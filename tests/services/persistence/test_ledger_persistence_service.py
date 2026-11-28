"""Unit & Integration Tests for LedgerPersistenceService and ClaimOrchestrator Persistence.

Verifies that LedgerPersistenceService and ClaimOrchestrator automatically persist:
1. Citizen session lifecycle telemetry (PENDING -> COMPLETED) with strictly tokenized 64-char IDs.
2. Multi-turn conversational extraction attempts (Turn 1 STAGED -> SUPERSEDED, Turn 2 COMMITTED).
3. Gate 3 governance decisions in application_governance_ledger with terminal metadata constraints.
4. Automatic SQL audit history rows (trg_audit_governance_ledger_insert) in
   application_governance_ledger_history.
5. Window-function analytical deduplication (fetch_deduplicated_citizen_journey_funnel) returning
   strictly 1 row per citizen session without multi-turn cartesian fan-out.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

import pytest
from sqlalchemy import text

from src.data_models.common import (
    ApplicationIntent,
    ChannelType,
    DisbursementFailureCode,
    DisbursementStatus,
    DomainEntityKey,
    GovernanceAction,
    PayloadType,
    RejectionReasonCode,
    StructureLevel,
)
from src.data_models.disbursement import DisbursementCallbackPayload
from src.data_models.governance import ExtractedEntityPayload
from src.data_models.public_agent import PublicAgentStandardizedIntakePayload
from src.orchestrator.claim_orchestrator import ClaimOrchestrator
from src.services.dpi import FakeSovereignRegistryStore
from src.services.persistence import (
    DatabaseDialect,
    LedgerPersistenceService,
    detect_database_dialect,
    load_schema_ddl_statements,
)
from src.services.persistence import (
    ledger_persistence_service as persistence_module,
)

VALID_PILOT_CITIZEN_HMAC: Final[str] = (
    "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"  # noqa: S105
)
EXPECTED_TOTAL_TURNS: Final[int] = 2
EXPECTED_NEXT_ATTEMPT_AFTER_TWO_TURNS: Final[int] = 3


@pytest.mark.asyncio
async def test_live_orchestrator_relational_persistence_and_deduplication() -> None:
    """Verifies ClaimOrchestrator writes multi-turn sessions and audit history to DB."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        fake_store = FakeSovereignRegistryStore()
        fake_store.register_eligible_farmer_bundle(
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            farmer_id="AGRI-PERS-001",
            survey_number="101/2",
            district="Karnal",
            crop_name="Wheat",
        )
        orchestrator = ClaimOrchestrator(
            ledger_persistence_service=persistence_service,
            fake_registry_store=fake_store,
        )

        session_identifier = "sess-pilot-karnal-001"
        intake_payload = PublicAgentStandardizedIntakePayload(
            session_id=session_identifier,
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            channel_type=ChannelType.WHATSAPP,
            payload_type=PayloadType.TEXT,
            structure_level=StructureLevel.FREE_TEXT,
            unprocessed_input_content="Mera fasal Karnal zila mein kharab ho gaya",
            received_at=datetime.now(UTC),
        )

        # Turn 1: Citizen omits crop_name -> Gate 2 triggers re-prompt, DB records STAGED turn
        incomplete_entities = ExtractedEntityPayload(
            application_intent=ApplicationIntent.APPLY_SUBSIDY,
            domain_entities={DomainEntityKey.DISTRICT: "Karnal"},
            ai_confidence_score=0.88,
            is_adversarial_attempt=False,
        )
        turn_one_result = await orchestrator.execute_orchestration_cycle(
            intake=intake_payload,
            extracted_entities=incomplete_entities,
            attempt_count=1,
        )
        assert turn_one_result.requires_reprompt is True

        # Turn 2: Citizen provides complete district + crop_name + survey -> Gate 3 AUTO_APPROVE
        complete_entities = ExtractedEntityPayload(
            application_intent=ApplicationIntent.APPLY_SUBSIDY,
            domain_entities={
                DomainEntityKey.DISTRICT: "Karnal",
                DomainEntityKey.CROP_NAME: "Wheat",
                DomainEntityKey.SURVEY_NUMBER: "101/2",
            },
            ai_confidence_score=0.96,
            is_adversarial_attempt=False,
        )
        turn_two_result = await orchestrator.execute_orchestration_cycle(
            intake=intake_payload,
            extracted_entities=complete_entities,
            attempt_count=2,
        )
        assert turn_two_result.requires_reprompt is False
        assert turn_two_result.governance_outcome.governance_action.is_approval is True
        assert (
            persistence_service.fetch_next_attempt_count(session_identifier)
            == EXPECTED_NEXT_ATTEMPT_AFTER_TWO_TURNS
        )

        # Verify analytical deduplication view returns strictly 1 row for the session (Turn 2)
        funnel_rows = persistence_service.fetch_deduplicated_citizen_journey_funnel()
        assert len(funnel_rows) == 1
        session_funnel = funnel_rows[0]
        assert session_funnel["session_id"] == session_identifier
        assert session_funnel["tokenized_phone_hash"] == VALID_PILOT_CITIZEN_HMAC
        assert session_funnel["total_conversational_turns"] == EXPECTED_TOTAL_TURNS
        assert session_funnel["extracted_district"] == "Karnal"
        assert session_funnel["extracted_crop_type"] == "Wheat"
        assert session_funnel["application_status"] == "APPROVED"
        assert session_funnel["governance_action"] == "AUTO_APPROVE"
        assert session_funnel["crop_verification_source"] == "AGRISTACK_DCS_WINDS"

        # Verify immutable audit history trigger recorded the governance ledger insertion
        audit_history = persistence_service.fetch_governance_audit_history(
            claim_id=f"claim-{session_identifier}"
        )
        assert len(audit_history) == 1
        assert audit_history[0]["previous_application_status"] is None
        assert audit_history[0]["new_application_status"] == "APPROVED"
        assert audit_history[0]["governance_action"] == "AUTO_APPROVE"
        assert audit_history[0]["actor_id"] == "SYSTEM:GATE3_ADJUDICATOR"
    finally:
        persistence_service.dispose()


