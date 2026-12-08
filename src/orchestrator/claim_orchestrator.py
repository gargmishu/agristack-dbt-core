"""Layer 4 Governance Engine: Claim Orchestrator & Policy Execution Pipeline.

Coordinates citizen claim governance across mandatory completeness validation,
multi-turn conversational reprompts, deterministic policy adjudication, and
post-decision payment/caseworker execution.

See: decisions/step3.3_layer4_orchestrator_brain.md
See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 2.1)
"""

import logging
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Final, Self

from src.config.channel_settings import get_helpline_number
from src.config.service_settings import (
    get_active_crop_season,
    get_sandbox_strict_registry_mode,
)
from src.data_models.caseworker import CaseworkerCaseReviewPayload
from src.data_models.common import (
    ApplicationIntent,
    ClaimId,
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
from src.domain.taxonomy import (
    AUTO_APPROVE_CONFIDENCE_THRESHOLD,
    EscalationReasonHint,
    clean_optional_text,
    coerce_bounded_land_area_ha,
    coerce_optional_float,
    format_masked_farmer_id,
    generate_claim_id,
    generate_disbursement_txn_id,
    generate_escalation_case_id,
    resolve_citizen_survey_display,
    resolve_statutory_sdrf_amount_inr,
)
from src.orchestrator.case_management_service import CaseManagementService
from src.orchestrator.claim_adjudicator import ClaimAdjudicator
from src.orchestrator.session_entity_merger import (
    MANDATORY_SUBSIDY_ENTITIES,
    SessionEntityMerger,
)
from src.services.ai.slm_extractor import SlmExtractionContext
from src.services.ai.vernacular_entity_parser import VernacularEntityParser
from src.services.dpi import (
    FakeSovereignRegistryStore,
    PaymentRailService,
    build_default_fake_sovereign_registry_store,
    create_beneficiary_registry_service,
    create_payment_rail_service,
)
from src.services.persistence import (
    AtomicTurnCommitResult,
    DuplicateApprovedClaimError,
    ExtractionAttemptWrite,
    GovernanceDecisionWrite,
    LedgerPersistenceService,
    SessionTelemetryWrite,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ClaimOrchestrator",
    "OrchestrationExecutionResult",
]

# Mandatory domain entities required for straight-through seasonal crop subsidy processing
_MANDATORY_SUBSIDY_ENTITIES: Final[tuple[DomainEntityKey, ...]] = MANDATORY_SUBSIDY_ENTITIES
_MAX_REPROMPT_ATTEMPTS: Final[int] = 3
_AUTO_APPROVE_CONFIDENCE_THRESHOLD: Final[float] = AUTO_APPROVE_CONFIDENCE_THRESHOLD


@dataclass(frozen=True)
class _TurnAttemptContext:
    """Resolved server-side session attempt, taint, and restart flags for one turn."""

    payload_id: str
    resolved_season: CropSeason
    session_is_tainted: bool
    raw_input_text: str
    authoritative_attempt_count: int
    effective_attempt_count: int
    is_restart_command: bool
    is_explicit_restart_confirmation: bool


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
        caseworker_ticket_id: Escalation ticket ID (`SPP-CASE-YYYY-C<8hex>_<8hex>`, or legacy
            numeric `SPP-CASE-YYYY-XXXXXX`) if staged for review.
        is_greeting_menu: True when responding to an initial greeting/menu inquiry without
            consuming a claim-clarification attempt.
        is_no_active_claim_status: True when a read-only CHECK_STATUS inquiry finds no
            existing claim for the citizen in the governance ledger.
        is_polite_closing: True when replying warmly to citizen gratitude or closing phrases.
        is_no_claim_to_appeal: True when option 3 is pressed with no rejected claim on file.
        previous_input_unrecognized: True when the latest reprompt turn made no entity progress.
        is_fresh_restart: True when the citizen explicitly confirmed restarting their application.
        approved_amount: Authoritative statutory SDRF payout in INR for approved claims.
        verified_by_officer: True when the claim reached approval via officer `MANUAL_APPROVE`.
        is_status_check: True when the result answers a read-only `CHECK_STATUS` inquiry.
        is_appeal_submission: True when the result stages a citizen appeal for officer review.
        escalation_reason_hint: Plain-language `EscalationReasonHint` driving citizen copy.
        verified_village: Verified revenue village and taluka label from cadastral records.
        verified_land_area_ha: Verified cadastral parcel area in hectares, if available.
        verified_sdrf_amount_inr: Authoritative cadastral SDRF relief amount in INR, preserved
            even on escalated claims so officer review UIs match cadastral payout norms.
        masked_farmer_id: Non-PII masked AgriStack Farmer ID suffix derived from HMAC token.
        additional_claim_records: Compact summaries of secondary claims on the same mobile.
        claim_id: Immutable segmented UUID4 claim identifier
            (`claim-<8hex>_<8hex>_<8hex>_<8hex>`) assigned on adjudicated turns or hydrated from
            the ledger during read-only status inquiries.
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
    escalation_reason_hint: EscalationReasonHint | None = None
    verified_village: str | None = None
    verified_land_area_ha: float | None = None
    verified_sdrf_amount_inr: float | None = None
    masked_farmer_id: str | None = None
    additional_claim_records: tuple[dict[str, str], ...] = ()
    claim_id: ClaimId | None = None
    active_season: CropSeason = field(default_factory=get_active_crop_season)

    @property
    def session_id(self) -> SessionId:
        """Primary session tracking identifier."""
        return self.governance_outcome.session_id

    @property
    def application_intent(self) -> ApplicationIntent:
        """Classified citizen intent driving workflow routing."""
        return self.extracted_entities.application_intent

    def as_concurrent_duplicate_rejection(
        self,
        duplicate_outcome: GovernanceOutcomePayload,
        *,
        active_season: CropSeason,
    ) -> Self:
        """Returns an AUTO_REJECT copy after a DB partial UNIQUE race, clearing payout state."""
        return replace(
            self,
            governance_outcome=duplicate_outcome,
            requires_reprompt=False,
            reprompt_message=None,
            disbursement_callback=None,
            caseworker_ticket_id=None,
            approved_amount=None,
            is_appeal_submission=False,
            escalation_reason_hint=None,
            claim_id=generate_claim_id(),
            active_season=active_season,
        )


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

    def __init__(  # noqa: PLR0913
        self,
        claim_adjudicator: ClaimAdjudicator | None = None,
        case_management_service: CaseManagementService | None = None,
        payment_rail_service: PaymentRailService | None = None,
        ledger_persistence_service: LedgerPersistenceService | None = None,
        *,
        fake_registry_store: FakeSovereignRegistryStore | None = None,
    ) -> None:
        """Initializes the claim orchestrator with required governance and DPI dependencies."""
        shared_store = fake_registry_store
        if shared_store is None and claim_adjudicator is not None:
            shared_store = claim_adjudicator.fake_registry_store
        if shared_store is None and (
            claim_adjudicator is None
            or case_management_service is None
            or payment_rail_service is None
        ):
            shared_store = build_default_fake_sovereign_registry_store()
        self._fake_registry_store = shared_store
        self._claim_adjudicator = claim_adjudicator or ClaimAdjudicator(
            fake_registry_store=shared_store
        )
        self._case_service = case_management_service or CaseManagementService(
            beneficiary_service=create_beneficiary_registry_service(store=shared_store),
            ledger_persistence_service=ledger_persistence_service,
        )
        self._payment_rail = payment_rail_service or create_payment_rail_service(store=shared_store)
        self._persistence = ledger_persistence_service
        self._session_merger = SessionEntityMerger(persistence=ledger_persistence_service)

    @property
    def fake_registry_store(self) -> FakeSovereignRegistryStore | None:
        """Returns the shared offline FakeSovereignRegistryStore backing default DPI clients."""
        return self._fake_registry_store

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
            attempt_count: Fallback 1-indexed conversational attempt count used only when
                `ledger_persistence_service` is `None` (stateless mode); when persistence is
                configured, server-side DB attempt counts take precedence.
            approved_payouts_ledger: Set of approved (citizen_token, season) claims.
            active_season: Optional active welfare scheme season identifier (auto-derived if None).
            identity_vc_proof: Optional selective-disclosure W3C Verifiable Credential proof
                forwarded to the sovereign identity registry.
            land_vc_proof: Optional selective-disclosure W3C Verifiable Credential proof
                forwarded to the cadastral land registry.

        Returns:
            OrchestrationExecutionResult with finalized governance action, tracking IDs,
            and payment/caseworker staging outcomes.

        Raises:
            SessionOwnershipMismatchError: If `intake.session_id` is already bound in persistence
                to a different citizen HMAC token.
        """
        session_id = intake.session_id
        if self._persistence is not None:
            self._persistence.assert_session_owner(
                session_id=str(session_id),
                tokenized_phone_hash=intake.tokenized_citizen_id,
            )

        turn_context = self._resolve_turn_attempt_context(
            intake=intake,
            extracted_entities=extracted_entities,
            attempt_count=attempt_count,
            active_season=active_season,
        )
        effective_entities, made_entity_progress = (
            self._session_merger.merge_prior_session_entities(
                session_id=str(session_id),
                tokenized_citizen_id=intake.tokenized_citizen_id,
                extracted_entities=extracted_entities,
                attempt_count=turn_context.authoritative_attempt_count,
                raw_input_text=turn_context.raw_input_text,
                session_is_tainted=turn_context.session_is_tainted,
                is_restart_command=turn_context.is_restart_command,
            )
        )

        if not effective_entities.is_adversarial_attempt and not turn_context.session_is_tainted:
            short_circuit_result = self._maybe_handle_read_only_or_ungated_intent(
                intake=intake,
                payload_id=turn_context.payload_id,
                extracted_entities=effective_entities,
                raw_input_text=turn_context.raw_input_text,
                resolved_season=turn_context.resolved_season,
            )
            if short_circuit_result is not None:
                return short_circuit_result

        citizen_stated_unknown = bool(turn_context.raw_input_text) and (
            VernacularEntityParser.is_unknown_entity_reply(turn_context.raw_input_text)
        )
        # Gate 2: Intake Completeness & Reprompt Validation
        missing_entities = self._check_claim_completeness(
            effective_entities,
            attempt_count=turn_context.effective_attempt_count,
            made_entity_progress=made_entity_progress,
            citizen_stated_unknown=citizen_stated_unknown,
            session_is_tainted=turn_context.session_is_tainted,
        )
        if missing_entities:
            reprompt_result = self._build_reprompt_result(
                session_id=session_id,
                payload_id=turn_context.payload_id,
                extracted_entities=effective_entities,
                missing_entities=missing_entities,
                active_season=turn_context.resolved_season,
                previous_input_unrecognized=(
                    turn_context.effective_attempt_count > 1
                    and not made_entity_progress
                    and not turn_context.is_restart_command
                ),
                is_fresh_restart=turn_context.is_explicit_restart_confirmation,
            )
            self._persist_reprompt_or_read_only_turn(
                intake=intake,
                orchestration_result=reprompt_result,
                include_extracted_entities=True,
            )
            return reprompt_result

        is_appeal_submission = (
            effective_entities.application_intent == ApplicationIntent.SUBMIT_APPEAL
        )
        if is_appeal_submission:
            effective_entities = self._hydrate_appeal_entities_if_persisted(
                tokenized_citizen_id=intake.tokenized_citizen_id,
                extracted_entities=effective_entities,
            )

        # Gate 3: Deterministic Policy Adjudication Matrix
        governance_outcome = await self._adjudicate_claim(
            intake=intake,
            payload_id=turn_context.payload_id,
            extracted_entities=effective_entities,
            active_season=turn_context.resolved_season,
            approved_payouts_ledger=approved_payouts_ledger,
            identity_vc_proof=identity_vc_proof,
            land_vc_proof=land_vc_proof,
        )

        return await self._reserve_commit_and_execute_post_decision(
            intake=intake,
            effective_entities=effective_entities,
            governance_outcome=governance_outcome,
            resolved_season=turn_context.resolved_season,
            is_appeal_submission=is_appeal_submission,
        )

    def get_pending_extraction_context(
        self,
        session_id: str,
        *,
        attempt_count: int = 1,
    ) -> SlmExtractionContext | None:
        """Returns non-PII active pending-slot metadata for multi-turn live SLM prompts (LLM-02).

        Queries previously extracted non-PII domain slots for `session_id` and identifies the
        next missing mandatory subsidy slot (`district`, `crop_name`, or `survey_number`) so
        live structured extraction prompts can accurately resolve bare 1-2 word replies.
        """
        if self._persistence is None:
            return None
        prior_entities_raw = self._persistence.fetch_prior_session_entities(session_id)
        if not prior_entities_raw:
            return None

        collected_entities: dict[DomainEntityKey, str] = {}
        pending_slot: DomainEntityKey | None = None
        for mandatory_key in _MANDATORY_SUBSIDY_ENTITIES:
            raw_value = prior_entities_raw.get(str(mandatory_key), "").strip()
            if raw_value:
                collected_entities[mandatory_key] = raw_value
            elif pending_slot is None:
                pending_slot = mandatory_key

        if pending_slot is None and not collected_entities:
            return None
        return SlmExtractionContext(
            pending_slot=pending_slot,
            collected_entities=collected_entities,
            attempt_count=attempt_count,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _resolve_turn_attempt_context(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
        active_season: CropSeason | None,
    ) -> _TurnAttemptContext:
        """Resolves DB-authoritative attempt counters, taint state, and restart flags once."""
        session_id_text = str(intake.session_id)
        resolved_season = (
            get_active_crop_season(intake.received_at) if active_season is None else active_season
        )
        session_is_tainted = self._persistence is not None and self._persistence.is_session_tainted(
            session_id_text
        )
        db_next_attempt = (
            self._persistence.fetch_next_attempt_count(session_id_text)
            if self._persistence is not None
            else 1
        )
        authoritative_attempt_count = (
            db_next_attempt if self._persistence is not None else max(1, attempt_count)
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
            authoritative_attempt_count > 1 or raw_input_text.strip() not in {"1", "१"}
        )
        effective_attempt_count = self._resolve_effective_attempt_count(
            session_id=session_id_text,
            db_next_attempt=db_next_attempt,
            authoritative_attempt_count=authoritative_attempt_count,
            is_restart_command=is_restart_command,
        )
        return _TurnAttemptContext(
            payload_id=f"ext-{uuid.uuid4().hex[:8]}",
            resolved_season=resolved_season,
            session_is_tainted=session_is_tainted,
            raw_input_text=raw_input_text,
            authoritative_attempt_count=authoritative_attempt_count,
            effective_attempt_count=effective_attempt_count,
            is_restart_command=is_restart_command,
            is_explicit_restart_confirmation=is_explicit_restart_confirmation,
        )

    def _resolve_effective_attempt_count(
        self,
        *,
        session_id: str,
        db_next_attempt: int,
        authoritative_attempt_count: int,
        is_restart_command: bool,
    ) -> int:
        """Computes restart-aware Gate 2 reprompt budget counter for the current turn."""
        if is_restart_command:
            return 1
        if self._persistence is not None and db_next_attempt > 1:
            return self._persistence.fetch_attempts_since_last_restart(session_id)
        return authoritative_attempt_count

    def _hydrate_appeal_entities_if_persisted(
        self,
        *,
        tokenized_citizen_id: str,
        extracted_entities: ExtractedEntityPayload,
    ) -> ExtractedEntityPayload:
        """Hydrates verified parcel entities from the latest persisted claim for appeals."""
        if self._persistence is None:
            return extracted_entities
        latest_for_appeal = self._persistence.fetch_latest_citizen_claim(tokenized_citizen_id)
        if latest_for_appeal is None:
            return extracted_entities
        return self._hydrate_entities_from_claim_metadata(
            extracted_entities=extracted_entities,
            latest_claim=latest_for_appeal,
        )

    def _maybe_handle_read_only_or_ungated_intent(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
        raw_input_text: str,
        resolved_season: CropSeason,
    ) -> OrchestrationExecutionResult | None:
        """Handles status inquiries, greetings/closings, and strict context-free menu appeals."""
        if extracted_entities.application_intent == ApplicationIntent.CHECK_STATUS:
            return self._handle_status_check_inquiry(
                intake=intake,
                payload_id=payload_id,
                extracted_entities=extracted_entities,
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
            ingress_channel=intake.channel_type.upper(),
            session_status="PENDING",
        )

    def _handle_status_check_inquiry(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        payload_id: str,
        extracted_entities: ExtractedEntityPayload,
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
        resolved_season = (
            clean_optional_text(latest_claim.get("active_season"))
            or clean_optional_text(metadata_dict.get("active_season"))
            or default_season
        )
        verified_by_officer = (
            str(latest_claim.get("governance_action", "")).strip().upper()
            == GovernanceAction.MANUAL_APPROVE
        )
        status_result = OrchestrationExecutionResult(
            governance_outcome=status_outcome,
            extracted_entities=hydrated_entities,
            requires_reprompt=False,
            caseworker_ticket_id=status_outcome.escalation_case_id,
            approved_amount=resolve_statutory_sdrf_amount_inr(
                explicit_relief_amount_inr=coerce_optional_float(
                    metadata_dict.get("approval_amount")
                ),
                land_area_hectares=None,
            ),
            verified_by_officer=verified_by_officer,
            is_status_check=True,
            escalation_reason_hint=EscalationReasonHint.coerce(
                metadata_dict.get("escalation_reason_hint")
            ),
            verified_village=clean_optional_text(metadata_dict.get("verified_village")),
            verified_land_area_ha=coerce_bounded_land_area_ha(
                metadata_dict.get("verified_land_area_ha")
            ),
            verified_sdrf_amount_inr=resolve_statutory_sdrf_amount_inr(
                explicit_relief_amount_inr=coerce_optional_float(
                    metadata_dict.get("verified_sdrf_amount_inr")
                ),
                land_area_hectares=None,
            ),
            masked_farmer_id=self._format_masked_farmer_id(intake.tokenized_citizen_id),
            additional_claim_records=additional_records,
            claim_id=clean_optional_text(latest_claim.get("claim_id")),
            active_season=resolved_season,
        )
        self._persist_reprompt_or_read_only_turn(
            intake=intake,
            orchestration_result=status_result,
            include_extracted_entities=False,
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
            cleaned_value = clean_optional_text(metadata.get(metadata_key))
            if cleaned_value is not None:
                summary[target_key] = cleaned_value
        if "reference" not in summary:
            fallback_reference = clean_optional_text(metadata.get("escalation_case_id"))
            if fallback_reference is not None:
                summary["reference"] = fallback_reference
        approved_amount = resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=coerce_optional_float(metadata.get("approval_amount")),
            land_area_hectares=None,
        )
        if approved_amount is not None:
            summary["amount"] = (
                str(int(approved_amount))
                if approved_amount.is_integer()
                else f"{approved_amount:.2f}"
            )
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
            existing_txn_id = (
                clean_optional_text(latest_claim.get("disbursement_txn_id"))
                or clean_optional_text(metadata.get("disbursement_txn_id"))
                or generate_disbursement_txn_id(evaluated_timestamp)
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
            metadata.get("escalation_case_id") or generate_escalation_case_id(evaluated_timestamp)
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

    @staticmethod
    def _build_turn_base_writes(
        *,
        intake: PublicAgentStandardizedIntakePayload,
        orchestration_result: OrchestrationExecutionResult,
        is_reprompt: bool,
        include_extracted_entities: bool,
    ) -> tuple[SessionTelemetryWrite, ExtractionAttemptWrite]:
        """Builds shared telemetry and append-only extraction write DTOs for a turn."""
        extracted_entities = orchestration_result.extracted_entities
        domain_entities = extracted_entities.domain_entities if include_extracted_entities else {}
        telemetry = SessionTelemetryWrite(
            session_id=str(intake.session_id),
            tokenized_phone_hash=intake.tokenized_citizen_id,
            ingress_channel=intake.channel_type.upper(),
            session_status="PENDING" if is_reprompt else "COMPLETED",
            completed_at=None if is_reprompt else datetime.now(UTC).isoformat(),
        )
        extraction = ExtractionAttemptWrite(
            payload_id=orchestration_result.governance_outcome.payload_id,
            raw_unstructured_text=(
                extracted_entities.resolved_transcript or intake.unprocessed_input_content
            ),
            extraction_confidence=float(extracted_entities.ai_confidence_score),
            processing_state="STAGED" if is_reprompt else "COMMITTED",
            extracted_district=clean_optional_text(domain_entities.get(DomainEntityKey.DISTRICT)),
            extracted_crop_type=clean_optional_text(domain_entities.get(DomainEntityKey.CROP_NAME)),
            extracted_survey_number=clean_optional_text(
                domain_entities.get(DomainEntityKey.SURVEY_NUMBER)
            ),
        )
        return telemetry, extraction

    def _persist_reprompt_or_read_only_turn(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        orchestration_result: OrchestrationExecutionResult,
        include_extracted_entities: bool,
    ) -> None:
        """Atomically persists telemetry and append-only extraction turn without ledger mutation."""
        if self._persistence is None:
            return

        telemetry, extraction = self._build_turn_base_writes(
            intake=intake,
            orchestration_result=orchestration_result,
            is_reprompt=orchestration_result.requires_reprompt,
            include_extracted_entities=include_extracted_entities,
        )
        self._persistence.persist_orchestration_turn_atomic(
            telemetry=telemetry,
            extraction=extraction,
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
        if self._has_completeness_bypass_flag(
            extracted,
            citizen_stated_unknown=citizen_stated_unknown,
            session_is_tainted=session_is_tainted,
        ):
            return []

        if extracted.application_intent != ApplicationIntent.APPLY_SUBSIDY:
            return []

        missing_entities = self._list_missing_mandatory_entities(extracted)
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

    @staticmethod
    def _has_completeness_bypass_flag(
        extracted: ExtractedEntityPayload,
        *,
        citizen_stated_unknown: bool,
        session_is_tainted: bool,
    ) -> bool:
        """Returns True when Gate 2 reprompts must be bypassed in favor of direct adjudication."""
        return (
            extracted.is_adversarial_attempt
            or extracted.is_structured_menu_bypass
            or citizen_stated_unknown
            or session_is_tainted
        )

    @staticmethod
    def _list_missing_mandatory_entities(extracted: ExtractedEntityPayload) -> list[str]:
        """Returns missing or blank mandatory subsidy entity key names in canonical order."""
        return [
            key.value
            for key in _MANDATORY_SUBSIDY_ENTITIES
            if key not in extracted.domain_entities
            or not str(extracted.domain_entities[key]).strip()
        ]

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
    def _build_request_more_info_outcome(
        *,
        session_id: str,
        payload_id: str,
        ai_confidence_score: float,
    ) -> GovernanceOutcomePayload:
        """Creates a standard non-terminal REQUEST_MORE_INFO governance outcome."""
        evaluated_at = datetime.now(UTC)
        return GovernanceOutcomePayload(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            escalation_case_id=generate_escalation_case_id(evaluated_at),
            evaluated_at=evaluated_at,
        )

    @classmethod
    def _build_greeting_menu_result(
        cls,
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
        greeting_outcome = cls._build_request_more_info_outcome(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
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

    @classmethod
    def _build_no_claim_to_appeal_result(
        cls,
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
        appeal_outcome = cls._build_request_more_info_outcome(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
        )
        return OrchestrationExecutionResult(
            governance_outcome=appeal_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=False,
            reprompt_message=appeal_message,
            is_no_claim_to_appeal=True,
            active_season=resolved_season,
        )

    @classmethod
    def _build_no_active_claim_result(
        cls,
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
        status_outcome = cls._build_request_more_info_outcome(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
        )
        return OrchestrationExecutionResult(
            governance_outcome=status_outcome,
            extracted_entities=extracted_entities,
            requires_reprompt=False,
            reprompt_message=status_message,
            is_no_active_claim_status=True,
            active_season=resolved_season,
        )

    @classmethod
    def _build_reprompt_result(  # noqa: PLR0913
        cls,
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
        reprompt_outcome = cls._build_request_more_info_outcome(
            session_id=session_id,
            payload_id=payload_id,
            ai_confidence_score=extracted_entities.ai_confidence_score,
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

    async def _reserve_commit_and_execute_post_decision(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        effective_entities: ExtractedEntityPayload,
        governance_outcome: GovernanceOutcomePayload,
        resolved_season: CropSeason,
        is_appeal_submission: bool,
    ) -> OrchestrationExecutionResult:
        """Executes reserve-before-pay atomic persistence, dedup fallback, and payout settlement."""
        final_result, case_review_payload = self._assemble_adjudicated_result(
            intake=intake,
            effective_entities=effective_entities,
            governance_outcome=governance_outcome,
            resolved_season=resolved_season,
            is_appeal_submission=is_appeal_submission,
        )

        if self._persistence is not None:
            final_result = self._persist_adjudicated_result_or_handle_race(
                intake=intake,
                orchestration_result=final_result,
                active_season=resolved_season,
                case_review_payload=case_review_payload,
            )
        elif case_review_payload is not None:
            (
                _was_staged,
                canonical_case_id,
            ) = await self._case_service.stage_or_reuse_incident_ticket(case_review_payload)
            final_result = self._sync_canonical_identifiers(
                final_result,
                canonical_case_id=canonical_case_id,
                canonical_claim_id=self._case_service.get_case_claim_id(canonical_case_id),
            )

        if not final_result.governance_outcome.governance_action.is_approval:
            return final_result

        return await self._dispatch_and_reconcile_disbursement(final_result)

    def _assemble_adjudicated_result(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        effective_entities: ExtractedEntityPayload,
        governance_outcome: GovernanceOutcomePayload,
        resolved_season: CropSeason,
        is_appeal_submission: bool,
    ) -> tuple[OrchestrationExecutionResult, CaseworkerCaseReviewPayload | None]:
        """Resolves statutory SDRF payout basis, builds result, and prepares escalation payload."""
        verified_village, verified_area_ha, parcel_sdrf_amount = self._resolve_parcel_context(
            governance_outcome.land_verification_result
        )
        missing_payout_basis = (
            governance_outcome.governance_action.is_approval and parcel_sdrf_amount is None
        )
        effective_outcome = (
            self._escalate_missing_payout_basis(governance_outcome)
            if missing_payout_basis
            else governance_outcome
        )
        claim_id = generate_claim_id()
        is_review = effective_outcome.governance_action.is_review
        escalation_hint = (
            self._resolve_escalation_reason_hint(
                effective_entities,
                governance_outcome=effective_outcome,
                is_appeal=is_appeal_submission,
                missing_payout_basis=missing_payout_basis,
            )
            if is_review
            else None
        )
        adjudicated_result = OrchestrationExecutionResult(
            governance_outcome=effective_outcome,
            extracted_entities=effective_entities,
            requires_reprompt=False,
            caseworker_ticket_id=effective_outcome.escalation_case_id if is_review else None,
            approved_amount=(
                parcel_sdrf_amount if effective_outcome.governance_action.is_approval else None
            ),
            is_appeal_submission=is_appeal_submission and is_review,
            escalation_reason_hint=escalation_hint,
            verified_village=verified_village,
            verified_land_area_ha=verified_area_ha,
            verified_sdrf_amount_inr=parcel_sdrf_amount,
            masked_farmer_id=self._format_masked_farmer_id(intake.tokenized_citizen_id),
            claim_id=claim_id,
            active_season=resolved_season,
        )
        case_review_payload = (
            self._build_caseworker_review_payload(
                intake=intake,
                orchestration_result=adjudicated_result,
            )
            if is_review and effective_outcome.escalation_case_id
            else None
        )
        return adjudicated_result, case_review_payload

    def _persist_adjudicated_result_or_handle_race(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        orchestration_result: OrchestrationExecutionResult,
        active_season: CropSeason,
        case_review_payload: CaseworkerCaseReviewPayload | None,
    ) -> OrchestrationExecutionResult:
        """Commits adjudicated turn atomically; converts UNIQUE index races into AUTO_REJECT."""
        try:
            commit_result = self._commit_adjudicated_turn_atomic(
                intake=intake,
                orchestration_result=orchestration_result,
                active_season=active_season,
                case_review_payload=case_review_payload,
            )
        except DuplicateApprovedClaimError as duplicate_claim_error:
            logger.warning(
                "Reserve-before-pay UNIQUE conflict (%s) on session=%s season=%s; rejecting",
                duplicate_claim_error.conflict_scope,
                intake.session_id,
                active_season,
            )
            duplicate_outcome = self._build_concurrent_duplicate_rejection_outcome(
                orchestration_result.governance_outcome,
                conflict_scope=duplicate_claim_error.conflict_scope,
            )
            rejection_result = orchestration_result.as_concurrent_duplicate_rejection(
                duplicate_outcome,
                active_season=active_season,
            )
            self._commit_adjudicated_turn_atomic(
                intake=intake,
                orchestration_result=rejection_result,
                active_season=active_season,
                case_review_payload=None,
            )
            return rejection_result

        synced_result = self._sync_canonical_identifiers(
            orchestration_result,
            canonical_case_id=commit_result.canonical_case_id,
            canonical_claim_id=commit_result.canonical_claim_id,
        )
        if case_review_payload is not None:
            self._case_service.mirror_committed_ticket_in_memory(
                case_review=case_review_payload,
                canonical_case_id=synced_result.caseworker_ticket_id,
                canonical_claim_id=synced_result.claim_id,
            )
        return synced_result

    async def _dispatch_and_reconcile_disbursement(
        self,
        approved_result: OrchestrationExecutionResult,
    ) -> OrchestrationExecutionResult:
        """Dispatches payment post-reservation and persists synchronous callback outcomes."""
        disbursement_callback = await self._payment_rail.initiate_disbursement(
            approved_result.governance_outcome
        )
        if disbursement_callback is None:
            return approved_result

        expected_txn_id = approved_result.governance_outcome.disbursement_txn_id
        txn_matches = expected_txn_id is not None and (
            disbursement_callback.disbursement_txn_id == expected_txn_id
        )
        reconciled = txn_matches and (
            self._persistence is None
            or self._persistence.reconcile_disbursement_callback(disbursement_callback)
        )
        if not reconciled:
            logger.warning(
                "Synchronous disbursement callback rejected for claim=%s expected_txn=%s "
                "callback_txn=%s status=%s",
                approved_result.claim_id,
                expected_txn_id,
                disbursement_callback.disbursement_txn_id,
                disbursement_callback.disbursement_status,
            )
            return self._build_unreconciled_disbursement_result(approved_result)

        updated_outcome = approved_result.governance_outcome.model_copy(
            update={"disbursement_status": disbursement_callback.disbursement_status}
        )
        return replace(
            approved_result,
            governance_outcome=updated_outcome,
            disbursement_callback=disbursement_callback,
        )

    def _build_unreconciled_disbursement_result(
        self,
        approved_result: OrchestrationExecutionResult,
    ) -> OrchestrationExecutionResult:
        """Returns authoritative persisted disbursement status when a sync callback is rejected."""
        persisted_claim = (
            self._persistence.fetch_claim_by_id(approved_result.claim_id)
            if self._persistence is not None and approved_result.claim_id is not None
            else None
        )
        persisted_status = (
            self._coerce_disbursement_status(persisted_claim.get("disbursement_status"))
            if persisted_claim is not None
            else approved_result.governance_outcome.disbursement_status
        )
        persisted_outcome = approved_result.governance_outcome.model_copy(
            update={"disbursement_status": persisted_status}
        )
        return replace(
            approved_result,
            governance_outcome=persisted_outcome,
            disbursement_callback=None,
        )

    @staticmethod
    def _sync_canonical_identifiers(
        orchestration_result: OrchestrationExecutionResult,
        *,
        canonical_case_id: str | None,
        canonical_claim_id: str | None,
    ) -> OrchestrationExecutionResult:
        """Synchronizes reused open ticket case_id and canonical claim_id onto the result."""
        updated_result = orchestration_result
        if (
            canonical_case_id is not None
            and canonical_case_id != updated_result.caseworker_ticket_id
        ):
            synced_outcome = updated_result.governance_outcome.model_copy(
                update={"escalation_case_id": canonical_case_id}
            )
            updated_result = replace(
                updated_result,
                governance_outcome=synced_outcome,
                caseworker_ticket_id=canonical_case_id,
            )
        if canonical_claim_id is not None and canonical_claim_id != updated_result.claim_id:
            updated_result = replace(updated_result, claim_id=canonical_claim_id)
        return updated_result

    @staticmethod
    def _escalate_missing_payout_basis(
        governance_outcome: GovernanceOutcomePayload,
    ) -> GovernanceOutcomePayload:
        """Converts an AUTO_APPROVE lacking statutory SDRF amount/area into manual review."""
        payout_check = {
            "step": "9b",
            "check_name": "Statutory SDRF Payout Basis",
            "status": "ESCALATE",
            "mode": "LIVE_GUARD",
            "detail": (
                "Cadastral verification lacked a valid statutory SDRF payout within policy "
                "bounds; escalated to officer review instead of fabricating or exceeding limits."
            ),
        }
        return GovernanceOutcomePayload(
            session_id=governance_outcome.session_id,
            payload_id=governance_outcome.payload_id,
            ai_confidence_score=governance_outcome.ai_confidence_score,
            eligibility_status=EligibilityStatus.REQUIRES_REVIEW,
            governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
            escalation_case_id=generate_escalation_case_id(governance_outcome.evaluated_at),
            crop_verification_source=governance_outcome.crop_verification_source,
            crop_verification_status=governance_outcome.crop_verification_status,
            evaluated_at=governance_outcome.evaluated_at,
            verification_checks=[*governance_outcome.verification_checks, payout_check],
            land_verification_result=governance_outcome.land_verification_result,
        )

    @staticmethod
    def _build_concurrent_duplicate_rejection_outcome(
        governance_outcome: GovernanceOutcomePayload,
        *,
        conflict_scope: str,
    ) -> GovernanceOutcomePayload:
        """Builds a deterministic AUTO_REJECT outcome after a DB partial UNIQUE index conflict."""
        conflict_check = {
            "step": "9c",
            "check_name": "Atomic Ledger Reserve-Before-Pay Guard",
            "status": "FAIL",
            "mode": "DB_RULE",
            "detail": (
                f"Database partial UNIQUE index ({conflict_scope}) blocked concurrent duplicate "
                "APPROVED claim; zero disbursement dispatched."
            ),
        }
        return GovernanceOutcomePayload(
            session_id=governance_outcome.session_id,
            payload_id=governance_outcome.payload_id,
            ai_confidence_score=governance_outcome.ai_confidence_score,
            eligibility_status=EligibilityStatus.INELIGIBLE,
            governance_action=GovernanceAction.AUTO_REJECT,
            rejection_reason=RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON,
            crop_verification_source=governance_outcome.crop_verification_source,
            crop_verification_status=governance_outcome.crop_verification_status,
            evaluated_at=governance_outcome.evaluated_at,
            verification_checks=[*governance_outcome.verification_checks, conflict_check],
            land_verification_result=governance_outcome.land_verification_result,
        )

    def _build_caseworker_review_payload(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        orchestration_result: OrchestrationExecutionResult,
    ) -> CaseworkerCaseReviewPayload:
        """Builds an officer review payload with immutable claim_id and canonical parcel info."""
        governance_outcome = orchestration_result.governance_outcome
        extracted_entities = orchestration_result.extracted_entities
        missing_payout_basis = (
            orchestration_result.escalation_reason_hint
            == EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS
        )
        escalation_case_id = str(governance_outcome.escalation_case_id)
        ticket_entities: DomainEntities = dict(extracted_entities.domain_entities)
        resolved_district, _resolved_crop, resolved_survey = self._resolve_verified_parcel_fields(
            orchestration_result
        )
        if resolved_district:
            ticket_entities[DomainEntityKey.DISTRICT] = resolved_district
        if resolved_survey:
            ticket_entities[DomainEntityKey.SURVEY_NUMBER] = (
                resolve_citizen_survey_display(resolved_survey) or resolved_survey
            )

        return CaseworkerCaseReviewPayload(
            escalation_case_id=escalation_case_id,
            claim_id=orchestration_result.claim_id,
            session_id=intake.session_id,
            payload_id=governance_outcome.payload_id,
            tokenized_citizen_id=intake.tokenized_citizen_id,
            application_intent=extracted_entities.application_intent,
            extracted_entities=ticket_entities,
            unprocessed_input_content=intake.unprocessed_input_content,
            escalation_reason=self._resolve_escalation_reason(
                extracted_entities,
                governance_outcome=governance_outcome,
                missing_payout_basis=missing_payout_basis,
            ),
            staged_at=datetime.now(UTC),
        )

    @classmethod
    def _resolve_escalation_reason(
        cls,
        extracted_entities: ExtractedEntityPayload,
        *,
        governance_outcome: GovernanceOutcomePayload | None = None,
        missing_payout_basis: bool = False,
    ) -> EscalationReasonCode:
        """Determines the structured escalation reason for a caseworker review ticket."""
        if missing_payout_basis:
            return EscalationReasonCode.POLICY_REVIEW_REQUIRED
        if extracted_entities.is_adversarial_attempt:
            return EscalationReasonCode.ADVERSARIAL_ATTEMPT_FLAGGED
        if extracted_entities.application_intent in (
            ApplicationIntent.SUBMIT_APPEAL,
            ApplicationIntent.GRIEVANCE_REDIRECTION,
        ):
            return EscalationReasonCode.POLICY_REVIEW_REQUIRED
        if cls._has_missing_mandatory_entities(extracted_entities):
            return EscalationReasonCode.MISSING_MANDATORY_ENTITIES
        if cls._requires_crop_policy_review(extracted_entities, governance_outcome):
            return EscalationReasonCode.POLICY_REVIEW_REQUIRED
        return EscalationReasonCode.LOW_AI_CONFIDENCE

    @staticmethod
    def _has_missing_mandatory_entities(extracted_entities: ExtractedEntityPayload) -> bool:
        """Returns True when an APPLY_SUBSIDY payload lacks any mandatory domain entity."""
        if extracted_entities.application_intent != ApplicationIntent.APPLY_SUBSIDY:
            return False
        return any(
            key not in extracted_entities.domain_entities
            or not str(extracted_entities.domain_entities[key]).strip()
            for key in _MANDATORY_SUBSIDY_ENTITIES
        )

    @staticmethod
    def _requires_crop_policy_review(
        extracted_entities: ExtractedEntityPayload,
        governance_outcome: GovernanceOutcomePayload | None,
    ) -> bool:
        """Returns True when crop survey status or high-confidence evidence needs policy review."""
        if governance_outcome is None:
            return False
        crop_status = governance_outcome.crop_verification_status
        if crop_status is not None and crop_status.requires_human_escalation:
            return True
        return (
            governance_outcome.crop_verification_source is not None
            and extracted_entities.ai_confidence_score >= _AUTO_APPROVE_CONFIDENCE_THRESHOLD
        )

    def _commit_adjudicated_turn_atomic(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        orchestration_result: OrchestrationExecutionResult,
        active_season: CropSeason,
        case_review_payload: CaseworkerCaseReviewPayload | None,
    ) -> AtomicTurnCommitResult:
        """Persists telemetry, extraction, governance ledger, and review ticket atomically."""
        if self._persistence is None:
            return AtomicTurnCommitResult()

        outcome = orchestration_result.governance_outcome
        telemetry, extraction = self._build_turn_base_writes(
            intake=intake,
            orchestration_result=orchestration_result,
            is_reprompt=False,
            include_extracted_entities=True,
        )
        application_status, metadata_dictionary = self._build_persisted_governance_metadata(
            orchestration_result=orchestration_result,
            active_season=active_season,
        )
        disbursement_state = (
            str(outcome.disbursement_status) if outcome.disbursement_status is not None else None
        )
        claim_identifier = orchestration_result.claim_id or generate_claim_id()
        ticket_row = (
            self._case_service.prepare_new_ticket_row(case_review_payload)
            if case_review_payload is not None
            else None
        )
        return self._persistence.persist_orchestration_turn_atomic(
            telemetry=telemetry,
            extraction=extraction,
            governance=GovernanceDecisionWrite(
                claim_id=claim_identifier,
                payload_id=outcome.payload_id,
                tokenized_identity_hash=intake.tokenized_citizen_id,
                application_status=application_status,
                claimant_eligibility_status=str(outcome.eligibility_status),
                governance_action=str(outcome.governance_action),
                evaluated_at=outcome.evaluated_at.isoformat(),
                disbursement_status=disbursement_state,
                governance_metadata=metadata_dictionary,
                active_season=active_season,
            ),
            caseworker_ticket=ticket_row,
        )

    @classmethod
    def _build_persisted_governance_metadata(
        cls,
        *,
        orchestration_result: OrchestrationExecutionResult,
        active_season: CropSeason,
    ) -> tuple[str, dict[str, object]]:
        """Builds application_status and structured JSON metadata for ledger persistence."""
        outcome = orchestration_result.governance_outcome
        resolved_district, resolved_crop, resolved_survey = cls._resolve_verified_parcel_fields(
            orchestration_result
        )
        metadata_dictionary: dict[str, object] = {
            "reviewer_id": "SYSTEM:GATE3_ADJUDICATOR",
            "active_season": active_season,
        }
        land_result = outcome.land_verification_result
        entitled_land = land_result if land_result is not None and land_result.is_entitled else None
        verified_sdrf_rate = (
            entitled_land.sdrf_rate_per_ha_inr if entitled_land is not None else None
        )
        # Persist explicit sentinel when an entitled parcel failed statutory payout bounds (e.g.
        # above MAX_SDRF_APPROVAL_AMOUNT_INR) so OfficerCasePresenter does not fall back to
        # irrigated area*rate or offline store estimates when another hint (e.g. DCS_PENDING) wins.
        payout_basis_unavailable = (
            True
            if entitled_land is not None
            and orchestration_result.verified_sdrf_amount_inr is None
            and (
                entitled_land.sdrf_relief_amount_inr is not None
                or entitled_land.land_area_hectares is not None
            )
            else None
        )
        optional_fields: tuple[tuple[str, object], ...] = (
            ("verified_district", resolved_district),
            ("verified_crop_name", resolved_crop),
            ("verified_survey_number", resolved_survey),
            (
                "crop_verification_source",
                str(outcome.crop_verification_source)
                if outcome.crop_verification_source is not None
                else None,
            ),
            (
                "crop_verification_status",
                str(outcome.crop_verification_status)
                if outcome.crop_verification_status is not None
                else None,
            ),
            ("verified_village", orchestration_result.verified_village),
            ("verified_land_area_ha", orchestration_result.verified_land_area_ha),
            ("verified_sdrf_rate_per_ha_inr", verified_sdrf_rate),
            ("verified_sdrf_amount_inr", orchestration_result.verified_sdrf_amount_inr),
            ("sdrf_payout_basis_unavailable", payout_basis_unavailable),
            ("escalation_reason_hint", orchestration_result.escalation_reason_hint),
        )
        for field_key, field_value in optional_fields:
            if field_value is not None:
                metadata_dictionary[field_key] = field_value

        if outcome.verification_checks:
            metadata_dictionary["verification_checks"] = outcome.verification_checks
        return cls._finalize_governance_status_metadata(
            orchestration_result=orchestration_result,
            metadata_dictionary=metadata_dictionary,
        )

    @staticmethod
    def _resolve_verified_parcel_fields(
        orchestration_result: OrchestrationExecutionResult,
    ) -> tuple[str | None, str | None, str | None]:
        """Resolves authoritative district, crop, and survey metadata with land_record fallback."""
        domain_entities = orchestration_result.extracted_entities.domain_entities
        extracted_district = clean_optional_text(domain_entities.get(DomainEntityKey.DISTRICT))
        extracted_crop = clean_optional_text(domain_entities.get(DomainEntityKey.CROP_NAME))
        extracted_survey = clean_optional_text(domain_entities.get(DomainEntityKey.SURVEY_NUMBER))
        land_result = orchestration_result.governance_outcome.land_verification_result
        if land_result is None or not land_result.is_entitled:
            return extracted_district, extracted_crop, extracted_survey
        resolved_district = land_result.district or extracted_district
        resolved_survey = (
            land_result.citizen_survey_number or land_result.land_record_id or extracted_survey
        )
        return resolved_district, extracted_crop, resolved_survey

    @staticmethod
    def _finalize_governance_status_metadata(
        *,
        orchestration_result: OrchestrationExecutionResult,
        metadata_dictionary: dict[str, object],
    ) -> tuple[str, dict[str, object]]:
        """Attaches terminal status-specific metadata fields and returns ledger status string."""
        outcome = orchestration_result.governance_outcome
        if outcome.governance_action.is_approval:
            if orchestration_result.approved_amount is None:
                raise ValueError(
                    "Cannot persist APPROVED governance decision without authoritative SDRF amount."
                )
            metadata_dictionary["approval_amount"] = orchestration_result.approved_amount
            if outcome.disbursement_txn_id:
                metadata_dictionary["disbursement_txn_id"] = outcome.disbursement_txn_id
            return "APPROVED", metadata_dictionary
        if outcome.governance_action.is_rejection:
            metadata_dictionary["rejection_reason"] = (
                str(outcome.rejection_reason) if outcome.rejection_reason else "INELIGIBLE_CLAIM"
            )
            return "REJECTED", metadata_dictionary
        if outcome.escalation_case_id:
            metadata_dictionary["escalation_case_id"] = outcome.escalation_case_id
        return "UNDER_REVIEW", metadata_dictionary

    @staticmethod
    def _resolve_parcel_context(
        land_result: LandVerificationResult | None,
    ) -> tuple[str | None, float | None, float | None]:
        """Resolves verified revenue village, land area (ha), and statutory SDRF payout amount."""
        if land_result is None or not land_result.is_entitled:
            return None, None, None

        village_label: str | None = None
        if land_result.village and land_result.taluka:
            village_label = f"{land_result.village} ({land_result.taluka})"
        elif land_result.village:
            village_label = land_result.village

        sdrf_amount = resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=land_result.sdrf_relief_amount_inr,
            land_area_hectares=land_result.land_area_hectares,
            rate_per_hectare_inr=land_result.sdrf_rate_per_ha_inr,
        )
        return village_label, land_result.land_area_hectares, sdrf_amount

    @staticmethod
    def _format_masked_farmer_id(tokenized_citizen_id: str) -> str:
        """Builds a non-PII numeric masked AgriStack Farmer ID suffix from the HMAC token."""
        return format_masked_farmer_id(tokenized_citizen_id)

    @staticmethod
    def _resolve_escalation_reason_hint(
        extracted_entities: ExtractedEntityPayload,
        *,
        governance_outcome: GovernanceOutcomePayload,
        is_appeal: bool,
        missing_payout_basis: bool = False,
    ) -> EscalationReasonHint:
        """Derives a plain-language escalation trigger hint for citizen review notifications."""
        if missing_payout_basis:
            return EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS
        if is_appeal:
            return EscalationReasonHint.APPEAL
        if governance_outcome.crop_verification_status == CropVerificationStatus.PENDING_SURVEY:
            return EscalationReasonHint.DCS_PENDING
        if governance_outcome.crop_verification_status == CropVerificationStatus.DISPUTED:
            return EscalationReasonHint.DCS_DISPUTED
        raw_survey = extracted_entities.domain_entities.get(DomainEntityKey.SURVEY_NUMBER)
        if not raw_survey or not str(raw_survey).strip():
            return EscalationReasonHint.UNKNOWN_KHASRA
        return EscalationReasonHint.VERIFICATION_NEEDED
