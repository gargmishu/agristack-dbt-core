"""Layer 3 AI Perception: Sovereign Bhashini Speech & Translation Service.

Provides stateless Automatic Speech Recognition (ASR), Neural Machine Translation (NMT),
and Text-to-Speech (TTS) model inference across 22 scheduled Indian languages.

Architectural Boundary (Layer 3 Bhashini Models vs. Layer 1 Telephony Edge):
- Bhashini (`BhashiniService` at Layer 3) provides the stateless foundational speech and
  translation model APIs (`ASR` audio-to-text, `NMT` text-to-text, `TTS` text-to-audio).
  It does not terminate SIP/PSTN telecom calls, manage Voice Activity Detection (VAD), or
  handle mid-call barge-in interruptions.
- Upstream telephony edge runtimes (such as COSS/EkStep's open-source VoicEra platform on
  8kHz PSTN/SIP paired with Layer 1 `IvrConnector`) answer feature-phone calls, manage
  real-time bidirectional audio streaming and VAD/barge-in at <₹1/min, and deliver signed
  8kHz/16kHz audio streams into `agristack-dbt-core`, which tokenizes PII in RAM (Layer 2),
  invokes `BhashiniService` (Layer 3), and enforces 3-Gate eligibility governance (Layer 4).

In production and staging environments, LiveBhashiniService enforces live HTTPS communication
with strict fail-fast configuration and fail-closed error handling (no mock fallback).
In non-production sandbox mode, setting `ENABLE_LIVE_BHASHINI=true` with non-placeholder
credentials opts cleanly into LiveBhashiniService; otherwise MockBhashiniService provides
deterministic simulation for offline testing.

See: decisions/step2.0_canonical_domain_schemas.md (Section 3.2)
See: decisions/step3.1_foundational_mock_boundaries.md (Section 3.1)
See: decisions/step3.7_live_service_integration.md
See: decisions/step3.6_speech_and_translation_evaluation.md
"""

from __future__ import annotations

import base64
import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Final, Literal, Protocol, Self

from httpx import AsyncClient

from src.config.service_settings import (
    get_bhashini_api_key,
    get_bhashini_endpoint,
    get_bhashini_pipeline_id,
    get_bhashini_timeout_seconds,
    get_bhashini_ulca_api_key,
    get_bhashini_user_id,
    get_enable_live_bhashini,
    get_max_audio_payload_bytes,
    is_live_only_environment,
    is_production,
)
from src.errors.service_errors import (
    AudioPayloadTooLargeError,
    ServiceConfigurationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.services.ai.ai_mock_fixtures import (
    DEFAULT_NMT_FALLBACK_KEY,
    MOCK_ASR_TRANSCRIPTIONS,
    MOCK_NMT_TRANSLATIONS,
    MOCK_STREAM_EMPTY_KEYWORD,
    MOCK_STREAM_ERROR_KEYWORDS,
    MOCK_TTS_URL_TEMPLATE,
)
from src.services.ai.ai_runtime_resilience import (
    AiCircuitBreaker,
    AiCircuitBreakerConfig,
    AiInferenceTelemetryRecorder,
    get_shared_ai_telemetry_hub,
    is_retryable_service_error,
)
from src.services.http_transport import (
    ServiceHttpTransport,
    ServiceTransportConfig,
    get_shared_http_client,
)

logger = logging.getLogger(__name__)

__all__ = [
    "BhashiniRuntimePreflight",
    "BhashiniService",
    "LiveBhashiniService",
    "MockBhashiniService",
    "UlcaPipelineCredentials",
    "create_bhashini_service",
    "fetch_ulca_pipeline_credentials",
    "inspect_bhashini_runtime_preflight",
    "probe_remote_audio_size",
    "validate_audio_payload_size",
]

_DEFAULT_AUDIO_PROBE_TIMEOUT_SECONDS: Final[float] = 2.0
_BASE64_BYTES_PER_QUANTUM: Final[int] = 3
_BASE64_CHARS_PER_QUANTUM: Final[int] = 4
_BASE64_DOUBLE_PADDING_BYTES: Final[int] = 2
_ULCA_PIPELINE_PATH: Final[str] = "/services/inference/pipeline"
_ULCA_CONFIG_BASE_URL: Final[str] = "https://meity-auth.ulcacontrib.org"
_ULCA_GET_MODELS_PIPELINE_PATH: Final[str] = "/ulca/apis/v0/model/getModelsPipeline"
_DEFAULT_ASR_SERVICE_IDS: Final[tuple[str, ...]] = (
    "bhashini/bharatgen/asr",
    "ai4bharat/conformer-hi-gpu--t4",
    "bhashini/iitm/asr-misc--gpu--t4",
)
_DEFAULT_NMT_SERVICE_IDS: Final[tuple[str, ...]] = (
    "bhashini/cdac-noida/nmt",
    "bhashini/iiith/nmt-all",
)
_DEFAULT_TTS_SERVICE_IDS: Final[tuple[str, ...]] = ("bhashini/bodhan/indic-tts",)
_DEFAULT_AUDIO_FORMAT: Final[str] = "wav"
_DEFAULT_SAMPLING_RATE_HZ: Final[int] = 8000
_DEFAULT_TTS_GENDER: Final[str] = "female"
_DATA_URI_PREFIX: Final[str] = "data:"
_DATA_URI_WAV_PREFIX: Final[str] = "data:audio/wav;base64,"
_MOCK_KEY_PREFIX: Final[str] = "mock_"
_MEDIA_TYPE_TO_AUDIO_FORMAT: Final[dict[str, str]] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "mp4",
    "audio/flac": "flac",
}
_MAX_REGISTERED_AUDIO_TRANSCRIPTS: Final[int] = 128

