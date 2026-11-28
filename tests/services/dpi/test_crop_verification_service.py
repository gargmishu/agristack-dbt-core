"""Unit tests for Gate-2 AgriStack DCS (UFSI) and inline WINDS weather crop verification."""

from http import HTTPStatus
from typing import Final

import httpx
import pytest

from src.data_models.common import CropVerificationSource, CropVerificationStatus
from src.errors.service_errors import (
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.services.dpi import (
    FakeCropAndCalamityService,
    FakeDcsCalamityRecord,
    FakeSovereignRegistryStore,
    LiveCropVerificationService,
    create_crop_verification_service,
)

_CITIZEN_HASH: Final[str] = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
_APPROVAL_THRESHOLD: Final[float] = 0.85


@pytest.mark.asyncio
async def test_fake_crop_verification_service_and_seeded_dcs_registry() -> None:
    store = FakeSovereignRegistryStore()
    store.register_dcs_record(
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-PADDY-101",
            survey_number="DCS-PLOT-PADDY-101",
            district="Karnal",
            taluka="Indri",
            season="KHARIF-2026",
            sown_crops=("PADDY", "RICE"),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=0.96,
            winds_weather_trigger_met=True,
            crop_loss_percentage=46.0,
        )
    )
    store.register_dcs_record(
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-PENDING-202",
            survey_number="DCS-PLOT-PENDING-202",
            district="Karnal",
            taluka="Indri",
            season="KHARIF-2026",
            sown_crops=("WHEAT",),
            survey_status=CropVerificationStatus.PENDING_SURVEY,
            verification_confidence=0.70,
            winds_weather_trigger_met=True,
            crop_loss_percentage=None,
        )
    )
    store.register_dcs_record(
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-DISPUTED-303",
            survey_number="DCS-PLOT-DISPUTED-303",
            district="Karnal",
            taluka="Indri",
            season="KHARIF-2026",
            sown_crops=("SOYBEAN",),
            survey_status=CropVerificationStatus.DISPUTED,
            verification_confidence=0.65,
            winds_weather_trigger_met=True,
            crop_loss_percentage=None,
        )
    )
    store.register_dcs_record(
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-LOWCONF-404",
            survey_number="DCS-PLOT-LOWCONF-404",
            district="Karnal",
            taluka="Indri",
            season="KHARIF-2026",
            sown_crops=("ONION",),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=0.72,
            winds_weather_trigger_met=True,
            crop_loss_percentage=40.0,
        )
    )
    service = FakeCropAndCalamityService(store)

    paddy_match = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "DCS-PLOT-PADDY-101", "Paddy", "KHARIF-2026"
    )
    assert paddy_match.is_crop_verified is True
    assert paddy_match.survey_status == CropVerificationStatus.VERIFIED
    assert paddy_match.verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert paddy_match.verification_confidence >= _APPROVAL_THRESHOLD
    assert paddy_match.dcs_farmer_season_summary_id == "UFSI-FSS-2026-PADDY-101"

    cotton_mismatch = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "DCS-PLOT-PADDY-101", "Cotton", "KHARIF-2026"
    )
    assert cotton_mismatch.is_crop_verified is False
    assert cotton_mismatch.survey_status == CropVerificationStatus.CROP_MISMATCH

    pending = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "DCS-PLOT-PENDING-202", "Wheat", "KHARIF-2026"
    )
    assert pending.is_crop_verified is False
    assert pending.survey_status == CropVerificationStatus.PENDING_SURVEY
    assert pending.survey_status.requires_human_escalation is True

    disputed = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "DCS-PLOT-DISPUTED-303", "Soybean", "KHARIF-2026"
    )
    assert disputed.is_crop_verified is False
    assert disputed.survey_status == CropVerificationStatus.DISPUTED
    assert disputed.survey_status.requires_human_escalation is True

    low_conf = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "DCS-PLOT-LOWCONF-404", "Onion", "KHARIF-2026"
    )
    assert low_conf.is_crop_verified is True
    assert low_conf.survey_status == CropVerificationStatus.VERIFIED
    assert low_conf.verification_confidence < _APPROVAL_THRESHOLD

    unseeded = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "UNSEEDED-PLOT-999", "Onion", "KHARIF-2026"
    )
    assert unseeded.is_crop_verified is False
    assert unseeded.survey_status == CropVerificationStatus.PENDING_SURVEY

    blank_crop = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "DCS-PLOT-PADDY-101", "   ", "KHARIF-2026"
    )
    assert blank_crop.survey_status == CropVerificationStatus.CROP_MISMATCH


