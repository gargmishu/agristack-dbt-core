"""Unit tests for Fake & Live MOSIP / AgriStack Farmer Identity Verification services."""

from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Final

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
    FakeFarmerRecord,
    FakeFarmerRegistryService,
    FakeSovereignRegistryStore,
    FakeVerifiableCredentialVerifier,
    LiveIdentityVerificationService,
    build_fake_selective_disclosure_proof,
    create_identity_verification_service,
)

_ACTIVE_CITIZEN_HASH: Final[str] = (
    "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
)
_INACTIVE_CITIZEN_HASH: Final[str] = (
    "b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5ea1"
)
_UNREGISTERED_CITIZEN_HASH: Final[str] = "0" * 64


@pytest.mark.asyncio
async def test_fake_identity_verification_verifies_registered_active_farmer_only() -> None:
    store = FakeSovereignRegistryStore()
    store.register_farmer(
        FakeFarmerRecord(
            farmer_id="AGRI-TEST-001",
            display_label="Active Farmer",
            masked_mobile="XXXXXX1111",
            tokenized_citizen_id=_ACTIVE_CITIZEN_HASH,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=("KHARIF-2026",),
        )
    )
    store.register_farmer(
        FakeFarmerRecord(
            farmer_id="AGRI-TEST-002",
            display_label="Suspended Farmer",
            masked_mobile="XXXXXX2222",
            tokenized_citizen_id=_INACTIVE_CITIZEN_HASH,
            is_active_farmer=False,
            is_bank_dbt_seeded=True,
            enrolled_seasons=("KHARIF-2026",),
        )
    )
    service = FakeFarmerRegistryService(store)

    assert await service.verify_identity_token(_ACTIVE_CITIZEN_HASH) is True
    assert await service.verify_identity_token(_INACTIVE_CITIZEN_HASH) is False
    assert await service.verify_identity_token(_UNREGISTERED_CITIZEN_HASH) is False
    assert await service.verify_identity_token("   ") is False


@pytest.mark.asyncio
async def test_live_identity_verification_endpoint_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer mosip_token"
        assert str(request.url) == "https://mosip.gov.in/v1/identity/verify"
        return httpx.Response(HTTPStatus.OK, json={"is_verified": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="mosip_token",
        http_client=client,
    )
    is_valid = await service.verify_identity_token("a" * 64)
    assert is_valid is True


@pytest.mark.asyncio
async def test_live_identity_verification_constructor_validation() -> None:
    client = httpx.AsyncClient()
    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveIdentityVerificationService(endpoint_url="", api_key="valid_key", http_client=client)

    with pytest.raises(ServiceConfigurationError, match="must start with 'http://' or 'https://'"):
        LiveIdentityVerificationService(
            endpoint_url="mosip.gov.in", api_key="valid_key", http_client=client
        )

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveIdentityVerificationService(
            endpoint_url="https://mosip.gov.in", api_key="", http_client=client
        )


@pytest.mark.asyncio
async def test_live_identity_verification_fail_closed_on_500() -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="MOSIP Outage")

    client = httpx.AsyncClient(transport=httpx.MockTransport(error_handler))
    service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.verify_identity_token("a" * 64)


@pytest.mark.asyncio
async def test_live_identity_verification_fail_closed_on_auth_failure() -> None:
    def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.FORBIDDEN, text="Forbidden")

    client = httpx.AsyncClient(transport=httpx.MockTransport(auth_handler))
    service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="invalid_key",
        http_client=client,
    )
    with pytest.raises(ServiceAuthenticationError, match="MOSIP authentication failed"):
        await service.verify_identity_token("a" * 64)


@pytest.mark.asyncio
async def test_live_identity_verification_malformed_payload_error() -> None:
    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.BAD_REQUEST,
            text="Invalid HMAC token length: expected 64 hex characters",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler))
    service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceRequestPayloadError, match="Invalid HMAC token length"):
        await service.verify_identity_token("short_token")


@pytest.mark.asyncio
async def test_live_identity_verification_response_payload_contract_violation() -> None:
    def invalid_schema_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json={"status": "ok"})  # missing 'is_verified'

    client = httpx.AsyncClient(transport=httpx.MockTransport(invalid_schema_handler))
    service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="invalid schema"):
        await service.verify_identity_token("a" * 64)


@pytest.mark.asyncio
async def test_live_identity_verification_non_dict_json_response() -> None:
    def list_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json=["unexpected", "array"])

    client = httpx.AsyncClient(transport=httpx.MockTransport(list_json_handler))
    service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="non-dictionary JSON"):
        await service.verify_identity_token("a" * 64)


