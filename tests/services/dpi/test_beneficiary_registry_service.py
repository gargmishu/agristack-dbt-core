"""Unit tests for Fake & Live OpenSPP Social Beneficiary Registry services."""

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Final

import httpx
import pytest

from src.config import get_active_crop_season
from src.data_models.caseworker import CaseworkerCaseReviewPayload
from src.data_models.common import ApplicationIntent, EscalationReasonCode
from src.errors.service_errors import (
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.services.dpi import (
    FakeBeneficiaryRegistryService,
    FakeFarmerRecord,
    FakeSovereignRegistryStore,
    LiveBeneficiaryRegistryService,
    create_beneficiary_registry_service,
)

_SEEDED_CITIZEN_HASH: Final[str] = (
    "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
)
_UNSEEDED_BANK_CITIZEN_HASH: Final[str] = (
    "b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5ea1"
)
_UNREGISTERED_CITIZEN_HASH: Final[str] = "0" * 64


@pytest.mark.asyncio
async def test_fake_beneficiary_registry_enforces_enrollment_and_bank_dbt_seeding() -> None:
    active_season = get_active_crop_season()
    store = FakeSovereignRegistryStore()
    store.register_farmer(
        FakeFarmerRecord(
            farmer_id="AGRI-BEN-001",
            display_label="Seeded Beneficiary",
            masked_mobile="XXXXXX1001",
            tokenized_citizen_id=_SEEDED_CITIZEN_HASH,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=(active_season, "PM_KISAN"),
        )
    )
    store.register_farmer(
        FakeFarmerRecord(
            farmer_id="AGRI-BEN-002",
            display_label="Unseeded Bank Beneficiary",
            masked_mobile="XXXXXX1002",
            tokenized_citizen_id=_UNSEEDED_BANK_CITIZEN_HASH,
            is_active_farmer=True,
            is_bank_dbt_seeded=False,
            enrolled_seasons=(active_season, "PM_KISAN"),
        )
    )
    service = FakeBeneficiaryRegistryService(store)

    assert await service.query_beneficiary_eligibility(_SEEDED_CITIZEN_HASH, "PM_KISAN") is True
    assert (
        await service.query_beneficiary_eligibility(_SEEDED_CITIZEN_HASH, "UNENROLLED_SCHEME")
        is False
    )
    assert await service.query_beneficiary_eligibility(_SEEDED_CITIZEN_HASH, "   ") is False
    assert (
        await service.query_beneficiary_eligibility(_UNSEEDED_BANK_CITIZEN_HASH, "PM_KISAN")
        is False
    )
    assert (
        await service.query_beneficiary_eligibility(_UNREGISTERED_CITIZEN_HASH, "PM_KISAN") is False
    )

    ticket_payload = CaseworkerCaseReviewPayload(
        escalation_case_id="SPP-CASE-2026-100200",
        session_id="sess_12345678",
        payload_id="ext_12345678",
        tokenized_citizen_id=_SEEDED_CITIZEN_HASH,
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        unprocessed_input_content="Fasal kharab ho gayi hai",
        escalation_reason=EscalationReasonCode.LOW_AI_CONFIDENCE,
        staged_at=datetime.now(UTC),
    )
    assert await service.verify_incident_ticket_eligibility(ticket_payload) is True


@pytest.mark.asyncio
async def test_live_beneficiary_registry_endpoint_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer openspp_key"
        assert str(request.url) == "https://openspp.gov.in/v1/social/eligibility"
        return httpx.Response(HTTPStatus.OK, json={"is_eligible": True, "scheme_id": "PM_KISAN"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = LiveBeneficiaryRegistryService(
        endpoint_url="https://openspp.gov.in",
        api_key="openspp_key",
        http_client=client,
    )
    is_eligible = await service.query_beneficiary_eligibility("a" * 64, "PM_KISAN")
    assert is_eligible is True

    payload = CaseworkerCaseReviewPayload(
        escalation_case_id="SPP-CASE-2026-100200",
        session_id="sess_12345678",
        payload_id="ext_12345678",
        tokenized_citizen_id="a" * 64,
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        unprocessed_input_content="Fasal kharab ho gayi hai",
        escalation_reason=EscalationReasonCode.LOW_AI_CONFIDENCE,
        staged_at=datetime.now(UTC),
    )
    assert await service.verify_incident_ticket_eligibility(payload) is True


@pytest.mark.asyncio
async def test_live_beneficiary_registry_constructor_validation() -> None:
    client = httpx.AsyncClient()
    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveBeneficiaryRegistryService(endpoint_url="", api_key="valid_key", http_client=client)

    with pytest.raises(ServiceConfigurationError, match="must start with 'http://' or 'https://'"):
        LiveBeneficiaryRegistryService(
            endpoint_url="openspp.gov.in", api_key="valid_key", http_client=client
        )

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveBeneficiaryRegistryService(
            endpoint_url="https://openspp.gov.in", api_key="", http_client=client
        )


@pytest.mark.asyncio
async def test_live_beneficiary_registry_fail_closed_on_500() -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="OpenSPP Outage")

    client = httpx.AsyncClient(transport=httpx.MockTransport(error_handler))
    service = LiveBeneficiaryRegistryService(
        endpoint_url="https://openspp.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.query_beneficiary_eligibility("a" * 64, "PM_KISAN")


@pytest.mark.asyncio
async def test_live_beneficiary_registry_fail_closed_on_auth_failure() -> None:
    def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.FORBIDDEN, text="Forbidden")

    client = httpx.AsyncClient(transport=httpx.MockTransport(auth_handler))
    service = LiveBeneficiaryRegistryService(
        endpoint_url="https://openspp.gov.in",
        api_key="invalid_key",
        http_client=client,
    )
    with pytest.raises(ServiceAuthenticationError, match="OpenSPP authentication failed"):
        await service.query_beneficiary_eligibility("a" * 64, "PM_KISAN")


@pytest.mark.asyncio
async def test_live_beneficiary_registry_malformed_payload_error() -> None:
    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            text="Unprocessable social scheme identifier",
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler))
    service = LiveBeneficiaryRegistryService(
        endpoint_url="https://openspp.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceRequestPayloadError, match="Unprocessable social scheme identifier"):
        await service.query_beneficiary_eligibility("a" * 64, "INVALID_SCHEME")


@pytest.mark.asyncio
async def test_live_beneficiary_registry_response_payload_contract_violation() -> None:
    def invalid_schema_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json={"status": "ok"})  # missing 'is_eligible'

    client = httpx.AsyncClient(transport=httpx.MockTransport(invalid_schema_handler))
    service = LiveBeneficiaryRegistryService(
        endpoint_url="https://openspp.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="invalid schema"):
        await service.query_beneficiary_eligibility("a" * 64, "PM-KISAN")


@pytest.mark.asyncio
async def test_live_beneficiary_registry_non_dict_json_response() -> None:
    def list_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json=["unexpected", "array"])

    client = httpx.AsyncClient(transport=httpx.MockTransport(list_json_handler))
    service = LiveBeneficiaryRegistryService(
        endpoint_url="https://openspp.gov.in",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="non-dictionary JSON"):
        await service.query_beneficiary_eligibility("a" * 64, "PM-KISAN")


