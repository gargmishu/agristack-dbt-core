"""Officer Queue Presenter for District Caseworker HITL Review UI.

Hydrates non-PII parcel evidence, statutory SDRF payout estimates (without fabricating flat
payouts or ignoring persisted non-irrigated rates), masked Farmer IDs, and plain-language review
reason badges for staged escalation tickets while keeping Layer 3 `PublicAgentHttpServer` focused
on HTTP transport concerns.

See: decisions/step2.3_governance_flows_and_state_transitions.md
See: decisions/step3.4_layer3_intake_gateway_and_connectors.md
"""

from __future__ import annotations

from typing import Final

from src.data_models.caseworker import (
    CaseworkerCaseReviewPayload,
    OfficerParcelEvidence,
    PresentedOfficerCasePayload,
)
from src.data_models.common import (
    ApplicationIntent,
    CropVerificationStatus,
    DomainEntityKey,
    EscalationReasonCode,
)
from src.domain.taxonomy import (
    EscalationReasonHint,
    clean_optional_text,
    coerce_bounded_land_area_ha,
    format_masked_farmer_id,
    resolve_statutory_sdrf_amount_inr,
)
from src.services.dpi import FakeSovereignRegistryStore
from src.services.persistence import LedgerPersistenceService

__all__ = ["OfficerCasePresenter"]

_OFFICER_REVIEW_REASON_LABELS: Final[dict[EscalationReasonCode, str]] = {
    EscalationReasonCode.POLICY_REVIEW_REQUIRED: "Officer Verification Required",
    EscalationReasonCode.MISSING_MANDATORY_ENTITIES: "Missing Land/Crop Details",
    EscalationReasonCode.LOW_AI_CONFIDENCE: "Low Extraction Confidence",
    EscalationReasonCode.ADVERSARIAL_ATTEMPT_FLAGGED: "Security Firewall Review",
}


