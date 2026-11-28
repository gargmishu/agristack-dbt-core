"""Layer 4 Governance Engine: Claim Adjudicator (Gate 3 Decision Matrix).

Evaluates citizen claims against AI confidence thresholds, sovereign identity records,
cadastral landholdings, and anti-double-dipping ledgers to assign authoritative
governance determinations (AUTO_APPROVE, AUTO_REJECT, or ROUTE_FOR_MANUAL_REVIEW).

See: decisions/step3.3_layer4_orchestrator_brain.md (Section 4: Gate 3 Matrix)
See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 3.1 & 4.1)
See: decisions/step2.0_canonical_domain_schemas.md (Section 4.3)
See: roadmap.md (Phase 3 Step 3.3 Layer 4 Governance Router)
"""

import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from src.data_models.common import (
    ApplicationIntent,
    CropVerificationSource,
    CropVerificationStatus,
    DisbursementStatus,
    DomainEntityKey,
    EligibilityStatus,
    GovernanceAction,
    RejectionReasonCode,
)
from src.data_models.governance import (
    ClaimEvaluationPayload,
    CropVerificationResult,
    ExtractedEntityPayload,
    GovernanceOutcomePayload,
)
from src.services.dpi import (
    BeneficiaryRegistryService,
    CropVerificationService,
    IdentityVerificationService,
    LandRegistryService,
    SchemePolicyService,
    create_beneficiary_registry_service,
    create_crop_verification_service,
    create_identity_verification_service,
    create_land_registry_service,
    create_scheme_policy_service,
)

logger = logging.getLogger(__name__)

__all__ = ["ClaimAdjudicator"]

_AUTO_APPROVE_CONFIDENCE_THRESHOLD: Final[float] = 0.85


@dataclass(frozen=True)
class _RegistryEntitlementOutcome:
    """Internal result aggregating Gate-2/Gate-3 sovereign registry verification checks."""

    rejection_reason: RejectionReasonCode | None = None
    requires_officer_escalation: bool = False
    crop_result: CropVerificationResult | None = None