@pytest.mark.asyncio
async def test_live_beneficiary_registry_service_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENSPP_API_ENDPOINT", raising=False)
    monkeypatch.delenv("OPENSPP_API_KEY", raising=False)

    with pytest.raises(ServiceConfigurationError, match="endpoint URL is required"):
        LiveBeneficiaryRegistryService.from_env()

    with pytest.raises(ServiceConfigurationError, match="API key is required"):
        LiveBeneficiaryRegistryService.from_env(endpoint_url="https://openspp.gov.in")

    service = LiveBeneficiaryRegistryService.from_env(
        endpoint_url="https://openspp.gov.in", api_key="valid_key"
    )
    assert isinstance(service, LiveBeneficiaryRegistryService)

    monkeypatch.setenv("OPENSPP_API_ENDPOINT", "https://openspp.gov.in")
    monkeypatch.setenv("OPENSPP_API_KEY", "valid_key")
    service_env = LiveBeneficiaryRegistryService.from_env()
    assert isinstance(service_env, LiveBeneficiaryRegistryService)


@pytest.mark.asyncio
async def test_create_beneficiary_registry_service_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("OPENSPP_API_ENDPOINT", raising=False)
    monkeypatch.delenv("OPENSPP_API_KEY", raising=False)

    service = create_beneficiary_registry_service()
    assert isinstance(service, FakeBeneficiaryRegistryService)

    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(ServiceConfigurationError, match="OPENSPP_API_ENDPOINT"):
        create_beneficiary_registry_service()

    monkeypatch.setenv("OPENSPP_API_ENDPOINT", "https://openspp.gov.in")
    monkeypatch.setenv("OPENSPP_API_KEY", "prod_token")
    live_service = create_beneficiary_registry_service()
    assert isinstance(live_service, LiveBeneficiaryRegistryService)
