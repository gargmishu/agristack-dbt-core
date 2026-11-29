from datetime import UTC, datetime
from typing import Final

import pytest

from src.data_models.caseworker import (
    CaseworkerCaseReviewPayload,
    CaseworkerReviewOutcomePayload,
)
from src.data_models.common import (
    ApplicationIntent,
    ApplicationStatus,
    EscalationReasonCode,
    GovernanceAction,
)
from src.orchestrator import CaseManagementService
from src.services.persistence import LedgerPersistenceService

MOCK_CITIZEN_TOKEN: Final[str] = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"  # noqa: S105
EXPECTED_AUDIT_ENTRY_COUNT: Final[int] = 2


def build_case() -> CaseworkerCaseReviewPayload:
    return CaseworkerCaseReviewPayload(
        escalation_case_id="SPP-CASE-2026-100200",
        session_id="sess_stage_1",
        payload_id="ext_stage_1",
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        extracted_entities={},
        unprocessed_input_content="Raw text for manual review",
        escalation_reason=EscalationReasonCode.LOW_AI_CONFIDENCE,
        staged_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_case_management_stage_incident_ticket() -> None:
    service = CaseManagementService()
    case = build_case()

    staged, canonical_case_id = await service.stage_or_reuse_incident_ticket(case)
    assert staged is True
    assert canonical_case_id == "SPP-CASE-2026-100200"
    retrieved = service.get_staged_case("SPP-CASE-2026-100200")
    assert retrieved is not None
    assert retrieved.session_id == "sess_stage_1"
    assert len(service.list_staged_cases()) == 1


@pytest.mark.asyncio
async def test_case_management_process_officer_review() -> None:
    service = CaseManagementService()
    await service.stage_or_reuse_incident_ticket(build_case())
    review = CaseworkerReviewOutcomePayload(
        escalation_case_id="SPP-CASE-2026-100200",
        reviewer_id="OFFICER-UUID-12345",
        governance_action=GovernanceAction.MANUAL_APPROVE,
        review_notes="Field inspection verified land ownership",
        approved_amount=5000.0,
        rejection_reason=None,
        reviewed_at=datetime.now(UTC),
    )
    processed = await service.process_officer_review(review)
    assert processed is True
    assert service.get_case_status(review.escalation_case_id) == ApplicationStatus.APPROVED
    assert service.list_review_audit_entries(review.escalation_case_id) == [review]
    assert service.get_staged_case(review.escalation_case_id) is None

    # Reviewing an unstaged / already-processed ticket should return False
    unstaged_res = await service.process_officer_review(review)
    assert unstaged_res is False


@pytest.mark.asyncio
async def test_case_management_process_officer_review_unsupported_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = CaseManagementService()
    await service.stage_or_reuse_incident_ticket(build_case())

    # Construct review outcome with action outside
    # (MANUAL_APPROVE, MANUAL_REJECT, REQUEST_MORE_INFO)
    # Using object.__setattr__ to bypass Pydantic model validator for unit testing service guard
    review = CaseworkerReviewOutcomePayload(
        escalation_case_id="SPP-CASE-2026-100200",
        reviewer_id="OFFICER-UUID-12345",
        governance_action=GovernanceAction.MANUAL_APPROVE,
        review_notes="Field inspection verified land ownership",
        approved_amount=5000.0,
        rejection_reason=None,
        reviewed_at=datetime.now(UTC),
    )
    object.__setattr__(review, "governance_action", GovernanceAction.AUTO_APPROVE)
    review_result = await service.process_officer_review(review)
    assert review_result is False


@pytest.mark.asyncio
async def test_case_management_resolve_citizen_clarification() -> None:
    service = CaseManagementService()
    await service.stage_or_reuse_incident_ticket(build_case())
    await service.process_officer_review(
        CaseworkerReviewOutcomePayload(
            escalation_case_id="SPP-CASE-2026-100200",
            reviewer_id="OFFICER-UUID-12345",
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            review_notes="Please provide the updated crop survey number",
            approved_amount=None,
            rejection_reason=None,
            reviewed_at=datetime.now(UTC),
        )
    )
    resolved = await service.resolve_citizen_clarification(
        escalation_case_id="SPP-CASE-2026-100200",
        citizen_clarification_text="  Updated crop survey number is 402/A  ",
    )
    assert resolved is True
    assert service.get_case_status("SPP-CASE-2026-100200") == ApplicationStatus.UNDER_REVIEW
    assert (
        service.get_citizen_clarification("SPP-CASE-2026-100200")
        == "Updated crop survey number is 402/A"
    )
    assert [entry.text for entry in service.get_citizen_clarifications("SPP-CASE-2026-100200")] == [
        "Updated crop survey number is 402/A"
    ]
    returned_clarifications = service.get_citizen_clarifications("SPP-CASE-2026-100200")
    returned_clarifications.clear()
    assert service.get_citizen_clarifications("SPP-CASE-2026-100200")
    updated_case = service.get_staged_case("SPP-CASE-2026-100200")
    assert updated_case is not None
    assert updated_case.unprocessed_input_content == "Raw text for manual review"
    assert len(updated_case.clarification_history) == 1
    assert updated_case.clarification_history[0].text == "Updated crop survey number is 402/A"
    assert updated_case.clarification_history[0].received_at.tzinfo == UTC

    # Empty inputs should fail
    assert await service.resolve_citizen_clarification("", "Note") is False
    assert await service.resolve_citizen_clarification("SPP-CASE-2026-100200", "  ") is False
    assert (
        await service.resolve_citizen_clarification(
            "SPP-CASE-2026-100200", "A second clarification"
        )
        is False
    )
    await service.process_officer_review(
        CaseworkerReviewOutcomePayload(
            escalation_case_id="SPP-CASE-2026-100200",
            reviewer_id="OFFICER-UUID-12345",
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            review_notes="Please provide the updated village code",
            approved_amount=None,
            rejection_reason=None,
            reviewed_at=datetime.now(UTC),
        )
    )
    assert (
        await service.resolve_citizen_clarification(
            "SPP-CASE-2026-100200", "Updated village code is VLG-22"
        )
        is True
    )
    assert (
        service.get_citizen_clarification("SPP-CASE-2026-100200")
        == "Updated village code is VLG-22"
    )
    assert [entry.text for entry in service.get_citizen_clarifications("SPP-CASE-2026-100200")] == [
        "Updated crop survey number is 402/A",
        "Updated village code is VLG-22",
    ]


@pytest.mark.asyncio
async def test_case_management_db_backed_queue_survives_restart() -> None:
    """Verifies staged tickets, clarifications, and officer reviews survive service restart."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        initial_service = CaseManagementService(ledger_persistence_service=persistence_service)
        staged_ok, _ = await initial_service.stage_or_reuse_incident_ticket(build_case())
        assert staged_ok is True

        # Simulate server restart by constructing a brand-new CaseManagementService on the same DB
        restarted_service = CaseManagementService(ledger_persistence_service=persistence_service)
        recovered = restarted_service.get_staged_case("SPP-CASE-2026-100200")
        assert recovered is not None
        assert recovered.session_id == "sess_stage_1"
        assert len(restarted_service.list_staged_cases()) == 1

        requested_info = await restarted_service.process_officer_review(
            CaseworkerReviewOutcomePayload(
                escalation_case_id="SPP-CASE-2026-100200",
                reviewer_id="OFFICER-KARNAL-01",
                governance_action=GovernanceAction.REQUEST_MORE_INFO,
                review_notes="Confirm Khasra number",
                approved_amount=None,
                rejection_reason=None,
                reviewed_at=datetime.now(UTC),
            )
        )
        assert requested_info is True

        third_service = CaseManagementService(ledger_persistence_service=persistence_service)
        assert third_service.get_case_status("SPP-CASE-2026-100200") == (
            ApplicationStatus.INFO_REQUESTED
        )
        assert (
            await third_service.resolve_citizen_clarification(
                "SPP-CASE-2026-100200", "Khasra 202/1B confirmed"
            )
            is True
        )
        assert third_service.get_citizen_clarification("SPP-CASE-2026-100200") == (
            "Khasra 202/1B confirmed"
        )
        approved = await third_service.process_officer_review(
            CaseworkerReviewOutcomePayload(
                escalation_case_id="SPP-CASE-2026-100200",
                reviewer_id="OFFICER-KARNAL-01",
                governance_action=GovernanceAction.MANUAL_APPROVE,
                review_notes="Verified after restart",
                approved_amount=22100.0,
                rejection_reason=None,
                reviewed_at=datetime.now(UTC),
            )
        )
        assert approved is True

        fourth_service = CaseManagementService(ledger_persistence_service=persistence_service)
        assert fourth_service.get_case_status("SPP-CASE-2026-100200") == ApplicationStatus.APPROVED
        assert fourth_service.get_staged_case("SPP-CASE-2026-100200") is None
        assert (
            len(fourth_service.list_review_audit_entries("SPP-CASE-2026-100200"))
            == EXPECTED_AUDIT_ENTRY_COUNT
        )
    finally:
        persistence_service.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_persistence", [False, True])
async def test_stage_incident_ticket_enforces_single_open_ticket_per_session(
    use_persistence: bool,
) -> None:
    """Verifies duplicate open-session tickets return False and preserve the canonical ticket."""
    persistence_service = (
        LedgerPersistenceService(database_url="sqlite:///:memory:") if use_persistence else None
    )
    try:
        service = CaseManagementService(ledger_persistence_service=persistence_service)
        first_ticket = build_case()
        second_ticket = first_ticket.model_copy(
            update={"escalation_case_id": "SPP-CASE-2026-200300", "payload_id": "ext_stage_2"}
        )

        first_staged, first_case_id = await service.stage_or_reuse_incident_ticket(first_ticket)
        second_staged, second_case_id = await service.stage_or_reuse_incident_ticket(second_ticket)

        assert first_staged is True
        assert first_case_id == "SPP-CASE-2026-100200"
        assert second_staged is False
        assert second_case_id == "SPP-CASE-2026-100200"
        assert service.get_open_ticket_id_for_session("sess_stage_1") == "SPP-CASE-2026-100200"
        assert service.get_staged_case("SPP-CASE-2026-200300") is None
        assert len(service.list_staged_cases()) == 1

        # Closing the first ticket allows a subsequent ticket on the same session to be staged
        await service.process_officer_review(
            CaseworkerReviewOutcomePayload(
                escalation_case_id="SPP-CASE-2026-100200",
                reviewer_id="OFFICER-KARNAL-01",
                governance_action=GovernanceAction.MANUAL_APPROVE,
                review_notes="Verified land record document manually",
                approved_amount=6000.0,
                reviewed_at=datetime.now(UTC),
            )
        )
        post_close_staged, post_close_case_id = await service.stage_or_reuse_incident_ticket(
            second_ticket
        )

        assert post_close_staged is True
        assert post_close_case_id == "SPP-CASE-2026-200300"
        assert service.get_open_ticket_id_for_session("sess_stage_1") == "SPP-CASE-2026-200300"
    finally:
        if persistence_service is not None:
            persistence_service.dispose()


@pytest.mark.asyncio
async def test_stage_or_reuse_incident_ticket_handles_concurrent_unique_index_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies concurrent open-session race returns (False, existing_case_id) cleanly."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        worker_one = CaseManagementService(ledger_persistence_service=persistence_service)
        worker_two = CaseManagementService(ledger_persistence_service=persistence_service)
        first_ticket = build_case()
        second_ticket = first_ticket.model_copy(
            update={"escalation_case_id": "SPP-CASE-2026-300400", "payload_id": "ext_stage_race"}
        )

        # Simulate race: worker_two checks before worker_one commits, then hits UNIQUE index
        original_fetch = persistence_service.fetch_open_caseworker_ticket_for_session
        check_counter = {"calls": 0}

        def racy_fetch(session_id: str) -> dict[str, object] | None:
            check_counter["calls"] += 1
            if check_counter["calls"] == 1:
                return None
            return original_fetch(session_id)

        first_staged, _ = await worker_one.stage_or_reuse_incident_ticket(first_ticket)
        monkeypatch.setattr(
            persistence_service,
            "fetch_open_caseworker_ticket_for_session",
            racy_fetch,
        )

        raced_staged, canonical_case_id = await worker_two.stage_or_reuse_incident_ticket(
            second_ticket
        )

        assert first_staged is True
        assert raced_staged is False
        assert canonical_case_id == "SPP-CASE-2026-100200"
        assert worker_two.get_staged_case("SPP-CASE-2026-300400") is None
        assert worker_two.get_open_ticket_id_for_session("sess_stage_1") == "SPP-CASE-2026-100200"
    finally:
        persistence_service.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("use_persistence", [False, True])
@pytest.mark.parametrize(
    ("review_action", "approved_amount", "expected_status"),
    [
        (GovernanceAction.REQUEST_MORE_INFO, None, ApplicationStatus.INFO_REQUESTED),
        (GovernanceAction.MANUAL_APPROVE, 15000.0, ApplicationStatus.APPROVED),
    ],
)
async def test_re_staging_existing_ticket_after_review_preserves_status_and_audit_history(
    use_persistence: bool,
    review_action: GovernanceAction,
    approved_amount: float | None,
    expected_status: ApplicationStatus,
) -> None:
    """Verifies replaying same escalation_case_id never reverts status or wipes audit entries."""
    persistence_service = (
        LedgerPersistenceService(database_url="sqlite:///:memory:") if use_persistence else None
    )
    try:
        initial_service = CaseManagementService(ledger_persistence_service=persistence_service)
        ticket = build_case()
        await initial_service.stage_or_reuse_incident_ticket(ticket)
        officer_review = CaseworkerReviewOutcomePayload(
            escalation_case_id=ticket.escalation_case_id,
            reviewer_id="OFFICER-KARNAL-01",
            governance_action=review_action,
            review_notes="Officer reviewed cadastral evidence carefully",
            approved_amount=approved_amount,
            reviewed_at=datetime.now(UTC),
        )
        await initial_service.process_officer_review(officer_review)

        # Simulate service restart in DB mode so RAM caches start empty
        replay_service = (
            CaseManagementService(ledger_persistence_service=persistence_service)
            if use_persistence
            else initial_service
        )

        replayed_staged, replayed_case_id = await replay_service.stage_or_reuse_incident_ticket(
            ticket
        )

        assert replayed_staged is False
        assert replayed_case_id == ticket.escalation_case_id
        assert replay_service.get_case_status(ticket.escalation_case_id) == expected_status
        assert replay_service.list_review_audit_entries(ticket.escalation_case_id) == [
            officer_review
        ]
    finally:
        if persistence_service is not None:
            persistence_service.dispose()
