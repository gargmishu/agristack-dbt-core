"""Unit tests verifying cross-dialect SQL query template parity and invariants."""

from src.services.persistence.ledger_sql_queries import (
    CASEWORKER_TICKET_UPSERT_BY_DIALECT,
    DISBURSEMENT_UPDATE_BY_DIALECT,
    EXTRACTION_INSERT_BY_DIALECT,
    FETCH_LATEST_CITIZEN_CLAIM_SQL,
    GOVERNANCE_UPSERT_BY_DIALECT,
    REQUIRED_AUDIT_TRIGGERS_BY_DIALECT,
    REQUIRED_LEDGER_TABLES,
    SESSION_TELEMETRY_UPSERT_BY_DIALECT,
)
from src.services.persistence.schema_ddl_loader import DatabaseDialect


def test_dialect_dispatch_maps_cover_both_sqlite_and_postgresql() -> None:
    """Verifies every dialect dispatch map provides both SQLite and PostgreSQL templates."""
    for dispatch_map in (
        SESSION_TELEMETRY_UPSERT_BY_DIALECT,
        EXTRACTION_INSERT_BY_DIALECT,
        GOVERNANCE_UPSERT_BY_DIALECT,
        DISBURSEMENT_UPDATE_BY_DIALECT,
        CASEWORKER_TICKET_UPSERT_BY_DIALECT,
    ):
        assert set(dispatch_map) == {DatabaseDialect.SQLITE, DatabaseDialect.POSTGRESQL}
        assert "rowid" not in dispatch_map[DatabaseDialect.SQLITE].lower()
        assert "rowid" not in dispatch_map[DatabaseDialect.POSTGRESQL].lower()

    assert "caseworker_review_queue" in REQUIRED_LEDGER_TABLES
    assert set(REQUIRED_AUDIT_TRIGGERS_BY_DIALECT) == {
        DatabaseDialect.SQLITE,
        DatabaseDialect.POSTGRESQL,
    }
    assert "rowid" not in FETCH_LATEST_CITIZEN_CLAIM_SQL.lower()