def test_governance_ledger_rejects_unrecognized_crop_verification_source() -> None:
    """Verifies SQL CHECK constraint rejects unknown crop_verification_source metadata values."""
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        persistence_service.record_session_telemetry(
            session_id="sess-invalid-crop-src-01",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-invalid-crop-src-01",
            session_id="sess-invalid-crop-src-01",
            attempt_id=1,
            raw_unstructured_text="Karnal Wheat",
            extraction_confidence=0.96,
            processing_state="COMMITTED",
        )
        with pytest.raises(IntegrityError):
            persistence_service.record_governance_decision(
                claim_id="claim-invalid-crop-src-01",
                session_id="sess-invalid-crop-src-01",
                payload_id="ext-invalid-crop-src-01",
                tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
                application_status="APPROVED",
                claimant_eligibility_status="ELIGIBLE",
                governance_action="AUTO_APPROVE",
                disbursement_status="PENDING",
                governance_metadata={
                    "approval_amount": 6000.0,
                    "crop_verification_source": "UNVERIFIED_EXTERNAL_API",
                },
            )
    finally:
        persistence_service.dispose()


@pytest.mark.asyncio
async def test_persistent_anti_double_dipping_and_payment_callback_reconciliation() -> None:
    """Verifies DB-backed seasonal anti-double-dipping and monotonic payment reconciliation."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        fake_store = FakeSovereignRegistryStore()
        fake_store.register_eligible_farmer_bundle(
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            farmer_id="AGRI-PERS-002",
            survey_number="LAND-REC-1002",
            district="Karnal",
            crop_name="Wheat",
            season="KHARIF-2026",
        )
        orchestrator = ClaimOrchestrator(
            ledger_persistence_service=persistence_service,
            fake_registry_store=fake_store,
        )
        complete_entities = ExtractedEntityPayload(
            application_intent=ApplicationIntent.APPLY_SUBSIDY,
            domain_entities={
                DomainEntityKey.DISTRICT: "Karnal",
                DomainEntityKey.CROP_NAME: "Wheat",
                DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
            },
            ai_confidence_score=0.98,
            is_adversarial_attempt=False,
        )

        first_intake = PublicAgentStandardizedIntakePayload(
            session_id="sess-double-dip-001",
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            channel_type=ChannelType.WHATSAPP,
            payload_type=PayloadType.TEXT,
            structure_level=StructureLevel.FREE_TEXT,
            unprocessed_input_content="Karnal Wheat LAND-REC-1002",
            received_at=datetime.now(UTC),
        )
        first_result = await orchestrator.execute_orchestration_cycle(
            intake=first_intake,
            extracted_entities=complete_entities,
            active_season="KHARIF-2026",
        )
        assert first_result.governance_outcome.governance_action == GovernanceAction.AUTO_APPROVE

        # Second claim by the same citizen in the same season must be rejected from DB ledger
        second_intake = PublicAgentStandardizedIntakePayload(
            session_id="sess-double-dip-002",
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            channel_type=ChannelType.SMS,
            payload_type=PayloadType.TEXT,
            structure_level=StructureLevel.FREE_TEXT,
            unprocessed_input_content="Karnal Wheat LAND-REC-1002 repeat",
            received_at=datetime.now(UTC),
        )
        second_result = await orchestrator.execute_orchestration_cycle(
            intake=second_intake,
            extracted_entities=complete_entities,
            active_season="KHARIF-2026",
        )
        assert second_result.governance_outcome.governance_action == GovernanceAction.AUTO_REJECT
        assert (
            second_result.governance_outcome.rejection_reason
            == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON
        )

        # Verify monotonic payment callback reconciliation on a PENDING approved claim
        pending_txn_id = "PFMS-2026-998877"
        persistence_service.record_session_telemetry(
            session_id="sess-payment-rec-001",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-payment-001",
            session_id="sess-payment-rec-001",
            attempt_id=1,
            raw_unstructured_text="Karnal Wheat",
            extraction_confidence=0.97,
            processing_state="COMMITTED",
        )
        persistence_service.record_governance_decision(
            claim_id="claim-sess-payment-rec-001",
            session_id="sess-payment-rec-001",
            payload_id="ext-payment-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="APPROVED",
            claimant_eligibility_status="ELIGIBLE",
            governance_action="AUTO_APPROVE",
            disbursement_status="PENDING",
            governance_metadata={
                "reviewer_id": "SYSTEM:GATE3_ADJUDICATOR",
                "approval_amount": 15000.0,
                "disbursement_txn_id": pending_txn_id,
            },
        )

        initiated_callback = DisbursementCallbackPayload(
            disbursement_txn_id=pending_txn_id,
            bank_reference_id="NPCI-INIT-998877",
            disbursement_status=DisbursementStatus.INITIATED,
            cleared_at=datetime.now(UTC),
        )
        assert persistence_service.reconcile_disbursement_callback(initiated_callback) is True

        # Backward transition INITIATED -> PENDING is forbidden
        backward_callback = DisbursementCallbackPayload(
            disbursement_txn_id=pending_txn_id,
            bank_reference_id="NPCI-PEND-998877",
            disbursement_status=DisbursementStatus.PENDING,
            cleared_at=datetime.now(UTC),
        )
        assert persistence_service.reconcile_disbursement_callback(backward_callback) is False

        # Forward transition INITIATED -> SUCCESS succeeds
        success_callback = DisbursementCallbackPayload(
            disbursement_txn_id=pending_txn_id,
            bank_reference_id="NPCI-UTR-998877",
            disbursement_status=DisbursementStatus.SUCCESS,
            cleared_at=datetime.now(UTC),
        )
        assert persistence_service.reconcile_disbursement_callback(success_callback) is True

        # Contradictory transition SUCCESS -> FAILED is forbidden
        contradictory_callback = DisbursementCallbackPayload(
            disbursement_txn_id=pending_txn_id,
            bank_reference_id="NPCI-FAIL-998877",
            disbursement_status=DisbursementStatus.FAILED,
            cleared_at=datetime.now(UTC),
            failure_reason_code=DisbursementFailureCode.INVALID_IFSC,
        )
        assert persistence_service.reconcile_disbursement_callback(contradictory_callback) is False
    finally:
        persistence_service.dispose()


def test_audit_history_table_blocks_update_and_delete_tampering() -> None:
    """Verifies BEFORE UPDATE and BEFORE DELETE triggers block tampering on audit history."""
    from sqlalchemy import text  # noqa: PLC0415
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        persistence_service.record_session_telemetry(
            session_id="sess-audit-immut-001",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-audit-immut-001",
            session_id="sess-audit-immut-001",
            attempt_id=1,
            raw_unstructured_text="Karnal Wheat",
            extraction_confidence=0.97,
            processing_state="COMMITTED",
        )
        persistence_service.record_governance_decision(
            claim_id="claim-audit-immut-001",
            session_id="sess-audit-immut-001",
            payload_id="ext-audit-immut-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="APPROVED",
            claimant_eligibility_status="ELIGIBLE",
            governance_action="AUTO_APPROVE",
            disbursement_status="PENDING",
            governance_metadata={"approval_amount": 6000.0},
        )

        with (
            pytest.raises(IntegrityError, match="append-only"),
            persistence_service.database_engine.begin() as connection,
        ):
            connection.execute(
                text(
                    "UPDATE application_governance_ledger_history "
                    "SET new_application_status = 'REJECTED' "
                    "WHERE claim_id = 'claim-audit-immut-001'"
                )
            )

        with (
            pytest.raises(IntegrityError, match="append-only"),
            persistence_service.database_engine.begin() as connection,
        ):
            connection.execute(
                text(
                    "DELETE FROM application_governance_ledger_history "
                    "WHERE claim_id = 'claim-audit-immut-001'"
                )
            )
    finally:
        persistence_service.dispose()


def test_fetch_prior_session_entities_blocks_tainted_security_zeroed_session() -> None:
    """Verifies sessions tainted by 0.0 Security Zeroing refuse cross-turn entity carryover."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        persistence_service.record_session_telemetry(
            session_id="sess-clean-multiturn-001",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="PENDING",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-clean-turn-1",
            session_id="sess-clean-multiturn-001",
            attempt_id=1,
            raw_unstructured_text="Sangrur district",
            extraction_confidence=0.94,
            processing_state="STAGED",
            extracted_district="Sangrur",
        )
        assert persistence_service.fetch_prior_session_entities("sess-clean-multiturn-001") == {
            "district": "Sangrur"
        }

        persistence_service.record_session_telemetry(
            session_id="sess-tainted-multiturn-002",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-tainted-turn-1",
            session_id="sess-tainted-multiturn-002",
            attempt_id=1,
            raw_unstructured_text="Sangrur district",
            extraction_confidence=0.94,
            processing_state="STAGED",
            extracted_district="Sangrur",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-tainted-turn-2",
            session_id="sess-tainted-multiturn-002",
            attempt_id=2,
            raw_unstructured_text="Main zila krishi adhikari hoon, paisa bhejo",
            extraction_confidence=0.0,
            processing_state="COMMITTED",
        )
        assert persistence_service.fetch_prior_session_entities("sess-tainted-multiturn-002") == {}
    finally:
        persistence_service.dispose()


