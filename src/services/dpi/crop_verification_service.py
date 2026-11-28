"""Authoritative DPI Registry: Sovereign AgriStack DCS & Weather Crop Verification Service.

Verifies seasonal crop cultivation against sovereign ground-truth AgriStack Digital Crop
Survey (`DCS` via `UFSI`, interoperable with `OpenG2P/crop-sown-registry`
`FARMER_SEASON_SUMMARY`) and optional inline block/LGD weather calamity triggers (`WINDS` / IMD).

State deployments that wish to supplement sovereign DCS records with secondary remote-sensing
corroboration can compose or implement the `CropVerificationService` protocol externally without
introducing proprietary earth-observation dependencies into core adjudication.

In production environments, `LiveCropVerificationService` enforces live HTTPS communication with
strict fail-fast configuration and fail-closed error handling (zero mock fallback).
In non-production environments, `MockCropVerificationService` provides deterministic offline
simulation out of the box.

See: decisions/step2.0_canonical_domain_schemas.md (Section 4.3)
See: decisions/step2.3_governance_flows_and_state_transitions.md
See: decisions/step3.1_foundational_mock_boundaries.md
See: decisions/step3.7_live_service_integration.md
See: roadmap.md (Phase 3 Step 3.1 Service Abstractions)
"""

import logging
from typing import Any, Final, Protocol, Self

from httpx import AsyncClient

from src.config.service_settings import (
    get_active_crop_season,
    get_agristack_dcs_api_key,
    get_agristack_dcs_endpoint,
    get_sandbox_strict_registry_mode,
    is_production,
)
from src.data_models.common import CropVerificationSource, CropVerificationStatus
from src.data_models.governance import CropVerificationResult
from src.errors.service_errors import ServiceResponsePayloadError
from src.services.ai.vernacular_entity_parser import VernacularEntityParser
from src.services.dpi.dpi_mock_fixtures import (
    INELIGIBLE_CROP_PREFIX,
    INVALID_LAND_RECORD_PREFIX,
    INVALID_SURVEY_NUMBER,
    MOCK_CADASTRAL_REGISTRY,
    MOCK_DCS_SEASON_SUMMARY_REGISTRY,
    UNMET_WINDS_BLOCK_PREFIX,
    UNVERIFIED_IDENTITY_PREFIX,
    UNVERIFIED_IDENTITY_TOKEN_ZERO,
)
from src.services.http_transport import (
    ServiceHttpTransport,
    ServiceTransportConfig,
    get_shared_http_client,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CropVerificationService",
    "LiveCropVerificationService",
    "MockCropVerificationService",
    "create_crop_verification_service",
]

_DEFAULT_DPI_TIMEOUT_SECONDS: Final[float] = 3.0
_UFSI_DCS_VERIFY_PATH: Final[str] = "/v1/ufsi/dcs/crop-sown/verify"

_AUTHORITATIVE_DCS_CONFIDENCE: Final[float] = 0.96
_PENDING_SURVEY_CONFIDENCE: Final[float] = 0.70
_DISPUTED_SURVEY_CONFIDENCE: Final[float] = 0.65

_OPENG2P_STATUS_MAP: Final[dict[str, CropVerificationStatus]] = {
    "VERIFIED": CropVerificationStatus.VERIFIED,
    "APPROVED": CropVerificationStatus.VERIFIED,
    "CONFIRMED": CropVerificationStatus.VERIFIED,
    "PENDING": CropVerificationStatus.PENDING_SURVEY,
    "PENDING_SURVEY": CropVerificationStatus.PENDING_SURVEY,
    "IN_PROGRESS": CropVerificationStatus.PENDING_SURVEY,
    "DISPUTED": CropVerificationStatus.DISPUTED,
    "AMBIGUOUS": CropVerificationStatus.DISPUTED,
    "CROP_MISMATCH": CropVerificationStatus.CROP_MISMATCH,
    "MISMATCH": CropVerificationStatus.CROP_MISMATCH,
    "REJECTED": CropVerificationStatus.CROP_MISMATCH,
    "WEATHER_TRIGGER_NOT_MET": CropVerificationStatus.WEATHER_TRIGGER_NOT_MET,
}


class CropVerificationService(Protocol):
    """Vendor-neutral protocol contract for Gate-2 seasonal crop cultivation verification."""

    async def verify_crop_cultivation(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        crop_name: str,
        active_season: str | None = None,
        block_lgd_code: str | None = None,
    ) -> CropVerificationResult:
        """Verifies seasonal crop sowing and optional inline block weather triggers."""
        ...


