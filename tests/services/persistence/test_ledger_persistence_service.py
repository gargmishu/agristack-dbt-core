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

import json
import logging
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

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
from src.domain.taxonomy import (
    CANONICAL_DISTRICT_ALIASES,
    INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY,
)
from src.orchestrator.claim_orchestrator import ClaimOrchestrator
from src.services.dpi import FakeSovereignRegistryStore
from src.services.persistence import (
    CaseworkerTicketRow,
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
            active_season="RABI-2026-27",
            governance_metadata={
                "reviewer_id": "SYSTEM:GATE3_ADJUDICATOR",
                "approval_amount": 15000.0,
                "disbursement_txn_id": pending_txn_id,
                "active_season": "RABI-2026-27",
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
_EXPECTED_POSTGRES_FUNCTION_COUNT: Final[int] = 3
_EXPECTED_POSTGRES_TRIGGER_COUNT: Final[int] = 4
_EXPECTED_POSTGRES_VIEW_COUNT: Final[int] = 3
_EXPECTED_SQLITE_TABLE_COUNT: Final[int] = 5
_EXPECTED_SQLITE_TRIGGER_COUNT: Final[int] = 5
_EXPECTED_SQLITE_VIEW_COUNT: Final[int] = 3
_EXPECTED_DOLLAR_DELIMITERS_PER_FUNCTION: Final[int] = 2
_EXPECTED_CONFIDENCE_FLOAT: Final[float] = 0.945
_EXPECTED_SQLITE_BUSY_TIMEOUT_MS: Final[int] = 5000
_SECOND_CITIZEN_HMAC: Final[str] = (
    "b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f"  # noqa: S105
)
_THIRD_CITIZEN_HMAC: Final[str] = "c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f70"  # noqa: S105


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
            {"trigger_name": "trg_prevent_governance_ledger_delete"},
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


@pytest.fixture
def sqlite_ledger_service() -> Iterator[LedgerPersistenceService]:
    """Provides a fresh in-memory SQLite LedgerPersistenceService and disposes it cleanly."""
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        yield persistence_service
    finally:
        persistence_service.dispose()


def _seed_session_and_extraction(
    persistence_service: LedgerPersistenceService,
    *,
    session_id: str,
    payload_id: str,
    tokenized_citizen_id: str,
) -> None:
    """Seeds parent telemetry and extraction rows required by foreign key constraints."""
    persistence_service.record_session_telemetry(
        session_id=session_id,
        tokenized_phone_hash=tokenized_citizen_id,
        ingress_channel="WHATSAPP",
        session_status="COMPLETED",
    )
    persistence_service.record_extraction_attempt(
        payload_id=payload_id,
        session_id=session_id,
        attempt_id=1,
        raw_unstructured_text="Karnal Wheat 101/2",
        extraction_confidence=0.96,
        processing_state="COMMITTED",
        extracted_district="Karnal",
        extracted_crop_type="Wheat",
        extracted_survey_number="101/2",
    )


def _seed_approved_claim(  # noqa: PLR0913
    persistence_service: LedgerPersistenceService,
    *,
    claim_id: str,
    session_id: str,
    payload_id: str,
    tokenized_citizen_id: str,
    active_season: str = "KHARIF-2026",
    verified_district: str = "Karnal",
    verified_survey_number: str = "101/2",
    disbursement_txn_id: str = "PFMS-UQ-0001",
) -> None:
    """Seeds parent rows and one APPROVED governance claim for uniqueness and retry tests."""
    _seed_session_and_extraction(
        persistence_service,
        session_id=session_id,
        payload_id=payload_id,
        tokenized_citizen_id=tokenized_citizen_id,
    )
    persistence_service.record_governance_decision(
        claim_id=claim_id,
        session_id=session_id,
        payload_id=payload_id,
        tokenized_identity_hash=tokenized_citizen_id,
        application_status="APPROVED",
        claimant_eligibility_status="ELIGIBLE",
        governance_action="AUTO_APPROVE",
        disbursement_status="PENDING",
        active_season=active_season,
        governance_metadata={
            "approval_amount": 17000.0,
            "active_season": active_season,
            "verified_district": verified_district,
            "verified_survey_number": verified_survey_number,
            "disbursement_txn_id": disbursement_txn_id,
        },
    )


def test_sqlite_runtime_pragmas_enforce_foreign_keys_and_file_wal_mode(tmp_path: Path) -> None:
    """Verifies SQLite sets foreign_keys=ON, busy_timeout=5000, WAL on disk, and blocks orphans."""
    sqlite_file = tmp_path / "pilot_wal_check.db"
    persistence_service = LedgerPersistenceService(database_url=f"sqlite:///{sqlite_file}")
    try:
        with persistence_service.database_engine.connect() as connection:
            foreign_keys_enabled = connection.execute(text("PRAGMA foreign_keys")).scalar()
            busy_timeout_ms = connection.execute(text("PRAGMA busy_timeout")).scalar()
            journal_mode = str(connection.execute(text("PRAGMA journal_mode")).scalar()).lower()

        assert foreign_keys_enabled == 1
        assert busy_timeout_ms == _EXPECTED_SQLITE_BUSY_TIMEOUT_MS
        assert journal_mode == "wal"

        with pytest.raises(IntegrityError):
            persistence_service.record_governance_decision(
                claim_id="claim-orphan-fk-001",
                session_id="sess-nonexistent-parent",
                payload_id="ext-nonexistent-parent",
                tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
                application_status="APPROVED",
                claimant_eligibility_status="ELIGIBLE",
                governance_action="AUTO_APPROVE",
                disbursement_status="PENDING",
                active_season="KHARIF-2026",
                governance_metadata={"approval_amount": 6000.0},
            )
    finally:
        persistence_service.dispose()


@pytest.mark.parametrize(
    ("application_status", "governance_action", "disbursement_status", "governance_metadata"),
    [
        ("BOGUS_STATUS", "AUTO_APPROVE", "PENDING", {"approval_amount": 6000.0}),
        ("APPROVED", "AUTO_APPROVE", "NOT_A_VALID_STATE", {"approval_amount": 6000.0}),
        ("APPROVED", "AUTO_APPROVE", "PENDING", {"approval_amount": "not_numeric"}),
        ("UNDER_REVIEW", "ROUTE_FOR_MANUAL_REVIEW", None, {"approval_amount": None}),
        ("UNDER_REVIEW", "ROUTE_FOR_MANUAL_REVIEW", None, {"rejection_reason": None}),
        (
            "UNDER_REVIEW",
            "ROUTE_FOR_MANUAL_REVIEW",
            None,
            {"reviewer_id": "X" * 129},
        ),
    ],
)
def test_sqlite_check_constraints_reject_invalid_enums_null_json_and_long_actor(
    sqlite_ledger_service: LedgerPersistenceService,
    application_status: str,
    governance_action: str,
    disbursement_status: str | None,
    governance_metadata: dict[str, object],
) -> None:
    """Verifies SQLite CHECK constraints match PostgreSQL enum, JSON null, and length parity."""
    _seed_session_and_extraction(
        sqlite_ledger_service,
        session_id="sess-chk-001",
        payload_id="ext-chk-001",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
    )

    with pytest.raises(IntegrityError):
        sqlite_ledger_service.record_governance_decision(
            claim_id="claim-chk-invalid",
            session_id="sess-chk-001",
            payload_id="ext-chk-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status=application_status,
            claimant_eligibility_status="ELIGIBLE",
            governance_action=governance_action,
            disbursement_status=disbursement_status,
            active_season="KHARIF-2026",
            governance_metadata=governance_metadata,
        )


def test_sqlite_check_constraint_rejects_malformed_json_metadata(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies SQLite json_valid CHECK rejects malformed governance_metadata payloads."""
    _seed_session_and_extraction(
        sqlite_ledger_service,
        session_id="sess-bad-json-01",
        payload_id="ext-bad-json-01",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
    )

    with (
        pytest.raises(IntegrityError),
        sqlite_ledger_service.database_engine.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO application_governance_ledger ("
                "claim_id, session_id, payload_id, tokenized_identity_hash, "
                "active_season, application_status, claimant_eligibility_status, "
                "governance_action, evaluated_at, disbursement_status, governance_metadata"
                ") VALUES ("
                "'claim-bad-json-01', 'sess-bad-json-01', 'ext-bad-json-01', :token, "
                "'KHARIF-2026', 'UNDER_REVIEW', 'REQUIRES_REVIEW', "
                "'ROUTE_FOR_MANUAL_REVIEW', '2026-09-11T10:00:00Z', NULL, '{invalid_json'"
                ")"
            ),
            {"token": VALID_PILOT_CITIZEN_HMAC},
        )


def test_partial_unique_index_blocks_duplicate_approved_citizen_season(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies uq_approved_citizen_season rejects a second active APPROVED claim per citizen."""
    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-uq-cit-1",
        session_id="sess-uq-cit-1",
        payload_id="ext-uq-cit-1",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        disbursement_txn_id="PFMS-CIT-1",
    )

    with pytest.raises(IntegrityError):
        _seed_approved_claim(
            sqlite_ledger_service,
            claim_id="claim-uq-cit-2",
            session_id="sess-uq-cit-2",
            payload_id="ext-uq-cit-2",
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            verified_district="Panipat",
            verified_survey_number="205/4",
            disbursement_txn_id="PFMS-CIT-2",
        )


def test_partial_unique_index_blocks_duplicate_approved_parcel_season(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies uq_approved_parcel_season blocks a second citizen claiming the same parcel."""
    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-uq-par-1",
        session_id="sess-uq-par-1",
        payload_id="ext-uq-par-1",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        verified_district="Karnal",
        verified_survey_number="101/2",
        disbursement_txn_id="PFMS-PAR-1",
    )

    with pytest.raises(IntegrityError):
        _seed_approved_claim(
            sqlite_ledger_service,
            claim_id="claim-uq-par-2",
            session_id="sess-uq-par-2",
            payload_id="ext-uq-par-2",
            tokenized_citizen_id=_SECOND_CITIZEN_HMAC,
            verified_district="  KARNAL ",
            verified_survey_number="101/2",
            disbursement_txn_id="PFMS-PAR-2",
        )


def test_partial_unique_index_blocks_duplicate_disbursement_txn_id(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies uq_disbursement_txn_id blocks colliding PFMS/NPCI disbursement transaction IDs."""
    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-uq-txn-1",
        session_id="sess-uq-txn-1",
        payload_id="ext-uq-txn-1",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        disbursement_txn_id="PFMS-COLLIDE-01",
    )

    with pytest.raises(IntegrityError):
        _seed_approved_claim(
            sqlite_ledger_service,
            claim_id="claim-uq-txn-2",
            session_id="sess-uq-txn-2",
            payload_id="ext-uq-txn-2",
            tokenized_citizen_id=_THIRD_CITIZEN_HMAC,
            verified_district="Sangrur",
            verified_survey_number="88/9",
            disbursement_txn_id="PFMS-COLLIDE-01",
        )


@pytest.mark.parametrize(
    "retryable_status",
    [DisbursementStatus.FAILED, DisbursementStatus.RETURNED],
)
def test_retry_allowed_and_excluded_from_approved_ledgers_after_failed_or_returned(
    sqlite_ledger_service: LedgerPersistenceService,
    retryable_status: DisbursementStatus,
) -> None:
    """Verifies FAILED/RETURNED rows are excluded from ledger reads and permit a fresh retry."""
    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-retry-orig",
        session_id="sess-retry-orig",
        payload_id="ext-retry-orig",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        disbursement_txn_id="PFMS-RETRY-ORIG",
    )
    failure_callback = DisbursementCallbackPayload(
        disbursement_txn_id="PFMS-RETRY-ORIG",
        bank_reference_id="NPCI-RETRY-001",
        disbursement_status=retryable_status,
        cleared_at=datetime.now(UTC),
        failure_reason_code=DisbursementFailureCode.INVALID_IFSC,
    )

    reconciled = sqlite_ledger_service.reconcile_disbursement_callback(failure_callback)
    approved_payouts = sqlite_ledger_service.fetch_approved_payouts_ledger()
    approved_parcels = sqlite_ledger_service.fetch_approved_parcels_ledger()

    assert reconciled is True
    assert approved_payouts == set()
    assert approved_parcels == set()

    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-retry-new",
        session_id="sess-retry-new",
        payload_id="ext-retry-new",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        disbursement_txn_id="PFMS-RETRY-NEW",
    )
    assert (
        VALID_PILOT_CITIZEN_HMAC,
        "KHARIF-2026",
    ) in sqlite_ledger_service.fetch_approved_payouts_ledger()


