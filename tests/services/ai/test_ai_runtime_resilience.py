"""Unit tests for shared AI circuit breaker, bounded retry, and telemetry hub."""

from http import HTTPStatus
from typing import Final

import pytest

from src.errors.service_errors import ServiceAuthenticationError, ServiceUnavailableError
from src.services.ai.ai_runtime_resilience import (
    AiCircuitBreaker,
    AiCircuitBreakerConfig,
    AiInferenceTelemetryRecorder,
    AiTelemetryHub,
    execute_with_bounded_retry,
    is_retryable_service_error,
)

_TEST_THRESHOLD: Final[int] = 2
_TEST_RECOVERY_SECONDS: Final[float] = 10.0
_TEST_PROMPT_TOKENS: Final[int] = 120
_TEST_COMPLETION_TOKENS: Final[int] = 45
_TEST_TOTAL_TOKENS: Final[int] = 165
_EXPECTED_RETRY_ATTEMPTS: Final[int] = 3
_EXPECTED_TELEMETRY_REQUESTS: Final[int] = 7
_EXPECTED_TELEMETRY_ERRORS: Final[int] = 2
_EXPECTED_MIN_P50_MS: Final[float] = 300.0
_EXPECTED_MIN_P95_MS: Final[float] = 600.0
_EXPECTED_MIN_P99_MS: Final[float] = 700.0


def test_circuit_breaker_opens_on_threshold_and_recovers_after_cooldown() -> None:
    current_time = 100.0

    def fake_clock() -> float:
        return current_time

    breaker = AiCircuitBreaker(
        service_name="sovereign_slm",
        config=AiCircuitBreakerConfig(
            failure_threshold=_TEST_THRESHOLD,
            recovery_timeout_seconds=_TEST_RECOVERY_SECONDS,
        ),
        clock=fake_clock,
    )

    assert breaker.is_open is False
    assert breaker.record_failure() is False
    assert breaker.is_open is False
    assert breaker.record_failure() is True
    assert breaker.is_open is True
    assert breaker.trip_count == 1

    with pytest.raises(ServiceUnavailableError, match="Circuit breaker OPEN"):
        breaker.ensure_closed()

    current_time = 111.0
    assert breaker.is_open is False
    breaker.ensure_closed()
    breaker.record_success()
    assert breaker.consecutive_failures == 0


def test_circuit_breaker_config_rejects_invalid_bounds() -> None:
    with pytest.raises(ValueError, match="failure_threshold"):
        AiCircuitBreakerConfig(failure_threshold=0)
    with pytest.raises(ValueError, match="recovery_timeout_seconds"):
        AiCircuitBreakerConfig(recovery_timeout_seconds=0.0)


@pytest.mark.asyncio
async def test_execute_with_bounded_retry_recovers_on_transient_429_and_503() -> None:
    attempts = 0
    recorded_sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_sleeps.append(seconds)

    async def flaky_operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ServiceUnavailableError(
                "rate limited",
                service_name="sovereign_slm",
                status_code=HTTPStatus.TOO_MANY_REQUESTS,
            )
        if attempts == _TEST_THRESHOLD:
            raise ServiceUnavailableError(
                "gateway unavailable",
                service_name="sovereign_slm",
                status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            )
        return "recovered"

    breaker = AiCircuitBreaker(
        service_name="sovereign_slm",
        config=AiCircuitBreakerConfig(failure_threshold=5, recovery_timeout_seconds=10.0),
    )
    result = await execute_with_bounded_retry(
        flaky_operation,
        circuit_breaker=breaker,
        max_attempts=_EXPECTED_RETRY_ATTEMPTS,
        initial_backoff_seconds=0.05,
        total_budget_seconds=2.0,
        sleep_fn=fake_sleep,
    )

    assert result == "recovered"
    assert attempts == _EXPECTED_RETRY_ATTEMPTS
    assert recorded_sleeps == [0.05, 0.1]
    assert breaker.consecutive_failures == 0


@pytest.mark.asyncio
async def test_execute_with_bounded_retry_does_not_retry_auth_failure_or_open_circuit() -> None:
    attempts = 0

    async def auth_failing_operation() -> str:
        nonlocal attempts
        attempts += 1
        raise ServiceAuthenticationError(
            "unauthorized",
            service_name="sovereign_slm",
            status_code=HTTPStatus.UNAUTHORIZED,
        )

    assert (
        is_retryable_service_error(ServiceAuthenticationError("auth", service_name="sovereign_slm"))
        is False
    )

    with pytest.raises(ServiceAuthenticationError, match="unauthorized"):
        await execute_with_bounded_retry(auth_failing_operation, max_attempts=3)
    assert attempts == 1

    breaker = AiCircuitBreaker(
        service_name="sovereign_slm",
        config=AiCircuitBreakerConfig(failure_threshold=1, recovery_timeout_seconds=60.0),
    )
    breaker.record_failure()
    recorder = AiInferenceTelemetryRecorder("sovereign_slm")

    with pytest.raises(ServiceUnavailableError, match="Circuit breaker OPEN"):
        await execute_with_bounded_retry(
            auth_failing_operation,
            circuit_breaker=breaker,
            telemetry_recorder=recorder,
            max_attempts=3,
        )
    assert recorder.snapshot().circuit_open_rejections == 1


def test_telemetry_hub_computes_percentiles_and_token_counters() -> None:
    hub = AiTelemetryHub()
    recorder = hub.get_recorder("sovereign_slm")

    for latency_seconds in (0.10, 0.20, 0.30, 0.40, 0.50):
        recorder.record_call(
            latency_seconds=latency_seconds,
            succeeded=True,
            prompt_tokens=_TEST_PROMPT_TOKENS,
            completion_tokens=_TEST_COMPLETION_TOKENS,
        )
    recorder.record_call(
        latency_seconds=0.60,
        succeeded=False,
        status_code=HTTPStatus.TOO_MANY_REQUESTS,
    )
    recorder.record_call(
        latency_seconds=0.70,
        succeeded=False,
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
    )

    snapshots = hub.snapshot_all()
    assert len(snapshots) == 1
    summary = snapshots[0]
    assert summary.service_name == "sovereign_slm"
    assert summary.total_requests == _EXPECTED_TELEMETRY_REQUESTS
    assert summary.error_count == _EXPECTED_TELEMETRY_ERRORS
    assert summary.rate_limit_count == 1
    assert summary.server_error_count == 1
    assert summary.prompt_tokens == _TEST_PROMPT_TOKENS * 5
    assert summary.completion_tokens == _TEST_COMPLETION_TOKENS * 5
    assert summary.total_tokens == _TEST_TOTAL_TOKENS * 5
    assert summary.latency_p50_ms >= _EXPECTED_MIN_P50_MS
    assert summary.latency_p95_ms >= _EXPECTED_MIN_P95_MS
    assert summary.latency_p99_ms >= _EXPECTED_MIN_P99_MS

    hub.reset_all()
    assert hub.snapshot_all()[0].total_requests == 0
