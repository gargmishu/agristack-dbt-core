"""Unit tests for the Gate-2 CropVerificationResult Pydantic contract."""

from typing import Final

import pytest
from pydantic import ValidationError

from src.data_models.common import CropVerificationSource, CropVerificationStatus
from src.data_models.governance import CropVerificationResult

_HIGH_CONFIDENCE: Final[float] = 0.96
_PENDING_CONFIDENCE: Final[float] = 0.70


def test_crop_verification_result_valid_verified_states() -> None:
    dcs_only = CropVerificationResult(
        is_crop_verified=True,
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=_HIGH_CONFIDENCE,
        verification_source=CropVerificationSource.AGRISTACK_DCS,
        land_record_id="DCS-PLOT-PADDY-101",
        crop_code_or_name="Paddy",
        season="KHARIF-2026",
        dcs_farmer_season_summary_id="FSS-2026-KHARIF-101",
    )
    assert dcs_only.is_crop_verified is True
    assert dcs_only.survey_status == CropVerificationStatus.VERIFIED
    assert dcs_only.verification_source == CropVerificationSource.AGRISTACK_DCS
    assert dcs_only.winds_weather_trigger_met is None

    with_winds = CropVerificationResult(
        is_crop_verified=True,
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.91,
        verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
        land_record_id="DCS-PLOT-PADDY-101",
        crop_code_or_name="Rice",
        season="KHARIF-2026",
        dcs_farmer_season_summary_id="FSS-2026-KHARIF-101",
        winds_weather_trigger_met=True,
    )
    assert with_winds.verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert with_winds.winds_weather_trigger_met is True


@pytest.mark.parametrize(
    ("status", "winds_flag"),
    [
        (CropVerificationStatus.PENDING_SURVEY, None),
        (CropVerificationStatus.DISPUTED, True),
        (CropVerificationStatus.CROP_MISMATCH, None),
        (CropVerificationStatus.WEATHER_TRIGGER_NOT_MET, False),
    ],
)
def test_crop_verification_result_valid_non_verified_states(
    status: CropVerificationStatus,
    winds_flag: bool | None,
) -> None:
    result = CropVerificationResult(
        is_crop_verified=False,
        survey_status=status,
        verification_confidence=_PENDING_CONFIDENCE,
        verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS
        if winds_flag is not None
        else CropVerificationSource.AGRISTACK_DCS,
        land_record_id="DCS-PLOT-202",
        crop_code_or_name="Wheat",
        season="RABI-2026",
        winds_weather_trigger_met=winds_flag,
    )
    assert result.is_crop_verified is False
    assert result.survey_status == status


def test_crop_verification_result_rejects_inconsistent_status_flags() -> None:
    with pytest.raises(ValidationError, match="is_crop_verified must be True"):
        CropVerificationResult(
            is_crop_verified=False,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_HIGH_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS,
            land_record_id="LAND-101",
            crop_code_or_name="Wheat",
            season="RABI-2026",
        )

    with pytest.raises(
        ValidationError, match="survey_status cannot be VERIFIED when winds_weather_trigger_met"
    ):
        CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_HIGH_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
            land_record_id="LAND-101",
            crop_code_or_name="Wheat",
            season="RABI-2026",
            winds_weather_trigger_met=False,
        )

    with pytest.raises(ValidationError, match="is_crop_verified must be False"):
        CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.PENDING_SURVEY,
            verification_confidence=_PENDING_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS,
            land_record_id="LAND-101",
            crop_code_or_name="Wheat",
            season="RABI-2026",
        )

    with pytest.raises(ValidationError, match="winds_weather_trigger_met must be False"):
        CropVerificationResult(
            is_crop_verified=False,
            survey_status=CropVerificationStatus.WEATHER_TRIGGER_NOT_MET,
            verification_confidence=1.0,
            verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
            land_record_id="LAND-101",
            crop_code_or_name="Wheat",
            season="RABI-2026",
            winds_weather_trigger_met=None,
        )


def test_crop_verification_result_rejects_blank_identifiers_and_raw_pii() -> None:
    with pytest.raises(ValidationError, match="String should have at least 1 character"):
        CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_HIGH_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS,
            land_record_id="   ",
            crop_code_or_name="Wheat",
            season="RABI-2026",
        )

    with pytest.raises(ValidationError, match="String should have at least 1 character"):
        CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_HIGH_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS,
            land_record_id="LAND-101",
            crop_code_or_name="   ",
            season="RABI-2026",
        )

    # Zero-Trust invariant: raw 12-digit Aadhaar UID or 10-digit Indian phone numbers rejected
    with pytest.raises(ValidationError, match="Zero-Trust violation"):
        CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_HIGH_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS,
            land_record_id="LAND-101",
            crop_code_or_name="Wheat",
            season="RABI-2026",
            dcs_farmer_season_summary_id="FSS-2345-6789-0123",
        )

    with pytest.raises(ValidationError, match="Zero-Trust violation"):
        CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_HIGH_CONFIDENCE,
            verification_source=CropVerificationSource.AGRISTACK_DCS,
            land_record_id="PLOT-9876543210",
            crop_code_or_name="Wheat",
            season="RABI-2026",
        )
