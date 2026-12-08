import base64
import json
from http import HTTPStatus
from typing import Final

import httpx
import pytest

from src.errors.service_errors import (
    AudioPayloadTooLargeError,
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.services.ai import (
    LiveBhashiniService,
    MockBhashiniService,
    create_bhashini_service,
    fetch_ulca_pipeline_credentials,
    inspect_bhashini_runtime_preflight,
)

_TEST_SMALL_AUDIO_LIMIT_BYTES: Final[int] = 1024
_OVERSIZED_DEFAULT_AUDIO_BYTES: Final[int] = 6 * 1024 * 1024


@pytest.mark.asyncio
async def test_mock_bhashini_service_transcribe() -> None:
    service = MockBhashiniService()
    transcription = await service.transcribe_audio(
        "https://sip-gateway.telecom.in/audio/sample.wav", "hi-IN"
    )
    assert isinstance(transcription, str)
    assert len(transcription) > 0


@pytest.mark.asyncio
async def test_mock_bhashini_service_transcribe_empty_stream() -> None:
    service = MockBhashiniService()
    transcription = await service.transcribe_audio(
        "https://sip-gateway.telecom.in/audio/empty_recording.wav", "hi-IN"
    )
    assert transcription == ""


@pytest.mark.asyncio
async def test_mock_bhashini_service_transcribe_error_stream() -> None:
    service = MockBhashiniService()
    with pytest.raises(
        ServiceRequestPayloadError, match="ASR audio stream formatting or download error"
    ):
        await service.transcribe_audio(
            "https://sip-gateway.telecom.in/audio/invalid_stream.wav", "hi-IN"
        )


@pytest.mark.asyncio
async def test_mock_bhashini_service_translate() -> None:
    service = MockBhashiniService()
    translation = await service.translate_text("Mera khet kharab ho gaya hai", "hi-IN", "en-IN")
    assert isinstance(translation, str)
    assert len(translation) > 0


@pytest.mark.asyncio
async def test_mock_bhashini_service_translate_fallback_and_other_locales() -> None:
    service = MockBhashiniService()
    fallback = await service.translate_text("Anjaan vakya bina keyword ke", "hi-IN", "en-IN")
    assert "PM KISAN installment" in fallback

    other_locale = await service.translate_text("Vanakkam", "ta-IN", "hi-IN")
    assert other_locale == "[Translated to hi-IN] Vanakkam"


@pytest.mark.asyncio
async def test_mock_bhashini_service_translate_same_locale() -> None:
    service = MockBhashiniService()
    text = "Already English text"
    translation = await service.translate_text(text, "en-IN", "en-IN")
    assert translation == text


@pytest.mark.asyncio
async def test_mock_bhashini_service_translate_empty_text() -> None:
    service = MockBhashiniService()
    translation = await service.translate_text("   ", "hi-IN", "en-IN")
    assert translation == ""


@pytest.mark.asyncio
async def test_mock_bhashini_service_synthesize() -> None:
    service = MockBhashiniService()
    audio_url = await service.synthesize_speech("Aapka aavedan swikar kar liya gaya hai", "hi-IN")
    assert isinstance(audio_url, str)
    assert audio_url.startswith("https://")


@pytest.mark.asyncio
async def test_mock_bhashini_service_synthesize_empty_text_raises() -> None:
    service = MockBhashiniService()
    with pytest.raises(ValueError, match="Cannot synthesize empty response text"):
        await service.synthesize_speech("   ", "hi-IN")


@pytest.mark.asyncio
async def test_live_bhashini_service_endpoints_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        assert request.headers.get("Authorization") == "test_secret_key"
        assert url_str == "https://dhruva-api.bhashini.gov.in/services/inference/pipeline"
        payload = httpx.Response(HTTPStatus.OK, content=request.content).json()
        task_type = payload["pipelineTasks"][0]["taskType"]

        if task_type == "asr":
            audio_entry = payload["inputData"]["audio"][0]
            if "audioContent" in audio_entry:
                return httpx.Response(
                    HTTPStatus.OK,
                    json={
                        "pipelineResponse": [
                            {
                                "taskType": "asr",
                                "output": [{"source": "Transcribed from base64 audio"}],
                            }
                        ]
                    },
                )
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "pipelineResponse": [
                        {
                            "taskType": "asr",
                            "output": [{"source": "Live transcribed Hindi speech"}],
                        }
                    ]
                },
            )
        if task_type == "translation":
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "pipelineResponse": [
                        {
                            "taskType": "translation",
                            "output": [
                                {
                                    "source": "Namaste",
                                    "target": "Live translated English text",
                                }
                            ],
                        }
                    ]
                },
            )
        if task_type == "tts":
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "pipelineResponse": [
                        {
                            "taskType": "tts",
                            "audio": [{"audioContent": "UklGRiQAAABXQVZFZm10IBAAAAABAAEA"}],
                        }
                    ]
                },
            )
        return httpx.Response(HTTPStatus.NOT_FOUND)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = LiveBhashiniService(
        endpoint_url="https://dhruva-api.bhashini.gov.in/services/inference/pipeline",
        api_key="test_secret_key",
        http_client=client,
    )

    transcript = await service.transcribe_audio("https://carrier.in/audio.wav", "hi-IN")
    assert transcript == "Live transcribed Hindi speech"

    tts_data_uri = await service.synthesize_speech("Disbursement approved", "hi-IN")
    assert tts_data_uri == "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEA"

    base64_transcript = await service.transcribe_audio(tts_data_uri, "hi-IN")
    assert base64_transcript == "Transcribed from base64 audio"

    translation = await service.translate_text("Namaste", "hi-IN", "en-IN")
    assert translation == "Live translated English text"