LocalAudioResolver = Callable[[str], tuple[bytes, str] | None]


@dataclass(frozen=True, slots=True)
class BhashiniRuntimePreflight:
    """Preflight summary describing resolved Bhashini speech/translation runtime mode."""

    mode: Literal["LIVE", "MOCK"]
    endpoint_url: str | None
    timeout_seconds: float
    asr_service_ids: tuple[str, ...]
    nmt_service_ids: tuple[str, ...]
    tts_service_ids: tuple[str, ...]
    activation_policy: str


@dataclass(frozen=True, slots=True)
class UlcaPipelineCredentials:
    """Refreshed ULCA Dhruva inference callback URL and Authorization credential."""

    callback_url: str
    inference_api_key: str
    pipeline_id: str


def validate_audio_payload_size(
    audio_url: str,
    *,
    max_bytes: int | None = None,
    audio_size_bytes: int | None = None,
) -> int | None:
    """Enforces MAX_AUDIO_PAYLOAD_BYTES on reported byte counts and inline base64 data URIs.

    Args:
        audio_url: HTTP/HTTPS recording URL or inline `data:audio/...;base64,...` URI.
        max_bytes: Optional explicit byte ceiling (defaults to MAX_AUDIO_PAYLOAD_BYTES / 5 MiB).
        audio_size_bytes: Optional reported audio payload size in bytes from carrier metadata.

    Returns:
        Validated audio payload byte size if known, or None when remote size is unknown.

    Raises:
        AudioPayloadTooLargeError: If reported or inline decoded audio exceeds max_bytes (413).
    """
    effective_max_bytes = max_bytes if max_bytes is not None else get_max_audio_payload_bytes()
    if audio_size_bytes is not None and audio_size_bytes > effective_max_bytes:
        raise AudioPayloadTooLargeError(
            f"Audio payload size ({audio_size_bytes} bytes) exceeds maximum permitted limit "
            f"of {effective_max_bytes} bytes.",
            actual_bytes=audio_size_bytes,
            max_bytes=effective_max_bytes,
            service_name="bhashini",
        )

    stripped_url = audio_url.strip()
    if stripped_url.startswith(_DATA_URI_PREFIX) and "," in stripped_url:
        decoded_bytes = _estimate_data_uri_decoded_bytes(stripped_url)
        if decoded_bytes > effective_max_bytes:
            raise AudioPayloadTooLargeError(
                f"Inline audio payload size ({decoded_bytes} bytes) exceeds maximum permitted "
                f"limit of {effective_max_bytes} bytes.",
                actual_bytes=decoded_bytes,
                max_bytes=effective_max_bytes,
                service_name="bhashini",
            )
        return decoded_bytes

    return audio_size_bytes


async def probe_remote_audio_size(
    audio_url: str,
    *,
    http_client: AsyncClient,
    max_bytes: int | None = None,
    timeout_seconds: float = _DEFAULT_AUDIO_PROBE_TIMEOUT_SECONDS,
) -> int | None:
    """Probes remote HTTP/HTTPS audio Content-Length via HEAD and enforces max_bytes.

    Sends an unauthenticated HEAD request so Bhashini API credentials are never forwarded to
    third-party carrier or telephony media hosts. Fails closed with AudioPayloadTooLargeError
    (HTTP 413) whenever Content-Length exceeds the configured limit.
    """
    stripped_url = audio_url.strip()
    if not stripped_url.startswith(("http://", "https://")):
        return None

    effective_max_bytes = max_bytes if max_bytes is not None else get_max_audio_payload_bytes()
    try:
        head_response = await http_client.head(
            stripped_url,
            follow_redirects=True,
            timeout=timeout_seconds,
        )
    except Exception as error:
        logger.debug("Skipping remote audio HEAD probe after transport error: %s", error)
        return None

    raw_content_length = head_response.headers.get("content-length")
    if raw_content_length is None or not raw_content_length.strip():
        return None

    try:
        content_length = int(raw_content_length.strip())
    except ValueError:
        return None

    if content_length > effective_max_bytes:
        raise AudioPayloadTooLargeError(
            f"Remote audio payload size ({content_length} bytes) exceeds maximum permitted "
            f"limit of {effective_max_bytes} bytes.",
            actual_bytes=content_length,
            max_bytes=effective_max_bytes,
            service_name="bhashini",
        )
    return content_length


