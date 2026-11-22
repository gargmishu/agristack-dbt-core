"""Layer 4 Governance Engine: Claim Orchestrator & Policy Execution Pipeline.

Coordinates citizen claim governance across mandatory completeness validation,
multi-turn conversational reprompts, deterministic policy adjudication, and
post-decision payment/caseworker execution.

See: decisions/step3.3_layer4_orchestrator_brain.md
See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 2.1)
"""

import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from src.data_models.caseworker import CaseworkerCaseReviewPayload
from src.data_models.common import (
    ApplicationIntent,
    CropSeason,
    DisbursementStatus,
    DomainEntities,
    DomainEntityKey,
    EligibilityStatus,
    EscalationReasonCode,
    GovernanceAction,
    RejectionReasonCode,
    SessionId,
)
from src.data_models.disbursement import DisbursementCallbackPayload
from src.data_models.governance import (
    ClaimEvaluationPayload,
    ExtractedEntityPayload,
    GovernanceOutcomePayload,
)
from src.data_models.public_agent import PublicAgentStandardizedIntakePayload
from src.orchestrator.case_management_service import CaseManagementService
from src.orchestrator.claim_adjudicator import ClaimAdjudicator
from src.services.dpi import PaymentRailService, create_payment_rail_service
from src.services.persistence import LedgerPersistenceService

logger = logging.getLogger(__name__)

__all__ = [
    "ClaimOrchestrator",
    "OrchestrationExecutionResult",
]

# Mandatory domain entities required for seasonal crop subsidy claim processing
_MANDATORY_SUBSIDY_ENTITIES: Final[tuple[DomainEntityKey, ...]] = (
    DomainEntityKey.DISTRICT,
    DomainEntityKey.CROP_NAME,
)
_MAX_REPROMPT_ATTEMPTS: Final[int] = 3
_MERGED_TURN_CONFIDENCE_FLOOR: Final[float] = 0.91


@dataclass(frozen=True)
class OrchestrationExecutionResult:
    """Execution outcome returned by the Claim Orchestrator.

    Encapsulates session progress, governance outcome, extracted parameters, and optional
    next steps.

    Attributes:
        governance_outcome: Governance adjudication verdict.
        extracted_entities: Extracted domain parameter dictionary.
        requires_reprompt: True if mandatory entity completeness failed and requires citizen
            clarification.
        reprompt_message: Clarification prompt message if reprompt is required.
        disbursement_callback: Payment clearing callback receipt if automated payout was
            initiated.
        caseworker_ticket_id: Escalation ticket ID (`SPP-CASE-YYYY-XXXXXX`) if staged for review.

    See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 2.1)
    """

    governance_outcome: GovernanceOutcomePayload
    extracted_entities: ExtractedEntityPayload
    requires_reprompt: bool = False
    reprompt_message: str | None = None
    disbursement_callback: DisbursementCallbackPayload | None = None
    caseworker_ticket_id: str | None = None

    @property
    def session_id(self) -> SessionId:
        """Primary session tracking identifier."""
        return self.governance_outcome.session_id

    @property
    def application_intent(self) -> ApplicationIntent:
        """Classified citizen intent driving workflow routing."""
        return self.extracted_entities.application_intent