@pytest.mark.asyncio
async def test_live_bhashini_service_tts_audio_uri_and_same_locale() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "pipelineResponse": [
                    {
                        "taskType": "tts",
                        "audio": [{"audioUri": "https://cdn.bhashini.gov.in/live_audio.wav"}],
                    }
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = LiveBhashiniService(
        endpoint_url="https://dhruva-api.bhashini.gov.in",
        api_key="test_secret_key",
        http_client=client,
    )
    assert await service.translate_text("Already English", "en-IN", "en-US") == "Already English"
    tts_url = await service.synthesize_speech("Disbursement approved", "hi-IN")
    assert tts_url == "https://cdn.bhashini.gov.in/live_audio.wav"


@pytest.mark.asyncio
async def test_live_bhashini_service_empty_text_short_circuits() -> None:
    client = httpx.AsyncClient()
    service = LiveBhashiniService(
        endpoint_url="https://api.bhashini.gov.in",
        api_key="test_secret_key",
        http_client=client,
    )
    assert await service.translate_text("   ", "hi-IN", "en-IN") == ""
    with pytest.raises(ValueError, match="Cannot synthesize empty response text"):
        await service.synthesize_speech("   ", "hi-IN")


@pytest.mark.asyncio
async def test_live_bhashini_service_constructor_validation() -> None:
    client = httpx.AsyncClient()
    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveBhashiniService(endpoint_url="", api_key="valid_key", http_client=client)

    with pytest.raises(ServiceConfigurationError, match="must start with 'http://' or 'https://'"):
        LiveBhashiniService(
            endpoint_url="api.bhashini.gov.in", api_key="valid_key", http_client=client
        )

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveBhashiniService(
            endpoint_url="https://api.bhashini.gov.in", api_key="", http_client=client
        )


@pytest.mark.asyncio
async def test_live_bhashini_service_fail_closed_on_500() -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="Bhashini Cluster Outage")

    client = httpx.AsyncClient(transport=httpx.MockTransport(error_handler))
    service = LiveBhashiniService(
        endpoint_url="https://api.bhashini.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.transcribe_audio("https://carrier.in/audio.wav", "hi-IN")

    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.translate_text("Mera khet kharab ho gaya", "hi-IN", "en-IN")

    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.synthesize_speech("Aapka aavedan swikar hua", "hi-IN")


@pytest.mark.asyncio
async def test_live_bhashini_service_fail_closed_on_auth_failure() -> None:
    def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.UNAUTHORIZED, text="Unauthorized")

    client = httpx.AsyncClient(transport=httpx.MockTransport(auth_handler))
    service = LiveBhashiniService(
        endpoint_url="https://api.bhashini.gov.in",
        api_key="invalid_key",
        http_client=client,
    )
    with pytest.raises(ServiceAuthenticationError, match="Bhashini authentication failed"):
        await service.translate_text("Mera khet kharab ho gaya", "hi-IN", "en-IN")


