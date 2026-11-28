from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import httpx
import pytest

from src.data_models.dpi import SelectiveDisclosurePredicate
from src.errors.service_errors import (
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.services.dpi import (
    LiveLandRegistryService,
    MockLandRegistryService,
    MockVerifiableCredentialVerifier,
    build_mock_selective_disclosure_proof,
    create_land_registry_service,
)
from src.services.dpi.dpi_mock_fixtures import (
    INVALID_SURVEY_NUMBER,
    UNVERIFIED_IDENTITY_PREFIX,
)


@pytest.mark.asyncio
async def test_mock_land_registry_verify_land_record() -> None:
    service = MockLandRegistryService()
    citizen_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
    is_valid = await service.verify_land_record(citizen_hash, "LAND-REC-1002")
    assert is_valid is True


@pytest.mark.asyncio
async def test_mock_land_registry_reject_unentitled_parcel() -> None:
    service = MockLandRegistryService()
    citizen_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
    is_valid = await service.verify_land_record(citizen_hash, "LAND-REC-3006")
    assert is_valid is False


@pytest.mark.asyncio
async def test_mock_land_registry_reject_zero_token() -> None:
    service = MockLandRegistryService()
    zero_hash = "0" * 64
    is_valid = await service.verify_land_record(zero_hash, "LAND-REC-1002")
    assert is_valid is False


@pytest.mark.asyncio
async def test_mock_land_registry_reject_invalid_prefix() -> None:
    service = MockLandRegistryService()
    citizen_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
    is_valid = await service.verify_land_record(citizen_hash, "INVALID-REC-999")
    assert is_valid is False


@pytest.mark.asyncio
async def test_mock_land_registry_reject_unverified_identity_prefix() -> None:
    service = MockLandRegistryService()
    unverified_hash = UNVERIFIED_IDENTITY_PREFIX + "a" * (64 - len(UNVERIFIED_IDENTITY_PREFIX))
    is_valid = await service.verify_land_record(unverified_hash, "LAND-REC-1002")
    assert is_valid is False


@pytest.mark.asyncio
async def test_mock_land_registry_reject_invalid_survey_number() -> None:
    service = MockLandRegistryService()
    citizen_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
    is_valid = await service.verify_land_record(citizen_hash, f"LAND-{INVALID_SURVEY_NUMBER}")
    assert is_valid is False


@pytest.mark.asyncio
async def test_mock_land_registry_reject_empty_record_id() -> None:
    service = MockLandRegistryService()
    citizen_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
    assert await service.verify_land_record(citizen_hash, "   ") is False


@pytest.mark.asyncio
async def test_live_land_registry_endpoint_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer agristack_key"
        assert str(request.url) == "https://agristack.gov.in/v1/land/cadastral/verify"
        return httpx.Response(
            HTTPStatus.OK,
            json={"is_entitled": True, "land_record_id": "LAND-REC-999"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="agristack_key",
        http_client=client,
    )
    is_valid = await service.verify_land_record("a" * 64, "LAND-REC-999")
    assert is_valid is True


@pytest.mark.asyncio
async def test_live_land_registry_constructor_validation() -> None:
    client = httpx.AsyncClient()
    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveLandRegistryService(endpoint_url="", api_key="valid_key", http_client=client)

    with pytest.raises(ServiceConfigurationError, match="must start with 'http://' or 'https://'"):
        LiveLandRegistryService(
            endpoint_url="agristack.gov.in", api_key="valid_key", http_client=client
        )

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveLandRegistryService(
            endpoint_url="https://agristack.gov.in", api_key="", http_client=client
        )


@pytest.mark.asyncio
async def test_live_land_registry_fail_closed_on_500() -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="Internal Registry Outage")

    client = httpx.AsyncClient(transport=httpx.MockTransport(error_handler))
    service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.verify_land_record("a" * 64, "LAND-REC-1002")


@pytest.mark.asyncio
async def test_live_land_registry_fail_closed_on_auth_failure() -> None:
    def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.UNAUTHORIZED, text="Unauthorized")

    client = httpx.AsyncClient(transport=httpx.MockTransport(auth_handler))
    service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="invalid_key",
        http_client=client,
    )
    with pytest.raises(ServiceAuthenticationError, match="AgriStack authentication failed"):
        await service.verify_land_record("a" * 64, "LAND-REC-1002")


@pytest.mark.asyncio
async def test_live_land_registry_malformed_payload_error() -> None:
    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.BAD_REQUEST, text="Invalid land record identifier format")

    client = httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler))
    service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceRequestPayloadError, match="Invalid land record identifier"):
        await service.verify_land_record("a" * 64, "INVALID_FORMAT")


@pytest.mark.asyncio
async def test_live_land_registry_response_payload_contract_violation() -> None:
    def invalid_schema_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json={"status": "ok"})  # missing 'is_entitled'

    client = httpx.AsyncClient(transport=httpx.MockTransport(invalid_schema_handler))
    service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="invalid schema"):
        await service.verify_land_record("a" * 64, "LAND-REC-1002")


@pytest.mark.asyncio
async def test_live_land_registry_non_dict_json_response() -> None:
    def list_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json=["unexpected", "array"])

    client = httpx.AsyncClient(transport=httpx.MockTransport(list_json_handler))
    service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="non-dictionary JSON"):
        await service.verify_land_record("a" * 64, "LAND-REC-1002")