@pytest.mark.asyncio
async def test_live_identity_verification_service_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MOSIP_API_ENDPOINT", raising=False)
    monkeypatch.delenv("MOSIP_API_KEY", raising=False)

    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveIdentityVerificationService.from_env()

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveIdentityVerificationService.from_env(endpoint_url="https://mosip.gov.in")

    service = LiveIdentityVerificationService.from_env(
        endpoint_url="https://mosip.gov.in", api_key="valid_key"
    )
    assert isinstance(service, LiveIdentityVerificationService)

    monkeypatch.setenv("MOSIP_API_ENDPOINT", "https://mosip.gov.in")
    monkeypatch.setenv("MOSIP_API_KEY", "valid_key")
    service_env = LiveIdentityVerificationService.from_env()
    assert isinstance(service_env, LiveIdentityVerificationService)


@pytest.mark.asyncio
async def test_create_identity_verification_service_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("MOSIP_API_ENDPOINT", raising=False)
    monkeypatch.delenv("MOSIP_API_KEY", raising=False)

    service = create_identity_verification_service()
    assert isinstance(service, FakeFarmerRegistryService)

    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(ServiceConfigurationError, match="MOSIP_API_ENDPOINT"):
        create_identity_verification_service()

    monkeypatch.setenv("MOSIP_API_ENDPOINT", "https://mosip.gov.in")
    monkeypatch.setenv("MOSIP_API_KEY", "prod_token")
    live_service = create_identity_verification_service()
    assert isinstance(live_service, LiveIdentityVerificationService)


@pytest.mark.asyncio
async def test_identity_verification_opt_in_vc_proofs_and_default_registry_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies opt-in VC proof checks (valid/expired/revoked/tampered) and default opt-out."""
    now = datetime.now(UTC)
    store = FakeSovereignRegistryStore()
    store.register_farmer(
        FakeFarmerRecord(
            farmer_id="AGRI-VC-001",
            display_label="VC Farmer",
            masked_mobile="XXXXXX9001",
            tokenized_citizen_id=_ACTIVE_CITIZEN_HASH,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=("KHARIF-2026",),
        )
    )

    valid_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_ACTIVE_CITIZEN_HASH,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
    )
    expired_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_ACTIVE_CITIZEN_HASH,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        issued_at=now - timedelta(days=10),
        expires_at=now - timedelta(seconds=10),
    )
    revoked_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_ACTIVE_CITIZEN_HASH,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        credential_id="urn:uuid:vc-revoked-farmer-001",
    )
    tampered_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_ACTIVE_CITIZEN_HASH,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        tampered=True,
    )

    # Default (ENABLE_VC_PROOF_VERIFICATION unset) ignores VC proof and uses Fake Farmer Registry
    monkeypatch.delenv("ENABLE_VC_PROOF_VERIFICATION", raising=False)
    default_fake = FakeFarmerRegistryService(store)
    assert (
        await default_fake.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=tampered_proof)
        is True
    )

    # Opt-in via ENABLE_VC_PROOF_VERIFICATION=true evaluates proofs fail-closed
    monkeypatch.setenv("ENABLE_VC_PROOF_VERIFICATION", "true")
    assert (
        await default_fake.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=valid_proof) is True
    )
    assert (
        await default_fake.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=expired_proof)
        is False
    )
    assert (
        await default_fake.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=revoked_proof)
        is False
    )
    assert (
        await default_fake.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=tampered_proof)
        is False
    )

    # Live service delegates to injected VC verifier without hitting MOSIP HTTP when proof supplied
    mosip_calls = 0

    def mosip_handler(request: httpx.Request) -> httpx.Response:
        nonlocal mosip_calls
        mosip_calls += 1
        return httpx.Response(HTTPStatus.OK, json={"is_verified": True})

    live_service = LiveIdentityVerificationService(
        endpoint_url="https://mosip.gov.in",
        api_key="mosip_token",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(mosip_handler)),
        vc_verifier=FakeVerifiableCredentialVerifier(),
    )
    assert (
        await live_service.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=valid_proof) is True
    )
    assert (
        await live_service.verify_identity_token(_ACTIVE_CITIZEN_HASH, vc_proof=tampered_proof)
        is False
    )
    assert mosip_calls == 0

    # Without vc_proof, standard live MOSIP HTTP flow continues unchanged
    assert await live_service.verify_identity_token(_ACTIVE_CITIZEN_HASH) is True
    assert mosip_calls == 1
