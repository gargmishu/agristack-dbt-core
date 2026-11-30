"""Caseworker incident review staging payload schema.

See: decisions/step2.0_canonical_domain_schemas.md
See: decisions/step2.3_governance_flows_and_state_transitions.md
"""

from typing import Self

from pydantic import Field

from src.data_models.caseworker.citizen_clarification_payload import CitizenClarificationPayload
from src.data_models.common import (
    ApplicationIntent,
    ClaimId,
    DomainEntities,
    EscalationCaseId,
    EscalationReasonCode,
    ExtractionPayloadId,
    HmacCitizenToken,
    PositiveSdrfAmountInr,
    SessionId,
    StrictBaseModel,
    UnprocessedInputContent,
    UtcTimestamp,
    VerifiedLandAreaHectares,
)

__all__ = [
    "CaseworkerCaseReviewPayload",
    "OfficerParcelEvidence",
    "PresentedOfficerCasePayload",
]


class CaseworkerCaseReviewPayload(StrictBaseModel):
    """Data model representing a staged case review ticket for caseworker review.

    Carries full incident context to the District Agricultural Officer Review Ledger
    when automated processing triggers a human-in-the-loop escalation gate (e.g. low AI
    confidence [60%-94%], cadastral record mismatches, or extraction failure).

    Key Invariants:
    - `tokenized_citizen_id` must be a valid 64-character hexadecimal SHA-256 HMAC token to
      guarantee cleartext PII (MSISDN/Aadhaar) never enters caseworker queues.
    - Fallback Context: `extracted_entities` defaults to `{}` so unparseable or failed AI
      extractions can still be staged and reviewed via `unprocessed_input_content`.
    - `escalation_case_id` must match the format `SPP-CASE-YYYY-C<8hex>_<8hex>` (or legacy
      numeric `SPP-CASE-YYYY-XXXXXX`).

    See: decisions/step2.0_canonical_domain_schemas.md#441-case-review-payload
    See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 4.4)
    See: decisions/step0.3_zero_trust_tokenization.md
    """

    escalation_case_id: EscalationCaseId
    session_id: SessionId
    payload_id: ExtractionPayloadId
    tokenized_citizen_id: HmacCitizenToken
    application_intent: ApplicationIntent
    unprocessed_input_content: UnprocessedInputContent
    escalation_reason: EscalationReasonCode
    staged_at: UtcTimestamp = Field(
        ..., description="UTC timestamp when incident ticket was staged into review dashboard"
    )
    claim_id: ClaimId | None = Field(
        default=None,
        description=(
            "Immutable governance ledger claim_id associated with this escalated review ticket."
        ),
    )
    extracted_entities: DomainEntities = Field(
        default_factory=dict,
        description=(
            "Extracted domain parameters. May be empty ({}) if escalation was "
            "triggered by AI entity extraction failure or unparseable input."
        ),
    )
    clarification_history: list[CitizenClarificationPayload] = Field(
        default_factory=list,
        description=(
            "Chronological log of citizen clarifications submitted in response to "
            "caseworker REQUEST_MORE_INFO inquiries."
        ),
    )


class OfficerParcelEvidence(StrictBaseModel):
    """Non-PII cadastral parcel evidence and statutory SDRF estimate for officer HITL review."""

    verified_village: str | None = Field(
        default=None,
        description="Authoritative revenue village and taluka label, if resolved",
    )
    verified_land_area_ha: VerifiedLandAreaHectares | None = Field(
        default=None,
        description="Authoritative bounded cadastral parcel area in hectares, if available",
    )
    estimated_sdrf_amount_inr: PositiveSdrfAmountInr | None = Field(
        default=None,
        description="Statutory bounded SDRF relief estimate in INR without flat defaults",
    )


class PresentedOfficerCasePayload(CaseworkerCaseReviewPayload):
    """Typed officer-queue presentation payload adding Zero-PII cadastral evidence fields."""

    masked_farmer_id: str = Field(
        ...,
        min_length=1,
        max_length=32,
        description="Deterministic Zero-PII masked AgriStack Farmer ID suffix",
    )
    verified_village: str | None = Field(
        default=None,
        description="Authoritative revenue village and taluka label, if resolved",
    )
    verified_land_area_ha: VerifiedLandAreaHectares | None = Field(
        default=None,
        description="Authoritative bounded cadastral parcel area in hectares, if available",
    )
    estimated_sdrf_amount_inr: PositiveSdrfAmountInr | None = Field(
        default=None,
        description="Statutory bounded SDRF relief estimate in INR without flat defaults",
    )
    review_reason_label: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Plain-language review badge displayed in the officer HITL queue",
    )

    @classmethod
    def from_staged_case(
        cls,
        case_item: CaseworkerCaseReviewPayload,
        *,
        masked_farmer_id: str,
        parcel_evidence: OfficerParcelEvidence,
        review_reason_label: str,
    ) -> Self:
        """Builds a strictly validated presented payload forwarding all base ticket fields."""
        return cls.model_validate(
            {
                **case_item.model_dump(),
                "clarification_history": list(case_item.clarification_history),
                "masked_farmer_id": masked_farmer_id,
                **parcel_evidence.model_dump(),
                "review_reason_label": review_reason_label,
            }
        )