@pytest.mark.asyncio
async def test_fake_dcs_winds_block_weather_trigger_provenance() -> None:
    store = FakeSovereignRegistryStore()
    store.register_dcs_record(
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-WINDS-101",
            survey_number="LAND-REC-1002",
            district="Karnal",
            taluka="Indri",
            season="KHARIF-2026",
            sown_crops=("PADDY",),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=0.96,
            winds_weather_trigger_met=True,
            crop_loss_percentage=45.0,
        )
    )
    store.mark_winds_block_dry("LGD-BLOCK-DRY-09")
    service = FakeCropAndCalamityService(store)

    met_result = await service.verify_crop_cultivation(
        _CITIZEN_HASH,
        "LAND-REC-1002",
        "Paddy",
        "KHARIF-2026",
        block_lgd_code="LGD-BLOCK-KARNAL-01",
    )
    assert met_result.is_crop_verified is True
    assert met_result.survey_status == CropVerificationStatus.VERIFIED
    assert met_result.verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert met_result.winds_weather_trigger_met is True

    unmet_result = await service.verify_crop_cultivation(
        _CITIZEN_HASH,
        "LAND-REC-1002",
        "Paddy",
        "KHARIF-2026",
        block_lgd_code="LGD-BLOCK-DRY-09",
    )
    assert unmet_result.is_crop_verified is False
    assert unmet_result.survey_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
    assert unmet_result.verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert unmet_result.winds_weather_trigger_met is False


@pytest.mark.asyncio
async def test_live_ufsi_dcs_direct_and_openg2p_farmer_season_summary_responses() -> None:
    def direct_ufsi_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer ufsi_key"
        assert str(request.url) == "https://ufsi.agristack.gov.in/v1/ufsi/dcs/crop-sown/verify"
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "is_crop_verified": True,
                "survey_status": "VERIFIED",
                "verification_confidence": 0.97,
                "dcs_farmer_season_summary_id": "UFSI-FSS-999",
            },
        )

    direct_client = httpx.AsyncClient(transport=httpx.MockTransport(direct_ufsi_handler))
    direct_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=direct_client,
    )
    direct_result = await direct_service.verify_crop_cultivation(
        _CITIZEN_HASH, "LAND-REC-999", "Onion", "KHARIF-2026"
    )
    assert direct_result.is_crop_verified is True
    assert direct_result.survey_status == CropVerificationStatus.VERIFIED
    assert direct_result.verification_source == CropVerificationSource.AGRISTACK_DCS
    assert direct_result.dcs_farmer_season_summary_id == "UFSI-FSS-999"

    def openg2p_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "farmer_season_summary": {
                    "summary_id": "OG2P-FSS-2026-44",
                    "survey_status": "APPROVED",
                    "sown_crops": [
                        {"crop_code": "CROP-PADDY", "crop_name": "Paddy", "confidence_score": 0.95}
                    ],
                }
            },
        )

    openg2p_client = httpx.AsyncClient(transport=httpx.MockTransport(openg2p_handler))
    openg2p_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=openg2p_client,
    )
    matched = await openg2p_service.verify_crop_cultivation(
        _CITIZEN_HASH, "PLOT-44", "Paddy", "KHARIF-2026"
    )
    assert matched.is_crop_verified is True
    assert matched.dcs_farmer_season_summary_id == "OG2P-FSS-2026-44"

    mismatched = await openg2p_service.verify_crop_cultivation(
        _CITIZEN_HASH, "PLOT-44", "Cotton", "KHARIF-2026"
    )
    assert mismatched.is_crop_verified is False
    assert mismatched.survey_status == CropVerificationStatus.CROP_MISMATCH

    def pending_openg2p_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "farmer_season_summary": {
                    "summary_id": "OG2P-FSS-2026-45",
                    "survey_status": "PENDING_SURVEY",
                    "sown_crops": [],
                }
            },
        )

    pending_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(pending_openg2p_handler)),
    )
    pending_result = await pending_service.verify_crop_cultivation(
        _CITIZEN_HASH, "PLOT-45", "Paddy", "KHARIF-2026"
    )
    assert pending_result.is_crop_verified is False
    assert pending_result.survey_status == CropVerificationStatus.PENDING_SURVEY