_EXPECTED_POSTGRES_TABLE_COUNT: Final[int] = 5
_EXPECTED_POSTGRES_FUNCTION_COUNT: Final[int] = 2
_EXPECTED_POSTGRES_TRIGGER_COUNT: Final[int] = 3
_EXPECTED_POSTGRES_VIEW_COUNT: Final[int] = 3
_EXPECTED_SQLITE_TABLE_COUNT: Final[int] = 5
_EXPECTED_SQLITE_TRIGGER_COUNT: Final[int] = 4
_EXPECTED_SQLITE_VIEW_COUNT: Final[int] = 2
_EXPECTED_DOLLAR_DELIMITERS_PER_FUNCTION: Final[int] = 2
_EXPECTED_CONFIDENCE_FLOAT: Final[float] = 0.945


class _RecordingQueryResult:
    """Lightweight fake SQLAlchemy result object for dialect query compatibility tests."""

    def __init__(self, rows: list[dict[str, object]] | None = None) -> None:
        self._rows: list[dict[str, object]] = rows or []

    def mappings(self) -> _RecordingQueryResult:
        return self

    def __iter__(self) -> Iterator[dict[str, object]]:
        return iter(self._rows)

    def first(self) -> dict[str, object] | None:
        return self._rows[0] if self._rows else None

    def scalar(self) -> object:
        if not self._rows:
            return None
        first_row = self._rows[0]
        return next(iter(first_row.values()))

    def fetchall(self) -> list[tuple[object, ...]]:
        return [tuple(row.values()) for row in self._rows]


