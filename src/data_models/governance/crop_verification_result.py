"""Gate-2 Crop Verification Result payload schema.

Represents a structured, zero-PII verification outcome from sovereign AgriStack Digital Crop
Survey (DCS via UFSI / OpenG2P `crop-sown-registry` `FARMER_SEASON_SUMMARY`) and optional
block-level WINDS / IMD weather calamity trigger flags.

See: decisions/step2.0_canonical_domain_schemas.md (Section 4.3)
See: decisions/step3.1_foundational_mock_boundaries.md
See: decisions/step4.3_three_gate_governance_and_conversational_loops.md
"""

import re
from typing import Final

from pydantic import Field, model_validator

from src.data_models.common import (
    AiConfidenceScore,
    CropSeason,
    CropVerificationSource,
    CropVerificationStatus,
    StrictBaseModel,
)

__all__ = ["SDRF_MIN_CROP_LOSS_PERCENTAGE", "CropVerificationResult"]

# Statutory MHA SDRF minimum crop loss percentage threshold for disaster input subsidy.
SDRF_MIN_CROP_LOSS_PERCENTAGE: Final[float] = 33.0

# Guard against accidental leakage of raw 12-digit Aadhaar UIDs or 10-digit Indian mobile numbers
# into non-PII registry reference identifiers.
_RAW_PII_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<!\d)(?:\+91[\s\-]?[6-9]\d{9}|[6-9]\d{9}|\d{4}[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)"
)


class CropVerificationResult(StrictBaseModel):
    """Validated, immutable, zero-PII result from Gate-2 seasonal crop verification.

    Contract Truth Table:
    - `VERIFIED`: `is_crop_verified` MUST be `True`; `winds_weather_trigger_met` MUST NOT be
      `False`.
    - `PENDING_SURVEY` / `DISPUTED`: `is_crop_verified` MUST be `False`; routes deterministically
      to human agricultural officer review (`ROUTE_FOR_MANUAL_REVIEW`).
    - `CROP_MISMATCH`: `is_crop_verified` MUST be `False`; routes to `AUTO_REJECT`
      (`INELIGIBLE_CROP_TYPE`).
    - `WEATHER_TRIGGER_NOT_MET`: `is_crop_verified` MUST be `False` and
      `winds_weather_trigger_met` MUST be `False`; routes to `AUTO_REJECT` (`POLICY_EXCLUSION`).
    """

    is_crop_verified: bool = Field(
        ...,
        description="True only when authoritative crop survey verification passes",
    )
    survey_status: CropVerificationStatus = Field(
        ...,
        description="Authoritative Digital Crop Survey / weather trigger verification status",
    )
    verification_confidence: AiConfidenceScore = Field(
        ...,
        description="Bounded [0.0, 1.0] confidence score for crop verification evidence",
    )
    verification_source: CropVerificationSource = Field(
        ...,
        description="Non-PII provenance tag identifying the verification registry source",
    )
    land_record_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Cadastral plot or survey/Khasra identifier evaluated against DCS",
    )
    crop_code_or_name: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Normalized crop code or crop name evaluated for the active season",
    )
    season: CropSeason
    dcs_farmer_season_summary_id: str | None = Field(
        default=None,
        min_length=3,
        max_length=128,
        description=(
            "Optional non-PII AgriStack UFSI / OpenG2P FARMER_SEASON_SUMMARY reference identifier"
        ),
    )
    winds_weather_trigger_met: bool | None = Field(
        default=None,
        description=(
            "Optional WINDS / IMD block-level weather calamity trigger status "
            "(None when block weather feed was not evaluated)"
        ),
    )
    crop_loss_percentage: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description=(
            "Assessed plot/block crop damage percentage from Girdawari/CCE/satellite survey "
            "(statutory MHA SDRF threshold is >= 33.0%)"
        ),
    )

    @property
    def meets_sdrf_loss_threshold(self) -> bool | None:
        """Returns whether assessed crop loss meets the statutory >= 33% MHA SDRF norm."""
        if self.crop_loss_percentage is None:
            return None
        return self.crop_loss_percentage >= SDRF_MIN_CROP_LOSS_PERCENTAGE

    @model_validator(mode="after")
    def validate_zero_pii_identifiers(self) -> "CropVerificationResult":
        """Guards all string identifier fields against accidental raw PII leakage."""
        for field_name, field_value in (
            ("land_record_id", self.land_record_id),
            ("crop_code_or_name", self.crop_code_or_name),
            ("dcs_farmer_season_summary_id", self.dcs_farmer_season_summary_id),
        ):
            if field_value is not None and _RAW_PII_PATTERN.search(field_value):
                raise ValueError(f"Zero-Trust violation: raw PII pattern detected in {field_name}")
        return self

    @model_validator(mode="after")
    def validate_status_consistency(self) -> "CropVerificationResult":
        """Enforces logical consistency between survey_status, is_crop_verified, and WINDS flag."""
        if self.survey_status == CropVerificationStatus.VERIFIED:
            if not self.is_crop_verified:
                raise ValueError("is_crop_verified must be True when survey_status is VERIFIED")
            if self.winds_weather_trigger_met is False:
                raise ValueError(
                    "survey_status cannot be VERIFIED when winds_weather_trigger_met is False"
                )
            return self

        if self.is_crop_verified:
            raise ValueError(
                f"is_crop_verified must be False when survey_status is {self.survey_status}"
            )

        if (
            self.survey_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
            and self.winds_weather_trigger_met is not False
        ):
            raise ValueError(
                "winds_weather_trigger_met must be False when survey_status is "
                "WEATHER_TRIGGER_NOT_MET"
            )
        return self
