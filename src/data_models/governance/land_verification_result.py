"""Gate-2 Cadastral Land Verification Result payload schema.

Represents a structured, zero-PII verification outcome from sovereign AgriStack Cadastral
Land Records, including owner-binding verification, revenue jurisdiction (`taluka`/`village`),
parcel area, and statutory MHA SDRF relief calculation parameters.

See: decisions/step2.0_canonical_domain_schemas.md (Section 4.3)
See: decisions/step3.1_foundational_mock_boundaries.md
See: decisions/step4.3_three_gate_governance_and_conversational_loops.md
"""

from pydantic import Field

from src.data_models.common import StrictBaseModel

__all__ = ["LandVerificationResult"]


class LandVerificationResult(StrictBaseModel):
    """Validated, immutable, zero-PII outcome from cadastral land registry verification."""

    is_entitled: bool = Field(
        ...,
        description="True when parcel exists, matches district, is entitled, and owner matches",
    )
    owner_verified: bool = Field(
        ...,
        description="True when caller identity token matches the registered parcel owner",
    )
    land_record_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Requested survey/Khasra or cadastral parcel identifier",
    )
    citizen_survey_number: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Human-readable citizen Khasra/Survey number (e.g. '104/2')",
    )
    district: str | None = Field(
        default=None,
        max_length=128,
        description="Verified revenue district name",
    )
    taluka: str | None = Field(
        default=None,
        max_length=128,
        description="Verified revenue tehsil / taluka / LGD block for WINDS calamity lookups",
    )
    village: str | None = Field(
        default=None,
        max_length=128,
        description="Verified revenue village name",
    )
    land_area_hectares: float | None = Field(
        default=None,
        gt=0.0,
        description="Verified cultivable parcel area in hectares",
    )
    sdrf_relief_amount_inr: float | None = Field(
        default=None,
        gt=0.0,
        description="Computed statutory MHA SDRF relief amount in INR for the parcel",
    )
    sdrf_rate_per_ha_inr: float | None = Field(
        default=None,
        gt=0.0,
        description="Applicable statutory MHA SDRF rate per hectare in INR",
    )
    failure_reason: str | None = Field(
        default=None,
        max_length=256,
        description="Non-PII diagnostic failure code when is_entitled is False",
    )