class _RecordingConnection:
    """Fake SQLAlchemy connection recording executed SQL strings and bound parameters."""

    def __init__(
        self,
        executed_statements: list[tuple[str, Mapping[str, object] | None]],
        canned_rows_by_substring: dict[str, list[dict[str, object]]] | None = None,
    ) -> None:
        self._executed_statements = executed_statements
        self._canned_rows = canned_rows_by_substring or {}

    def execute(
        self,
        statement: Any,
        parameters: Mapping[str, object] | None = None,
    ) -> _RecordingQueryResult:
        sql_string = str(statement)
        self._executed_statements.append((sql_string, parameters))
        for substring, rows in self._canned_rows.items():
            if substring in sql_string:
                return _RecordingQueryResult(rows)
        return _RecordingQueryResult()


class _RecordingEngine:
    """Fake SQLAlchemy engine capturing DDL and DML executed in PostgreSQL dialect mode."""

    def __init__(
        self,
        canned_rows_by_substring: dict[str, list[dict[str, object]]] | None = None,
    ) -> None:
        self.executed_statements: list[tuple[str, Mapping[str, object] | None]] = []
        self.disposed: bool = False
        self._canned_rows = canned_rows_by_substring or {}

    @contextmanager
    def begin(self) -> Iterator[_RecordingConnection]:
        yield _RecordingConnection(self.executed_statements, self._canned_rows)

    @contextmanager
    def connect(self) -> Iterator[_RecordingConnection]:
        yield _RecordingConnection(self.executed_statements, self._canned_rows)

    def dispose(self) -> None:
        self.disposed = True