@pytest.mark.asyncio
async def test_live_land_registry_service_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_KEY", raising=False)

    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveLandRegistryService.from_env()

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveLandRegistryService.from_env(endpoint_url="https://agristack.gov.in")

    service = LiveLandRegistryService.from_env(
        endpoint_url="https://agristack.gov.in", api_key="valid_key"
    )
    assert isinstance(service, LiveLandRegistryService)

    monkeypatch.setenv("AGRISTACK_REGISTRY_API_ENDPOINT", "https://agristack.gov.in")
    monkeypatch.setenv("AGRISTACK_REGISTRY_API_KEY", "valid_key")
    service_env = LiveLandRegistryService.from_env()
    assert isinstance(service_env, LiveLandRegistryService)


@pytest.mark.asyncio
async def test_create_land_registry_service_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_KEY", raising=False)

    service = create_land_registry_service()
    assert isinstance(service, MockLandRegistryService)

    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(ServiceConfigurationError, match="AGRISTACK_REGISTRY_API_ENDPOINT"):
        create_land_registry_service()

    monkeypatch.setenv("AGRISTACK_REGISTRY_API_ENDPOINT", "https://agristack.gov.in")
    monkeypatch.setenv("AGRISTACK_REGISTRY_API_KEY", "prod_token")
    live_service = create_land_registry_service()
    assert isinstance(live_service, LiveLandRegistryService)


@pytest.mark.asyncio
async def test_land_registry_opt_in_vc_proofs_and_default_ufsi_compatibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies opt-in land VC proofs (valid/expired/revoked/tampered/scope) and opt-out."""
    citizen_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
    now = datetime.now(UTC)

    valid_land_proof = build_mock_selective_disclosure_proof(
        subject_tokenized_id=citizen_hash,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
        issuer_did="did:web:cadastral.agristack.gov.in",
    )
    expired_land_proof = build_mock_selective_disclosure_proof(
        subject_tokenized_id=citizen_hash,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
        issued_at=now - timedelta(days=10),
        expires_at=now - timedelta(seconds=10),
    )
    revoked_land_proof = build_mock_selective_disclosure_proof(
        subject_tokenized_id=citizen_hash,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
        credential_id="urn:uuid:vc-revoked-land-001",
    )
    tampered_land_proof = build_mock_selective_disclosure_proof(
        subject_tokenized_id=citizen_hash,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
        tampered=True,
    )

    # Opt-out by default preserves standard AgriStack cadastral flow
    monkeypatch.delenv("ENABLE_VC_PROOF_VERIFICATION", raising=False)
    default_mock = MockLandRegistryService()
    assert (
        await default_mock.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=tampered_land_proof
        )
        is True
    )

    # Opt-in via ENABLE_VC_PROOF_VERIFICATION=true validates parcel scope & cryptographic proofs
    monkeypatch.setenv("ENABLE_VC_PROOF_VERIFICATION", "true")
    assert (
        await default_mock.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=valid_land_proof
        )
        is True
    )
    assert (
        await default_mock.verify_land_record(
            citizen_hash, "LAND-REC-2004", vc_proof=valid_land_proof
        )
        is False
    )
    assert (
        await default_mock.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=expired_land_proof
        )
        is False
    )
    assert (
        await default_mock.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=revoked_land_proof
        )
        is False
    )
    assert (
        await default_mock.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=tampered_land_proof
        )
        is False
    )

    # Live land registry uses injected VC verifier when proof is passed, UFSI HTTP otherwise
    ufsi_calls = 0

    def ufsi_handler(request: httpx.Request) -> httpx.Response:
        nonlocal ufsi_calls
        ufsi_calls += 1
        return httpx.Response(HTTPStatus.OK, json={"is_entitled": True})

    live_service = LiveLandRegistryService(
        endpoint_url="https://agristack.gov.in",
        api_key="agristack_key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(ufsi_handler)),
        vc_verifier=MockVerifiableCredentialVerifier(),
    )
    assert (
        await live_service.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=valid_land_proof
        )
        is True
    )
    assert (
        await live_service.verify_land_record(
            citizen_hash, "LAND-REC-1002", vc_proof=revoked_land_proof
        )
        is False
    )
    assert ufsi_calls == 0

    assert await live_service.verify_land_record(citizen_hash, "LAND-REC-1002") is True
    assert ufsi_calls == 1


@pytest.mark.asyncio
async def test_mock_land_registry_strict_mode_enforces_district_jurisdiction() -> None:
    strict_service = MockLandRegistryService(strict_registry_mode=True)
    citizen_hash = "a" * 64

    assert await strict_service.verify_land_record(citizen_hash, "45/1B", district="Karnal") is True
    assert await strict_service.verify_land_record(citizen_hash, "45/1B", district="करनाल") is True
    assert await strict_service.verify_land_record(citizen_hash, "104/2", district="संगरूर") is True
    assert await strict_service.verify_land_record(citizen_hash, "45/1B", district="Pune") is False
    assert await strict_service.verify_land_record(citizen_hash, "104/2", district="पुणे") is False
    assert await strict_service.verify_land_record(citizen_hash, "445", district="Sangrur") is False