@pytest.mark.asyncio
async def test_live_ufsi_dcs_inline_winds_weather_trigger_and_error_handling() -> None:
    def inline_unmet_weather_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://ufsi.agristack.gov.in/v1/ufsi/dcs/crop-sown/verify"
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "is_crop_verified": True,
                "survey_status": "VERIFIED",
                "winds_weather_trigger_met": False,
            },
        )

    service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(inline_unmet_weather_handler)),
    )
    unmet_weather = await service.verify_crop_cultivation(
        _CITIZEN_HASH, "LAND-REC-999", "Paddy", "KHARIF-2026", block_lgd_code="LGD-BLOCK-77"
    )
    assert unmet_weather.is_crop_verified is False
    assert unmet_weather.survey_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
    assert unmet_weather.verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert unmet_weather.winds_weather_trigger_met is False

    bad_schema_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(HTTPStatus.OK, json={"status": "ok"})
            )
        ),
    )
    with pytest.raises(ServiceResponsePayloadError, match="invalid schema"):
        await bad_schema_service.verify_crop_cultivation(
            _CITIZEN_HASH, "LAND-REC-999", "Onion", "KHARIF-2026"
        )

    outage_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="UFSI Outage")
            )
        ),
    )
    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await outage_service.verify_crop_cultivation(
            _CITIZEN_HASH, "LAND-REC-1002", "Onion", "KHARIF-2026"
        )

    auth_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="invalid_key",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(HTTPStatus.UNAUTHORIZED, text="Unauthorized")
            )
        ),
    )
    with pytest.raises(
        ServiceAuthenticationError, match="AgriStack DCS \\(UFSI\\) Verification authentication"
    ):
        await auth_service.verify_crop_cultivation(
            _CITIZEN_HASH, "LAND-REC-1002", "Onion", "KHARIF-2026"
        )

    bad_req_service = LiveCropVerificationService(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="ufsi_key",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(HTTPStatus.BAD_REQUEST, text="Invalid DCS payload")
            )
        ),
    )
    with pytest.raises(ServiceRequestPayloadError, match="Invalid DCS payload"):
        await bad_req_service.verify_crop_cultivation(
            _CITIZEN_HASH, "LAND-REC-1002", "Onion", "KHARIF-2026"
        )


@pytest.mark.asyncio
async def test_create_crop_verification_service_factory_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("AGRISTACK_DCS_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_DCS_API_KEY", raising=False)

    default_service = create_crop_verification_service()
    assert isinstance(default_service, FakeCropAndCalamityService)
    default_outcome = await default_service.verify_crop_cultivation(
        _CITIZEN_HASH, "104/2", "Rice", "KHARIF-2026"
    )
    assert default_outcome.verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert default_outcome.survey_status == CropVerificationStatus.VERIFIED

    explicit_live = create_crop_verification_service(
        endpoint_url="https://ufsi.agristack.gov.in",
        api_key="explicit_token",
    )
    assert isinstance(explicit_live, LiveCropVerificationService)

    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(ServiceConfigurationError, match="AGRISTACK_DCS_API_ENDPOINT"):
        create_crop_verification_service()

    monkeypatch.setenv("AGRISTACK_DCS_API_ENDPOINT", "https://ufsi.agristack.gov.in")
    monkeypatch.setenv("AGRISTACK_DCS_API_KEY", "prod_dcs_token")
    prod_dcs_service = create_crop_verification_service()
    assert isinstance(prod_dcs_service, LiveCropVerificationService)