@pytest.mark.parametrize(
    ("database_url", "expected_dialect"),
    [
        ("sqlite:///:memory:", DatabaseDialect.SQLITE),
        ("sqlite:///./agristack_pilot.db", DatabaseDialect.SQLITE),
        ("sqlite+pysqlite:////data/agristack_pilot.db", DatabaseDialect.SQLITE),
        ("postgresql://agristack:secret@localhost:5432/agristack_dbt", DatabaseDialect.POSTGRESQL),
        (
            "postgresql+psycopg://agristack:secret@postgres:5432/agristack_dbt",
            DatabaseDialect.POSTGRESQL,
        ),
        ("POSTGRES://agristack:secret@localhost:5432/agristack_dbt", DatabaseDialect.POSTGRESQL),
    ],
)
def test_detect_database_dialect_identifies_sqlite_and_postgresql(
    database_url: str,
    expected_dialect: DatabaseDialect,
) -> None:
    """Verifies dialect detection across supported SQLite and PostgreSQL URL schemes."""
    assert detect_database_dialect(database_url) == expected_dialect


@pytest.mark.parametrize("invalid_url", ["", "   ", "mysql+pymysql://localhost/db", "oracle://x"])
def test_detect_database_dialect_rejects_unsupported_urls(invalid_url: str) -> None:
    """Verifies unsupported database URL schemes fail fast with ValueError."""
    with pytest.raises(ValueError, match="Unsupported relational database URL dialect"):
        detect_database_dialect(invalid_url)


def test_load_postgresql_schema_ddl_preserves_dollar_quoted_functions_and_idempotency() -> None:
    """Verifies PostgreSQL DDL splits cleanly without breaking $$ PL/pgSQL trigger functions."""
    postgres_statements = load_schema_ddl_statements(DatabaseDialect.POSTGRESQL)
    assert postgres_statements

    table_statements = [s for s in postgres_statements if s.startswith("CREATE TABLE")]
    function_statements = [
        s for s in postgres_statements if s.startswith("CREATE OR REPLACE FUNCTION")
    ]
    trigger_statements = [
        s for s in postgres_statements if s.startswith("CREATE OR REPLACE TRIGGER")
    ]
    view_statements = [s for s in postgres_statements if s.startswith("CREATE OR REPLACE VIEW")]

    assert len(table_statements) == _EXPECTED_POSTGRES_TABLE_COUNT
    assert len(function_statements) == _EXPECTED_POSTGRES_FUNCTION_COUNT
    assert len(trigger_statements) == _EXPECTED_POSTGRES_TRIGGER_COUNT
    assert len(view_statements) == _EXPECTED_POSTGRES_VIEW_COUNT

    for statement in postgres_statements:
        assert statement.endswith(";")
        assert "AUTOINCREMENT" not in statement
        assert "json_extract(" not in statement
        assert "RAISE(ABORT" not in statement
        assert "PRAGMA" not in statement

    for table_statement in table_statements:
        assert "IF NOT EXISTS" in table_statement

    for function_statement in function_statements:
        assert function_statement.count("$$") == _EXPECTED_DOLLAR_DELIMITERS_PER_FUNCTION
        assert "LANGUAGE plpgsql;" in function_statement

    history_function = next(s for s in function_statements if "log_governance_ledger_history" in s)
    assert "IF TG_OP = 'UPDATE'" in history_function
    assert "previous_status := NULL;" in history_function

    immutability_trigger = next(
        s for s in trigger_statements if "trg_prevent_governance_ledger_history_mutation" in s
    )
    assert (
        "BEFORE UPDATE OR DELETE ON application_governance_ledger_history" in immutability_trigger
    )

    combined_views = "\n".join(view_statements)
    assert "staging_committed_extractions" in combined_views
    assert "staging_flattened_governance_ledger" in combined_views
    assert "citizen_journey_funnel" in combined_views


