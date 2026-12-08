"""Shared AI Inference Resilience, Circuit Breaker & Latency/Token Telemetry.

Provides dependency-free, thread-safe runtime resilience primitives shared across Layer 3
sovereign speech (Bhashini ULCA), Small Language Model (SLM) extraction, and Layer 2B
semantic prompt-injection guard adapters:
1. Consecutive-failure circuit breaker (`AiCircuitBreaker`) preventing cascading upstream
   brownouts from exhausting carrier webhook SLAs (WhatsApp, IVR, SMS).
2. Bounded deadline-aware retry helper (`execute_with_bounded_retry`) retrying only transient
   HTTP 429 / 5xx / transport outages within a fixed wall-clock latency budget.
3. Thread-safe inference telemetry hub (`AiTelemetryHub`) tracking per-service request counts,
   HTTP 429/5xx error counts, circuit-open rejections, prompt/completion token usage, and
   bounded p50/p95/p99 latency percentiles for Prometheus `/metrics` export.

See: decisions/step3.7_live_service_integration.md
See: decisions/step3.6_speech_and_translation_evaluation.md
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Final, TypeVar

from src.errors.service_errors import ServiceUnavailableError

__all__ = [
    "DEFAULT_CIRCUIT_FAILURE_THRESHOLD",
    "DEFAULT_CIRCUIT_RECOVERY_SECONDS",
    "AiCircuitBreaker",
    "AiCircuitBreakerConfig",
    "AiInferenceTelemetryRecorder",
    "AiInferenceTelemetrySnapshot",
    "AiTelemetryHub",
    "execute_with_bounded_retry",
    "get_shared_ai_telemetry_hub",
    "is_retryable_service_error",
]

DEFAULT_CIRCUIT_FAILURE_THRESHOLD: Final[int] = 5
DEFAULT_CIRCUIT_RECOVERY_SECONDS: Final[float] = 30.0

_MAX_LATENCY_WINDOW_SAMPLES: Final[int] = 512
_RETRYABLE_HTTP_STATUSES: Final[frozenset[HTTPStatus]] = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
_MILLISECONDS_PER_SECOND: Final[float] = 1000.0
_P50_QUANTILE: Final[float] = 0.50
_P95_QUANTILE: Final[float] = 0.95
_P99_QUANTILE: Final[float] = 0.99

_ReturnType = TypeVar("_ReturnType")


@dataclass(frozen=True, slots=True)
class AiCircuitBreakerConfig:
    """Configuration parameters for an AI service consecutive-failure circuit breaker."""

    failure_threshold: int = DEFAULT_CIRCUIT_FAILURE_THRESHOLD
    recovery_timeout_seconds: float = DEFAULT_CIRCUIT_RECOVERY_SECONDS

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError(f"failure_threshold must be at least 1, got {self.failure_threshold}.")
        if not math.isfinite(self.recovery_timeout_seconds) or self.recovery_timeout_seconds <= 0.0:
            raise ValueError(
                "recovery_timeout_seconds must be a finite positive float, "
                f"got {self.recovery_timeout_seconds}."
            )


class AiCircuitBreaker:
    """Thread-safe circuit breaker guarding upstream AI inference calls against brownouts."""

    def __init__(
        self,
        *,
        service_name: str,
        config: AiCircuitBreakerConfig | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """Initializes circuit breaker state for a single named AI service boundary."""
        self._service_name = service_name
        self._config = config or AiCircuitBreakerConfig()
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._opened_until_monotonic: float | None = None
        self._trip_count = 0

    @property
    def is_open(self) -> bool:
        """Returns True when the circuit is actively open and rejecting traffic."""
        with self._lock:
            return self._is_open_unlocked(self._clock())

    @property
    def consecutive_failures(self) -> int:
        """Returns the current count of consecutive upstream failures."""
        with self._lock:
            return self._consecutive_failures

    @property
    def trip_count(self) -> int:
        """Returns cumulative number of times the circuit has tripped open."""
        with self._lock:
            return self._trip_count

    def ensure_closed(self) -> None:
        """Raises ServiceUnavailableError immediately while the circuit is open."""
        with self._lock:
            now_monotonic = self._clock()
            if self._is_open_unlocked(now_monotonic):
                remaining_seconds = max(
                    0.0,
                    (self._opened_until_monotonic or now_monotonic) - now_monotonic,
                )
                raise ServiceUnavailableError(
                    f"Circuit breaker OPEN for '{self._service_name}' "
                    f"(retry after {remaining_seconds:.1f}s).",
                    service_name=self._service_name,
                    status_code=HTTPStatus.SERVICE_UNAVAILABLE,
                )

    def record_success(self) -> None:
        """Resets consecutive failure streak and closes the circuit."""
        with self._lock:
            self._consecutive_failures = 0
            self._opened_until_monotonic = None

    def record_failure(self) -> bool:
        """Records a retryable failure and returns True if this failure tripped the circuit."""
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._config.failure_threshold:
                now_monotonic = self._clock()
                was_already_open = self._is_open_unlocked(now_monotonic)
                self._opened_until_monotonic = now_monotonic + self._config.recovery_timeout_seconds
                if not was_already_open:
                    self._trip_count += 1
                    return True
            return False

    def reset(self) -> None:
        """Resets circuit breaker counters and state for isolated testing."""
        with self._lock:
            self._consecutive_failures = 0
            self._opened_until_monotonic = None
            self._trip_count = 0

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _is_open_unlocked(self, now_monotonic: float) -> bool:
        """Evaluates whether the cooldown window is still active (caller holds lock)."""
        if self._opened_until_monotonic is None:
            return False
        if now_monotonic >= self._opened_until_monotonic:
            self._opened_until_monotonic = None
            return False
        return True


@dataclass(frozen=True, slots=True)
class AiInferenceTelemetrySnapshot:
    """Point-in-time read-only telemetry summary for an AI inference service."""

    service_name: str
    total_requests: int
    error_count: int
    rate_limit_count: int
    server_error_count: int
    circuit_open_rejections: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_p50_ms: float
    latency_p95_ms: float
    latency_p99_ms: float


class AiInferenceTelemetryRecorder:
    """Thread-safe latency, token, and error telemetry collector for one AI service."""

    def __init__(self, service_name: str) -> None:
        """Initializes bounded latency window and zeroed inference counters."""
        self._service_name = service_name
        self._lock = threading.Lock()
        self._total_requests = 0
        self._error_count = 0
        self._rate_limit_count = 0
        self._server_error_count = 0
        self._circuit_open_rejections = 0
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._total_tokens = 0
        self._latencies_ms: deque[float] = deque(maxlen=_MAX_LATENCY_WINDOW_SAMPLES)

    def record_call(  # noqa: PLR0913
        self,
        *,
        latency_seconds: float,
        succeeded: bool,
        status_code: int | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        """Records a completed inference call with latency, error status, and token usage."""
        safe_latency_ms = max(0.0, latency_seconds * _MILLISECONDS_PER_SECOND)
        safe_prompt_tokens = max(0, prompt_tokens)
        safe_completion_tokens = max(0, completion_tokens)
        resolved_total_tokens = (
            max(0, total_tokens)
            if total_tokens > 0
            else safe_prompt_tokens + safe_completion_tokens
        )
        with self._lock:
            self._total_requests += 1
            self._latencies_ms.append(safe_latency_ms)
            self._prompt_tokens += safe_prompt_tokens
            self._completion_tokens += safe_completion_tokens
            self._total_tokens += resolved_total_tokens
            if not succeeded:
                self._error_count += 1
                if status_code == HTTPStatus.TOO_MANY_REQUESTS:
                    self._rate_limit_count += 1
                elif status_code is not None and status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
                    self._server_error_count += 1

    def record_circuit_open_rejection(self) -> None:
        """Increments count of calls short-circuited by an open circuit breaker."""
        with self._lock:
            self._circuit_open_rejections += 1

    def snapshot(self) -> AiInferenceTelemetrySnapshot:
        """Returns an immutable snapshot with computed p50, p95, and p99 latency in ms."""
        with self._lock:
            sorted_latencies = sorted(self._latencies_ms)
            return AiInferenceTelemetrySnapshot(
                service_name=self._service_name,
                total_requests=self._total_requests,
                error_count=self._error_count,
                rate_limit_count=self._rate_limit_count,
                server_error_count=self._server_error_count,
                circuit_open_rejections=self._circuit_open_rejections,
                prompt_tokens=self._prompt_tokens,
                completion_tokens=self._completion_tokens,
                total_tokens=self._total_tokens,
                latency_p50_ms=_compute_percentile(sorted_latencies, _P50_QUANTILE),
                latency_p95_ms=_compute_percentile(sorted_latencies, _P95_QUANTILE),
                latency_p99_ms=_compute_percentile(sorted_latencies, _P99_QUANTILE),
            )

    def reset(self) -> None:
        """Clears all telemetry counters and latency history."""
        with self._lock:
            self._total_requests = 0
            self._error_count = 0
            self._rate_limit_count = 0
            self._server_error_count = 0
            self._circuit_open_rejections = 0
            self._prompt_tokens = 0
            self._completion_tokens = 0
            self._total_tokens = 0
            self._latencies_ms.clear()


class AiTelemetryHub:
    """Process-wide registry aggregating per-service AI inference telemetry recorders."""

    def __init__(self) -> None:
        """Initializes thread-safe mapping of service names to telemetry recorders."""
        self._lock = threading.Lock()
        self._recorders: dict[str, AiInferenceTelemetryRecorder] = {}

    def get_recorder(self, service_name: str) -> AiInferenceTelemetryRecorder:
        """Returns or creates the telemetry recorder for a given AI service identifier."""
        normalized_name = service_name.strip().lower()
        with self._lock:
            recorder = self._recorders.get(normalized_name)
            if recorder is None:
                recorder = AiInferenceTelemetryRecorder(normalized_name)
                self._recorders[normalized_name] = recorder
            return recorder

    def snapshot_all(self) -> tuple[AiInferenceTelemetrySnapshot, ...]:
        """Returns sorted immutable snapshots for all tracked AI inference services."""
        with self._lock:
            ordered_names = sorted(self._recorders.keys())
            ordered_recorders = [self._recorders[name] for name in ordered_names]
        return tuple(recorder.snapshot() for recorder in ordered_recorders)

    def reset_all(self) -> None:
        """Resets every registered AI service telemetry recorder."""
        with self._lock:
            recorders = list(self._recorders.values())
        for recorder in recorders:
            recorder.reset()


_SHARED_AI_TELEMETRY_HUB: Final[AiTelemetryHub] = AiTelemetryHub()


def get_shared_ai_telemetry_hub() -> AiTelemetryHub:
    """Returns the singleton process-wide AI inference telemetry hub."""
    return _SHARED_AI_TELEMETRY_HUB


def is_retryable_service_error(error: Exception) -> bool:
    """Determines whether an exception represents a transient retryable AI upstream fault."""
    if not isinstance(error, ServiceUnavailableError):
        return False
    if error.status_code is None:
        return True
    return error.status_code in _RETRYABLE_HTTP_STATUSES


async def execute_with_bounded_retry(  # noqa: PLR0913
    operation: Callable[[], Awaitable[_ReturnType]],
    *,
    circuit_breaker: AiCircuitBreaker | None = None,
    telemetry_recorder: AiInferenceTelemetryRecorder | None = None,
    max_attempts: int = 2,
    initial_backoff_seconds: float = 0.15,
    total_budget_seconds: float | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
) -> _ReturnType:
    """Executes an async AI call with circuit-breaker gating and deadline-bounded retry."""
    resolved_attempts = max(1, max_attempts)
    resolved_sleep = sleep_fn or asyncio.sleep
    resolved_clock = clock or time.monotonic
    start_monotonic = resolved_clock()

    if circuit_breaker is not None:
        _ensure_circuit_closed_or_record(circuit_breaker, telemetry_recorder)

    last_error: Exception | None = None
    for attempt_index in range(resolved_attempts):
        try:
            result = await operation()
        except Exception as error:
            last_error = error
            if not is_retryable_service_error(error):
                raise
            if circuit_breaker is not None:
                circuit_breaker.record_failure()
            if attempt_index + 1 >= resolved_attempts:
                raise
            backoff_seconds = _resolve_bounded_backoff_seconds(
                attempt_index=attempt_index,
                initial_backoff_seconds=initial_backoff_seconds,
                total_budget_seconds=total_budget_seconds,
                elapsed_seconds=resolved_clock() - start_monotonic,
            )
            if backoff_seconds is None:
                raise
            if backoff_seconds > 0.0:
                await resolved_sleep(backoff_seconds)
            if circuit_breaker is not None:
                circuit_breaker.ensure_closed()
            continue

        if circuit_breaker is not None:
            circuit_breaker.record_success()
        return result

    if last_error is not None:
        raise last_error
    raise RuntimeError("Bounded retry loop exited without executing operation.")


# -----------------------------------------------------------------------------
# Private Module Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _ensure_circuit_closed_or_record(
    circuit_breaker: AiCircuitBreaker,
    telemetry_recorder: AiInferenceTelemetryRecorder | None,
) -> None:
    """Checks circuit breaker state and records rejection telemetry when open."""
    try:
        circuit_breaker.ensure_closed()
    except ServiceUnavailableError:
        if telemetry_recorder is not None:
            telemetry_recorder.record_circuit_open_rejection()
        raise


def _resolve_bounded_backoff_seconds(
    *,
    attempt_index: int,
    initial_backoff_seconds: float,
    total_budget_seconds: float | None,
    elapsed_seconds: float,
) -> float | None:
    """Computes exponential backoff clamped to the remaining retry deadline budget."""
    backoff_seconds = initial_backoff_seconds * float(1 << max(0, attempt_index))
    if total_budget_seconds is None:
        return backoff_seconds
    remaining_budget = total_budget_seconds - elapsed_seconds
    if remaining_budget <= 0.0:
        return None
    return min(backoff_seconds, remaining_budget)


def _compute_percentile(sorted_values: list[float], quantile: float) -> float:
    """Computes nearest-rank percentile from an already-sorted non-empty list of values."""
    if not sorted_values:
        return 0.0
    target_index = max(0, math.ceil(quantile * len(sorted_values)) - 1)
    clamped_index = min(len(sorted_values) - 1, target_index)
    return round(sorted_values[clamped_index], 3)