@pytest.mark.asyncio
async def test_live_bhashini_service_malformed_payload_error() -> None:
    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            text="Unsupported audio encoding: expected 8kHz/16kHz PCM WAV",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler))
    service = LiveBhashiniService(
        endpoint_url="https://api.bhashini.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceRequestPayloadError, match="Unsupported audio encoding"):
        await service.transcribe_audio("https://carrier.in/corrupted.wav", "hi-IN")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed_payload",
    [
        {"unexpected_status": "ok"},
        {"pipelineResponse": []},
        {"pipelineResponse": ["not-a-dict"]},
        {"pipelineResponse": [{"output": [], "audio": []}]},
        {"pipelineResponse": [{"output": ["not-a-dict"], "audio": ["not-a-dict"]}]},
        {"pipelineResponse": [{"output": [{"source": 123}], "audio": [{"audioUri": ""}]}]},
    ],
)
async def test_live_bhashini_service_response_payload_contract_violation(
    malformed_payload: dict[str, object],
) -> None:
    def missing_field_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json=malformed_payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(missing_field_handler))
    service = LiveBhashiniService(
        endpoint_url="https://api.bhashini.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="missing 'transcript' field"):
        await service.transcribe_audio("https://carrier.in/valid.wav", "hi-IN")
    with pytest.raises(ServiceResponsePayloadError, match="missing 'translated_text' field"):
        await service.translate_text("Mera khet", "hi-IN", "en-IN")
    with pytest.raises(ServiceResponsePayloadError, match="missing 'audio_url' field"):
        await service.synthesize_speech("Mera khet", "hi-IN")


@pytest.mark.asyncio
async def test_create_bhashini_service_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    # Non-production without credentials returns MockBhashiniService
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("BHASHINI_API_ENDPOINT", raising=False)
    monkeypatch.delenv("BHASHINI_API_KEY", raising=False)

    service = create_bhashini_service()
    assert isinstance(service, MockBhashiniService)

    # Production without credentials raises ServiceConfigurationError
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(ServiceConfigurationError, match="BHASHINI_API_ENDPOINT"):
        create_bhashini_service()

    # Production with credentials returns LiveBhashiniService
    monkeypatch.setenv("BHASHINI_API_ENDPOINT", "https://api.bhashini.gov.in")
    monkeypatch.setenv("BHASHINI_API_KEY", "prod_token")
    live_service = create_bhashini_service()
    assert isinstance(live_service, LiveBhashiniService)


@pytest.mark.asyncio
async def test_live_bhashini_service_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BHASHINI_API_ENDPOINT", raising=False)
    monkeypatch.delenv("BHASHINI_API_KEY", raising=False)

    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveBhashiniService.from_env()

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveBhashiniService.from_env(endpoint_url="https://api.bhashini.gov.in")

    # From explicit parameters
    service = LiveBhashiniService.from_env(
        endpoint_url="https://api.bhashini.gov.in", api_key="test_key"
    )
    assert isinstance(service, LiveBhashiniService)

    # From environment variables
    monkeypatch.setenv("BHASHINI_API_ENDPOINT", "https://api.bhashini.gov.in")
    monkeypatch.setenv("BHASHINI_API_KEY", "prod_key")
    env_service = LiveBhashiniService.from_env()
    assert isinstance(env_service, LiveBhashiniService)


@pytest.mark.asyncio
async def test_live_bhashini_service_blocks_oversized_data_uri_and_reported_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies LLM-06 enforces MAX_AUDIO_PAYLOAD_BYTES before live BHASHINI ASR dispatch."""
    monkeypatch.setenv("MAX_AUDIO_PAYLOAD_BYTES", str(_TEST_SMALL_AUDIO_LIMIT_BYTES))
    bhashini_calls = 0

    def asr_handler(request: httpx.Request) -> httpx.Response:
        nonlocal bhashini_calls
        bhashini_calls += 1
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "pipelineResponse": [
                    {"taskType": "asr", "output": [{"source": "Valid short audio"}]}
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(asr_handler))
    service = LiveBhashiniService(
        endpoint_url="https://dhruva-api.bhashini.gov.in",
        api_key="live_key",
        http_client=client,
    )

    oversized_bytes = b"\x00" * (_TEST_SMALL_AUDIO_LIMIT_BYTES + 256)
    oversized_uri = f"data:audio/wav;base64,{base64.b64encode(oversized_bytes).decode()}"
    with pytest.raises(AudioPayloadTooLargeError) as oversized_info:
        await service.transcribe_audio(oversized_uri, "hi-IN")
    assert oversized_info.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert oversized_info.value.max_bytes == _TEST_SMALL_AUDIO_LIMIT_BYTES
    assert bhashini_calls == 0

    with pytest.raises(AudioPayloadTooLargeError) as reported_info:
        await service.transcribe_audio(
            "https://carrier.in/oversized.wav",
            "hi-IN",
            audio_size_bytes=_TEST_SMALL_AUDIO_LIMIT_BYTES + 1,
        )
    assert reported_info.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert bhashini_calls == 0

    valid_bytes = b"\x00" * 512
    valid_uri = f"data:audio/wav;base64,{base64.b64encode(valid_bytes).decode()}"
    transcript = await service.transcribe_audio(valid_uri, "hi-IN")
    assert transcript == "Valid short audio"
    assert bhashini_calls == 1


@pytest.mark.asyncio
async def test_live_bhashini_service_probes_remote_head_content_length_without_auth_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies remote audio HEAD probe rejects >5 MiB recordings without leaking API key."""
    monkeypatch.delenv("MAX_AUDIO_PAYLOAD_BYTES", raising=False)
    bhashini_calls = 0
    probe_headers: list[httpx.Headers] = []

    def asr_handler(request: httpx.Request) -> httpx.Response:
        nonlocal bhashini_calls
        bhashini_calls += 1
        return httpx.Response(HTTPStatus.OK, json={})

    def head_probe_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "HEAD"
        probe_headers.append(request.headers)
        return httpx.Response(
            HTTPStatus.OK,
            headers={"Content-Length": str(_OVERSIZED_DEFAULT_AUDIO_BYTES)},
        )

    service = LiveBhashiniService(
        endpoint_url="https://dhruva-api.bhashini.gov.in",
        api_key="super_secret_bhashini_key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(asr_handler)),
        audio_probe_client=httpx.AsyncClient(transport=httpx.MockTransport(head_probe_handler)),
    )

    with pytest.raises(AudioPayloadTooLargeError) as probe_error_info:
        await service.transcribe_audio("https://carrier.in/six_mb_recording.wav", "hi-IN")

    assert probe_error_info.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert probe_error_info.value.actual_bytes == _OVERSIZED_DEFAULT_AUDIO_BYTES
    assert bhashini_calls == 0
    assert len(probe_headers) == 1
    assert "authorization" not in probe_headers[0]


@pytest.mark.asyncio
async def test_create_bhashini_service_sandbox_opt_in_and_preflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies ENABLE_LIVE_BHASHINI opt-in, mock key rejection, and preflight summary."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENABLE_LIVE_BHASHINI", raising=False)
    monkeypatch.delenv("BHASHINI_API_ENDPOINT", raising=False)
    monkeypatch.delenv("BHASHINI_API_KEY", raising=False)

    mock_preflight = inspect_bhashini_runtime_preflight()
    assert mock_preflight.mode == "MOCK"
    assert isinstance(create_bhashini_service(), MockBhashiniService)

    # Enabling live BHASHINI with placeholder mock_ key fails closed
    monkeypatch.setenv("ENABLE_LIVE_BHASHINI", "true")
    monkeypatch.setenv(
        "BHASHINI_API_ENDPOINT",
        "https://dhruva-api.bhashini.gov.in/services/inference/pipeline",
    )
    monkeypatch.setenv("BHASHINI_API_KEY", "mock_bhashini_key_dev")
    with pytest.raises(ServiceConfigurationError, match="Placeholder 'BHASHINI_API_KEY'"):
        inspect_bhashini_runtime_preflight()
    with pytest.raises(ServiceConfigurationError, match="Placeholder 'BHASHINI_API_KEY'"):
        create_bhashini_service()

    # Non-placeholder key activates LiveBhashiniService cleanly in sandbox mode
    monkeypatch.setenv("BHASHINI_API_KEY", "live_dhruva_inference_token")
    live_preflight = inspect_bhashini_runtime_preflight()
    assert live_preflight.mode == "LIVE"
    assert "SANDBOX_OPT_IN" in live_preflight.activation_policy
    assert isinstance(create_bhashini_service(), LiveBhashiniService)