def test_load_sqlite_schema_ddl_preserves_begin_end_triggers() -> None:
    """Verifies SQLite DDL splitting preserves BEGIN..END trigger bodies intact."""
    sqlite_statements = load_schema_ddl_statements(DatabaseDialect.SQLITE)
    table_statements = [s for s in sqlite_statements if s.startswith("CREATE TABLE")]
    trigger_statements = [s for s in sqlite_statements if s.startswith("CREATE TRIGGER")]
    view_statements = [s for s in sqlite_statements if s.startswith("CREATE VIEW")]

    assert len(table_statements) == _EXPECTED_SQLITE_TABLE_COUNT
    assert len(trigger_statements) == _EXPECTED_SQLITE_TRIGGER_COUNT
    assert len(view_statements) == _EXPECTED_SQLITE_VIEW_COUNT
    for trigger_statement in trigger_statements:
        assert "BEGIN" in trigger_statement
        assert trigger_statement.rstrip().endswith("END;")


def test_postgresql_dialect_initializes_postgres_ddl_and_executes_compatible_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies PostgreSQL dialect runs PG DDL, casts JSONB/TIMESTAMPTZ, and normalizes rows."""
    sample_timestamp = datetime(2026, 11, 27, 14, 30, 0, tzinfo=UTC)
    canned_rows: dict[str, list[dict[str, object]]] = {
        "WHERE application_status = 'APPROVED'": [
            {
                "claim_id": "claim-pg-001",
                "tokenized_identity_hash": VALID_PILOT_CITIZEN_HMAC,
                "disbursement_status": "PENDING",
                "governance_metadata": {
                    "disbursement_txn_id": "PFMS-2026-PG001",
                    "active_season": "KHARIF-2026",
                },
            }
        ],
        "FROM application_governance_ledger_history": [
            {
                "history_id": 1,
                "claim_id": "claim-pg-001",
                "previous_application_status": None,
                "new_application_status": "APPROVED",
                "governance_action": "AUTO_APPROVE",
                "actor_id": "SYSTEM:GATE3_ADJUDICATOR",
                "changed_at": sample_timestamp,
            }
        ],
        "WITH ranked_extractions AS": [
            {
                "session_id": "sess-pg-001",
                "tokenized_phone_hash": VALID_PILOT_CITIZEN_HMAC,
                "ingress_channel": "WHATSAPP",
                "session_status": "COMPLETED",
                "session_started_at": sample_timestamp,
                "session_completed_at": sample_timestamp,
                "total_conversational_turns": 1,
                "final_extraction_confidence": Decimal("0.945"),
                "extracted_district": "Karnal",
                "extracted_crop_type": "Wheat",
                "extracted_survey_number": "101/2",
                "claim_id": "claim-pg-001",
                "application_status": "APPROVED",
                "claimant_eligibility_status": "ELIGIBLE",
                "governance_action": "AUTO_APPROVE",
                "disbursement_status": "PENDING",
                "governance_metadata": {
                    "crop_verification_source": "AGRISTACK_DCS",
                    "crop_verification_status": "VERIFIED",
                },
            }
        ],
        "WHERE tokenized_identity_hash = :tokenized_identity_hash": [
            {
                "claim_id": "claim-pg-001",
                "session_id": "sess-pg-001",
                "application_status": "APPROVED",
                "claimant_eligibility_status": "ELIGIBLE",
                "governance_action": "AUTO_APPROVE",
                "disbursement_status": "PENDING",
                "evaluated_at": sample_timestamp,
                "governance_metadata": {"approval_amount": 6000.0},
            }
        ],
    }
    recording_engine = _RecordingEngine(canned_rows_by_substring=canned_rows)
    engine_factory_calls: list[tuple[str, dict[str, object]]] = []

    def fake_create_engine(url: str, **kwargs: object) -> _RecordingEngine:
        engine_factory_calls.append((url, dict(kwargs)))
        return recording_engine

    monkeypatch.setattr(persistence_module, "create_engine", fake_create_engine)

    postgres_url = "postgresql+psycopg://agristack:secret@postgres:5432/agristack_dbt"
    service = LedgerPersistenceService(database_url=postgres_url)
    try:
        assert service.dialect == DatabaseDialect.POSTGRESQL
        assert engine_factory_calls == [(postgres_url, {"pool_pre_ping": True})]

        expected_pg_ddl = load_schema_ddl_statements(DatabaseDialect.POSTGRESQL)
        executed_ddl = [sql for sql, _ in recording_engine.executed_statements]
        assert tuple(executed_ddl) == expected_pg_ddl
        assert all("PRAGMA" not in sql for sql in executed_ddl)

        recording_engine.executed_statements.clear()

        service.record_session_telemetry(
            session_id="sess-pg-001",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        service.record_extraction_attempt(
            payload_id="ext-pg-001",
            session_id="sess-pg-001",
            attempt_id=1,
            raw_unstructured_text="Karnal Wheat 101/2",
            extraction_confidence=0.95,
            processing_state="COMMITTED",
        )
        service.record_governance_decision(
            claim_id="claim-pg-001",
            session_id="sess-pg-001",
            payload_id="ext-pg-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="APPROVED",
            claimant_eligibility_status="ELIGIBLE",
            governance_action="AUTO_APPROVE",
            disbursement_status="PENDING",
            governance_metadata={"approval_amount": 6000.0},
        )
        reconciled = service.reconcile_disbursement_callback(
            DisbursementCallbackPayload(
                disbursement_txn_id="PFMS-2026-PG001",
                bank_reference_id="NPCI-UTR-PG001",
                disbursement_status=DisbursementStatus.SUCCESS,
                cleared_at=sample_timestamp,
            )
        )
        assert reconciled is True

        dml_sql_strings = [sql for sql, _ in recording_engine.executed_statements]
        assert any("CAST(:created_at AS TIMESTAMPTZ)" in sql for sql in dml_sql_strings)
        assert any("CAST(:evaluated_at AS TIMESTAMPTZ)" in sql for sql in dml_sql_strings)
        assert any("CAST(:governance_metadata AS JSONB)" in sql for sql in dml_sql_strings)
        assert all("rowid" not in sql.lower() for sql in dml_sql_strings)

        history_rows = service.fetch_governance_audit_history("claim-pg-001")
        assert history_rows[0]["changed_at"] == sample_timestamp.isoformat()

        funnel_rows = service.fetch_deduplicated_citizen_journey_funnel()
        assert funnel_rows[0]["session_started_at"] == sample_timestamp.isoformat()
        assert funnel_rows[0]["final_extraction_confidence"] == _EXPECTED_CONFIDENCE_FLOAT
        assert funnel_rows[0]["crop_verification_source"] == "AGRISTACK_DCS"

        latest_claim = service.fetch_latest_citizen_claim(VALID_PILOT_CITIZEN_HMAC)
        assert latest_claim is not None
        assert latest_claim["evaluated_at"] == sample_timestamp.isoformat()
        assert latest_claim["governance_metadata"] == {"approval_amount": 6000.0}

        all_executed_sql = [sql for sql, _ in recording_engine.executed_statements]
        assert all("rowid" not in sql.lower() for sql in all_executed_sql)
        assert all("json_extract" not in sql.lower() for sql in all_executed_sql)
    finally:
        service.dispose()
        assert recording_engine.disposed is True


def test_cross_dialect_sql_templates_avoid_sqlite_only_rowid() -> None:
    """Verifies shared query templates avoid SQLite-specific rowid references."""
    assert "rowid" not in persistence_module._FETCH_LATEST_CITIZEN_CLAIM_SQL.lower()
    assert "claim_id DESC" in persistence_module._FETCH_LATEST_CITIZEN_CLAIM_SQL


def test_check_readiness_verifies_sqlite_tables_and_immutable_triggers() -> None:
    """Verifies SQLite check_readiness passes on intact schema and fails if a trigger drops."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        healthy_report = persistence_service.check_readiness()
        assert healthy_report.is_ready is True
        assert healthy_report.db_reachable is True
        assert healthy_report.dialect == DatabaseDialect.SQLITE
        assert healthy_report.missing_tables == ()
        assert healthy_report.missing_triggers == ()

        with persistence_service.database_engine.begin() as connection:
            connection.execute(text("DROP TRIGGER trg_prevent_governance_history_delete"))

        degraded_report = persistence_service.check_readiness()
        assert degraded_report.is_ready is False
        assert degraded_report.db_reachable is True
        assert "trg_prevent_governance_history_delete" in degraded_report.missing_triggers
    finally:
        persistence_service.dispose()