class OfficerCasePresenter:
    """Enriches staged officer-queue review tickets with citizen-scoped cadastral evidence."""

    def __init__(
        self,
        *,
        ledger_persistence_service: LedgerPersistenceService,
        fake_registry_store: FakeSovereignRegistryStore | None = None,
    ) -> None:
        """Initializes presenter with ledger persistence and optional offline registry store."""
        self._ledger_persistence_service = ledger_persistence_service
        self._fake_registry_store = fake_registry_store

    def present_staged_case(
        self,
        case_item: CaseworkerCaseReviewPayload,
    ) -> PresentedOfficerCasePayload:
        """Constructs a strictly typed officer-queue payload with Zero-PII parcel evidence."""
        linked_claim = self._ledger_persistence_service.fetch_claim_for_ticket(
            claim_id=case_item.claim_id,
            session_id=str(case_item.session_id),
            tokenized_identity_hash=case_item.tokenized_citizen_id,
        )
        raw_metadata = linked_claim.get("governance_metadata") if linked_claim else None
        metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
        escalation_hint = EscalationReasonHint.coerce(metadata.get("escalation_reason_hint"))
        crop_status = CropVerificationStatus.coerce(metadata.get("crop_verification_status"))

        parcel_evidence = self._resolve_parcel_evidence(
            case_item=case_item,
            metadata=metadata,
            escalation_hint=escalation_hint,
        )
        review_reason_label = self._resolve_review_reason_label(
            case_item=case_item,
            escalation_hint=escalation_hint,
            crop_status=crop_status,
        )
        return PresentedOfficerCasePayload.from_staged_case(
            case_item,
            masked_farmer_id=format_masked_farmer_id(case_item.tokenized_citizen_id),
            parcel_evidence=parcel_evidence,
            review_reason_label=review_reason_label,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _resolve_parcel_evidence(
        self,
        *,
        case_item: CaseworkerCaseReviewPayload,
        metadata: dict[str, object],
        escalation_hint: EscalationReasonHint | None,
    ) -> OfficerParcelEvidence:
        """Resolves village, bounded area (ha), and statutory SDRF without fabricating payouts."""
        verified_village = clean_optional_text(metadata.get("verified_village"))
        raw_land_area = metadata.get("verified_land_area_ha")
        verified_land_area_ha = coerce_bounded_land_area_ha(raw_land_area)
        if (
            escalation_hint == EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS
            or metadata.get("sdrf_payout_basis_unavailable") is True
        ):
            return OfficerParcelEvidence(
                verified_village=verified_village,
                verified_land_area_ha=verified_land_area_ha,
                estimated_sdrf_amount_inr=None,
            )

        raw_explicit_sdrf = metadata.get("verified_sdrf_amount_inr")
        raw_persisted_rate = metadata.get("verified_sdrf_rate_per_ha_inr")
        has_persisted_basis = (
            raw_land_area is not None
            or raw_explicit_sdrf is not None
            or raw_persisted_rate is not None
        )
        if verified_village is None and not has_persisted_basis:
            return self._lookup_authorized_fallback_parcel(case_item)
        # Fail closed without offline registry fallback whenever persisted parcel/SDRF basis keys
        # exist, passing raw_land_area unmasked so corrupted area rejects explicit amounts too.
        estimated_sdrf_amount_inr = resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=raw_explicit_sdrf,
            land_area_hectares=raw_land_area,
            rate_per_hectare_inr=raw_persisted_rate,
        )
        return OfficerParcelEvidence(
            verified_village=verified_village,
            verified_land_area_ha=verified_land_area_ha,
            estimated_sdrf_amount_inr=estimated_sdrf_amount_inr,
        )

    def _lookup_authorized_fallback_parcel(
        self,
        case_item: CaseworkerCaseReviewPayload,
    ) -> OfficerParcelEvidence:
        """Hydrates offline parcel evidence via citizen- and district-authorized store lookup."""
        raw_survey = clean_optional_text(
            case_item.extracted_entities.get(DomainEntityKey.SURVEY_NUMBER)
        )
        if self._fake_registry_store is None or raw_survey is None:
            return OfficerParcelEvidence()
        ticket_district = clean_optional_text(
            case_item.extracted_entities.get(DomainEntityKey.DISTRICT)
        )
        entitled_parcel = self._fake_registry_store.lookup_entitled_parcel_for_citizen(
            raw_survey,
            tokenized_citizen_id=case_item.tokenized_citizen_id,
            district=ticket_district,
        )
        if entitled_parcel is None:
            return OfficerParcelEvidence()
        bounded_area_ha = coerce_bounded_land_area_ha(entitled_parcel.land_area_hectares)
        fallback_sdrf = resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=entitled_parcel.sdrf_relief_amount_inr,
            land_area_hectares=entitled_parcel.land_area_hectares,
            rate_per_hectare_inr=entitled_parcel.sdrf_rate_per_ha_inr,
        )
        return OfficerParcelEvidence(
            verified_village=f"{entitled_parcel.village} ({entitled_parcel.taluka})",
            verified_land_area_ha=bounded_area_ha,
            estimated_sdrf_amount_inr=fallback_sdrf,
        )

    @staticmethod
    def _resolve_review_reason_label(
        *,
        case_item: CaseworkerCaseReviewPayload,
        escalation_hint: EscalationReasonHint | None,
        crop_status: CropVerificationStatus | None,
    ) -> str:
        """Resolves human-readable officer queue review badge from escalation and DCS state."""
        if (
            escalation_hint == EscalationReasonHint.DCS_PENDING
            or crop_status == CropVerificationStatus.PENDING_SURVEY
        ):
            return "Digital Crop Survey Pending"
        if (
            escalation_hint == EscalationReasonHint.DCS_DISPUTED
            or crop_status == CropVerificationStatus.DISPUTED
        ):
            return "Digital Crop Survey Disputed"
        if escalation_hint == EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS:
            return "Missing Statutory SDRF Payout Basis"
        if case_item.application_intent == ApplicationIntent.SUBMIT_APPEAL:
            return "Citizen Grievance Appeal"
        return _OFFICER_REVIEW_REASON_LABELS.get(
            case_item.escalation_reason,
            str(case_item.escalation_reason).replace("_", " ").title(),
        )
