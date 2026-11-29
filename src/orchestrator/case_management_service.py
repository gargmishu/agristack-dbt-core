"""Layer 4 Governance Engine: Caseworker Case Management Service.

Coordinates incident review ticket lifecycle, district caseworker review queues,
and officer adjudication workflows for escalated claims.

Why locate case management in Layer 4 Orchestrator?
Governs internal domain escalation staging (Flow 2), caseworker review queues, officer
audit logging, and citizen clarification resolution loops within Layer 4 Governance.
It interacts with external social protection registries strictly as an external DPI
boundary client for OpenSPP synchronization.

See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 3.2)
See: decisions/step3.1_foundational_mock_boundaries.md (Section 3.3)
See: roadmap.md (Phase 3 Step 3.3 Layer 4 Brain)
"""

import json
import logging
from datetime import UTC, datetime

from src.data_models.caseworker import (
    CaseworkerCaseReviewPayload,
    CaseworkerReviewOutcomePayload,
    CitizenClarificationPayload,
)
from src.data_models.common import ApplicationStatus, GovernanceAction
from src.services.dpi import (
    BeneficiaryRegistryService,
    create_beneficiary_registry_service,
)
from src.services.persistence import CaseworkerTicketRow, LedgerPersistenceService

logger = logging.getLogger(__name__)

__all__ = ["CaseManagementService"]