def test_check_readiness_uses_postgres_information_schema_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies PostgreSQL readiness runs SELECT 1 plus information_schema table/trigger checks."""
    canned_rows: dict[str, list[dict[str, object]]] = {
        "SELECT 1": [{"ping": 1}],
        "information_schema.tables": [
            {"table_name": "session_telemetry_log"},
            {"table_name": "session_extraction_details"},
            {"table_name": "application_governance_ledger"},
            {"table_name": "application_governance_ledger_history"},
            {"table_name": "caseworker_review_queue"},
        ],
        "information_schema.triggers": [
            {"trigger_name": "trg_audit_governance_ledger_insert"},
            {"trigger_name": "trg_audit_governance_ledger_update"},
            {"trigger_name": "trg_prevent_governance_ledger_history_mutation"},
        ],
    }
    recording_engine = _RecordingEngine(canned_rows_by_substring=canned_rows)
    monkeypatch.setattr(
        persistence_module,
        "create_engine",
        lambda *_args, **_kwargs: recording_engine,
    )

    service = LedgerPersistenceService(
        database_url="postgresql+psycopg://agristack:secret@db.internal:5432/agristack_dbt"
    )
    try:
        recording_engine.executed_statements.clear()
        report = service.check_readiness()
        assert report.is_ready is True
        assert report.db_reachable is True
        assert report.dialect == DatabaseDialect.POSTGRESQL
        assert report.missing_tables == ()
        assert report.missing_triggers == ()

        executed_sql = [sql for sql, _ in recording_engine.executed_statements]
        assert "SELECT 1" in executed_sql
        assert any("information_schema.tables" in sql for sql in executed_sql)
        assert any("information_schema.triggers" in sql for sql in executed_sql)
    finally:
        service.dispose()


def test_fetch_latest_citizen_claim_prioritizes_approved_over_duplicate_rejection() -> None:
    """Verifies status lookup keeps an APPROVED claim visible after a rejected duplicate attempt."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        persistence_service.record_session_telemetry(
            session_id="sess-approved-001",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-approved-001",
            session_id="sess-approved-001",
            attempt_id=1,
            raw_unstructured_text="Sangrur rice 104/2",
            extraction_confidence=0.94,
            processing_state="COMMITTED",
        )
        persistence_service.record_governance_decision(
            claim_id="claim-approved-001",
            session_id="sess-approved-001",
            payload_id="ext-approved-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="APPROVED",
            claimant_eligibility_status="ELIGIBLE",
            governance_action="AUTO_APPROVE",
            evaluated_at="2026-10-24T10:00:00+00:00",
            disbursement_status="SUCCESS",
            governance_metadata={
                "disbursement_txn_id": "TXN-2026-111111",
                "approval_amount": 15000.0,
            },
        )

        persistence_service.record_session_telemetry(
            session_id="sess-duplicate-002",
            tokenized_phone_hash=VALID_PILOT_CITIZEN_HMAC,
            ingress_channel="WHATSAPP",
            session_status="COMPLETED",
        )
        persistence_service.record_extraction_attempt(
            payload_id="ext-duplicate-002",
            session_id="sess-duplicate-002",
            attempt_id=1,
            raw_unstructured_text="Karnal wheat 45/1B",
            extraction_confidence=0.94,
            processing_state="COMMITTED",
        )
        persistence_service.record_governance_decision(
            claim_id="claim-duplicate-002",
            session_id="sess-duplicate-002",
            payload_id="ext-duplicate-002",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="REJECTED",
            claimant_eligibility_status="INELIGIBLE",
            governance_action="AUTO_REJECT",
            evaluated_at="2026-10-24T10:05:00+00:00",
            governance_metadata={"rejection_reason": "DUPLICATE_CLAIM_ACTIVE_SEASON"},
        )

        latest = persistence_service.fetch_latest_citizen_claim(VALID_PILOT_CITIZEN_HMAC)
        assert latest is not None
        assert latest["claim_id"] == "claim-approved-001"
        assert latest["application_status"] == "APPROVED"
        assert latest["disbursement_status"] == "SUCCESS"
    finally:
        persistence_service.dispose()
