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
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

from src.config.channel_settings import get_helpline_number
from src.config.service_settings import (
    get_active_crop_season,
    get_sandbox_strict_registry_mode,
)
from src.data_models.caseworker import CaseworkerCaseReviewPayload
from src.data_models.common import (
    ApplicationIntent,
    CropSeason,
    CropVerificationStatus,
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
from src.data_models.dpi import SelectiveDisclosureProofPayload
from src.data_models.governance import (
    ClaimEvaluationPayload,
    ExtractedEntityPayload,
    GovernanceOutcomePayload,
    LandVerificationResult,
)
from src.data_models.public_agent import PublicAgentStandardizedIntakePayload
from src.orchestrator.case_management_service import CaseManagementService
from src.orchestrator.claim_adjudicator import ClaimAdjudicator
from src.services.ai.vernacular_entity_parser import VernacularEntityParser
from src.services.dpi import PaymentRailService, create_payment_rail_service
from src.services.persistence import LedgerPersistenceService

logger = logging.getLogger(__name__)

__all__ = [
    "ClaimOrchestrator",
    "OrchestrationExecutionResult",
]

# Mandatory domain entities required for straight-through seasonal crop subsidy processing
_MANDATORY_SUBSIDY_ENTITIES: Final[tuple[DomainEntityKey, ...]] = (
    DomainEntityKey.DISTRICT,
    DomainEntityKey.CROP_NAME,
    DomainEntityKey.SURVEY_NUMBER,
)
_MAX_REPROMPT_ATTEMPTS: Final[int] = 3
_MERGED_TURN_CONFIDENCE_FLOOR: Final[float] = 0.91
_AUTO_APPROVE_CONFIDENCE_THRESHOLD: Final[float] = 0.85
_DEFAULT_APPROVAL_AMOUNT_INR: Final[float] = 15000.0
_CORRECTABLE_REJECTION_FAILED_SLOTS: Final[dict[str, frozenset[DomainEntityKey]]] = {
    "LAND_RECORD_NOT_FOUND": frozenset({DomainEntityKey.DISTRICT, DomainEntityKey.SURVEY_NUMBER}),
    "INELIGIBLE_CROP_TYPE": frozenset({DomainEntityKey.CROP_NAME}),
    "POLICY_EXCLUSION": frozenset({DomainEntityKey.DISTRICT, DomainEntityKey.CROP_NAME}),
}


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
        is_greeting_menu: True when responding to an initial greeting/menu inquiry without
            consuming a claim-clarification attempt.
        is_no_active_claim_status: True when a read-only CHECK_STATUS inquiry finds no
            existing claim for the citizen in the governance ledger.
        active_season: Active scheme season evaluated during adjudication.

    See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 2.1)
    """

    governance_outcome: GovernanceOutcomePayload
    extracted_entities: ExtractedEntityPayload
    requires_reprompt: bool = False
    reprompt_message: str | None = None
    disbursement_callback: DisbursementCallbackPayload | None = None
    caseworker_ticket_id: str | None = None
    is_greeting_menu: bool = False
    is_no_active_claim_status: bool = False
    is_polite_closing: bool = False
    is_no_claim_to_appeal: bool = False
    previous_input_unrecognized: bool = False
    is_fresh_restart: bool = False
    approved_amount: float | None = None
    verified_by_officer: bool = False
    is_status_check: bool = False
    is_appeal_submission: bool = False
    escalation_reason_hint: str | None = None
    verified_village: str | None = None
    verified_land_area_ha: float | None = None
    masked_farmer_id: str | None = None
    additional_claim_records: tuple[dict[str, str], ...] = ()
    active_season: CropSeason = field(default_factory=get_active_crop_season)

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
        self._case_service = case_management_service or CaseManagementService(
            ledger_persistence_service=ledger_persistence_service,
        )
        self._payment_rail = payment_rail_service or create_payment_rail_service()
        self._persistence = ledger_persistence_service

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoint
    # -------------------------------------------------------------------------

    async def execute_orchestration_cycle(  # noqa: PLR0913
        self,
        intake: PublicAgentStandardizedIntakePayload,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int = 1,
        approved_payouts_ledger: set[tuple[str, str]] | None = None,
        active_season: CropSeason | None = None,
        *,
        identity_vc_proof: SelectiveDisclosureProofPayload | None = None,
        land_vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> OrchestrationExecutionResult:
        """Executes complete end-to-end orchestration pipeline across governance gates.

        Args:
            intake: Validated PublicAgentStandardizedIntakePayload from Layer 3.
            extracted_entities: Structured ExtractedEntityPayload from Layer 3 Entity Extractor.
            attempt_count: Current attempt count for multi-turn conversational loop.
            approved_payouts_ledger: Set of approved (citizen_token, season) claims.
            active_season: Optional active welfare scheme season identifier (auto-derived if None).

        Returns:
            OrchestrationExecutionResult with finalized governance action, tracking IDs,
            and payment/caseworker staging outcomes.
        """
        session_id = intake.session_id
        payload_id = f"ext-{uuid.uuid4().hex[:8]}"
        resolved_season = (
            get_active_crop_season(intake.received_at) if active_season is None else active_season
        )
        session_is_tainted = self._persistence is not None and self._persistence.is_session_tainted(
            str(session_id)
        )
        raw_input_text = (
            intake.unprocessed_input_content
            if intake.payload_type.is_text
            else (extracted_entities.resolved_transcript or "")
        )
        is_restart_command = bool(raw_input_text) and (
            VernacularEntityParser.is_restart_application_reply(raw_input_text)
        )
        is_explicit_restart_confirmation = is_restart_command and (
            attempt_count > 1 or raw_input_text.strip() not in {"1", "१"}
        )

        effective_entities, made_entity_progress = self._merge_prior_session_entities(
            session_id=str(session_id),
            tokenized_citizen_id=intake.tokenized_citizen_id,
            extracted_entities=extracted_entities,
            attempt_count=attempt_count,
            raw_input_text=raw_input_text,
            session_is_tainted=session_is_tainted,
            is_restart_command=is_restart_command,
        )

        if not effective_entities.is_adversarial_attempt and not session_is_tainted:
            short_circuit_result = self._maybe_handle_read_only_or_ungated_intent(
                intake=intake,
                payload_id=payload_id,
                extracted_entities=effective_entities,
                attempt_count=attempt_count,
                raw_input_text=raw_input_text,
                resolved_season=resolved_season,
            )
            if short_circuit_result is not None:
                return short_circuit_result

        citizen_stated_unknown = bool(raw_input_text) and (
            VernacularEntityParser.is_unknown_entity_reply(raw_input_text)
        )
        effective_attempt_count = (
            1
            if is_restart_command
            else (
                self._persistence.fetch_attempts_since_last_restart(str(session_id))
                if self._persistence is not None and attempt_count > 1
                else attempt_count
            )
        )

        # Gate 2: Intake Completeness & Reprompt Validation
        missing_entities = self._check_claim_completeness(
            effective_entities,
            attempt_count=effective_attempt_count,
            made_entity_progress=made_entity_progress,
            citizen_stated_unknown=citizen_stated_unknown,
            session_is_tainted=session_is_tainted,
        )
        if missing_entities:
            reprompt_result = self._build_reprompt_result(
                session_id=session_id,
                payload_id=payload_id,
                extracted_entities=effective_entities,
                missing_entities=missing_entities,
                active_season=resolved_season,
                previous_input_unrecognized=(
                    effective_attempt_count > 1
                    and not made_entity_progress
                    and not is_restart_command
                ),
                is_fresh_restart=is_explicit_restart_confirmation,
            )
            self._persist_orchestration_turn(
                intake=intake,
                attempt_count=attempt_count,
                orchestration_result=reprompt_result,
                active_season=resolved_season,
            )
            return reprompt_result

        is_appeal_submission = (
            effective_entities.application_intent == ApplicationIntent.SUBMIT_APPEAL
        )
        if is_appeal_submission and self._persistence is not None:
            latest_for_appeal = self._persistence.fetch_latest_citizen_claim(
                intake.tokenized_citizen_id
            )
            if latest_for_appeal is not None:
                effective_entities = self._hydrate_entities_from_claim_metadata(
                    extracted_entities=effective_entities,
                    latest_claim=latest_for_appeal,
                )

        # Gate 3: Deterministic Policy Adjudication Matrix
        governance_outcome = await self._adjudicate_claim(
            intake=intake,
            payload_id=payload_id,
            extracted_entities=effective_entities,
            active_season=resolved_season,
            approved_payouts_ledger=approved_payouts_ledger,
            identity_vc_proof=identity_vc_proof,
            land_vc_proof=land_vc_proof,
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
                governance_outcome=governance_outcome,
            )

        verified_village, verified_area_ha, parcel_sdrf_amount = self._resolve_parcel_context(
            governance_outcome.land_verification_result
        )
        final_result = OrchestrationExecutionResult(
            governance_outcome=governance_outcome,
            extracted_entities=effective_entities,
            requires_reprompt=False,
            disbursement_callback=disbursement_callback,
            caseworker_ticket_id=staged_case_id,
            approved_amount=(
                parcel_sdrf_amount if governance_outcome.governance_action.is_approval else None
            ),
            is_appeal_submission=is_appeal_submission
            and governance_outcome.governance_action.is_review,
            escalation_reason_hint=(
                self._resolve_escalation_reason_hint(
                    effective_entities,
                    governance_outcome=governance_outcome,
                    is_appeal=is_appeal_submission,
                )
                if governance_outcome.governance_action.is_review
                else None
            ),
            verified_village=verified_village,
            verified_land_area_ha=verified_area_ha,
            masked_farmer_id=self._format_masked_farmer_id(intake.tokenized_citizen_id),
            active_season=resolved_season,
        )
        self._persist_orchestration_turn(
            intake=intake,
            attempt_count=attempt_count,
            orchestration_result=final_result,
            active_season=resolved_season,
        )
        return final_result

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _merge_prior_session_entities(  # noqa: PLR0913
        self,
        *,
        session_id: str,
        tokenized_citizen_id: str,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
        raw_input_text: str,
        session_is_tainted: bool,
        is_restart_command: bool = False,
    ) -> tuple[ExtractedEntityPayload, bool]:
        """Merges prior session or rejected-claim entities, handling restarts and bare slots."""
        if extracted_entities.is_adversarial_attempt or session_is_tainted:
            return extracted_entities, False

        if is_restart_command and not extracted_entities.is_structured_menu_bypass:
            fresh_payload = ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=max(
                    extracted_entities.ai_confidence_score,
                    _MERGED_TURN_CONFIDENCE_FLOOR,
                ),
                domain_entities={},
                is_adversarial_attempt=False,
                is_structured_menu_bypass=False,
                resolved_transcript=extracted_entities.resolved_transcript,
            )
            return fresh_payload, False

        has_stateful_history = attempt_count > 1 and self._persistence is not None
        if not has_stateful_history and not extracted_entities.is_structured_menu_bypass:
            corrected_payload = self._merge_rejected_claim_correction(
                tokenized_citizen_id=tokenized_citizen_id,
                extracted_entities=extracted_entities,
                raw_input_text=raw_input_text,
            )
            if corrected_payload is not None:
                return corrected_payload, True

        has_current_mandatory_entity = any(
            bool(str(extracted_entities.domain_entities.get(key, "")).strip())
            for key in _MANDATORY_SUBSIDY_ENTITIES
        )
        prior_entities = (
            self._persistence.fetch_prior_session_entities(session_id)
            if has_stateful_history and self._persistence is not None
            else {}
        )

        merged_domain_entities: DomainEntities = dict(extracted_entities.domain_entities)
        made_entity_progress = attempt_count <= 1 and has_current_mandatory_entity
        for carry_key in _MANDATORY_SUBSIDY_ENTITIES:
            current_value = str(extracted_entities.domain_entities.get(carry_key, "")).strip()
            prior_value = prior_entities.get(carry_key.value, "").strip()
            if has_stateful_history and current_value and not prior_value:
                made_entity_progress = True
            elif prior_value and not current_value:
                merged_domain_entities[carry_key] = prior_value

        allowed_slot_intents = (
            (
                ApplicationIntent.APPLY_SUBSIDY,
                ApplicationIntent.UNKNOWN,
                ApplicationIntent.UPDATE_CROP_DETAILS,
            )
            if has_stateful_history
            else (ApplicationIntent.APPLY_SUBSIDY,)
        )
        can_fill_pending_slot = (
            not has_current_mandatory_entity
            and not extracted_entities.is_structured_menu_bypass
            and extracted_entities.application_intent in allowed_slot_intents
        )
        if can_fill_pending_slot and self._apply_pending_slot_reply(
            merged_domain_entities=merged_domain_entities,
            raw_input_text=raw_input_text,
        ):
            made_entity_progress = attempt_count <= 1 or has_stateful_history

        if merged_domain_entities == extracted_entities.domain_entities:
            return extracted_entities, made_entity_progress

        resolved_intent = extracted_entities.application_intent
        if resolved_intent in (ApplicationIntent.UNKNOWN, ApplicationIntent.UPDATE_CROP_DETAILS):
            resolved_intent = ApplicationIntent.APPLY_SUBSIDY

        merged_payload = ExtractedEntityPayload(
            application_intent=resolved_intent,
            ai_confidence_score=max(
                extracted_entities.ai_confidence_score,
                _MERGED_TURN_CONFIDENCE_FLOOR,
            ),
            domain_entities=merged_domain_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=extracted_entities.is_structured_menu_bypass,
        )
        return merged_payload, made_entity_progress

    def _merge_rejected_claim_correction(
        self,
        *,
        tokenized_citizen_id: str,
        extracted_entities: ExtractedEntityPayload,
        raw_input_text: str,
    ) -> ExtractedEntityPayload | None:
        """Carries forward valid fields from a citizen's latest rejected claim on partial retry."""
        if self._persistence is None or extracted_entities.application_intent not in (
            ApplicationIntent.APPLY_SUBSIDY,
            ApplicationIntent.UNKNOWN,
            ApplicationIntent.UPDATE_CROP_DETAILS,
        ):
            return None

        latest_claim = self._persistence.fetch_latest_citizen_claim(tokenized_citizen_id)
        if (
            latest_claim is None
            or str(latest_claim.get("application_status", "")).upper() != "REJECTED"
        ):
            return None

        raw_metadata = latest_claim.get("governance_metadata")
        if not isinstance(raw_metadata, dict):
            return None
        rejection_reason = str(raw_metadata.get("rejection_reason", "")).strip().upper()
        failed_slots = _CORRECTABLE_REJECTION_FAILED_SLOTS.get(rejection_reason)
        if failed_slots is None:
            return None

        prior_slots: DomainEntities = {}
        for metadata_key, entity_key in (
            ("verified_district", DomainEntityKey.DISTRICT),
            ("verified_crop_name", DomainEntityKey.CROP_NAME),
            ("verified_survey_number", DomainEntityKey.SURVEY_NUMBER),
        ):
            stored_value = raw_metadata.get(metadata_key)
            if stored_value is not None and str(stored_value).strip():
                prior_slots[entity_key] = str(stored_value).strip()
        if not prior_slots:
            return None

        return self._build_corrected_claim_payload(
            extracted_entities=extracted_entities,
            prior_slots=prior_slots,
            failed_slots=failed_slots,
            raw_input_text=raw_input_text,
        )

    @classmethod
    def _build_corrected_claim_payload(
        cls,
        *,
        extracted_entities: ExtractedEntityPayload,
        prior_slots: DomainEntities,
        failed_slots: frozenset[DomainEntityKey],
        raw_input_text: str,
    ) -> ExtractedEntityPayload | None:
        """Combines targeted single/two-field citizen corrections with saved rejected-claim data."""
        supplied: DomainEntities = {
            key: str(extracted_entities.domain_entities[key]).strip()
            for key in _MANDATORY_SUBSIDY_ENTITIES
            if key in extracted_entities.domain_entities
            and str(extracted_entities.domain_entities[key]).strip()
        }
        if not supplied and raw_input_text:
            if (
                VernacularEntityParser.is_unknown_entity_reply(raw_input_text)
                and DomainEntityKey.SURVEY_NUMBER in failed_slots
            ):
                preserved: DomainEntities = {
                    key: value
                    for key, value in prior_slots.items()
                    if key != DomainEntityKey.SURVEY_NUMBER
                }
                if preserved:
                    return ExtractedEntityPayload(
                        application_intent=ApplicationIntent.APPLY_SUBSIDY,
                        ai_confidence_score=_MERGED_TURN_CONFIDENCE_FLOOR,
                        domain_entities=preserved,
                        is_adversarial_attempt=False,
                        is_structured_menu_bypass=False,
                    )
            bare_slot = cls._resolve_bare_correction_slot(
                raw_input_text=raw_input_text,
                failed_slots=failed_slots,
            )
            if bare_slot is not None:
                supplied[bare_slot[0]] = bare_slot[1]

        if not supplied or len(supplied) >= len(_MANDATORY_SUBSIDY_ENTITIES):
            return None

        merged_entities: DomainEntities = dict(extracted_entities.domain_entities)
        merged_entities.update(supplied)
        carry_failed_slots = len(supplied) == 1
        for key, prior_value in prior_slots.items():
            if key in merged_entities:
                continue
            if carry_failed_slots or key not in failed_slots:
                merged_entities[key] = prior_value

        return ExtractedEntityPayload(
            application_intent=ApplicationIntent.APPLY_SUBSIDY,
            ai_confidence_score=max(
                extracted_entities.ai_confidence_score,
                _MERGED_TURN_CONFIDENCE_FLOOR,
            ),
            domain_entities=merged_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=False,
        )

    @staticmethod
    def _resolve_bare_correction_slot(
        *,
        raw_input_text: str,
        failed_slots: frozenset[DomainEntityKey],
    ) -> tuple[DomainEntityKey, str] | None:
        """Resolves a bare 1-2 word reply (e.g. '104/2', 'rice', 'Sangrur') to its target slot."""
        if not VernacularEntityParser.is_bare_nominal_reply(raw_input_text):
            return None
        candidate_order: list[DomainEntityKey] = [
            DomainEntityKey.SURVEY_NUMBER,
            DomainEntityKey.CROP_NAME,
        ]
        if DomainEntityKey.DISTRICT in failed_slots:
            candidate_order.append(DomainEntityKey.DISTRICT)
        for target_key in candidate_order:
            resolved = VernacularEntityParser.resolve_pending_slot_reply(
                raw_input_text,
                expected_entity=target_key,
            )
            if resolved is not None:
                return target_key, resolved
        return None

    @staticmethod
    def _apply_pending_slot_reply(
        merged_domain_entities: DomainEntities,
        raw_input_text: str,
    ) -> bool:
        """Fills the first unfilled mandatory slot when the citizen sent a bare nominal reply."""
        if not raw_input_text:
            return False
        for mandatory_key in _MANDATORY_SUBSIDY_ENTITIES:
            if str(merged_domain_entities.get(mandatory_key, "")).strip():
                continue
            resolved_value = VernacularEntityParser.resolve_pending_slot_reply(
                raw_input_text,
                expected_entity=mandatory_key,
            )
            if resolved_value is not None:
                merged_domain_entities[mandatory_key] = resolved_value
                return True
            return False
        return False

    def _maybe_handle_read_only_or_ungated_intent(  # noqa: PLR0913
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
        raw_input_text: str,
        resolved_season: CropSeason,
    ) -> OrchestrationExecutionResult | None:
        """Handles status inquiries, greetings/closings, and strict context-free menu appeals."""
        if extracted_entities.application_intent == ApplicationIntent.CHECK_STATUS:
            return self._handle_status_check_inquiry(
                intake=intake,
                payload_id=payload_id,
                extracted_entities=extracted_entities,
                attempt_count=attempt_count,
                default_season=resolved_season,
            )
        if extracted_entities.application_intent == ApplicationIntent.SCHEME_INQUIRY:
            is_closing = bool(raw_input_text) and VernacularEntityParser.is_polite_closing_reply(
                raw_input_text
            )
            greeting_result = self._build_greeting_menu_result(
                session_id=intake.session_id,
                payload_id=payload_id,
                extracted_entities=extracted_entities,
                active_season=resolved_season,
                is_polite_closing=is_closing,
            )
            self._persist_greeting_inquiry_turn(intake=intake)
            return greeting_result

        is_menu_appeal = (
            extracted_entities.application_intent == ApplicationIntent.SUBMIT_APPEAL
            and get_sandbox_strict_registry_mode()
            and self._persistence is not None
            and (
                raw_input_text.strip() in {"3", "३"} or extracted_entities.is_structured_menu_bypass
            )
        )
        if is_menu_appeal and self._persistence is not None:
            latest_claim = self._persistence.fetch_latest_citizen_claim(intake.tokenized_citizen_id)
            if latest_claim is None or str(latest_claim.get("application_status", "")).upper() != (
                "REJECTED"
            ):
                no_appeal_result = self._build_no_claim_to_appeal_result(
                    session_id=intake.session_id,
                    payload_id=payload_id,
                    extracted_entities=extracted_entities,
                    active_season=resolved_season,
                )
                self._persist_greeting_inquiry_turn(intake=intake)
                return no_appeal_result
        return None

    def _persist_greeting_inquiry_turn(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
    ) -> None:
        """Records active session telemetry for a greeting without consuming an extraction turn."""
        if self._persistence is None:
            return
        self._persistence.record_session_telemetry(
            session_id=str(intake.session_id),
            tokenized_phone_hash=intake.tokenized_citizen_id,
            ingress_channel=intake.channel_type.value.upper(),
            session_status="PENDING",
        )

    def _handle_status_check_inquiry(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
        default_season: CropSeason,
    ) -> OrchestrationExecutionResult:
        """Resolves a read-only citizen claim status inquiry without mutating ledger claims."""
        all_claims = (
            self._persistence.fetch_all_citizen_claims(intake.tokenized_citizen_id)
            if self._persistence is not None
            else []
        )
        if not all_claims:
            no_claim_result = self._build_no_active_claim_result(
                session_id=intake.session_id,
                payload_id=payload_id,
                extracted_entities=extracted_entities,
                active_season=default_season,
            )
            self._persist_greeting_inquiry_turn(intake=intake)
            return no_claim_result

        latest_claim = all_claims[0]
        additional_records = tuple(
            self._summarize_additional_claim(claim_row) for claim_row in all_claims[1:]
        )

        status_outcome = self._build_status_outcome_from_ledger_row(
            session_id=intake.session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
            latest_claim=latest_claim,
        )
        hydrated_entities = self._hydrate_entities_from_claim_metadata(
            extracted_entities=extracted_entities,
            latest_claim=latest_claim,
        )
        raw_metadata = latest_claim.get("governance_metadata")
        metadata_dict = raw_metadata if isinstance(raw_metadata, dict) else {}
        stored_season = metadata_dict.get("active_season")
        resolved_season = (
            str(stored_season).strip()
            if stored_season is not None and str(stored_season).strip()
            else default_season
        )
        raw_amount = metadata_dict.get("approval_amount")
        approved_amount = (
            float(raw_amount)
            if isinstance(raw_amount, (int, float)) and not isinstance(raw_amount, bool)
            else None
        )
        verified_by_officer = (
            str(latest_claim.get("governance_action", "")).strip().upper() == "MANUAL_APPROVE"
        )
        stored_village = metadata_dict.get("verified_village")
        stored_area = metadata_dict.get("verified_land_area_ha")
        final_village = (
            str(stored_village).strip()
            if stored_village is not None and str(stored_village).strip()
            else None
        )
        final_area = (
            float(stored_area)
            if isinstance(stored_area, (int, float)) and not isinstance(stored_area, bool)
            else None
        )
        stored_escalation_hint = metadata_dict.get("escalation_reason_hint")
        final_escalation_hint = (
            str(stored_escalation_hint).strip()
            if stored_escalation_hint is not None and str(stored_escalation_hint).strip()
            else None
        )
        status_result = OrchestrationExecutionResult(
            governance_outcome=status_outcome,
            extracted_entities=hydrated_entities,
            requires_reprompt=False,
            caseworker_ticket_id=status_outcome.escalation_case_id,
            approved_amount=approved_amount,
            verified_by_officer=verified_by_officer,
            is_status_check=True,
            escalation_reason_hint=final_escalation_hint,
            verified_village=final_village,
            verified_land_area_ha=final_area,
            masked_farmer_id=self._format_masked_farmer_id(intake.tokenized_citizen_id),
            additional_claim_records=additional_records,
            active_season=resolved_season,
        )
        self._persist_read_only_turn(
            intake=intake,
            attempt_count=attempt_count,
            orchestration_result=status_result,
        )
        return status_result

    @staticmethod
    def _summarize_additional_claim(claim_row: dict[str, object]) -> dict[str, str]:
        """Builds a compact non-PII summary dict for secondary claims on the same mobile."""
        raw_metadata = claim_row.get("governance_metadata")
        metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
        summary: dict[str, str] = {
            "status": str(claim_row.get("application_status", "")).strip().upper(),
        }
        for target_key, metadata_key in (
            ("district", "verified_district"),
            ("crop", "verified_crop_name"),
            ("survey", "verified_survey_number"),
            ("season", "active_season"),
            ("reference", "disbursement_txn_id"),
        ):
            metadata_value = metadata.get(metadata_key)
            if metadata_value is not None and str(metadata_value).strip():
                summary[target_key] = str(metadata_value).strip()
        if "reference" not in summary and metadata.get("escalation_case_id"):
            summary["reference"] = str(metadata["escalation_case_id"]).strip()
        raw_amount = metadata.get("approval_amount")
        if isinstance(raw_amount, (int, float)) and not isinstance(raw_amount, bool):
            summary["amount"] = str(int(round(raw_amount)))
        return summary

    @staticmethod
    def _hydrate_entities_from_claim_metadata(
        *,
        extracted_entities: ExtractedEntityPayload,
        latest_claim: dict[str, object],
    ) -> ExtractedEntityPayload:
        """Restores verified parcel metadata from a stored ledger claim for status cards."""
        raw_metadata = latest_claim.get("governance_metadata")
        if not isinstance(raw_metadata, dict):
            return extracted_entities

        enriched_entities: DomainEntities = dict(extracted_entities.domain_entities)
        metadata_key_map = (
            ("verified_district", DomainEntityKey.DISTRICT),
            ("verified_crop_name", DomainEntityKey.CROP_NAME),
            ("verified_survey_number", DomainEntityKey.SURVEY_NUMBER),
        )
        for metadata_key, entity_key in metadata_key_map:
            stored_value = raw_metadata.get(metadata_key)
            if stored_value is not None and str(stored_value).strip():
                enriched_entities[entity_key] = str(stored_value).strip()

        if enriched_entities == extracted_entities.domain_entities:
            return extracted_entities
        return extracted_entities.model_copy(update={"domain_entities": enriched_entities})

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
            raw_unstructured_text=(
                extracted_entities.resolved_transcript or intake.unprocessed_input_content
            ),
            extraction_confidence=float(extracted_entities.ai_confidence_score),
            processing_state="STAGED" if is_reprompt else "COMMITTED",
        )

    def _check_claim_completeness(
        self,
        extracted: ExtractedEntityPayload,
        attempt_count: int = 1,
        *,
        made_entity_progress: bool = False,
        citizen_stated_unknown: bool = False,
        session_is_tainted: bool = False,
    ) -> list[str]:
        """Gate 2: Intake & Intent Validation Gate.

        Checks mandatory domain entities for subsidy claims and manages multi-turn
        conversational re-prompt loops. Allows progressive step-by-step collection across
        all mandatory entities when the citizen is actively supplying new fields, while
        halting stalled retries, tainted sessions, or explicit 'don't know' replies for
        officer escalation.
        """
        if (
            extracted.is_adversarial_attempt
            or extracted.is_structured_menu_bypass
            or citizen_stated_unknown
            or session_is_tainted
        ):
            return []

        if extracted.application_intent != ApplicationIntent.APPLY_SUBSIDY:
            return []

        missing_entities: list[str] = [
            key.value
            for key in _MANDATORY_SUBSIDY_ENTITIES
            if key not in extracted.domain_entities
            or not str(extracted.domain_entities[key]).strip()
        ]
        if not missing_entities:
            return []

        max_progressive_attempts = len(_MANDATORY_SUBSIDY_ENTITIES) + 1
        can_reprompt = attempt_count < _MAX_REPROMPT_ATTEMPTS or (
            made_entity_progress and attempt_count <= max_progressive_attempts
        )
        if can_reprompt:
            logger.info(
                "Gate 2: Missing mandatory entities=%s on attempt=%d; triggering re-prompt",
                missing_entities,
                attempt_count,
            )
            return missing_entities

        return []

    async def _adjudicate_claim(  # noqa: PLR0913
        self,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        active_season: CropSeason,
        approved_payouts_ledger: set[tuple[str, str]] | None,
        *,
        identity_vc_proof: SelectiveDisclosureProofPayload | None = None,
        land_vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> GovernanceOutcomePayload:
        """Constructs context and invokes Gate 3 policy adjudication."""
        effective_payouts_ledger: set[tuple[str, str]] = set(approved_payouts_ledger or set())
        effective_parcels_ledger: set[tuple[str, str, str]] = set()
        if self._persistence is not None:
            effective_payouts_ledger.update(self._persistence.fetch_approved_payouts_ledger())
            effective_parcels_ledger.update(self._persistence.fetch_approved_parcels_ledger())

        claim_payload = ClaimEvaluationPayload(
            session_id=intake.session_id,
            payload_id=payload_id,
            tokenized_citizen_id=intake.tokenized_citizen_id,
            extracted_payload=extracted_entities,
            active_season=active_season,
            approved_payouts_ledger=effective_payouts_ledger,
            approved_parcels_ledger=effective_parcels_ledger,
            identity_vc_proof=identity_vc_proof,
            land_vc_proof=land_vc_proof,
        )
        return await self._claim_adjudicator.evaluate_claim(claim_payload)

    @staticmethod
    def _build_greeting_menu_result(
        *,
        session_id: str,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        active_season: CropSeason | None = None,
        is_polite_closing: bool = False,
    ) -> OrchestrationExecutionResult:
        """Constructs a non-consuming greeting menu or warm polite closing result."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
        helpline_number = get_helpline_number()
        greeting_message = (
            f"You're welcome! Message us anytime (1 to apply, 2 for status) or dial "
            f"{helpline_number}."
            if is_polite_closing
            else (
                "Namaste! Reply 1 to apply for crop loss relief "
                "(with District, Crop & Khasra No.), 2 to check claim status, "
                "or 3 to file an appeal."
            )
        )
        greeting_outcome = GovernanceOutcomePayload(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            escalation_case_id=f"SPP-CASE-2026-{secrets.randbelow(900000) + 100000:06d}",
            evaluated_at=datetime.now(UTC),
        )
        return OrchestrationExecutionResult(
            governance_outcome=greeting_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=not is_polite_closing,
            reprompt_message=greeting_message,
            is_greeting_menu=not is_polite_closing,
            is_polite_closing=is_polite_closing,
            active_season=resolved_season,
        )

    @staticmethod
    def _build_no_claim_to_appeal_result(
        *,
        session_id: str,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        active_season: CropSeason | None = None,
    ) -> OrchestrationExecutionResult:
        """Constructs a read-only response when option 3 is pressed with no rejected claim."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
        appeal_message = (
            "No rejected crop loss subsidy claim was found for this registered mobile number "
            f"to appeal ({resolved_season}). Reply 1 to submit a new claim first."
        )
        appeal_outcome = GovernanceOutcomePayload(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            escalation_case_id=f"SPP-CASE-2026-{secrets.randbelow(900000) + 100000:06d}",
            evaluated_at=datetime.now(UTC),
        )
        return OrchestrationExecutionResult(
            governance_outcome=appeal_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=False,
            reprompt_message=appeal_message,
            is_no_claim_to_appeal=True,
            active_season=resolved_season,
        )

    @staticmethod
    def _build_no_active_claim_result(
        *,
        session_id: str,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        active_season: CropSeason | None = None,
    ) -> OrchestrationExecutionResult:
        """Constructs a read-only status-check response when no claim exists in the ledger."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
        status_message = (
            "No active crop loss subsidy claim found for this registered mobile number "
            f"(linked Farmer ID, {resolved_season}). "
            "Reply 1 (or share your District, Crop & Khasra No.) to submit a new claim."
        )
        status_outcome = GovernanceOutcomePayload(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            escalation_case_id=f"SPP-CASE-2026-{secrets.randbelow(900000) + 100000:06d}",
            evaluated_at=datetime.now(UTC),
        )
        return OrchestrationExecutionResult(
            governance_outcome=status_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=False,
            reprompt_message=status_message,
            is_no_active_claim_status=True,
            active_season=resolved_season,
        )

    @staticmethod
    def _build_reprompt_result(  # noqa: PLR0913
        session_id: str,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        missing_entities: list[str],
        active_season: CropSeason | None = None,
        *,
        previous_input_unrecognized: bool = False,
        is_fresh_restart: bool = False,
    ) -> OrchestrationExecutionResult:
        """Constructs reprompt governance outcome and execution result for incomplete claims."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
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
            previous_input_unrecognized=previous_input_unrecognized,
            is_fresh_restart=is_fresh_restart,
            active_season=resolved_season,
        )

    async def _stage_caseworker_ticket(
        self,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        governance_outcome: GovernanceOutcomePayload,
    ) -> str:
        """Constructs and stages an escalation ticket in the case management service."""
        escalation_case_id = str(governance_outcome.escalation_case_id)
        case_payload = CaseworkerCaseReviewPayload(
            escalation_case_id=escalation_case_id,
            session_id=intake.session_id,
            payload_id=payload_id,
            tokenized_citizen_id=intake.tokenized_citizen_id,
            application_intent=extracted_entities.application_intent,
            extracted_entities=extracted_entities.domain_entities,
            unprocessed_input_content=intake.unprocessed_input_content,
            escalation_reason=self._resolve_escalation_reason(
                extracted_entities,
                governance_outcome=governance_outcome,
            ),
            staged_at=datetime.now(UTC),
        )
        await self._case_service.stage_incident_ticket(case_payload)
        return escalation_case_id

    @staticmethod
    def _resolve_escalation_reason(
        extracted_entities: ExtractedEntityPayload,
        *,
        governance_outcome: GovernanceOutcomePayload | None = None,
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

        if governance_outcome is not None and (
            (
                governance_outcome.crop_verification_status is not None
                and governance_outcome.crop_verification_status.requires_human_escalation
            )
            or (
                governance_outcome.crop_verification_source is not None
                and extracted_entities.ai_confidence_score >= _AUTO_APPROVE_CONFIDENCE_THRESHOLD
            )
        ):
            return EscalationReasonCode.POLICY_REVIEW_REQUIRED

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
        survey_value = extracted_entities.domain_entities.get(DomainEntityKey.SURVEY_NUMBER)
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
            raw_unstructured_text=(
                extracted_entities.resolved_transcript or intake.unprocessed_input_content
            ),
            extraction_confidence=float(extracted_entities.ai_confidence_score),
            processing_state="STAGED" if is_reprompt else "COMMITTED",
            extracted_district=str(district_value) if district_value else None,
            extracted_crop_type=str(crop_value) if crop_value else None,
            extracted_survey_number=str(survey_value) if survey_value else None,
        )

        if not is_reprompt:
            outcome = orchestration_result.governance_outcome
            application_status, metadata_dictionary = self._build_persisted_governance_metadata(
                orchestration_result=orchestration_result,
                active_season=active_season,
                district_value=district_value,
                crop_value=crop_value,
                survey_value=survey_value,
            )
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

    @staticmethod
    def _build_persisted_governance_metadata(  # noqa: PLR0913
        *,
        orchestration_result: OrchestrationExecutionResult,
        active_season: CropSeason,
        district_value: object,
        crop_value: object,
        survey_value: object,
    ) -> tuple[str, dict[str, object]]:
        """Builds application_status and structured JSON metadata for ledger persistence."""
        outcome = orchestration_result.governance_outcome
        metadata_dictionary: dict[str, object] = {
            "reviewer_id": "SYSTEM:GATE3_ADJUDICATOR",
            "active_season": active_season,
        }
        land_result = outcome.land_verification_result
        resolved_district = (
            land_result.district
            if land_result is not None and land_result.is_entitled and land_result.district
            else (str(district_value) if district_value else None)
        )
        resolved_survey = (
            land_result.citizen_survey_number
            if land_result is not None
            and land_result.is_entitled
            and land_result.citizen_survey_number
            else (str(survey_value) if survey_value else None)
        )
        optional_fields: tuple[tuple[str, object], ...] = (
            ("verified_district", resolved_district),
            ("verified_crop_name", str(crop_value) if crop_value else None),
            ("verified_survey_number", resolved_survey),
            (
                "crop_verification_source",
                outcome.crop_verification_source.value
                if outcome.crop_verification_source is not None
                else None,
            ),
            (
                "crop_verification_status",
                outcome.crop_verification_status.value
                if outcome.crop_verification_status is not None
                else None,
            ),
            ("verified_village", orchestration_result.verified_village),
            ("verified_land_area_ha", orchestration_result.verified_land_area_ha),
            ("escalation_reason_hint", orchestration_result.escalation_reason_hint),
        )
        for field_key, field_value in optional_fields:
            if field_value is not None:
                metadata_dictionary[field_key] = field_value

        if outcome.verification_checks:
            metadata_dictionary["verification_checks"] = outcome.verification_checks
        if outcome.governance_action.is_approval:
            metadata_dictionary["approval_amount"] = (
                orchestration_result.approved_amount
                if orchestration_result.approved_amount is not None
                else _DEFAULT_APPROVAL_AMOUNT_INR
            )
            if outcome.disbursement_txn_id:
                metadata_dictionary["disbursement_txn_id"] = outcome.disbursement_txn_id
            return "APPROVED", metadata_dictionary
        if outcome.governance_action.is_rejection:
            metadata_dictionary["rejection_reason"] = (
                outcome.rejection_reason.value if outcome.rejection_reason else "INELIGIBLE_CLAIM"
            )
            return "REJECTED", metadata_dictionary
        if outcome.escalation_case_id:
            metadata_dictionary["escalation_case_id"] = outcome.escalation_case_id
        return "UNDER_REVIEW", metadata_dictionary

    @staticmethod
    def _resolve_parcel_context(
        land_result: LandVerificationResult | None,
    ) -> tuple[str | None, float | None, float]:
        """Resolves verified revenue village, land area (ha), and SDRF payout from Gate 3."""
        if land_result is None or not land_result.is_entitled:
            return None, None, _DEFAULT_APPROVAL_AMOUNT_INR

        village_label: str | None = None
        if land_result.village and land_result.taluka:
            village_label = f"{land_result.village} ({land_result.taluka})"
        elif land_result.village:
            village_label = land_result.village

        sdrf_amount = (
            land_result.sdrf_relief_amount_inr
            if land_result.sdrf_relief_amount_inr is not None
            else _DEFAULT_APPROVAL_AMOUNT_INR
        )
        return village_label, land_result.land_area_hectares, sdrf_amount

    @staticmethod
    def _format_masked_farmer_id(tokenized_citizen_id: str) -> str:
        """Builds a non-PII numeric masked AgriStack Farmer ID suffix from the HMAC token."""
        tail_hex = tokenized_citizen_id.strip()[-8:]
        try:
            numeric_suffix = f"{int(tail_hex, 16) % 10000:04d}"
        except ValueError:
            numeric_suffix = "0000"
        return f"AGRI-••••{numeric_suffix}"

    @staticmethod
    def _resolve_escalation_reason_hint(
        extracted_entities: ExtractedEntityPayload,
        *,
        governance_outcome: GovernanceOutcomePayload,
        is_appeal: bool,
    ) -> str:
        """Derives a plain-language escalation trigger hint for citizen review notifications."""
        if is_appeal:
            return "APPEAL"
        if governance_outcome.crop_verification_status == CropVerificationStatus.PENDING_SURVEY:
            return "DCS_PENDING"
        if governance_outcome.crop_verification_status == CropVerificationStatus.DISPUTED:
            return "DCS_DISPUTED"
        raw_survey = extracted_entities.domain_entities.get(DomainEntityKey.SURVEY_NUMBER)
        if not raw_survey or not str(raw_survey).strip():
            return "UNKNOWN_KHASRA"
        return "VERIFICATION_NEEDED"