class CaseManagementService:
    """Service governing caseworker review ticket queues and manual adjudication workflows.

    Maintains incident review ticket staging, queue queries, and officer adjudication
    determinations. When initialized with a `LedgerPersistenceService`, persists all staged
    tickets, citizen clarifications, and officer review audit outcomes durably in the
    relational `caseworker_review_queue` table so no tickets are lost across server restarts.

    See: decisions/step2.3_governance_flows_and_state_transitions.md (Section 3.2)
    """

    def __init__(
        self,
        beneficiary_service: BeneficiaryRegistryService | None = None,
        *,
        ledger_persistence_service: LedgerPersistenceService | None = None,
    ) -> None:
        """Initializes case management service with external beneficiary and ledger connectors.

        Args:
            beneficiary_service: Beneficiary enrollment platform service connector.
            ledger_persistence_service: Optional relational ledger backing `caseworker_review_queue`
                for restart-durable officer HITL queues.
        """
        self._beneficiary_service = beneficiary_service or create_beneficiary_registry_service()
        self._persistence = ledger_persistence_service
        self._staged_cases: dict[str, CaseworkerCaseReviewPayload] = {}
        self._case_records: dict[str, CaseworkerCaseReviewPayload] = {}
        self._case_statuses: dict[str, ApplicationStatus] = {}
        self._review_audit_log: dict[str, list[CaseworkerReviewOutcomePayload]] = {}

    async def stage_or_reuse_incident_ticket(
        self, case_review: CaseworkerCaseReviewPayload
    ) -> tuple[bool, str]:
        """Stages a ticket or returns `(False, existing_case_id)` if already staged or open.

        Enforces the single-open-ticket-per-session invariant uniformly across relational and
        in-memory modes, preserves existing tickets already beyond `UNDER_REVIEW`, and hydrates
        durable officer audit entries from persistence before any write.
        """
        logger.info(
            "Staging incident review ticket=%s session=%s reason=%s",
            case_review.escalation_case_id,
            case_review.session_id,
            case_review.escalation_reason,
        )
        if self._persistence is not None:
            ticket_row = self._build_ticket_row(
                case_review=case_review,
                case_status=ApplicationStatus.UNDER_REVIEW,
                audit_entries=self.list_review_audit_entries(case_review.escalation_case_id),
            )
            was_staged, canonical_case_id = self._persistence.stage_caseworker_ticket_if_open_slot(
                ticket_row
            )
            if not was_staged:
                logger.info(
                    "Session=%s already has officer ticket=%s; preserving existing ticket.",
                    case_review.session_id,
                    canonical_case_id,
                )
            return was_staged, canonical_case_id

        existing_same_status = self._case_statuses.get(case_review.escalation_case_id)
        if (
            existing_same_status is not None
            and existing_same_status != ApplicationStatus.UNDER_REVIEW
        ):
            logger.info(
                "Ticket=%s already in status=%s; preserving existing ticket without overwriting.",
                case_review.escalation_case_id,
                existing_same_status,
            )
            return False, case_review.escalation_case_id

        existing_open_case_id = self.get_open_ticket_id_for_session(str(case_review.session_id))
        if (
            existing_open_case_id is not None
            and existing_open_case_id != case_review.escalation_case_id
        ):
            logger.info(
                "Session=%s already has open officer ticket=%s; preserving existing ticket.",
                case_review.session_id,
                existing_open_case_id,
            )
            return False, existing_open_case_id

        self._staged_cases[case_review.escalation_case_id] = case_review
        self._case_records[case_review.escalation_case_id] = case_review
        self._case_statuses[case_review.escalation_case_id] = ApplicationStatus.UNDER_REVIEW
        return True, case_review.escalation_case_id

    def get_open_ticket_id_for_session(self, session_id: str) -> str | None:
        """Returns the escalation_case_id of an open ticket for session_id, if one exists."""
        if self._persistence is not None:
            existing_ticket = self._persistence.fetch_open_caseworker_ticket_for_session(session_id)
            return (
                str(existing_ticket["escalation_case_id"]) if existing_ticket is not None else None
            )
        for existing_case_id, existing_review in self._case_records.items():
            if existing_review.session_id == session_id and self._case_statuses.get(
                existing_case_id
            ) in (ApplicationStatus.UNDER_REVIEW, ApplicationStatus.INFO_REQUESTED):
                return existing_case_id
        return None

    def get_staged_case(self, escalation_case_id: str) -> CaseworkerCaseReviewPayload | None:
        """Retrieves a staged case review payload by escalation incident ticket ID.

        Args:
            escalation_case_id: The unique incident case ticket identifier string.

        Returns:
            CaseworkerCaseReviewPayload if found, None otherwise.
        """
        if self._persistence is not None:
            hydrated = self._hydrate_case_from_db(escalation_case_id)
            if hydrated is None:
                return None
            case_payload, case_status, _ = hydrated
            return case_payload if case_status == ApplicationStatus.UNDER_REVIEW else None
        return self._staged_cases.get(escalation_case_id)

    def list_staged_cases(self) -> list[CaseworkerCaseReviewPayload]:
        """Returns all currently staged caseworker incident review tickets.

        Returns:
            List of all staged CaseworkerCaseReviewPayload instances.
        """
        if self._persistence is not None:
            rows = self._persistence.fetch_caseworker_tickets(
                case_status=ApplicationStatus.UNDER_REVIEW.value
            )
            return [
                self._deserialize_case_payload(
                    row["case_payload_json"],
                    tokenized_citizen_id=str(row["tokenized_citizen_id"]),
                )
                for row in rows
            ]
        return list(self._staged_cases.values())

    def get_case_status(self, escalation_case_id: str) -> ApplicationStatus | None:
        """Returns the current lifecycle status for a staged or reviewed case.

        Args:
            escalation_case_id: The unique incident case ticket identifier string.

        Returns:
            Current ApplicationStatus enum value if case exists, None otherwise.
        """
        if self._persistence is not None:
            hydrated = self._hydrate_case_from_db(escalation_case_id)
            return hydrated[1] if hydrated is not None else None
        return self._case_statuses.get(escalation_case_id)

    def list_review_audit_entries(
        self, escalation_case_id: str
    ) -> list[CaseworkerReviewOutcomePayload]:
        """Returns a chronological copy of the audit history for one escalation case.

        Args:
            escalation_case_id: The unique incident case ticket identifier string.

        Returns:
            List of CaseworkerReviewOutcomePayload entries in chronological order.
        """
        if self._persistence is not None:
            hydrated = self._hydrate_case_from_db(escalation_case_id)
            return list(hydrated[2]) if hydrated is not None else []
        return list(self._review_audit_log.get(escalation_case_id, []))

    def get_citizen_clarification(self, escalation_case_id: str) -> str | None:
        """Returns the latest citizen clarification recorded for an escalation case.

        Args:
            escalation_case_id: The unique incident case ticket identifier string.

        Returns:
            Latest clarification text string if available, None otherwise.
        """
        clarifications = self.get_citizen_clarifications(escalation_case_id)
        return clarifications[-1].text if clarifications else None

    def get_citizen_clarifications(
        self, escalation_case_id: str
    ) -> list[CitizenClarificationPayload]:
        """Returns a copy of all citizen clarifications recorded for an escalation case.

        Args:
            escalation_case_id: The unique incident case ticket identifier string.

        Returns:
            List of CitizenClarificationPayload objects in historical order.
        """
        if self._persistence is not None:
            hydrated = self._hydrate_case_from_db(escalation_case_id)
            return list(hydrated[0].clarification_history) if hydrated is not None else []
        case_record = self._case_records.get(escalation_case_id)
        return list(case_record.clarification_history) if case_record else []

    async def process_officer_review(self, review_outcome: CaseworkerReviewOutcomePayload) -> bool:
        """Processes officer review outcome submitted from the caseworker dashboard.

        Validates review action constraints, updates case lifecycle state, and records
        officer justification notes into the audit trail.

        Args:
            review_outcome: Validated CaseworkerReviewOutcomePayload instance.

        Returns:
            True if the review decision was processed successfully, False if the case was
            not staged or the action is unsupported.
        """
        case_id = review_outcome.escalation_case_id
        staged_case = self.get_staged_case(case_id)
        if staged_case is None:
            logger.warning("Cannot process review for unstaged ticket=%s", case_id)
            return False

        next_status_by_action = {
            GovernanceAction.MANUAL_APPROVE: ApplicationStatus.APPROVED,
            GovernanceAction.MANUAL_REJECT: ApplicationStatus.REJECTED,
            GovernanceAction.REQUEST_MORE_INFO: ApplicationStatus.INFO_REQUESTED,
        }
        next_status = next_status_by_action.get(review_outcome.governance_action)
        if next_status is None:
            return False

        logger.info(
            "Processing officer review ticket=%s action=%s by reviewer=%s",
            case_id,
            review_outcome.governance_action,
            review_outcome.reviewer_id,
        )
        updated_audit_entries = [*self.list_review_audit_entries(case_id), review_outcome]
        self._case_records[case_id] = staged_case
        self._case_statuses[case_id] = next_status
        self._review_audit_log[case_id] = updated_audit_entries
        self._staged_cases.pop(case_id, None)
        self._persist_case_state(
            case_review=staged_case,
            case_status=next_status,
            audit_entries=updated_audit_entries,
        )
        return True

    async def resolve_citizen_clarification(
        self, escalation_case_id: str, citizen_clarification_text: str
    ) -> bool:
        """Handles a citizen response to a request-for-more-info case.

        This is the orchestration entrypoint for the citizen follow-up workflow.
        It validates the incoming reply, records that the clarification was received,
        and transitions the case back into the review queue for caseworker adjudication.

        Args:
            escalation_case_id: Incident ticket ID (SPP-CASE-YYYY-XXXXXX).
            citizen_clarification_text: Citizen text reply provided over conversational
            channel.

        Returns:
            True if the response was accepted and queued for re-review, False otherwise.
        """
        if not escalation_case_id.strip() or not citizen_clarification_text.strip():
            logger.warning(
                "Cannot resolve clarification: empty case_id='%s' or empty text",
                escalation_case_id,
            )
            return False

        if self.get_case_status(escalation_case_id) != ApplicationStatus.INFO_REQUESTED:
            logger.warning(
                "Cannot resolve clarification for ticket=%s: ticket not in INFO_REQUESTED status",
                escalation_case_id,
            )
            return False

        case_record = self._get_case_record(escalation_case_id)
        if case_record is None:
            return False

        logger.info(
            "Citizen clarification received for ticket=%s; transitioning to UNDER_REVIEW",
            escalation_case_id,
        )
        clarification = citizen_clarification_text.strip()
        clarification_received_at = datetime.now(UTC)
        updated_case = case_record.model_copy(
            update={
                "clarification_history": [
                    *case_record.clarification_history,
                    CitizenClarificationPayload(
                        text=clarification,
                        received_at=clarification_received_at,
                    ),
                ]
            }
        )
        audit_entries = self.list_review_audit_entries(escalation_case_id)
        self._case_records[escalation_case_id] = updated_case
        self._staged_cases[escalation_case_id] = updated_case
        self._case_statuses[escalation_case_id] = ApplicationStatus.UNDER_REVIEW
        self._persist_case_state(
            case_review=updated_case,
            case_status=ApplicationStatus.UNDER_REVIEW,
            audit_entries=audit_entries,
        )
        return True

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _get_case_record(self, escalation_case_id: str) -> CaseworkerCaseReviewPayload | None:
        """Returns the full CaseworkerCaseReviewPayload from DB or RAM cache."""
        if self._persistence is not None:
            hydrated = self._hydrate_case_from_db(escalation_case_id)
            return hydrated[0] if hydrated is not None else None
        return self._case_records.get(escalation_case_id)

    @staticmethod
    def _build_ticket_row(
        *,
        case_review: CaseworkerCaseReviewPayload,
        case_status: ApplicationStatus,
        audit_entries: list[CaseworkerReviewOutcomePayload],
    ) -> CaseworkerTicketRow:
        """Serializes a ticket payload, status, and audit trail into a Zero-PII row."""
        serialized_case = case_review.model_dump(mode="json")
        serialized_case.pop("tokenized_citizen_id", None)
        serialized_audit = json.dumps([entry.model_dump(mode="json") for entry in audit_entries])
        return CaseworkerTicketRow(
            escalation_case_id=case_review.escalation_case_id,
            session_id=str(case_review.session_id),
            payload_id=case_review.payload_id,
            tokenized_citizen_id=case_review.tokenized_citizen_id,
            case_status=case_status.value,
            case_payload_json=json.dumps(serialized_case),
            review_audit_json=serialized_audit,
            staged_at=case_review.staged_at.isoformat(),
        )

    def _persist_case_state(
        self,
        *,
        case_review: CaseworkerCaseReviewPayload,
        case_status: ApplicationStatus,
        audit_entries: list[CaseworkerReviewOutcomePayload],
    ) -> None:
        """Upserts the ticket payload, status, and audit trail into SQL when DB-backed."""
        if self._persistence is None:
            return
        ticket_row = self._build_ticket_row(
            case_review=case_review,
            case_status=case_status,
            audit_entries=audit_entries,
        )
        self._persistence.upsert_caseworker_ticket(ticket_row)

    def _hydrate_case_from_db(
        self,
        escalation_case_id: str,
    ) -> (
        tuple[
            CaseworkerCaseReviewPayload,
            ApplicationStatus,
            list[CaseworkerReviewOutcomePayload],
        ]
        | None
    ):
        """Loads and deserializes a ticket, its lifecycle status, and review audit trail."""
        if self._persistence is None:
            return None
        row = self._persistence.fetch_caseworker_ticket(escalation_case_id)
        if row is None:
            return None
        case_payload = self._deserialize_case_payload(
            row["case_payload_json"],
            tokenized_citizen_id=str(row["tokenized_citizen_id"]),
        )
        case_status = ApplicationStatus(str(row["case_status"]).strip().upper())
        audit_entries = self._deserialize_audit_entries(row["review_audit_json"])
        return case_payload, case_status, audit_entries

    @staticmethod
    def _deserialize_case_payload(
        raw_payload: object,
        *,
        tokenized_citizen_id: str | None = None,
    ) -> CaseworkerCaseReviewPayload:
        """Deserializes JSON string or dict into CaseworkerCaseReviewPayload."""
        parsed: object = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
        if isinstance(parsed, dict) and tokenized_citizen_id is not None:
            parsed = {**parsed, "tokenized_citizen_id": tokenized_citizen_id}
        return CaseworkerCaseReviewPayload.model_validate(parsed)

    @staticmethod
    def _deserialize_audit_entries(raw_audit: object) -> list[CaseworkerReviewOutcomePayload]:
        """Deserializes JSON list into CaseworkerReviewOutcomePayload entries."""
        parsed: object = json.loads(raw_audit) if isinstance(raw_audit, str) else raw_audit
        if not isinstance(parsed, list):
            return []
        return [CaseworkerReviewOutcomePayload.model_validate(item) for item in parsed]