class ClaimOrchestrator:
    """Claim orchestrator governing claim processing workflows across governance gates.

    Coordinates end-to-end processing across completeness validation, policy adjudication,
    and post-decision disbursement/caseworker staging:
    - Claim Completeness Validation (Gate 2): Validates mandatory domain entity completeness
      and manages multi-turn conversational re-prompt loops.
    - Governance Adjudication (Gate 3): Evaluates eligibility rules and routes to auto-payout,
      review, or rejection via the adjudication decision matrix.

    See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 2.1)
    """

    def __init__(
        self,
        claim_adjudicator: ClaimAdjudicator | None = None,
        case_management_service: CaseManagementService | None = None,
        payment_rail_service: PaymentRailService | None = None,
        ledger_persistence_service: LedgerPersistenceService | None = None,
    ) -> None:
        """Initializes the claim orchestrator with required governance and DPI dependencies."""
        self._claim_adjudicator = claim_adjudicator or ClaimAdjudicator()
        self._case_service = case_management_service or CaseManagementService()
        self._payment_rail = payment_rail_service or create_payment_rail_service()
        self._persistence = ledger_persistence_service

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoint
    # -------------------------------------------------------------------------

    async def execute_orchestration_cycle(
        self,
        intake: PublicAgentStandardizedIntakePayload,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int = 1,
        approved_payouts_ledger: set[tuple[str, str]] | None = None,
        active_season: CropSeason = "KHARIF-2026",
    ) -> OrchestrationExecutionResult:
        """Executes complete end-to-end orchestration pipeline across governance gates.

        Args:
            intake: Validated PublicAgentStandardizedIntakePayload from Layer 3.
            extracted_entities: Structured ExtractedEntityPayload from Layer 3 Entity Extractor.
            attempt_count: Current attempt count for multi-turn conversational loop.
            approved_payouts_ledger: Set of approved (citizen_token, season) claims.
            active_season: Active welfare scheme season identifier.

        Returns:
            OrchestrationExecutionResult with finalized governance action, tracking IDs,
            and payment/caseworker staging outcomes.
        """
        session_id = intake.session_id
        payload_id = f"ext-{uuid.uuid4().hex[:8]}"
        effective_entities = self._merge_prior_session_entities(
            session_id=str(session_id),
            extracted_entities=extracted_entities,
            attempt_count=attempt_count,
        )

        if not effective_entities.is_adversarial_attempt:
            if effective_entities.application_intent == ApplicationIntent.CHECK_STATUS:
                return self._handle_status_check_inquiry(
                    intake=intake,
                    payload_id=payload_id,
                    extracted_entities=effective_entities,
                    attempt_count=attempt_count,
                )
            if effective_entities.application_intent == ApplicationIntent.SCHEME_INQUIRY:
                inquiry_reprompt = self._build_reprompt_result(
                    session_id=session_id,
                    payload_id=payload_id,
                    extracted_entities=effective_entities,
                    missing_entities=[
                        DomainEntityKey.DISTRICT.value,
                        DomainEntityKey.CROP_NAME.value,
                    ],
                )
                self._persist_orchestration_turn(
                    intake=intake,
                    attempt_count=attempt_count,
                    orchestration_result=inquiry_reprompt,
                    active_season=active_season,
                )
                return inquiry_reprompt

        # Gate 2: Intake Completeness & Reprompt Validation
        missing_entities = self._check_claim_completeness(
            effective_entities, attempt_count=attempt_count
        )
        if missing_entities:
            reprompt_result = self._build_reprompt_result(
                session_id=session_id,
                payload_id=payload_id,
                extracted_entities=effective_entities,
                missing_entities=missing_entities,
            )
            self._persist_orchestration_turn(
                intake=intake,
                attempt_count=attempt_count,
                orchestration_result=reprompt_result,
                active_season=active_season,
            )
            return reprompt_result

        # Gate 3: Deterministic Policy Adjudication Matrix
        governance_outcome = await self._adjudicate_claim(
            intake=intake,
            payload_id=payload_id,
            extracted_entities=effective_entities,
            active_season=active_season,
            approved_payouts_ledger=approved_payouts_ledger,
        )

        # Post-Decision Processing: Payment Dispatch or Caseworker Staging
        disbursement_callback: DisbursementCallbackPayload | None = None
        staged_case_id: str | None = None
        if governance_outcome.governance_action.is_approval:
            disbursement_callback = await self._payment_rail.initiate_disbursement(
                governance_outcome
            )
        elif (
            governance_outcome.governance_action.is_review and governance_outcome.escalation_case_id
        ):
            staged_case_id = await self._stage_caseworker_ticket(
                intake=intake,
                payload_id=payload_id,
                extracted_entities=effective_entities,
                escalation_case_id=governance_outcome.escalation_case_id,
            )

        final_result = OrchestrationExecutionResult(
            governance_outcome=governance_outcome,
            extracted_entities=effective_entities,
            requires_reprompt=False,
            disbursement_callback=disbursement_callback,
            caseworker_ticket_id=staged_case_id,
        )
        self._persist_orchestration_turn(
            intake=intake,
            attempt_count=attempt_count,
            orchestration_result=final_result,
            active_season=active_season,
        )
        return final_result

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _merge_prior_session_entities(
        self,
        *,
        session_id: str,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
    ) -> ExtractedEntityPayload:
        """Merges prior turn entities from the same session during multi-turn conversations."""
        if (
            attempt_count <= 1
            or self._persistence is None
            or extracted_entities.is_adversarial_attempt
        ):
            return extracted_entities

        prior_entities = self._persistence.fetch_prior_session_entities(session_id)
        if not prior_entities:
            return extracted_entities

        merged_domain_entities: DomainEntities = dict(extracted_entities.domain_entities)
        prior_district = prior_entities.get(DomainEntityKey.DISTRICT.value)
        if (
            prior_district
            and not str(merged_domain_entities.get(DomainEntityKey.DISTRICT, "")).strip()
        ):
            merged_domain_entities[DomainEntityKey.DISTRICT] = prior_district

        prior_crop = prior_entities.get(DomainEntityKey.CROP_NAME.value)
        if (
            prior_crop
            and not str(merged_domain_entities.get(DomainEntityKey.CROP_NAME, "")).strip()
        ):
            merged_domain_entities[DomainEntityKey.CROP_NAME] = prior_crop

        if merged_domain_entities == extracted_entities.domain_entities:
            return extracted_entities

        resolved_intent = extracted_entities.application_intent
        if resolved_intent in (ApplicationIntent.UNKNOWN, ApplicationIntent.UPDATE_CROP_DETAILS):
            resolved_intent = ApplicationIntent.APPLY_SUBSIDY

        return ExtractedEntityPayload(
            application_intent=resolved_intent,
            ai_confidence_score=max(
                extracted_entities.ai_confidence_score,
                _MERGED_TURN_CONFIDENCE_FLOOR,
            ),
            domain_entities=merged_domain_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=extracted_entities.is_structured_menu_bypass,
        )

    def _handle_status_check_inquiry(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
    ) -> OrchestrationExecutionResult:
        """Resolves a read-only citizen claim status inquiry without mutating ledger claims."""
        latest_claim = (
            self._persistence.fetch_latest_citizen_claim(intake.tokenized_citizen_id)
            if self._persistence is not None
            else None
        )
        if latest_claim is None:
            missing_claim_result = self._build_reprompt_result(
                session_id=intake.session_id,
                payload_id=payload_id,
                extracted_entities=extracted_entities,
                missing_entities=[
                    DomainEntityKey.DISTRICT.value,
                    DomainEntityKey.CROP_NAME.value,
                ],
            )
            self._persist_read_only_turn(
                intake=intake,
                attempt_count=attempt_count,
                orchestration_result=missing_claim_result,
            )
            return missing_claim_result

        status_outcome = self._build_status_outcome_from_ledger_row(
            session_id=intake.session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
            latest_claim=latest_claim,
        )
        status_result = OrchestrationExecutionResult(
            governance_outcome=status_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=False,
            caseworker_ticket_id=status_outcome.escalation_case_id,
        )
        self._persist_read_only_turn(
            intake=intake,
            attempt_count=attempt_count,
            orchestration_result=status_result,
        )
        return status_result

    @classmethod
    def _build_status_outcome_from_ledger_row(
        cls,
        *,
        session_id: str,
        payload_id: str,
        ai_confidence_score: float,
        latest_claim: dict[str, object],
    ) -> GovernanceOutcomePayload:
        """Maps an existing governance ledger row into a read-only GovernanceOutcomePayload."""
        application_status = str(latest_claim.get("application_status", "")).upper()
        raw_metadata = latest_claim.get("governance_metadata")
        metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
        evaluated_timestamp = datetime.now(UTC)

        if application_status == "APPROVED":
            existing_txn_id = str(
                metadata.get("disbursement_txn_id")
                or f"TXN-2026-{secrets.randbelow(900000) + 100000:06d}"
            )
            disbursement_status = cls._coerce_disbursement_status(
                latest_claim.get("disbursement_status")
            )
            return GovernanceOutcomePayload(
                session_id=session_id,
                payload_id=payload_id,
                ai_confidence_score=ai_confidence_score,
                eligibility_status=EligibilityStatus.ELIGIBLE,
                governance_action=GovernanceAction.AUTO_APPROVE,
                disbursement_txn_id=existing_txn_id,
                disbursement_status=disbursement_status,
                evaluated_at=evaluated_timestamp,
            )

        if application_status == "REJECTED":
            rejection_reason = cls._coerce_rejection_reason(metadata.get("rejection_reason"))
            return GovernanceOutcomePayload(
                session_id=session_id,
                payload_id=payload_id,
                ai_confidence_score=ai_confidence_score,
                eligibility_status=EligibilityStatus.INELIGIBLE,
                governance_action=GovernanceAction.AUTO_REJECT,
                rejection_reason=rejection_reason,
                evaluated_at=evaluated_timestamp,
            )

        existing_case_id = str(
            metadata.get("escalation_case_id")
            or f"SPP-CASE-2026-{secrets.randbelow(900000) + 100000:06d}"
        )
        return GovernanceOutcomePayload(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
            escalation_case_id=existing_case_id,
            evaluated_at=evaluated_timestamp,
        )

    @staticmethod
    def _coerce_disbursement_status(raw_status: object) -> DisbursementStatus:
        """Coerces a stored ledger disbursement status string into DisbursementStatus."""
        if raw_status is not None:
            try:
                return DisbursementStatus(str(raw_status).strip().upper())
            except ValueError:
                return DisbursementStatus.PENDING
        return DisbursementStatus.PENDING

    @staticmethod
    def _coerce_rejection_reason(raw_reason: object) -> RejectionReasonCode:
        """Coerces a stored ledger rejection reason string into RejectionReasonCode."""
        if raw_reason is not None:
            try:
                return RejectionReasonCode(str(raw_reason).strip().upper())
            except ValueError:
                return RejectionReasonCode.OTHER
        return RejectionReasonCode.OTHER

    def _persist_read_only_turn(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        attempt_count: int,
        orchestration_result: OrchestrationExecutionResult,
    ) -> None:
        """Persists telemetry and extraction turn for read-only inquiries without claim mutation."""
        if self._persistence is None:
            return

        payload_id = orchestration_result.governance_outcome.payload_id
        extracted_entities = orchestration_result.extracted_entities
        is_reprompt = orchestration_result.requires_reprompt
        session_status = "PENDING" if is_reprompt else "COMPLETED"
        completed_timestamp = None if is_reprompt else datetime.now(UTC).isoformat()

        self._persistence.record_session_telemetry(
            session_id=str(intake.session_id),
            tokenized_phone_hash=intake.tokenized_citizen_id,
            ingress_channel=intake.channel_type.value.upper(),
            session_status=session_status,
            completed_at=completed_timestamp,
        )
        self._persistence.record_extraction_attempt(
            payload_id=payload_id,
            session_id=str(intake.session_id),
            attempt_id=attempt_count,
            raw_unstructured_text=intake.unprocessed_input_content,
            extraction_confidence=float(extracted_entities.ai_confidence_score),
            processing_state="STAGED" if is_reprompt else "COMMITTED",
        )

    def _check_claim_completeness(
        self,
        extracted: ExtractedEntityPayload,
        attempt_count: int = 1,
    ) -> list[str]:
        """Gate 2: Intake & Intent Validation Gate.

        Checks mandatory domain entities for subsidy claims and manages multi-turn
        conversational re-prompt loops (up to 3 attempts).

        Args:
            extracted: ExtractedEntityPayload output from Layer 3 Entity Extractor.
            attempt_count: Current citizen interaction attempt counter (1 to 3).

        Returns:
            List of missing mandatory entity field names requiring reprompt, or empty list if
            complete or maximum attempts reached.
        """
        if extracted.is_adversarial_attempt or extracted.is_structured_menu_bypass:
            return []

        if extracted.application_intent != ApplicationIntent.APPLY_SUBSIDY:
            return []

        missing_entities: list[str] = [
            key.value
            for key in _MANDATORY_SUBSIDY_ENTITIES
            if key not in extracted.domain_entities
            or not str(extracted.domain_entities[key]).strip()
        ]

        if missing_entities and attempt_count < _MAX_REPROMPT_ATTEMPTS:
            logger.info(
                "Gate 2: Missing mandatory entities=%s on attempt=%d; triggering re-prompt",
                missing_entities,
                attempt_count,
            )
            return missing_entities

        return []

    async def _adjudicate_claim(
        self,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        active_season: CropSeason,
        approved_payouts_ledger: set[tuple[str, str]] | None,
    ) -> GovernanceOutcomePayload:
        """Constructs context and invokes Gate 3 policy adjudication.

        Args:
            intake: Standardized intake payload containing session and citizen token.
            payload_id: Unique extraction payload identifier.
            extracted_entities: Extracted domain entities and AI confidence score.
            active_season: Active crop season for anti-duplicate claim evaluation.
            approved_payouts_ledger: Set of approved (citizen_token, season) tuples.

        Returns:
            GovernanceOutcomePayload containing the adjudication verdict.
        """
        effective_payouts_ledger: set[tuple[str, str]] = set(approved_payouts_ledger or set())
        if self._persistence is not None:
            effective_payouts_ledger.update(self._persistence.fetch_approved_payouts_ledger())

        claim_payload = ClaimEvaluationPayload(
            session_id=intake.session_id,
            payload_id=payload_id,
            tokenized_citizen_id=intake.tokenized_citizen_id,
            extracted_payload=extracted_entities,
            active_season=active_season,
            approved_payouts_ledger=effective_payouts_ledger,
        )
        return await self._claim_adjudicator.evaluate_claim(claim_payload)

    @staticmethod
    def _build_reprompt_result(
        session_id: str,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        missing_entities: list[str],
    ) -> OrchestrationExecutionResult:
        """Constructs reprompt governance outcome and execution result for incomplete claims.

        Args:
            session_id: Active session identifier.
            payload_id: Unique extraction payload identifier.
            extracted_entities: Partial extracted domain entities.
            missing_entities: List of missing mandatory entity field names.

        Returns:
            OrchestrationExecutionResult populated with reprompt instructions.
        """
        missing_fields_text = ", ".join(missing_entities)
        reprompt_message = (
            f"Kripya apne aavedan ke liye nimnlikhit jankari pradan karein: {missing_fields_text}"
        )
        reprompt_outcome = GovernanceOutcomePayload(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            escalation_case_id=f"SPP-CASE-2026-{secrets.randbelow(900000) + 100000:06d}",
            evaluated_at=datetime.now(UTC),
        )
        return OrchestrationExecutionResult(
            governance_outcome=reprompt_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=True,
            reprompt_message=reprompt_message,
        )

    async def _stage_caseworker_ticket(
        self,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        escalation_case_id: str,
    ) -> str:
        """Constructs and stages an escalation ticket in the case management service.

        Args:
            intake: Standardized intake payload with session and raw content.
            payload_id: Unique extraction payload identifier.
            extracted_entities: Extracted domain entities payload.
            escalation_case_id: Pre-generated escalation case identifier.

        Returns:
            The staged escalation case identifier string.
        """
        case_payload = CaseworkerCaseReviewPayload(
            escalation_case_id=escalation_case_id,
            session_id=intake.session_id,
            payload_id=payload_id,
            tokenized_citizen_id=intake.tokenized_citizen_id,
            application_intent=extracted_entities.application_intent,
            extracted_entities=extracted_entities.domain_entities,
            unprocessed_input_content=intake.unprocessed_input_content,
            escalation_reason=self._resolve_escalation_reason(extracted_entities),
            staged_at=datetime.now(UTC),
        )
        await self._case_service.stage_incident_ticket(case_payload)
        return escalation_case_id

    @staticmethod
    def _resolve_escalation_reason(
        extracted_entities: ExtractedEntityPayload,
    ) -> EscalationReasonCode:
        """Determines the structured escalation reason for a caseworker review ticket."""
        if extracted_entities.is_adversarial_attempt:
            return EscalationReasonCode.ADVERSARIAL_ATTEMPT_FLAGGED

        if extracted_entities.application_intent in (
            ApplicationIntent.SUBMIT_APPEAL,
            ApplicationIntent.GRIEVANCE_REDIRECTION,
        ):
            return EscalationReasonCode.POLICY_REVIEW_REQUIRED

        has_missing_mandatory_entities = (
            extracted_entities.application_intent == ApplicationIntent.APPLY_SUBSIDY
            and any(
                key not in extracted_entities.domain_entities
                or not str(extracted_entities.domain_entities[key]).strip()
                for key in _MANDATORY_SUBSIDY_ENTITIES
            )
        )
        if has_missing_mandatory_entities:
            return EscalationReasonCode.MISSING_MANDATORY_ENTITIES

        return EscalationReasonCode.LOW_AI_CONFIDENCE

    def _persist_orchestration_turn(
        self,
        intake: PublicAgentStandardizedIntakePayload,
        attempt_count: int,
        orchestration_result: OrchestrationExecutionResult,
        active_season: CropSeason,
    ) -> None:
        """Persists session telemetry, extraction attempt, and governance outcome to the ledger."""
        if self._persistence is None:
            return

        payload_id = orchestration_result.governance_outcome.payload_id
        extracted_entities = orchestration_result.extracted_entities
        district_value = extracted_entities.domain_entities.get(DomainEntityKey.DISTRICT)
        crop_value = extracted_entities.domain_entities.get(DomainEntityKey.CROP_NAME)
        is_reprompt = orchestration_result.requires_reprompt
        session_status = "PENDING" if is_reprompt else "COMPLETED"
        completed_timestamp = None if is_reprompt else datetime.now(UTC).isoformat()

        self._persistence.record_session_telemetry(
            session_id=str(intake.session_id),
            tokenized_phone_hash=intake.tokenized_citizen_id,
            ingress_channel=intake.channel_type.value.upper(),
            session_status=session_status,
            completed_at=completed_timestamp,
        )

        self._persistence.record_extraction_attempt(
            payload_id=payload_id,
            session_id=str(intake.session_id),
            attempt_id=attempt_count,
            raw_unstructured_text=intake.unprocessed_input_content,
            extraction_confidence=float(extracted_entities.ai_confidence_score),
            processing_state="STAGED" if is_reprompt else "COMMITTED",
            extracted_district=str(district_value) if district_value else None,
            extracted_crop_type=str(crop_value) if crop_value else None,
        )

        if not is_reprompt:
            outcome = orchestration_result.governance_outcome
            metadata_dictionary: dict[str, object] = {
                "reviewer_id": "SYSTEM:GATE3_ADJUDICATOR",
                "active_season": active_season,
            }
            if outcome.governance_action.is_approval:
                application_status = "APPROVED"
                metadata_dictionary["approval_amount"] = 15000.0
                if outcome.disbursement_txn_id:
                    metadata_dictionary["disbursement_txn_id"] = outcome.disbursement_txn_id
            elif outcome.governance_action.is_rejection:
                application_status = "REJECTED"
                metadata_dictionary["rejection_reason"] = (
                    outcome.rejection_reason.value
                    if outcome.rejection_reason
                    else "INELIGIBLE_CLAIM"
                )
            else:
                application_status = "UNDER_REVIEW"
                if outcome.escalation_case_id:
                    metadata_dictionary["escalation_case_id"] = outcome.escalation_case_id

            disbursement_state = (
                orchestration_result.disbursement_callback.disbursement_status.value.upper()
                if orchestration_result.disbursement_callback
                else (
                    outcome.disbursement_status.value.upper()
                    if outcome.disbursement_status
                    else None
                )
            )
            self._persistence.record_governance_decision(
                claim_id=f"claim-{intake.session_id}",
                session_id=str(intake.session_id),
                payload_id=payload_id,
                tokenized_identity_hash=intake.tokenized_citizen_id,
                application_status=application_status,
                claimant_eligibility_status=outcome.eligibility_status.value.upper(),
                governance_action=outcome.governance_action.value.upper(),
                evaluated_at=outcome.evaluated_at.isoformat(),
                disbursement_status=disbursement_state,
                governance_metadata=metadata_dictionary,
            )
