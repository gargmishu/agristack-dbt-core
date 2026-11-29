"""Unit tests for LandVerificationResult schema invariants."""

import pytest
from pydantic import ValidationError

from src.data_models.common import (
    MAX_LAND_AREA_HECTARES,
    MAX_SDRF_APPROVAL_AMOUNT_INR,
    MAX_SDRF_RATE_PER_HA_INR,
)
from src.data_models.governance import LandVerificationResult


def test_land_verification_result_valid_entitled_parcel() -> None:
    """Verifies valid entitled land parcel captures jurisdiction, area, and SDRF amount."""
    result = LandVerificationResult(
        is_entitled=True,
        owner_verified=True,
        land_record_id="104/2",
        citizen_survey_number="104/2",
        district="Sangrur",
        taluka="Sunam",
        village="Chhajli",
        land_area_hectares=1.4,
        sdrf_relief_amount_inr=23800.0,
        sdrf_rate_per_ha_inr=17000.0,
    )

    assert result.is_entitled is True
    assert result.owner_verified is True
    assert result.taluka == "Sunam"
    assert result.failure_reason is None


def test_land_verification_result_rejects_extra_fields_and_non_positive_area() -> None:
    """Verifies StrictBaseModel immutability, extra=forbid, and positive numeric bounds."""
    with pytest.raises(ValidationError):
        LandVerificationResult(
            is_entitled=False,
            owner_verified=False,
            land_record_id="104/2",
            land_area_hectares=0.0,
        )

    with pytest.raises(ValidationError):
        LandVerificationResult(
            is_entitled=False,
            owner_verified=False,
            land_record_id="104/2",
            unexpected_key="forbidden",  # type: ignore[call-arg]
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    [
        ("land_area_hectares", float("inf")),
        ("land_area_hectares", float("nan")),
        ("land_area_hectares", MAX_LAND_AREA_HECTARES + 1.0),
        ("sdrf_relief_amount_inr", float("inf")),
        ("sdrf_relief_amount_inr", float("-inf")),
        ("sdrf_relief_amount_inr", MAX_SDRF_APPROVAL_AMOUNT_INR + 1.0),
        ("sdrf_rate_per_ha_inr", float("nan")),
        ("sdrf_rate_per_ha_inr", MAX_SDRF_RATE_PER_HA_INR + 1.0),
    ],
)
def test_land_verification_result_rejects_non_finite_and_over_cap_values(
    field_name: str,
    invalid_value: float,
) -> None:
    """Verifies land area, SDRF amount, and rate enforce finite statutory ceilings."""
    payload_fields: dict[str, object] = {
        "is_entitled": True,
        "owner_verified": True,
        "land_record_id": "104/2",
        field_name: invalid_value,
    }

    with pytest.raises(ValidationError):
        LandVerificationResult(**payload_fields)  # type: ignore[arg-type]