async def fetch_ulca_pipeline_credentials(  # noqa: PLR0913
    *,
    user_id: str | None = None,
    ulca_api_key: str | None = None,
    pipeline_id: str | None = None,
    config_base_url: str = _ULCA_CONFIG_BASE_URL,
    http_client: AsyncClient | None = None,
    timeout_seconds: float | None = None,
) -> UlcaPipelineCredentials:
    """Refreshes live Dhruva callback URL and inference key via ULCA getModelsPipeline.

    Exchanges developer `BHASHINI_USER_ID` and `BHASHINI_ULCA_API_KEY` credentials against
    the MeitY ULCA configuration handshake so expired inference keys can be renewed cleanly
    at startup without manual token copying.
    """
    resolved_user_id = (user_id or get_bhashini_user_id() or "").strip()
    resolved_ulca_key = (ulca_api_key or get_bhashini_ulca_api_key() or "").strip()
    resolved_pipeline_id = (pipeline_id or get_bhashini_pipeline_id()).strip()
    if not resolved_user_id or not resolved_ulca_key:
        raise ServiceConfigurationError(
            "Both 'BHASHINI_USER_ID' and 'BHASHINI_ULCA_API_KEY' are required to refresh "
            "ULCA pipeline credentials.",
            service_name="bhashini",
        )

    resolved_timeout = (
        timeout_seconds if timeout_seconds is not None else get_bhashini_timeout_seconds()
    )
    resolved_client = http_client or get_shared_http_client()
    target_url = f"{config_base_url.rstrip('/')}{_ULCA_GET_MODELS_PIPELINE_PATH}"
    handshake_payload: dict[str, Any] = {
        "pipelineTasks": [
            {"taskType": "asr", "config": {"language": {"sourceLanguage": "hi"}}},
            {
                "taskType": "translation",
                "config": {"language": {"sourceLanguage": "hi", "targetLanguage": "en"}},
            },
            {"taskType": "tts", "config": {"language": {"sourceLanguage": "hi"}}},
        ],
        "pipelineRequestConfig": {"pipelineId": resolved_pipeline_id},
    }
    try:
        response = await resolved_client.post(
            target_url,
            json=handshake_payload,
            headers={
                "Content-Type": "application/json",
                "userID": resolved_user_id,
                "ulcaApiKey": resolved_ulca_key,
            },
            timeout=resolved_timeout,
        )
    except Exception as error:
        raise ServiceUnavailableError(
            f"ULCA getModelsPipeline handshake failed: {error}",
            service_name="bhashini",
        ) from error

    if response.status_code != HTTPStatus.OK:
        raise ServiceUnavailableError(
            f"ULCA getModelsPipeline handshake returned status={response.status_code}.",
            service_name="bhashini",
            status_code=response.status_code,
        )

    try:
        response_data = response.json()
        endpoint_block = response_data["pipelineInferenceAPIEndPoint"]
        callback_url = str(endpoint_block["callbackUrl"]).strip()
        inference_key = str(endpoint_block["inferenceApiKey"]["value"]).strip()
    except Exception as error:
        raise ServiceResponsePayloadError(
            f"ULCA getModelsPipeline response from {target_url} violated schema: {error}",
            service_name="bhashini",
        ) from error

    if not callback_url or not inference_key:
        raise ServiceResponsePayloadError(
            f"ULCA getModelsPipeline response from {target_url} returned empty credentials.",
            service_name="bhashini",
        )

    return UlcaPipelineCredentials(
        callback_url=callback_url,
        inference_api_key=inference_key,
        pipeline_id=resolved_pipeline_id,
    )


def inspect_bhashini_runtime_preflight(
    *,
    require_live: bool | None = None,
) -> BhashiniRuntimePreflight:
    """Inspects Bhashini environment settings and returns the resolved runtime mode.

    Raises:
        ServiceConfigurationError: If live mode is mandatory or explicitly opted in via
            `ENABLE_LIVE_BHASHINI=true` while endpoint/key credentials are missing or mock.
    """
    resolved_timeout = get_bhashini_timeout_seconds()
    must_be_live = is_live_only_environment() if require_live is None else require_live
    if must_be_live:
        configured_endpoint = get_bhashini_endpoint()
        configured_key = get_bhashini_api_key()
        _validate_live_bhashini_credentials(configured_endpoint, configured_key)
        activation_label = (
            "PRODUCTION_MANDATORY (Fail-Closed Live Speech)"
            if is_production()
            else "LIVE_ONLY_ENVIRONMENT (Fail-Closed Live Speech)"
        )
        return BhashiniRuntimePreflight(
            mode="LIVE",
            endpoint_url=configured_endpoint,
            timeout_seconds=resolved_timeout,
            asr_service_ids=_DEFAULT_ASR_SERVICE_IDS,
            nmt_service_ids=_DEFAULT_NMT_SERVICE_IDS,
            tts_service_ids=_DEFAULT_TTS_SERVICE_IDS,
            activation_policy=activation_label,
        )

    if require_live is None and get_enable_live_bhashini():
        configured_endpoint = get_bhashini_endpoint()
        configured_key = get_bhashini_api_key()
        _validate_live_bhashini_credentials(configured_endpoint, configured_key)
        return BhashiniRuntimePreflight(
            mode="LIVE",
            endpoint_url=configured_endpoint,
            timeout_seconds=resolved_timeout,
            asr_service_ids=_DEFAULT_ASR_SERVICE_IDS,
            nmt_service_ids=_DEFAULT_NMT_SERVICE_IDS,
            tts_service_ids=_DEFAULT_TTS_SERVICE_IDS,
            activation_policy="SANDBOX_OPT_IN (ENABLE_LIVE_BHASHINI=true)",
        )

    return BhashiniRuntimePreflight(
        mode="MOCK",
        endpoint_url=None,
        timeout_seconds=resolved_timeout,
        asr_service_ids=_DEFAULT_ASR_SERVICE_IDS,
        nmt_service_ids=_DEFAULT_NMT_SERVICE_IDS,
        tts_service_ids=_DEFAULT_TTS_SERVICE_IDS,
        activation_policy="OFFLINE_HERMETIC (Deterministic Mock Speech/Translation)",
    )