@pytest.mark.asyncio
async def test_live_bhashini_service_failover_local_resolver_and_ulca_refresh() -> None:
    """Verifies ASR/NMT serviceId failover, local clip base64 resolution, and ULCA refresh."""
    attempted_service_ids: list[str] = []
    received_audio_inputs: list[dict[str, object]] = []

    def failover_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getModelsPipeline"):
            assert request.headers.get("userID") == "ulca-user-01"
            assert request.headers.get("ulcaApiKey") == "ulca-api-key-01"
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "pipelineInferenceAPIEndPoint": {
                        "callbackUrl": "https://dhruva-api.bhashini.gov.in/services/inference/pipeline",
                        "inferenceApiKey": {"value": "refreshed_dhruva_key"},
                    }
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        task = body["pipelineTasks"][0]
        service_id = task["config"]["serviceId"]
        attempted_service_ids.append(service_id)
        if task["taskType"] == "asr":
            received_audio_inputs.append(body["inputData"]["audio"][0])
            if service_id == "bhashini/bharatgen/asr":
                return httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="DHRUVA-105")
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "pipelineResponse": [
                        {"taskType": "asr", "output": [{"source": "Failover transcript ok"}]}
                    ]
                },
            )
        if service_id == "bhashini/cdac-noida/nmt":
            return httpx.Response(HTTPStatus.SERVICE_UNAVAILABLE, text="NMT timeout")
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "pipelineResponse": [
                    {"taskType": "translation", "output": [{"target": "Failover translation ok"}]}
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(failover_handler))
    refreshed = await fetch_ulca_pipeline_credentials(
        user_id="ulca-user-01",
        ulca_api_key="ulca-api-key-01",
        http_client=client,
    )
    assert refreshed.inference_api_key == "refreshed_dhruva_key"

    wav_stub = b"RIFF\x24\x00\x00\x00WAVEfmt "
    service = LiveBhashiniService(
        endpoint_url=refreshed.callback_url,
        api_key=refreshed.inference_api_key,
        http_client=client,
        local_audio_resolver=lambda url: (
            (wav_stub, "audio/wav") if "/sandbox/media/" in url else None
        ),
    )
    transcript = await service.transcribe_audio(
        "http://127.0.0.1:8000/sandbox/media/clip-local123.wav",
        "hi-IN",
    )
    assert transcript == "Failover transcript ok"
    assert "audioContent" in received_audio_inputs[0]
    assert attempted_service_ids[:2] == [
        "bhashini/bharatgen/asr",
        "ai4bharat/conformer-hi-gpu--t4",
    ]

    translated = await service.translate_text("मेरी फसल खराब हो गई", "hi-IN", "en-IN")
    assert translated == "Failover translation ok"
    assert attempted_service_ids[2:] == [
        "bhashini/cdac-noida/nmt",
        "bhashini/iiith/nmt-all",
    ]