class ClaimAdjudicator:
    """Evaluates governance decision matrix based on confidence and registry eligibility.

    Coordinates eligibility verification across sovereign identity, cadastral land,
    AgriStack Digital Crop Survey (DCS via UFSI) and WINDS/IMD weather triggers, scheme
    policy, and beneficiary registry clients, generating authoritative
    `GovernanceOutcomePayload` determinations.

    Decision Rules:
    - Auto-Approval (`AUTO_APPROVE`): High confidence (>= 0.85 for both AI intake extraction
      and AgriStack DCS crop verification), verified identity, eligible cadastral land parcel,
      verified seasonal DCS crop cultivation, active scheme policy coverage, verified
      beneficiary registry enrollment, and no prior claim in the active season.
    - Escalation (`ROUTE_FOR_MANUAL_REVIEW`): Low/moderate AI or crop-survey confidence
      (< 0.85), pending or disputed DCS crop survey (`PENDING_SURVEY` / `DISPUTED`),
      missing mandatory entities, appeals, or adversarial prompt injection attempts.
    - Rejection (`AUTO_REJECT`): Duplicate active-season claim, unverified identity token,
      cadastral land record mismatch, explicit DCS crop mismatch, unmet block weather
      calamity trigger, or scheme/beneficiary policy exclusion.

    See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 3.1 & 4.1)
    """

    def __init__(
        self,
        identity_service: IdentityVerificationService | None = None,
        land_service: LandRegistryService | None = None,
        crop_service: CropVerificationService | None = None,
        scheme_policy_service: SchemePolicyService | None = None,
        beneficiary_service: BeneficiaryRegistryService | None = None,
    ) -> None:
        """Initializes the claim adjudicator with required sovereign registry services.

        Args:
            identity_service: Identity verification client (defaults to standard factory).
            land_service: Cadastral land ownership registry client (defaults to standard factory).
            crop_service: Sovereign AgriStack DCS (UFSI) crop verification client (defaults to
                standard factory).
            scheme_policy_service: Scheme policy metadata client (defaults to standard factory).
            beneficiary_service: Beneficiary enrollment client (defaults to standard factory).
        """
        self._identity_service = identity_service or create_identity_verification_service()
        self._land_service = land_service or create_land_registry_service()
        self._crop_service = crop_service or create_crop_verification_service()
        self._scheme_policy_service = scheme_policy_service or create_scheme_policy_service()
        self._beneficiary_service = beneficiary_service or create_beneficiary_registry_service()

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def evaluate_claim(
        self,
        payload: ClaimEvaluationPayload,
    ) -> GovernanceOutcomePayload:
        """Evaluates extracted entities and citizen credentials against Gate 3 rules matrix.

        Args:
            payload: Validated ClaimEvaluationPayload instance.

        Returns:
            Fully validated GovernanceOutcomePayload representing the adjudication outcome.
        """
        ledger = payload.approved_payouts_ledger or set()
        case_ticket_suffix = f"{secrets.randbelow(900000) + 100000:06d}"
        evaluated_at = datetime.now(UTC)
        extracted_payload = payload.extracted_payload

        # 1. Security Check: Adversarial Prompt Injection Zeroing Invariant
        if extracted_payload.is_adversarial_attempt or extracted_payload.ai_confidence_score == 0.0:
            logger.warning(
                "Adversarial attempt or zero-confidence claim flagged for session=%s; "
                "routing to caseworker review",
                payload.session_id,
            )
            return GovernanceOutcomePayload(
                session_id=payload.session_id,
                payload_id=payload.payload_id,
                ai_confidence_score=0.0,
                eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
                governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
                escalation_case_id=f"SPP-CASE-2026-{case_ticket_suffix}",
                evaluated_at=evaluated_at,
            )

        # 1b. Appeal & Grievance Escalation: Always stage for District Agricultural Officer review
        if extracted_payload.application_intent in (
            ApplicationIntent.SUBMIT_APPEAL,
            ApplicationIntent.GRIEVANCE_REDIRECTION,
        ):
            logger.info(
                "Citizen appeal or grievance submitted for session=%s; staging officer review",
                payload.session_id,
            )
            return GovernanceOutcomePayload(
                session_id=payload.session_id,
                payload_id=payload.payload_id,
                ai_confidence_score=extracted_payload.ai_confidence_score,
                eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
                governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
                escalation_case_id=f"SPP-CASE-2026-{case_ticket_suffix}",
                evaluated_at=evaluated_at,
            )

        # 2. Anti-Double-Dipping Ledger Invariant
        if (payload.tokenized_citizen_id, payload.active_season) in ledger:
            logger.warning(
                "Duplicate active claim detected for citizen=%s season=%s; rejecting",
                payload.tokenized_citizen_id[:16],
                payload.active_season,
            )
            return GovernanceOutcomePayload(
                session_id=payload.session_id,
                payload_id=payload.payload_id,
                ai_confidence_score=extracted_payload.ai_confidence_score,
                eligibility_status=EligibilityStatus.INELIGIBLE,
                governance_action=GovernanceAction.AUTO_REJECT,
                rejection_reason=RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON,
                evaluated_at=evaluated_at,
            )

        # 3-7. Identity, Cadastral Plot, AgriStack DCS Crop, Scheme Policy & Beneficiary Checks
        entitlement_outcome = await self._verify_registry_and_policy_entitlement(payload)
        crop_source: CropVerificationSource | None = (
            entitlement_outcome.crop_result.verification_source
            if entitlement_outcome.crop_result is not None
            else None
        )
        crop_status: CropVerificationStatus | None = (
            entitlement_outcome.crop_result.survey_status
            if entitlement_outcome.crop_result is not None
            else None
        )

        if entitlement_outcome.rejection_reason is not None:
            return GovernanceOutcomePayload(
                session_id=payload.session_id,
                payload_id=payload.payload_id,
                ai_confidence_score=extracted_payload.ai_confidence_score,
                eligibility_status=EligibilityStatus.INELIGIBLE,
                governance_action=GovernanceAction.AUTO_REJECT,
                rejection_reason=entitlement_outcome.rejection_reason,
                crop_verification_source=crop_source,
                crop_verification_status=crop_status,
                evaluated_at=evaluated_at,
            )

        # 8. Completeness & Threshold Gate: Mandatory Entities + Confidence (>= 0.85) + DCS Status
        if (
            not entitlement_outcome.requires_officer_escalation
            and not self._has_missing_mandatory_subsidy_entities(extracted_payload)
            and extracted_payload.ai_confidence_score >= _AUTO_APPROVE_CONFIDENCE_THRESHOLD
        ):
            logger.info(
                "Straight-through automated payout approved for session=%s score=%.2f source=%s",
                payload.session_id,
                extracted_payload.ai_confidence_score,
                crop_source,
            )
            return GovernanceOutcomePayload(
                session_id=payload.session_id,
                payload_id=payload.payload_id,
                ai_confidence_score=extracted_payload.ai_confidence_score,
                eligibility_status=EligibilityStatus.ELIGIBLE,
                governance_action=GovernanceAction.AUTO_APPROVE,
                disbursement_txn_id=f"TXN-2026-{case_ticket_suffix}",
                disbursement_status=DisbursementStatus.PENDING,
                crop_verification_source=crop_source,
                crop_verification_status=crop_status,
                evaluated_at=evaluated_at,
            )

        logger.info(
            "Incomplete, low-confidence, or pending/disputed DCS claim score=%.2f status=%s "
            "for session=%s; routing to caseworker",
            extracted_payload.ai_confidence_score,
            crop_status,
            payload.session_id,
        )
        return GovernanceOutcomePayload(
            session_id=payload.session_id,
            payload_id=payload.payload_id,
            ai_confidence_score=extracted_payload.ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
            escalation_case_id=f"SPP-CASE-2026-{case_ticket_suffix}",
            crop_verification_source=crop_source,
            crop_verification_status=crop_status,
            evaluated_at=evaluated_at,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @staticmethod
    def _has_missing_mandatory_subsidy_entities(
        extracted_payload: ExtractedEntityPayload,
    ) -> bool:
        """Returns True when an APPLY_SUBSIDY claim is missing district, crop, or survey_number."""
        if extracted_payload.application_intent != ApplicationIntent.APPLY_SUBSIDY:
            return False
        return any(
            mandatory_key not in extracted_payload.domain_entities
            or not str(extracted_payload.domain_entities[mandatory_key]).strip()
            for mandatory_key in (
                DomainEntityKey.DISTRICT,
                DomainEntityKey.CROP_NAME,
                DomainEntityKey.SURVEY_NUMBER,
            )
        )

    async def _verify_registry_and_policy_entitlement(
        self,
        payload: ClaimEvaluationPayload,
    ) -> _RegistryEntitlementOutcome:
        """Executes sequential identity, land, AgriStack DCS, policy, and beneficiary checks."""
        extracted_payload = payload.extracted_payload

        # 3. Sovereign Identity Registry Verification (with optional selective-disclosure VC proof)
        is_identity_verified = (
            await self._identity_service.verify_identity_token(
                payload.tokenized_citizen_id,
                vc_proof=payload.identity_vc_proof,
            )
            if payload.identity_vc_proof is not None
            else await self._identity_service.verify_identity_token(payload.tokenized_citizen_id)
        )
        if not is_identity_verified:
            logger.warning(
                "Unverified identity token for session=%s; rejecting",
                payload.session_id,
            )
            return _RegistryEntitlementOutcome(
                rejection_reason=RejectionReasonCode.IDENTITY_NOT_VERIFIED
            )

        if self._has_missing_mandatory_subsidy_entities(extracted_payload):
            logger.info(
                "Skipping cadastral/DCS lookup for incomplete subsidy claim session=%s; "
                "escalating for officer record lookup",
                payload.session_id,
            )
            return _RegistryEntitlementOutcome(requires_officer_escalation=True)

        # 4. Cadastral Plot Ownership Verification (with optional selective-disclosure VC proof)
        survey_number = str(
            extracted_payload.domain_entities.get(DomainEntityKey.SURVEY_NUMBER, "LAND-REC-1002")
        )
        raw_district = extracted_payload.domain_entities.get(DomainEntityKey.DISTRICT)
        claimed_district = str(raw_district).strip() if raw_district is not None else None
        is_land_verified = (
            await self._land_service.verify_land_record(
                payload.tokenized_citizen_id,
                survey_number,
                district=claimed_district or None,
                vc_proof=payload.land_vc_proof,
            )
            if payload.land_vc_proof is not None
            else await self._land_service.verify_land_record(
                payload.tokenized_citizen_id,
                survey_number,
                district=claimed_district or None,
            )
        )
        if not is_land_verified:
            logger.warning(
                "Cadastral land record mismatch for survey=%s citizen=%s; rejecting",
                survey_number,
                payload.tokenized_citizen_id[:16],
            )
            return _RegistryEntitlementOutcome(
                rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND
            )

        # 5. Sovereign AgriStack Digital Crop Survey (DCS via UFSI) & Optional WINDS Weather Check
        crop_name = str(extracted_payload.domain_entities.get(DomainEntityKey.CROP_NAME, "Wheat"))
        raw_taluka = extracted_payload.domain_entities.get(DomainEntityKey.TALUKA)
        block_lgd_code = str(raw_taluka).strip() if raw_taluka is not None else None
        crop_result = await self._crop_service.verify_crop_cultivation(
            payload.tokenized_citizen_id,
            survey_number,
            crop_name,
            payload.active_season,
            block_lgd_code or None,
        )
        crop_rejection = self._resolve_crop_rejection_reason(
            crop_result=crop_result,
            block_lgd_code=block_lgd_code,
        )
        if crop_rejection is not None:
            return _RegistryEntitlementOutcome(
                rejection_reason=crop_rejection,
                crop_result=crop_result,
            )

        crop_requires_escalation = (
            crop_result.survey_status.requires_human_escalation
            or crop_result.verification_confidence < _AUTO_APPROVE_CONFIDENCE_THRESHOLD
        )

        # 6-7. Scheme Policy Coverage & Beneficiary Enrollment Verification
        policy_rejection = await self._verify_scheme_and_beneficiary_policy(
            payload=payload,
            crop_name=crop_name,
        )
        if policy_rejection is not None:
            return _RegistryEntitlementOutcome(
                rejection_reason=policy_rejection,
                crop_result=crop_result,
            )

        return _RegistryEntitlementOutcome(
            rejection_reason=None,
            requires_officer_escalation=crop_requires_escalation,
            crop_result=crop_result,
        )

    @staticmethod
    def _resolve_crop_rejection_reason(
        *,
        crop_result: CropVerificationResult,
        block_lgd_code: str | None,
    ) -> RejectionReasonCode | None:
        """Maps explicit Gate-2 crop/weather mismatches to deterministic RejectionReasonCodes."""
        if crop_result.survey_status == CropVerificationStatus.CROP_MISMATCH:
            logger.warning(
                "AgriStack DCS crop mismatch for crop=%s survey=%s season=%s source=%s; rejecting",
                crop_result.crop_code_or_name,
                crop_result.land_record_id,
                crop_result.season,
                crop_result.verification_source,
            )
            return RejectionReasonCode.INELIGIBLE_CROP_TYPE
        if crop_result.survey_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET:
            logger.warning(
                "WINDS/IMD weather calamity trigger unmet for block=%s season=%s; rejecting",
                block_lgd_code,
                crop_result.season,
            )
            return RejectionReasonCode.POLICY_EXCLUSION
        return None

    async def _verify_scheme_and_beneficiary_policy(
        self,
        *,
        payload: ClaimEvaluationPayload,
        crop_name: str,
    ) -> RejectionReasonCode | None:
        """Verifies Data DHARA scheme policy coverage and OpenSPP beneficiary enrollment."""
        extracted_payload = payload.extracted_payload
        district = str(extracted_payload.domain_entities.get(DomainEntityKey.DISTRICT, "Karnal"))
        is_policy_covered = await self._scheme_policy_service.verify_scheme_policy_coverage(
            district,
            crop_name,
            payload.active_season,
        )
        if not is_policy_covered:
            logger.warning(
                "Scheme policy exclusion for district=%s crop=%s season=%s; rejecting",
                district,
                crop_name,
                payload.active_season,
            )
            return RejectionReasonCode.POLICY_EXCLUSION

        scheme_id = str(
            extracted_payload.domain_entities.get(
                DomainEntityKey.SUBSIDY_SCHEME_ID, payload.active_season
            )
        )
        is_beneficiary_eligible = await self._beneficiary_service.query_beneficiary_eligibility(
            payload.tokenized_citizen_id,
            scheme_id,
        )
        if not is_beneficiary_eligible:
            logger.warning(
                "Beneficiary registry exclusion for citizen=%s scheme=%s; rejecting",
                payload.tokenized_citizen_id[:16],
                scheme_id,
            )
            return RejectionReasonCode.POLICY_EXCLUSION

        return None