class BhashiniService(Protocol):
    """Protocol interface for multi-lingual Indic speech and translation perception.

    Provides automated ASR transcription, NMT vernacular translation, and TTS audio synthesis.
    """

    async def transcribe_audio(self, audio_url: str, language_locale: str) -> str:
        """Transcribes raw voice stream into text."""
        ...

    async def translate_text(
        self, text: str, source_locale: str, target_locale: str = "en-IN"
    ) -> str:
        """Translates text content into standard English or vernacular locale."""
        ...

    async def synthesize_speech(self, text: str, language_locale: str) -> str:
        """Synthesizes response text into spoken audio stream URL."""
        ...


class LiveBhashiniService:
    """Production live client executing HTTPS calls to sovereign Bhashini ULCA gateways.

    Dispatches standard ULCA inference pipeline tasks (`asr`, `translation`, `tts`) to
    `/services/inference/pipeline` with verified `serviceId` failover, per-task circuit-breaker
    protection, and latency telemetry. Strictly requires endpoint URL, inference API key,
    and pooled HTTP client. Fails closed with ServiceUnavailableError on network errors,
    timeouts, or remote 5xx outages, raises ServiceRequestPayloadError on malformed audio
    streams or unprocessable payloads (400/415/422), and raises ServiceResponsePayloadError
    on schema contract violations (502).
    """

    def __init__(  # noqa: PLR0913
        self,
        endpoint_url: str,
        api_key: str,
        http_client: AsyncClient,
        *,
        timeout_seconds: float | None = None,
        max_audio_payload_bytes: int | None = None,
        audio_probe_client: AsyncClient | None = None,
        asr_service_ids: tuple[str, ...] = _DEFAULT_ASR_SERVICE_IDS,
        nmt_service_ids: tuple[str, ...] = _DEFAULT_NMT_SERVICE_IDS,
        tts_service_ids: tuple[str, ...] = _DEFAULT_TTS_SERVICE_IDS,
        local_audio_resolver: LocalAudioResolver | None = None,
        circuit_breaker_config: AiCircuitBreakerConfig | None = None,
    ) -> None:
        """Initializes live Bhashini client with mandatory credentials, failover, and telemetry."""
        normalized_base_url = self._normalize_base_endpoint(endpoint_url)
        resolved_timeout = (
            timeout_seconds if timeout_seconds is not None else get_bhashini_timeout_seconds()
        )
        self._max_audio_payload_bytes = max_audio_payload_bytes
        self._audio_probe_client = audio_probe_client
        self._asr_service_ids = asr_service_ids or _DEFAULT_ASR_SERVICE_IDS
        self._nmt_service_ids = nmt_service_ids or _DEFAULT_NMT_SERVICE_IDS
        self._tts_service_ids = tts_service_ids or _DEFAULT_TTS_SERVICE_IDS
        self._local_audio_resolver = local_audio_resolver
        self._task_circuit_breakers: dict[str, AiCircuitBreaker] = {
            "asr": AiCircuitBreaker(service_name="bhashini_asr", config=circuit_breaker_config),
            "translation": AiCircuitBreaker(
                service_name="bhashini_nmt", config=circuit_breaker_config
            ),
            "tts": AiCircuitBreaker(service_name="bhashini_tts", config=circuit_breaker_config),
        }
        telemetry_hub = get_shared_ai_telemetry_hub()
        self._task_telemetry: dict[str, AiInferenceTelemetryRecorder] = {
            "asr": telemetry_hub.get_recorder("bhashini_asr"),
            "translation": telemetry_hub.get_recorder("bhashini_nmt"),
            "tts": telemetry_hub.get_recorder("bhashini_tts"),
        }
        self._transport = ServiceHttpTransport(
            http_client=http_client,
            api_key=api_key,
            config=ServiceTransportConfig(
                service_name="bhashini",
                service_title="Bhashini",
                timeout_seconds=resolved_timeout,
                auth_scheme="",
            ),
            base_url=normalized_base_url,
        )

    @classmethod
    def from_env(  # noqa: PLR0913
        cls,
        *,
        endpoint_url: str | None = None,
        api_key: str | None = None,
        http_client: AsyncClient | None = None,
        timeout_seconds: float | None = None,
        max_audio_payload_bytes: int | None = None,
        audio_probe_client: AsyncClient | None = None,
        local_audio_resolver: LocalAudioResolver | None = None,
    ) -> Self:
        """Factory constructor building live instance from environment settings or overrides."""
        return cls(
            endpoint_url=endpoint_url or get_bhashini_endpoint() or "",
            api_key=api_key or get_bhashini_api_key() or "",
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
            max_audio_payload_bytes=max_audio_payload_bytes,
            audio_probe_client=audio_probe_client,
            local_audio_resolver=local_audio_resolver,
        )

    def bind_local_audio_resolver(self, resolver: LocalAudioResolver | None) -> None:
        """Binds an optional in-RAM resolver translating sandbox media URLs to inline audio."""
        self._local_audio_resolver = resolver

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def transcribe_audio(
        self,
        audio_url: str,
        language_locale: str,
        *,
        audio_size_bytes: int | None = None,
    ) -> str:
        """Transcribes raw voice stream into text via live Bhashini ASR pipeline endpoint.

        Args:
            audio_url: Valid HTTP/HTTPS audio recording URL or base64 data URI from edge.
            language_locale: BCP 47 language locale identifier (e.g., 'hi-IN', 'ta-IN').
            audio_size_bytes: Optional reported audio size in bytes enforced prior to ASR.

        Returns:
            Transcribed text string in original spoken language.

        Raises:
            AudioPayloadTooLargeError: If audio exceeds MAX_AUDIO_PAYLOAD_BYTES (HTTP 413).
            ServiceRequestPayloadError: If audio file is malformed or rejected (400/415/422).
            ServiceResponsePayloadError: If response from Bhashini violates schema contract.
            ServiceUnavailableError: If live Bhashini service fails, times out, or returns 5xx.
            ServiceAuthenticationError: If live Bhashini service returns 401/403.
        """
        effective_max_bytes = (
            self._max_audio_payload_bytes
            if self._max_audio_payload_bytes is not None
            else get_max_audio_payload_bytes()
        )
        effective_audio_url, effective_audio_format = self._resolve_effective_audio_source(
            audio_url
        )
        validate_audio_payload_size(
            effective_audio_url,
            max_bytes=effective_max_bytes,
            audio_size_bytes=audio_size_bytes,
        )
        if (
            self._audio_probe_client is not None
            and audio_size_bytes is None
            and not effective_audio_url.strip().startswith(_DATA_URI_PREFIX)
        ):
            await probe_remote_audio_size(
                effective_audio_url,
                http_client=self._audio_probe_client,
                max_bytes=effective_max_bytes,
            )

        url_hash = hashlib.sha256(audio_url.encode("utf-8")).hexdigest()[:16]
        source_language = self._extract_language_code(language_locale)
        logger.info("Live transcribing audio for url_hash=%s locale=%s", url_hash, language_locale)

        audio_input = self._build_audio_input(effective_audio_url)
        response_data = await self._dispatch_with_service_failover(
            task_type="asr",
            service_ids=self._asr_service_ids,
            payload_builder=lambda service_id: {
                "pipelineTasks": [
                    {
                        "taskType": "asr",
                        "config": {
                            "language": {"sourceLanguage": source_language},
                            "serviceId": service_id,
                            "audioFormat": effective_audio_format,
                            "samplingRate": _DEFAULT_SAMPLING_RATE_HZ,
                        },
                    }
                ],
                "inputData": {"audio": [audio_input]},
            },
            context_label=f"audio_hash={url_hash}",
        )
        transcript = self._extract_pipeline_text_field(response_data, field_name="source")
        if transcript is not None:
            return transcript
        target_url = self._transport.resolve_url(_ULCA_PIPELINE_PATH)
        raise ServiceResponsePayloadError(
            f"Live Bhashini ASR response from {target_url} missing 'transcript' field.",
            service_name="bhashini",
        )

    async def translate_text(
        self, text: str, source_locale: str, target_locale: str = "en-IN"
    ) -> str:
        """Translates text content via live Bhashini NMT pipeline endpoint.

        Args:
            text: Source text string to translate.
            source_locale: Source language locale identifier.
            target_locale: Target language locale identifier (default: 'en-IN').

        Returns:
            Translated text string.

        Raises:
            ServiceRequestPayloadError: If translation payload is rejected as invalid (400/422).
            ServiceResponsePayloadError: If response from Bhashini violates schema contract.
            ServiceUnavailableError: If live Bhashini service fails, times out, or returns 5xx.
            ServiceAuthenticationError: If live Bhashini service returns 401/403.
        """
        logger.info("Live translating text from %s to %s", source_locale, target_locale)
        if not text.strip():
            return ""

        source_language = self._extract_language_code(source_locale)
        target_language = self._extract_language_code(target_locale)
        if source_language == target_language:
            return text

        response_data = await self._dispatch_with_service_failover(
            task_type="translation",
            service_ids=self._nmt_service_ids,
            payload_builder=lambda service_id: {
                "pipelineTasks": [
                    {
                        "taskType": "translation",
                        "config": {
                            "language": {
                                "sourceLanguage": source_language,
                                "targetLanguage": target_language,
                            },
                            "serviceId": service_id,
                        },
                    }
                ],
                "inputData": {"input": [{"source": text}]},
            },
            context_label=f"{source_locale}->{target_locale}",
        )
        translated_text = self._extract_pipeline_text_field(response_data, field_name="target")
        if translated_text is not None:
            return translated_text
        target_url = self._transport.resolve_url(_ULCA_PIPELINE_PATH)
        raise ServiceResponsePayloadError(
            f"Live Bhashini NMT response from {target_url} missing 'translated_text' field.",
            service_name="bhashini",
        )

    async def synthesize_speech(self, text: str, language_locale: str) -> str:
        """Synthesizes response text into spoken audio URI via live Bhashini TTS pipeline endpoint.

        Args:
            text: Text content to synthesize into speech.
            language_locale: Target speech language locale identifier.

        Returns:
            Audio URI or `data:audio/wav;base64,...` payload of generated speech recording.

        Raises:
            ValueError: If response text is empty.
            ServiceRequestPayloadError: If synthesis payload is rejected as invalid (400/422).
            ServiceResponsePayloadError: If response from Bhashini violates schema contract.
            ServiceUnavailableError: If live Bhashini service fails, times out, or returns 5xx.
            ServiceAuthenticationError: If live Bhashini service returns 401/403.
        """
        logger.info(
            "Live synthesizing speech for locale=%s text_len=%d", language_locale, len(text)
        )
        if not text.strip():
            raise ValueError("Cannot synthesize empty response text into speech.")

        source_language = self._extract_language_code(language_locale)
        response_data = await self._dispatch_with_service_failover(
            task_type="tts",
            service_ids=self._tts_service_ids,
            payload_builder=lambda service_id: {
                "pipelineTasks": [
                    {
                        "taskType": "tts",
                        "config": {
                            "language": {"sourceLanguage": source_language},
                            "serviceId": service_id,
                            "gender": _DEFAULT_TTS_GENDER,
                            "samplingRate": _DEFAULT_SAMPLING_RATE_HZ,
                        },
                    }
                ],
                "inputData": {"input": [{"source": text}]},
            },
            context_label=f"locale={language_locale}",
        )
        audio_uri = self._extract_pipeline_audio_uri(response_data)
        if audio_uri is not None:
            return audio_uri
        target_url = self._transport.resolve_url(_ULCA_PIPELINE_PATH)
        raise ServiceResponsePayloadError(
            f"Live Bhashini TTS response from {target_url} missing 'audio_url' field.",
            service_name="bhashini",
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _dispatch_with_service_failover(
        self,
        *,
        task_type: str,
        service_ids: tuple[str, ...],
        payload_builder: Callable[[str], dict[str, Any]],
        context_label: str,
    ) -> dict[str, Any]:
        """Dispatches a ULCA pipeline task with circuit-breaker gating and serviceId failover."""
        circuit_breaker = self._task_circuit_breakers[task_type]
        telemetry_recorder = self._task_telemetry[task_type]
        try:
            circuit_breaker.ensure_closed()
        except ServiceUnavailableError:
            telemetry_recorder.record_circuit_open_rejection()
            raise

        last_unavailable_error: ServiceUnavailableError | None = None
        for service_index, service_id in enumerate(service_ids):
            started_monotonic = time.monotonic()
            try:
                response_data = await self._transport.post_json(
                    _ULCA_PIPELINE_PATH,
                    payload=payload_builder(service_id),
                    context_label=f"{context_label} serviceId={service_id}",
                )
            except Exception as error:
                elapsed_seconds = time.monotonic() - started_monotonic
                status_code = (
                    error.status_code if isinstance(error, ServiceUnavailableError) else None
                )
                telemetry_recorder.record_call(
                    latency_seconds=elapsed_seconds,
                    succeeded=False,
                    status_code=status_code,
                )
                if not is_retryable_service_error(error):
                    raise
                if isinstance(error, ServiceUnavailableError):
                    last_unavailable_error = error
                has_fallback = service_index + 1 < len(service_ids)
                if has_fallback:
                    logger.warning(
                        "Bhashini %s serviceId=%s failed (%s); failing over to next serviceId",
                        task_type,
                        service_id,
                        error,
                    )
                    continue
                circuit_breaker.record_failure()
                raise

            elapsed_seconds = time.monotonic() - started_monotonic
            telemetry_recorder.record_call(latency_seconds=elapsed_seconds, succeeded=True)
            circuit_breaker.record_success()
            return response_data

        circuit_breaker.record_failure()
        if last_unavailable_error is not None:
            raise last_unavailable_error
        raise ServiceUnavailableError(
            f"All Bhashini {task_type} serviceIds failed for {context_label}.",
            service_name="bhashini",
        )

    def _resolve_effective_audio_source(self, audio_url: str) -> tuple[str, str]:
        """Resolves local sandbox URLs into inline base64 data URIs and derives audioFormat."""
        stripped_url = audio_url.strip()
        if self._local_audio_resolver is not None and not stripped_url.startswith(_DATA_URI_PREFIX):
            resolved_clip = self._local_audio_resolver(stripped_url)
            if resolved_clip is not None:
                raw_bytes, media_type = resolved_clip
                normalized_mime = media_type.split(";", maxsplit=1)[0].strip().lower()
                audio_format = _MEDIA_TYPE_TO_AUDIO_FORMAT.get(
                    normalized_mime, _DEFAULT_AUDIO_FORMAT
                )
                encoded_bytes = base64.b64encode(raw_bytes).decode("ascii")
                return f"data:{normalized_mime};base64,{encoded_bytes}", audio_format

        return stripped_url, self._detect_audio_format(stripped_url)

    @staticmethod
    def _detect_audio_format(audio_url: str) -> str:
        """Detects ULCA audioFormat ('wav', 'webm', 'ogg', 'mp3', etc.) from URI or extension."""
        lowered_url = audio_url.strip().lower()
        if lowered_url.startswith(_DATA_URI_PREFIX) and "," in lowered_url:
            header_part = lowered_url.split(",", maxsplit=1)[0]
            mime_candidate = header_part[5:].split(";", maxsplit=1)[0].strip()
            return _MEDIA_TYPE_TO_AUDIO_FORMAT.get(mime_candidate, _DEFAULT_AUDIO_FORMAT)
        clean_path = lowered_url.split("?", maxsplit=1)[0]
        for extension in ("webm", "ogg", "mp3", "mp4", "flac", "wav"):
            if clean_path.endswith(f".{extension}"):
                return extension
        return _DEFAULT_AUDIO_FORMAT

    @staticmethod
    def _normalize_base_endpoint(endpoint_url: str) -> str:
        """Strips trailing ULCA pipeline path if caller supplied full callback URL."""
        cleaned = endpoint_url.strip().rstrip("/")
        if cleaned.endswith(_ULCA_PIPELINE_PATH):
            return cleaned[: -len(_ULCA_PIPELINE_PATH)]
        return cleaned

    @staticmethod
    def _extract_language_code(language_locale: str) -> str:
        """Normalizes BCP 47 locale (e.g. 'hi-IN') into ULCA ISO-639-1 language code ('hi')."""
        return language_locale.strip().split("-", maxsplit=1)[0].split("_", maxsplit=1)[0].lower()

    @staticmethod
    def _build_audio_input(audio_url: str) -> dict[str, str]:
        """Constructs ULCA audio input object from a data URI or remote HTTP/HTTPS URL."""
        stripped_url = audio_url.strip()
        if stripped_url.startswith(_DATA_URI_PREFIX) and "," in stripped_url:
            base64_content = stripped_url.split(",", maxsplit=1)[1]
            return {"audioContent": base64_content}
        return {"audioUri": stripped_url}

    @staticmethod
    def _extract_first_task_response(response_data: dict[str, Any]) -> dict[str, Any] | None:
        """Extracts the first task dictionary from ULCA pipelineResponse list."""
        pipeline_response = response_data.get("pipelineResponse")
        if not isinstance(pipeline_response, list) or not pipeline_response:
            return None
        first_task = pipeline_response[0]
        return first_task if isinstance(first_task, dict) else None

    @classmethod
    def _extract_pipeline_text_field(
        cls, response_data: dict[str, Any], field_name: str
    ) -> str | None:
        """Extracts string field ('source' for ASR or 'target' for NMT) from pipeline output."""
        first_task = cls._extract_first_task_response(response_data)
        if first_task is None:
            return None
        output_items = first_task.get("output")
        if not isinstance(output_items, list) or not output_items:
            return None
        first_output = output_items[0]
        if not isinstance(first_output, dict):
            return None
        field_value = first_output.get(field_name)
        return field_value if isinstance(field_value, str) else None

    @classmethod
    def _extract_pipeline_audio_uri(cls, response_data: dict[str, Any]) -> str | None:
        """Extracts audio URI or formats base64 audioContent from TTS pipeline output."""
        first_task = cls._extract_first_task_response(response_data)
        if first_task is None:
            return None
        audio_items = first_task.get("audio")
        if not isinstance(audio_items, list) or not audio_items:
            return None
        first_audio = audio_items[0]
        if not isinstance(first_audio, dict):
            return None
        audio_uri = first_audio.get("audioUri")
        if isinstance(audio_uri, str) and audio_uri.strip():
            return audio_uri.strip()
        audio_content = first_audio.get("audioContent")
        if isinstance(audio_content, str) and audio_content.strip():
            return f"{_DATA_URI_WAV_PREFIX}{audio_content.strip()}"
        return None


class MockBhashiniService:
    """Deterministic local simulation of Bhashini perception for offline testing."""

    def __init__(self) -> None:
        """Initializes local Bhashini simulator with bounded in-memory transcript registry."""
        self._registered_transcripts: dict[str, str] = {}

    def register_audio_transcript(self, audio_url: str, sanitized_transcript: str) -> None:
        """Registers a sanitized Zero-PII transcript for a locally recorded sandbox audio URL."""
        cleaned_url = audio_url.strip()
        if not cleaned_url:
            return
        if len(self._registered_transcripts) >= _MAX_REGISTERED_AUDIO_TRANSCRIPTS:
            oldest_url = next(iter(self._registered_transcripts))
            self._registered_transcripts.pop(oldest_url, None)
        self._registered_transcripts[cleaned_url] = sanitized_transcript.strip()

    async def transcribe_audio(self, audio_url: str, language_locale: str) -> str:
        """Simulates speech transcription using registered sandbox recordings or mock rules."""
        cleaned_url = audio_url.strip()
        if cleaned_url in self._registered_transcripts:
            return self._registered_transcripts[cleaned_url]

        url_lower = cleaned_url.lower()
        if MOCK_STREAM_EMPTY_KEYWORD in url_lower:
            return ""
        if any(error_keyword in url_lower for error_keyword in MOCK_STREAM_ERROR_KEYWORDS):
            raise ServiceRequestPayloadError(
                "ASR audio stream formatting or download error.",
                service_name="bhashini",
            )
        return MOCK_ASR_TRANSCRIPTIONS.get(language_locale, MOCK_ASR_TRANSCRIPTIONS["default"])

    async def translate_text(
        self, text: str, source_locale: str, target_locale: str = "en-IN"
    ) -> str:
        """Simulates regional translation with deterministic dictionary mapping."""
        if not text.strip():
            return ""
        if source_locale == target_locale:
            return text
        if source_locale.startswith("hi") and target_locale.startswith("en"):
            for keyword, translation in MOCK_NMT_TRANSLATIONS.items():
                if keyword in text.lower():
                    return translation
            return MOCK_NMT_TRANSLATIONS[DEFAULT_NMT_FALLBACK_KEY]
        return f"[Translated to {target_locale}] {text}"

    async def synthesize_speech(self, text: str, language_locale: str) -> str:
        """Simulates speech synthesis with deterministic audio URL template."""
        if not text.strip():
            raise ValueError("Cannot synthesize empty response text into speech.")
        clean_locale = language_locale.replace("-", "_").lower()
        return MOCK_TTS_URL_TEMPLATE.format(locale=clean_locale)


def create_bhashini_service(  # noqa: PLR0913
    *,
    endpoint_url: str | None = None,
    api_key: str | None = None,
    http_client: AsyncClient | None = None,
    timeout_seconds: float | None = None,
    require_live: bool | None = None,
    local_audio_resolver: LocalAudioResolver | None = None,
) -> BhashiniService:
    """Factory creating appropriate Bhashini service implementation based on environment.

    Resolution follows a 4-tier precedence model:
    1. Mandatory Production / Staging: If require_live=True (or ENVIRONMENT is 'production' or
       'staging'), constructs LiveBhashiniService via environment settings, failing fast if
       credentials are missing or placeholder.
    2. Explicit Parameters: If endpoint_url and api_key are provided directly as arguments,
       constructs LiveBhashiniService targeting those coordinates (useful for local WireMock,
       stub proxies, or partial sandbox integration without enforcing production invariants).
    3. Explicit Sandbox Opt-In: When require_live is None and ENABLE_LIVE_BHASHINI=true,
       constructs LiveBhashiniService after validating non-placeholder BHASHINI_API_ENDPOINT
       and BHASHINI_API_KEY credentials.
    4. Offline Simulation: Otherwise returns MockBhashiniService to guarantee offline test
       isolation for local development and CI pipelines.
    """
    must_be_live = is_live_only_environment() if require_live is None else require_live
    if must_be_live:
        return LiveBhashiniService.from_env(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
            local_audio_resolver=local_audio_resolver,
        )

    if endpoint_url and api_key:
        return LiveBhashiniService(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
            local_audio_resolver=local_audio_resolver,
        )

    if require_live is None and get_enable_live_bhashini():
        configured_endpoint = get_bhashini_endpoint()
        configured_key = get_bhashini_api_key()
        _validate_live_bhashini_credentials(configured_endpoint, configured_key)
        return LiveBhashiniService.from_env(
            endpoint_url=configured_endpoint,
            api_key=configured_key,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
            local_audio_resolver=local_audio_resolver,
        )

    return MockBhashiniService()


# -----------------------------------------------------------------------------
# Private Module Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _validate_live_bhashini_credentials(
    endpoint_url: str | None,
    api_key: str | None,
) -> None:
    """Validates non-empty, non-placeholder Bhashini credentials for live activation."""
    if not endpoint_url or not endpoint_url.strip():
        raise ServiceConfigurationError(
            "Required environment variable 'BHASHINI_API_ENDPOINT' is missing or empty "
            "for live Bhashini speech activation.",
            service_name="bhashini",
        )
    if not api_key or not api_key.strip():
        raise ServiceConfigurationError(
            "Required environment variable 'BHASHINI_API_KEY' is missing or empty "
            "for live Bhashini speech activation.",
            service_name="bhashini",
        )
    if api_key.strip().lower().startswith(_MOCK_KEY_PREFIX):
        raise ServiceConfigurationError(
            "Placeholder 'BHASHINI_API_KEY' (mock_*) cannot be used when live Bhashini "
            "mode is enabled.",
            service_name="bhashini",
        )


def _estimate_data_uri_decoded_bytes(data_uri: str) -> int:
    """Estimates exact decoded byte length of a base64 data URI without allocating raw bytes."""
    encoded_segment = "".join(data_uri.split(",", maxsplit=1)[1].split())
    if not encoded_segment:
        return 0
    if encoded_segment.endswith("=="):
        padding = _BASE64_DOUBLE_PADDING_BYTES
    elif encoded_segment.endswith("="):
        padding = 1
    else:
        padding = 0
    return max(
        0,
        (len(encoded_segment) * _BASE64_BYTES_PER_QUANTUM) // _BASE64_CHARS_PER_QUANTUM - padding,
    )