class LiveCropVerificationService:
    """Production live HTTP client for AgriStack DCS (UFSI) verification gateways.

    Interoperates with both direct UFSI verification responses and OpenG2P
    `crop-sown-registry` `FARMER_SEASON_SUMMARY` payloads, honoring optional inline
    `winds_weather_trigger_met` block-level weather flags when provided by the state
    gateway. Strictly requires endpoint URL, API key, and pooled HTTP client for UFSI;
    fails closed on network outages, timeouts, HTTP 401/403/5xx, or schema violations.
    """

    def __init__(
        self,
        endpoint_url: str,
        api_key: str,
        http_client: AsyncClient,
        timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
    ) -> None:
        """Initializes live AgriStack DCS (UFSI) HTTP client."""
        self._transport = ServiceHttpTransport(
            http_client=http_client,
            api_key=api_key,
            config=ServiceTransportConfig(
                service_name="agristack_dcs",
                service_title="AgriStack DCS (UFSI) Verification",
                timeout_seconds=timeout_seconds,
            ),
            base_url=endpoint_url,
        )

    @classmethod
    def from_env(
        cls,
        endpoint_url: str | None = None,
        api_key: str | None = None,
        http_client: AsyncClient | None = None,
        timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
    ) -> Self:
        """Builds live UFSI DCS client from environment settings or explicit overrides."""
        return cls(
            endpoint_url=endpoint_url or get_agristack_dcs_endpoint() or "",
            api_key=api_key or get_agristack_dcs_api_key() or "",
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
        )

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def verify_crop_cultivation(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        crop_name: str,
        active_season: str | None = None,
        block_lgd_code: str | None = None,
    ) -> CropVerificationResult:
        """Verifies crop sowing against live AgriStack UFSI DCS gateway."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
        logger.info(
            "Live AgriStack DCS (UFSI) verifying crop=%s season=%s plot=%s token=%s...",
            crop_name,
            resolved_season,
            land_record_id,
            tokenized_citizen_id[:16],
        )

        request_payload: dict[str, Any] = {
            "tokenized_citizen_id": tokenized_citizen_id,
            "land_record_id": land_record_id,
            "crop_code_or_name": crop_name,
            "season": resolved_season,
            "registry_standard": "UFSI_OPENG2P_FARMER_SEASON_SUMMARY",
        }
        if block_lgd_code and block_lgd_code.strip():
            request_payload["block_lgd_code"] = block_lgd_code.strip()

        response_data = await self._transport.post_json(
            _UFSI_DCS_VERIFY_PATH,
            payload=request_payload,
            context_label=f"{land_record_id}:{crop_name}",
        )
        return self._parse_ufsi_response(
            response_data=response_data,
            land_record_id=land_record_id,
            crop_name=crop_name,
            active_season=resolved_season,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _parse_ufsi_response(
        self,
        *,
        response_data: dict[str, Any],
        land_record_id: str,
        crop_name: str,
        active_season: str,
    ) -> CropVerificationResult:
        """Parses direct UFSI or OpenG2P `FARMER_SEASON_SUMMARY` JSON responses."""
        farmer_summary = response_data.get("farmer_season_summary")
        if isinstance(farmer_summary, dict):
            return self._parse_farmer_season_summary(
                farmer_summary=farmer_summary,
                land_record_id=land_record_id,
                crop_name=crop_name,
                active_season=active_season,
            )

        if "is_crop_verified" not in response_data and "survey_status" not in response_data:
            target_url = self._transport.resolve_url(_UFSI_DCS_VERIFY_PATH)
            raise ServiceResponsePayloadError(
                f"Live AgriStack DCS (UFSI) verification returned invalid schema from "
                f"{target_url}.",
                service_name="agristack_dcs",
            )

        survey_status = self._resolve_survey_status(response_data)
        is_verified = survey_status == CropVerificationStatus.VERIFIED
        confidence = self._extract_confidence_score(
            response_data.get("verification_confidence"),
            default_score=(
                _AUTHORITATIVE_DCS_CONFIDENCE if is_verified else _PENDING_SURVEY_CONFIDENCE
            ),
        )
        winds_flag = self._extract_optional_bool(response_data.get("winds_weather_trigger_met"))
        summary_id = self._extract_optional_string(
            response_data.get("dcs_farmer_season_summary_id")
            or response_data.get("farmer_season_summary_id")
        )
        source = (
            CropVerificationSource.AGRISTACK_DCS_WINDS
            if winds_flag is not None
            else CropVerificationSource.AGRISTACK_DCS
        )
        if winds_flag is False and is_verified:
            survey_status = CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
            is_verified = False

        return CropVerificationResult(
            is_crop_verified=is_verified,
            survey_status=survey_status,
            verification_confidence=confidence,
            verification_source=source,
            land_record_id=land_record_id,
            crop_code_or_name=crop_name,
            season=active_season,
            dcs_farmer_season_summary_id=summary_id,
            winds_weather_trigger_met=winds_flag,
        )

    def _parse_farmer_season_summary(
        self,
        *,
        farmer_summary: dict[str, Any],
        land_record_id: str,
        crop_name: str,
        active_season: str,
    ) -> CropVerificationResult:
        """Maps an OpenG2P `crop-sown-registry` `FARMER_SEASON_SUMMARY` object."""
        raw_status = str(farmer_summary.get("survey_status", "VERIFIED")).strip().upper()
        base_status = _OPENG2P_STATUS_MAP.get(raw_status, CropVerificationStatus.PENDING_SURVEY)
        summary_id = self._extract_optional_string(farmer_summary.get("summary_id"))
        winds_flag = self._extract_optional_bool(farmer_summary.get("winds_weather_trigger_met"))
        source = (
            CropVerificationSource.AGRISTACK_DCS_WINDS
            if winds_flag is not None
            else CropVerificationSource.AGRISTACK_DCS
        )

        if base_status.requires_human_escalation:
            confidence = self._extract_confidence_score(
                farmer_summary.get("verification_confidence"),
                default_score=(
                    _PENDING_SURVEY_CONFIDENCE
                    if base_status == CropVerificationStatus.PENDING_SURVEY
                    else _DISPUTED_SURVEY_CONFIDENCE
                ),
            )
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=base_status,
                verification_confidence=confidence,
                verification_source=source,
                land_record_id=land_record_id,
                crop_code_or_name=crop_name,
                season=active_season,
                dcs_farmer_season_summary_id=summary_id,
                winds_weather_trigger_met=winds_flag,
            )

        sown_crops = farmer_summary.get("sown_crops")
        if not isinstance(sown_crops, list):
            target_url = self._transport.resolve_url(_UFSI_DCS_VERIFY_PATH)
            raise ServiceResponsePayloadError(
                f"Live OpenG2P FARMER_SEASON_SUMMARY missing sown_crops list from {target_url}.",
                service_name="agristack_dcs",
            )

        matched_entry = self._find_matching_sown_crop(sown_crops, crop_name=crop_name)
        if matched_entry is None:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.CROP_MISMATCH,
                verification_confidence=1.0,
                verification_source=source,
                land_record_id=land_record_id,
                crop_code_or_name=crop_name,
                season=active_season,
                dcs_farmer_season_summary_id=summary_id,
                winds_weather_trigger_met=winds_flag,
            )

        if winds_flag is False:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.WEATHER_TRIGGER_NOT_MET,
                verification_confidence=1.0,
                verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
                land_record_id=land_record_id,
                crop_code_or_name=crop_name,
                season=active_season,
                dcs_farmer_season_summary_id=summary_id,
                winds_weather_trigger_met=False,
            )

        confidence = self._extract_confidence_score(
            matched_entry.get("confidence_score", farmer_summary.get("verification_confidence")),
            default_score=_AUTHORITATIVE_DCS_CONFIDENCE,
        )
        return CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=confidence,
            verification_source=source,
            land_record_id=land_record_id,
            crop_code_or_name=crop_name,
            season=active_season,
            dcs_farmer_season_summary_id=summary_id,
            winds_weather_trigger_met=winds_flag,
        )

    @staticmethod
    def _resolve_survey_status(response_data: dict[str, Any]) -> CropVerificationStatus:
        """Resolves canonical CropVerificationStatus from a live UFSI response payload."""
        raw_status = response_data.get("survey_status")
        if isinstance(raw_status, str) and raw_status.strip():
            mapped = _OPENG2P_STATUS_MAP.get(raw_status.strip().upper())
            if mapped is not None:
                return mapped

        if bool(response_data.get("is_crop_verified")):
            return CropVerificationStatus.VERIFIED
        return CropVerificationStatus.CROP_MISMATCH

    @staticmethod
    def _find_matching_sown_crop(
        sown_crops: list[Any],
        *,
        crop_name: str,
    ) -> dict[str, Any] | None:
        """Matches claimed crop code or name against OpenG2P `sown_crops` entries."""
        target = crop_name.strip().upper()
        for entry in sown_crops:
            if not isinstance(entry, dict):
                continue
            entry_name = str(entry.get("crop_name") or "").strip().upper()
            entry_code = str(entry.get("crop_code") or "").strip().upper()
            if target in (entry_name, entry_code):
                return entry
        return None

    @staticmethod
    def _extract_confidence_score(raw_value: object, *, default_score: float) -> float:
        """Extracts a bounded [0.0, 1.0] confidence float with safe fallback."""
        if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            return max(0.0, min(1.0, float(raw_value)))
        return default_score

    @staticmethod
    def _extract_optional_bool(raw_value: object) -> bool | None:
        """Returns boolean value when explicitly present, or None when omitted."""
        if isinstance(raw_value, bool):
            return raw_value
        return None

    @staticmethod
    def _extract_optional_string(raw_value: object) -> str | None:
        """Returns stripped non-empty string when present, or None when absent."""
        if isinstance(raw_value, str) and raw_value.strip():
            return raw_value.strip()
        return None


class MockCropVerificationService:
    """Deterministic offline simulation of AgriStack DCS (UFSI) + WINDS/IMD weather triggers."""

    def __init__(self, *, strict_registry_mode: bool | None = None) -> None:
        """Initializes offline DCS simulator with optional fail-closed strict registry mode."""
        self._strict_registry_mode = strict_registry_mode

    async def verify_crop_cultivation(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        crop_name: str,
        active_season: str | None = None,
        block_lgd_code: str | None = None,
    ) -> CropVerificationResult:
        """Simulates UFSI / OpenG2P FARMER_SEASON_SUMMARY and block WINDS rules offline."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
        normalized_crop = crop_name.strip().upper()
        normalized_plot = land_record_id.strip()
        normalized_season = resolved_season.strip().upper()
        normalized_block = block_lgd_code.strip().upper() if block_lgd_code else ""

        if not (normalized_crop and normalized_plot and normalized_season):
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.CROP_MISMATCH,
                verification_confidence=1.0,
                verification_source=CropVerificationSource.AGRISTACK_DCS,
                land_record_id=normalized_plot or "UNSPECIFIED_PLOT",
                crop_code_or_name=normalized_crop or "UNSPECIFIED_CROP",
                season=normalized_season or get_active_crop_season(),
            )

        if self._is_explicit_invalid_input(
            tokenized_citizen_id=tokenized_citizen_id,
            normalized_plot=normalized_plot,
            normalized_crop=normalized_crop,
        ):
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.CROP_MISMATCH,
                verification_confidence=1.0,
                verification_source=CropVerificationSource.AGRISTACK_DCS,
                land_record_id=normalized_plot,
                crop_code_or_name=crop_name.strip(),
                season=normalized_season,
            )

        if normalized_block.startswith(UNMET_WINDS_BLOCK_PREFIX):
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.WEATHER_TRIGGER_NOT_MET,
                verification_confidence=1.0,
                verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
                land_record_id=normalized_plot,
                crop_code_or_name=crop_name.strip(),
                season=normalized_season,
                dcs_farmer_season_summary_id=f"UFSI-DCS-{normalized_season}-{normalized_plot}",
                winds_weather_trigger_met=False,
            )

        winds_triggered = True if normalized_block else None
        registered_plot_key = self._resolve_registered_dcs_plot_key(normalized_plot)
        if registered_plot_key is not None:
            return self._evaluate_registered_mock_plot(
                plot_id=registered_plot_key,
                crop_name=crop_name.strip(),
                normalized_season=normalized_season,
                winds_triggered=winds_triggered,
            )

        source = (
            CropVerificationSource.AGRISTACK_DCS_WINDS
            if winds_triggered is not None
            else CropVerificationSource.AGRISTACK_DCS
        )
        is_strict = (
            self._strict_registry_mode
            if self._strict_registry_mode is not None
            else get_sandbox_strict_registry_mode()
        )
        if is_strict:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.PENDING_SURVEY,
                verification_confidence=_PENDING_SURVEY_CONFIDENCE,
                verification_source=source,
                land_record_id=normalized_plot,
                crop_code_or_name=crop_name.strip(),
                season=normalized_season,
                dcs_farmer_season_summary_id=f"UFSI-DCS-UNENUMERATED-{normalized_plot}",
                winds_weather_trigger_met=winds_triggered,
            )

        return CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_AUTHORITATIVE_DCS_CONFIDENCE,
            verification_source=source,
            land_record_id=normalized_plot,
            crop_code_or_name=crop_name.strip(),
            season=normalized_season,
            dcs_farmer_season_summary_id=f"UFSI-DCS-{normalized_season}-{normalized_plot}",
            winds_weather_trigger_met=winds_triggered,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @staticmethod
    def _resolve_registered_dcs_plot_key(normalized_plot: str) -> str | None:
        """Resolves a direct DCS plot key or mapped cadastral survey number if seeded."""
        if normalized_plot in MOCK_DCS_SEASON_SUMMARY_REGISTRY:
            return normalized_plot
        upper_plot = normalized_plot.upper()
        if upper_plot in MOCK_DCS_SEASON_SUMMARY_REGISTRY:
            return upper_plot
        cadastral_parcel = MOCK_CADASTRAL_REGISTRY.get(normalized_plot)
        if cadastral_parcel is not None:
            survey_key = cadastral_parcel.survey_number.strip().upper()
            if survey_key in MOCK_DCS_SEASON_SUMMARY_REGISTRY:
                return survey_key
        return None

    @staticmethod
    def _is_explicit_invalid_input(
        *,
        tokenized_citizen_id: str,
        normalized_plot: str,
        normalized_crop: str,
    ) -> bool:
        """Detects deterministic mock rejection markers for ineligible crops or invalid plots."""
        return (
            normalized_crop.startswith(INELIGIBLE_CROP_PREFIX)
            or normalized_plot.startswith(INVALID_LAND_RECORD_PREFIX)
            or INVALID_SURVEY_NUMBER in normalized_plot
            or tokenized_citizen_id == UNVERIFIED_IDENTITY_TOKEN_ZERO
            or tokenized_citizen_id.startswith(UNVERIFIED_IDENTITY_PREFIX)
        )

    @staticmethod
    def _evaluate_registered_mock_plot(
        *,
        plot_id: str,
        crop_name: str,
        normalized_season: str,
        winds_triggered: bool | None,
    ) -> CropVerificationResult:
        """Evaluates a seeded OpenG2P FARMER_SEASON_SUMMARY plot record."""
        record = MOCK_DCS_SEASON_SUMMARY_REGISTRY[plot_id]
        source = (
            CropVerificationSource.AGRISTACK_DCS_WINDS
            if winds_triggered is not None
            else CropVerificationSource.AGRISTACK_DCS
        )
        if record.survey_status.requires_human_escalation:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=record.survey_status,
                verification_confidence=record.verification_confidence,
                verification_source=source,
                land_record_id=plot_id,
                crop_code_or_name=crop_name,
                season=normalized_season,
                dcs_farmer_season_summary_id=record.summary_id,
                winds_weather_trigger_met=winds_triggered,
            )

        canonical_claimed_crop = VernacularEntityParser.canonicalize_crop_key(crop_name)
        canonical_sown_crops = {
            VernacularEntityParser.canonicalize_crop_key(entry) for entry in record.sown_crops
        }
        if (
            crop_name.upper() not in record.sown_crops
            and canonical_claimed_crop not in canonical_sown_crops
        ):
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.CROP_MISMATCH,
                verification_confidence=1.0,
                verification_source=source,
                land_record_id=plot_id,
                crop_code_or_name=crop_name,
                season=normalized_season,
                dcs_farmer_season_summary_id=record.summary_id,
                winds_weather_trigger_met=winds_triggered,
            )

        return CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=record.verification_confidence,
            verification_source=source,
            land_record_id=plot_id,
            crop_code_or_name=crop_name,
            season=normalized_season,
            dcs_farmer_season_summary_id=record.summary_id,
            winds_weather_trigger_met=winds_triggered,
        )


def create_crop_verification_service(
    endpoint_url: str | None = None,
    api_key: str | None = None,
    http_client: AsyncClient | None = None,
    timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
    require_live: bool | None = None,
) -> CropVerificationService:
    """Factory creating the Gate-2 sovereign AgriStack DCS (UFSI) crop verification service.

    Transport resolution follows the standard 3-tier precedence model:
    1. Mandatory Production: If `require_live=True` (or `ENVIRONMENT='production'`),
       constructs `LiveCropVerificationService` from `AGRISTACK_DCS_API_ENDPOINT` and
       `AGRISTACK_DCS_API_KEY`, failing fast if credentials are missing.
    2. Explicit Parameters: If `endpoint_url` and `api_key` are provided directly,
       constructs a live UFSI DCS client targeting those coordinates.
    3. Offline Simulation: Otherwise returns deterministic `MockCropVerificationService`.
    """
    must_be_live = is_production() if require_live is None else require_live
    if must_be_live:
        return LiveCropVerificationService.from_env(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
        )
    if endpoint_url and api_key:
        return LiveCropVerificationService(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
        )
    return MockCropVerificationService()