def test_cag_audit_trigger_logs_disbursement_transitions_and_metadata_only_updates(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies CAG update trigger logs payment settlements and metadata-only mutations."""
    expected_history_count = 4
    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-cag-flow",
        session_id="sess-cag-flow",
        payload_id="ext-cag-flow",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        disbursement_txn_id="PFMS-CAG-FLOW",
    )

    initiated_ok = sqlite_ledger_service.reconcile_disbursement_callback(
        DisbursementCallbackPayload(
            disbursement_txn_id="PFMS-CAG-FLOW",
            bank_reference_id="NPCI-CAG-INIT-1",
            disbursement_status=DisbursementStatus.INITIATED,
            cleared_at=datetime.now(UTC),
        )
    )
    success_ok = sqlite_ledger_service.reconcile_disbursement_callback(
        DisbursementCallbackPayload(
            disbursement_txn_id="PFMS-CAG-FLOW",
            bank_reference_id="NPCI-CAG-SUCC-1",
            disbursement_status=DisbursementStatus.SUCCESS,
            cleared_at=datetime.now(UTC),
        )
    )
    sqlite_ledger_service.record_governance_decision(
        claim_id="claim-cag-flow",
        session_id="sess-cag-flow",
        payload_id="ext-cag-flow",
        tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
        application_status="APPROVED",
        claimant_eligibility_status="ELIGIBLE",
        governance_action="AUTO_APPROVE",
        disbursement_status="SUCCESS",
        active_season="KHARIF-2026",
        governance_metadata={
            "approval_amount": 17000.0,
            "disbursement_txn_id": "PFMS-CAG-FLOW",
            "audit_note": "Verified post-settlement UTR receipt",
        },
    )
    history_rows = sqlite_ledger_service.fetch_governance_audit_history("claim-cag-flow")

    assert initiated_ok is True
    assert success_ok is True
    assert len(history_rows) == expected_history_count
    assert history_rows[0]["previous_disbursement_status"] is None
    assert history_rows[0]["new_disbursement_status"] == "PENDING"
    assert history_rows[1]["previous_disbursement_status"] == "PENDING"
    assert history_rows[1]["new_disbursement_status"] == "INITIATED"
    assert history_rows[1]["metadata_changed"] == 1
    assert history_rows[2]["previous_disbursement_status"] == "INITIATED"
    assert history_rows[2]["new_disbursement_status"] == "SUCCESS"
    assert history_rows[3]["previous_disbursement_status"] == "SUCCESS"
    assert history_rows[3]["new_disbursement_status"] == "SUCCESS"
    assert history_rows[3]["metadata_changed"] == 1


def test_cag_audit_trigger_handles_128_char_actor_whitespace_fallback_and_db_commit_time(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies 128-char actor_id, blank reviewer_id -> SYSTEM:DEFAULT, and DB commit time."""
    long_reviewer_id = "CASEWORKER:" + ("A" * 117)
    backdated_evaluated_at = "2020-01-01T00:00:00Z"
    _seed_session_and_extraction(
        sqlite_ledger_service,
        session_id="sess-cag-actor",
        payload_id="ext-cag-actor",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
    )

    sqlite_ledger_service.record_governance_decision(
        claim_id="claim-cag-actor",
        session_id="sess-cag-actor",
        payload_id="ext-cag-actor",
        tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
        application_status="UNDER_REVIEW",
        claimant_eligibility_status="REQUIRES_REVIEW",
        governance_action="ROUTE_FOR_MANUAL_REVIEW",
        evaluated_at=backdated_evaluated_at,
        active_season="KHARIF-2026",
        governance_metadata={"reviewer_id": "   "},
    )
    sqlite_ledger_service.record_governance_decision(
        claim_id="claim-cag-actor",
        session_id="sess-cag-actor",
        payload_id="ext-cag-actor",
        tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
        application_status="APPROVED",
        claimant_eligibility_status="ELIGIBLE",
        governance_action="MANUAL_APPROVE",
        evaluated_at=backdated_evaluated_at,
        disbursement_status="PENDING",
        active_season="KHARIF-2026",
        governance_metadata={"reviewer_id": long_reviewer_id, "approval_amount": 17000.0},
    )

    history_rows = sqlite_ledger_service.fetch_governance_audit_history("claim-cag-actor")
    assert history_rows[0]["actor_id"] == "SYSTEM:DEFAULT"
    assert history_rows[0]["changed_at"] != backdated_evaluated_at
    assert history_rows[1]["actor_id"] == long_reviewer_id
    assert history_rows[1]["changed_at"] != backdated_evaluated_at


def test_cag_before_delete_trigger_blocks_governance_ledger_deletion(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies BEFORE DELETE trigger blocks DELETE on application_governance_ledger."""
    _seed_approved_claim(
        sqlite_ledger_service,
        claim_id="claim-no-delete",
        session_id="sess-no-delete",
        payload_id="ext-no-delete",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        disbursement_txn_id="PFMS-NO-DELETE",
    )

    with (
        pytest.raises(IntegrityError, match="immutable and cannot be deleted"),
        sqlite_ledger_service.database_engine.begin() as connection,
    ):
        connection.execute(
            text("DELETE FROM application_governance_ledger WHERE claim_id = 'claim-no-delete'")
        )


_LEGACY_PRE_W1P1_SQLITE_DDL: Final[str] = """
CREATE TABLE session_telemetry_log (
    session_id TEXT PRIMARY KEY,
    tokenized_phone_hash TEXT NOT NULL,
    ingress_channel TEXT NOT NULL,
    session_status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE session_extraction_details (
    payload_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    attempt_id INTEGER NOT NULL,
    raw_unstructured_text TEXT NOT NULL,
    extraction_confidence REAL NOT NULL,
    extracted_district TEXT,
    extracted_crop_type TEXT,
    processing_state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (session_id, attempt_id)
);
CREATE TABLE application_governance_ledger (
    claim_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    payload_id TEXT NOT NULL,
    tokenized_identity_hash TEXT NOT NULL,
    application_status TEXT NOT NULL,
    claimant_eligibility_status TEXT NOT NULL,
    governance_action TEXT NOT NULL,
    evaluated_at TEXT NOT NULL,
    disbursement_status TEXT,
    governance_metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE application_governance_ledger_history (
    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL,
    previous_application_status TEXT,
    new_application_status TEXT NOT NULL,
    governance_action TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    changed_at TEXT NOT NULL
);
CREATE TABLE caseworker_review_queue (
    escalation_case_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    payload_id TEXT NOT NULL,
    tokenized_citizen_id TEXT NOT NULL,
    case_status TEXT NOT NULL,
    case_payload_json TEXT NOT NULL,
    review_audit_json TEXT NOT NULL DEFAULT '[]',
    staged_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE VIEW citizen_journey_funnel AS
SELECT session_id, tokenized_phone_hash FROM session_telemetry_log;
CREATE TRIGGER trg_audit_governance_ledger_insert
AFTER INSERT ON application_governance_ledger
BEGIN
    INSERT INTO application_governance_ledger_history (
        claim_id, previous_application_status, new_application_status,
        governance_action, actor_id, changed_at
    ) VALUES (
        NEW.claim_id, NULL, NEW.application_status,
        NEW.governance_action, 'SYSTEM:LEGACY', NEW.evaluated_at
    );
END;
CREATE TRIGGER trg_audit_governance_ledger_update
AFTER UPDATE ON application_governance_ledger
BEGIN
    INSERT INTO application_governance_ledger_history (
        claim_id, previous_application_status, new_application_status,
        governance_action, actor_id, changed_at
    ) VALUES (
        NEW.claim_id, OLD.application_status, NEW.application_status,
        NEW.governance_action, 'SYSTEM:LEGACY', NEW.evaluated_at
    );
END;
"""


def test_legacy_sqlite_database_upgrades_columns_backfills_seasons_and_refreshes_views_triggers(
    tmp_path: Path,
) -> None:
    """Verifies upgrading a pre-W1-P1 SQLite pilot DB preserves seasons and upgrades views."""
    legacy_db_path = tmp_path / "legacy_pre_w1p1_pilot.db"
    expected_funnel_column_count = 24
    raw_connection = sqlite3.connect(legacy_db_path)
    try:
        raw_connection.executescript(_LEGACY_PRE_W1P1_SQLITE_DDL)
        raw_connection.executemany(
            "INSERT INTO session_telemetry_log VALUES (?, ?, 'WHATSAPP', 'COMPLETED', ?, NULL)",
            [
                ("sess-leg-1", VALID_PILOT_CITIZEN_HMAC, "2025-08-01T10:00:00Z"),
                ("sess-leg-2", VALID_PILOT_CITIZEN_HMAC, "2026-01-15T10:00:00Z"),
                ("sess-leg-3", _SECOND_CITIZEN_HMAC, "2025-09-01T10:00:00Z"),
            ],
        )
        raw_connection.executemany(
            "INSERT INTO session_extraction_details VALUES "
            "(?, ?, 1, 'Karnal Wheat', 0.95, 'Karnal', 'Wheat', 'COMMITTED', ?)",
            [
                ("ext-leg-1", "sess-leg-1", "2025-08-01T10:00:10Z"),
                ("ext-leg-2", "sess-leg-2", "2026-01-15T10:00:10Z"),
                ("ext-leg-3", "sess-leg-3", "2025-09-01T10:00:10Z"),
            ],
        )
        legacy_metadata_one = json.dumps(
            {
                "approval_amount": 15000.0,
                "active_season": "KHARIF-2025",
                "verified_district": "करनाल",
                "verified_survey_number": "LAND-REC-4008",
                "disbursement_txn_id": "PFMS-LEG-1",
            }
        )
        legacy_metadata_two = json.dumps(
            {
                "approval_amount": 15000.0,
                "active_season": "RABI-2025-26",
                "verified_district": "Karnal",
                "verified_survey_number": "104/2",
                "disbursement_txn_id": "PFMS-LEG-2",
            }
        )
        legacy_metadata_oversized = json.dumps(
            {
                "approval_amount": 15000.0,
                "active_season": "S" * 80,
                "verified_district": "D" * 150,
                "verified_survey_number": "V" * 150,
                "disbursement_txn_id": "T" * 150,
            }
        )
        raw_connection.executemany(
            "INSERT INTO application_governance_ledger VALUES "
            "(?, ?, ?, ?, 'APPROVED', 'ELIGIBLE', 'AUTO_APPROVE', ?, 'SUCCESS', ?)",
            [
                (
                    "claim-leg-1",
                    "sess-leg-1",
                    "ext-leg-1",
                    VALID_PILOT_CITIZEN_HMAC,
                    "2025-08-01T10:01:00Z",
                    legacy_metadata_one,
                ),
                (
                    "claim-leg-2",
                    "sess-leg-2",
                    "ext-leg-2",
                    VALID_PILOT_CITIZEN_HMAC,
                    "2026-01-15T10:01:00Z",
                    legacy_metadata_two,
                ),
                (
                    "claim-leg-3",
                    "sess-leg-3",
                    "ext-leg-3",
                    _SECOND_CITIZEN_HMAC,
                    "2025-09-01T10:01:00Z",
                    legacy_metadata_oversized,
                ),
            ],
        )
        # Clear history created by initial legacy insert so we can prove upgrade backfill
        # emits zero synthetic audit history rows.
        raw_connection.execute("DELETE FROM application_governance_ledger_history")
        raw_connection.commit()
    finally:
        raw_connection.close()

    upgraded_service = LedgerPersistenceService(database_url=f"sqlite:///{legacy_db_path}")
    try:
        approved_payouts = upgraded_service.fetch_approved_payouts_ledger()
        approved_parcels = upgraded_service.fetch_approved_parcels_ledger()
        with upgraded_service.database_engine.connect() as connection:
            funnel_result = connection.execute(text("SELECT * FROM citizen_journey_funnel"))
            funnel_column_names = list(funnel_result.keys())

        assert (VALID_PILOT_CITIZEN_HMAC, "KHARIF-2025") in approved_payouts
        assert (VALID_PILOT_CITIZEN_HMAC, "RABI-2025-26") in approved_payouts
        assert ("karnal", "104/2", "KHARIF-2025") in approved_parcels
        assert ("karnal", "104/2", "RABI-2025-26") in approved_parcels
        assert len(funnel_column_names) == expected_funnel_column_count
        assert upgraded_service.fetch_governance_audit_history("claim-leg-1") == []
        assert upgraded_service.fetch_governance_audit_history("claim-leg-2") == []
        assert upgraded_service.check_readiness().is_ready is True
    finally:
        upgraded_service.dispose()


def test_upsert_preserves_historical_season_and_callback_backfills_disbursement_txn(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies ON CONFLICT(claim_id) preserves prior active_season and callback backfills TXN."""
    _seed_session_and_extraction(
        sqlite_ledger_service,
        session_id="sess-hist-001",
        payload_id="ext-hist-001",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
    )
    sqlite_ledger_service.record_governance_decision(
        claim_id="claim-hist-001",
        session_id="sess-hist-001",
        payload_id="ext-hist-001",
        tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
        application_status="APPROVED",
        claimant_eligibility_status="ELIGIBLE",
        governance_action="AUTO_APPROVE",
        disbursement_status="PENDING",
        active_season="RABI-2025-26",
        governance_metadata={
            "approval_amount": 15000.0,
            "disbursement_txn_id": "PFMS-HIST-001",
        },
    )
    # Re-upsert with whitespace active_season during a later season -> must keep RABI-2025-26
    sqlite_ledger_service.record_governance_decision(
        claim_id="claim-hist-001",
        session_id="sess-hist-001",
        payload_id="ext-hist-001",
        tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
        application_status="APPROVED",
        claimant_eligibility_status="ELIGIBLE",
        governance_action="AUTO_APPROVE",
        disbursement_status="PENDING",
        active_season="   ",
        governance_metadata={
            "approval_amount": 15000.0,
            "disbursement_txn_id": "PFMS-HIST-001",
            "audit_note": "Reconciled",
        },
    )
    # Simulate legacy row with NULL promoted disbursement_txn_id column right before callback
    with sqlite_ledger_service.database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE application_governance_ledger "
                "SET disbursement_txn_id = NULL WHERE claim_id = 'claim-hist-001'"
            )
        )
    reconciled = sqlite_ledger_service.reconcile_disbursement_callback(
        DisbursementCallbackPayload(
            disbursement_txn_id="PFMS-HIST-001",
            bank_reference_id="NPCI-HIST-UTR-1",
            disbursement_status=DisbursementStatus.SUCCESS,
            cleared_at=datetime.now(UTC),
        )
    )

    assert reconciled is True
    assert sqlite_ledger_service.fetch_approved_payouts_ledger() == {
        (VALID_PILOT_CITIZEN_HMAC, "RABI-2025-26")
    }
    with sqlite_ledger_service.database_engine.connect() as connection:
        stored_row = (
            connection.execute(
                text(
                    "SELECT disbursement_txn_id, governance_metadata "
                    "FROM application_governance_ledger "
                    "WHERE claim_id = 'claim-hist-001'"
                )
            )
            .mappings()
            .first()
        )
    assert stored_row is not None
    assert stored_row["disbursement_txn_id"] == "PFMS-HIST-001"
    parsed_metadata = json.loads(str(stored_row["governance_metadata"]))
    assert parsed_metadata["active_season"] == "RABI-2025-26"


def test_kharif_2026_claim_survives_cross_season_upsert_and_service_restart(
    tmp_path: Path,
) -> None:
    """Verifies KHARIF-2026 claims stay KHARIF-2026 after RABI-2026-27 upsert and DB restart."""
    sqlite_file = tmp_path / "cross_season_restart.db"
    first_service = LedgerPersistenceService(database_url=f"sqlite:///{sqlite_file}")
    try:
        _seed_session_and_extraction(
            first_service,
            session_id="sess-kharif-001",
            payload_id="ext-kharif-001",
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        )
        first_service.record_governance_decision(
            claim_id="claim-kharif-001",
            session_id="sess-kharif-001",
            payload_id="ext-kharif-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="UNDER_REVIEW",
            claimant_eligibility_status="REQUIRES_REVIEW",
            governance_action="ROUTE_FOR_MANUAL_REVIEW",
            active_season="KHARIF-2026",
            governance_metadata={"reviewer_id": "SYSTEM:GATE3"},
        )
        # Officer approves the Nov 30 Kharif claim on Dec 1 during RABI-2026-27
        first_service.record_governance_decision(
            claim_id="claim-kharif-001",
            session_id="sess-kharif-001",
            payload_id="ext-kharif-001",
            tokenized_identity_hash=VALID_PILOT_CITIZEN_HMAC,
            application_status="APPROVED",
            claimant_eligibility_status="ELIGIBLE",
            governance_action="MANUAL_APPROVE",
            disbursement_status="SUCCESS",
            active_season="RABI-2026-27",
            governance_metadata={
                "reviewer_id": "OFFICER-KARNAL-01",
                "approval_amount": 17000.0,
                "active_season": "RABI-2026-27",
                "disbursement_txn_id": "PFMS-KHARIF-LATE-01",
            },
        )
        # Same farmer also has a legitimate new RABI-2026-27 approval
        _seed_approved_claim(
            first_service,
            claim_id="claim-rabi-002",
            session_id="sess-rabi-002",
            payload_id="ext-rabi-002",
            tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
            active_season="RABI-2026-27",
            disbursement_txn_id="PFMS-RABI-NEW-02",
        )
    finally:
        first_service.dispose()

    restarted_service = LedgerPersistenceService(database_url=f"sqlite:///{sqlite_file}")
    try:
        approved_payouts = restarted_service.fetch_approved_payouts_ledger()
        with restarted_service.database_engine.connect() as connection:
            kharif_metadata_raw = connection.execute(
                text(
                    "SELECT governance_metadata FROM application_governance_ledger "
                    "WHERE claim_id = 'claim-kharif-001'"
                )
            ).scalar()

        assert approved_payouts == {
            (VALID_PILOT_CITIZEN_HMAC, "KHARIF-2026"),
            (VALID_PILOT_CITIZEN_HMAC, "RABI-2026-27"),
        }
        assert json.loads(str(kharif_metadata_raw))["active_season"] == "KHARIF-2026"
    finally:
        restarted_service.dispose()


def test_fetch_approved_parcels_ledger_canonicalizes_non_null_vernacular_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies non-NULL uncanonicalized promoted columns still normalize via taxonomy rules."""
    canned_rows: dict[str, list[dict[str, object]]] = {
        "WHERE application_status = 'APPROVED'": [
            {
                "claim_id": "claim-non-null-vernacular",
                "tokenized_identity_hash": VALID_PILOT_CITIZEN_HMAC,
                "active_season": "KHARIF-2026",
                "canonical_district": "करनाल",
                "canonical_survey_number": "LAND-REC-4008",
                "disbursement_txn_id": "PFMS-VERN-COL-01",
                "disbursement_status": "SUCCESS",
                "governance_metadata": {"approval_amount": 15000.0},
            }
        ]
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
        approved_parcels = service.fetch_approved_parcels_ledger()

        assert approved_parcels == {("karnal", "104/2", "KHARIF-2026")}
    finally:
        service.dispose()


def test_postgres_and_sqlite_ddl_maintain_static_table_index_and_view_parity() -> None:
    """Statically verifies PostgreSQL and SQLite DDL expose identical tables, indexes, and views."""
    pg_ddl = "\n".join(load_schema_ddl_statements(DatabaseDialect.POSTGRESQL))
    sqlite_ddl = "\n".join(load_schema_ddl_statements(DatabaseDialect.SQLITE))
    table_pattern = re.compile(r"CREATE TABLE IF NOT EXISTS\s+(\w+)")
    unique_index_pattern = re.compile(r"CREATE UNIQUE INDEX IF NOT EXISTS\s+(\w+)")
    index_pattern = re.compile(r"CREATE INDEX IF NOT EXISTS\s+(\w+)")
    view_pattern = re.compile(r"CREATE (?:OR REPLACE )?VIEW (?:IF NOT EXISTS )?(\w+)")

    assert set(table_pattern.findall(pg_ddl)) == set(table_pattern.findall(sqlite_ddl))
    assert set(unique_index_pattern.findall(pg_ddl)) == set(
        unique_index_pattern.findall(sqlite_ddl)
    )
    assert set(index_pattern.findall(pg_ddl)) == set(index_pattern.findall(sqlite_ddl))
    assert set(view_pattern.findall(pg_ddl)) == set(view_pattern.findall(sqlite_ddl))


def test_postgres_backfill_taxonomy_matches_domain_single_source_of_truth() -> None:
    """Verifies postgres_schema.sql backfill aliases stay in sync with src.domain.taxonomy."""
    pg_ddl = "\n".join(load_schema_ddl_statements(DatabaseDialect.POSTGRESQL))
    vernacular_districts = {
        alias: canonical
        for alias, canonical in CANONICAL_DISTRICT_ALIASES.items()
        if alias != canonical
    }

    for alias, canonical in vernacular_districts.items():
        assert f"WHEN '{alias}' THEN '{canonical}'" in pg_ddl
    for internal_key, survey_display in INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY.items():
        assert f"WHEN '{internal_key}' THEN '{survey_display}'" in pg_ddl


def test_stage_caseworker_ticket_retries_when_racing_ticket_closes_before_conflict_lookup(
    sqlite_ledger_service: LedgerPersistenceService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies a transient slot conflict retries once if the racing ticket closed in between."""
    expected_attempt_count = 2
    original_upsert = sqlite_ledger_service.upsert_caseworker_ticket
    attempts = {"count": 0}

    def flaky_upsert(ticket_row: CaseworkerTicketRow) -> None:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
        original_upsert(ticket_row)

    monkeypatch.setattr(sqlite_ledger_service, "upsert_caseworker_ticket", flaky_upsert)
    ticket_row = CaseworkerTicketRow(
        escalation_case_id="SPP-CASE-2026-400500",
        session_id="sess-retry-slot-01",
        payload_id="ext-retry-slot-01",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        case_status="UNDER_REVIEW",
        case_payload_json="{}",
        review_audit_json="[]",
        staged_at="2026-09-11T10:00:00Z",
    )

    was_staged, canonical_case_id = sqlite_ledger_service.stage_caseworker_ticket_if_open_slot(
        ticket_row
    )

    assert was_staged is True
    assert canonical_case_id == "SPP-CASE-2026-400500"
    assert attempts["count"] == expected_attempt_count


def test_stage_caseworker_ticket_propagates_non_slot_integrity_error(
    sqlite_ledger_service: LedgerPersistenceService,
) -> None:
    """Verifies non-slot CHECK constraint failures propagate as IntegrityError."""
    invalid_ticket_row = CaseworkerTicketRow(
        escalation_case_id="SPP-CASE-2026-400501",
        session_id="sess-invalid-slot-01",
        payload_id="ext-invalid-slot-01",
        tokenized_citizen_id=VALID_PILOT_CITIZEN_HMAC,
        case_status="INVALID_STATUS",
        case_payload_json="{}",
        review_audit_json="[]",
        staged_at="2026-09-11T10:00:00Z",
    )

    with pytest.raises(IntegrityError):
        sqlite_ledger_service.stage_caseworker_ticket_if_open_slot(invalid_ticket_row)


def test_fetch_approved_parcels_ledger_canonicalizes_legacy_null_column_vernacular_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies legacy NULL-column parcel fallback canonicalizes vernacular/land keys."""
    canned_rows: dict[str, list[dict[str, object]]] = {
        "WHERE application_status = 'APPROVED'": [
            {
                "claim_id": "claim-legacy-vernacular",
                "tokenized_identity_hash": VALID_PILOT_CITIZEN_HMAC,
                "active_season": "KHARIF-2026",
                "canonical_district": None,
                "canonical_survey_number": None,
                "disbursement_txn_id": "PFMS-VERN-01",
                "disbursement_status": "SUCCESS",
                "governance_metadata": {
                    "approval_amount": 15000.0,
                    "verified_district": "करनाल",
                    "verified_survey_number": "LAND-REC-4008",
                    "active_season": "KHARIF-2026",
                },
            }
        ]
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
        approved_parcels = service.fetch_approved_parcels_ledger()

        assert approved_parcels == {("karnal", "104/2", "KHARIF-2026")}
    finally:
        service.dispose()


def test_approved_ledgers_skip_corrupt_missing_season_instead_of_today_fallback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verifies approved ledger reads skip missing active_season instead of today fallback."""
    canned_rows: dict[str, list[dict[str, object]]] = {
        "WHERE application_status = 'APPROVED'": [
            {
                "claim_id": "claim-corrupt-season",
                "tokenized_identity_hash": VALID_PILOT_CITIZEN_HMAC,
                "active_season": "",
                "canonical_district": "karnal",
                "canonical_survey_number": "101/2",
                "disbursement_txn_id": "PFMS-CORRUPT-01",
                "disbursement_status": "SUCCESS",
                "governance_metadata": {"approval_amount": 15000.0},
            },
            {
                "claim_id": "claim-valid-season",
                "tokenized_identity_hash": _SECOND_CITIZEN_HMAC,
                "active_season": "RABI-2025-26",
                "canonical_district": "sangrur",
                "canonical_survey_number": "104/2",
                "disbursement_txn_id": "PFMS-VALID-01",
                "disbursement_status": "SUCCESS",
                "governance_metadata": {"approval_amount": 15000.0},
            },
        ]
    }
    recording_engine = _RecordingEngine(canned_rows_by_substring=canned_rows)
    monkeypatch.setattr(
        persistence_module,
        "create_engine",
        lambda *_args, **_kwargs: recording_engine,
    )
    caplog.set_level(logging.ERROR, logger="src.services.persistence.ledger_persistence_service")
    service = LedgerPersistenceService(
        database_url="postgresql+psycopg://agristack:secret@db.internal:5432/agristack_dbt"
    )
    try:
        approved_payouts = service.fetch_approved_payouts_ledger()
        approved_parcels = service.fetch_approved_parcels_ledger()

        assert approved_payouts == {(_SECOND_CITIZEN_HMAC, "RABI-2025-26")}
        assert approved_parcels == {("sangrur", "104/2", "RABI-2025-26")}
        assert any("claim-corrupt-season" in record.getMessage() for record in caplog.records)
    finally:
        service.dispose()
