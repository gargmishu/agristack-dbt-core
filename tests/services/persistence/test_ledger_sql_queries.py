"""Unit tests verifying cross-dialect SQL query template parity and invariants."""

import re

import pytest

from src.services.persistence.ledger_sql_queries import (
    BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT,
    CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT,
    CASEWORKER_TICKET_UPSERT_BY_DIALECT,
    DISBURSEMENT_UPDATE_BY_DIALECT,
    EXTRACTION_INSERT_BY_DIALECT,
    FETCH_APPROVED_CLAIMS_FOR_RECONCILIATION_BY_DIALECT,
    FETCH_LATEST_CITIZEN_CLAIM_SQL,
    GOVERNANCE_UPSERT_BY_DIALECT,
    REQUIRED_AUDIT_TRIGGERS_BY_DIALECT,
    REQUIRED_LEDGER_TABLES,
    SESSION_TELEMETRY_UPSERT_BY_DIALECT,
)
from src.services.persistence.schema_ddl_loader import (
    DatabaseDialect,
    load_schema_ddl_statements,
)


def test_dialect_dispatch_maps_cover_both_sqlite_and_postgresql() -> None:
    """Verifies every dialect dispatch map provides both SQLite and PostgreSQL templates."""
    for dispatch_map in (
        SESSION_TELEMETRY_UPSERT_BY_DIALECT,
        EXTRACTION_INSERT_BY_DIALECT,
        GOVERNANCE_UPSERT_BY_DIALECT,
        DISBURSEMENT_UPDATE_BY_DIALECT,
        FETCH_APPROVED_CLAIMS_FOR_RECONCILIATION_BY_DIALECT,
        BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT,
        CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT,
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


def test_postgresql_governance_upsert_dialect_parity() -> None:
    """Verifies PostgreSQL governance upsert mirrors SQLite shallow merge and JSON column sync."""
    postgres_sql = GOVERNANCE_UPSERT_BY_DIALECT[DatabaseDialect.POSTGRESQL]
    shallow_merge_clause = (
        "excluded.governance_metadata || application_governance_ledger.governance_metadata"
    )
    coalesced_txn_clause = (
        "COALESCE(application_governance_ledger.disbursement_txn_id, excluded.disbursement_txn_id)"
    )

    assert postgres_sql.count(shallow_merge_clause) == 1
    assert f"CASE WHEN {coalesced_txn_clause} IS NOT NULL" in postgres_sql
    assert f"jsonb_build_object('disbursement_txn_id', {coalesced_txn_clause})" in postgres_sql
    assert "ELSE '{}'::jsonb END" in postgres_sql

    status_preservation_match = re.search(
        r"disbursement_status\s*=\s*CASE\s+WHEN\s+"
        r"application_governance_ledger\.disbursement_status\s+IN\s*\(([^)]+)\)",
        postgres_sql,
    )
    assert status_preservation_match is not None
    assert set(re.findall(r"'([A-Z_]+)'", status_preservation_match.group(1))) == {
        "SUCCESS",
        "FAILED",
        "RETURNED",
    }

    metadata_merge_match = re.search(
        r"governance_metadata\s*=\s*jsonb_set\("
        r"CASE\s+WHEN\s+application_governance_ledger\.application_status\s*=\s*'APPROVED'\s+"
        r"OR\s+application_governance_ledger\.disbursement_status\s+IN\s*\(([^)]+)\)",
        postgres_sql,
    )
    assert metadata_merge_match is not None
    assert set(re.findall(r"'([A-Z_]+)'", metadata_merge_match.group(1))) == {
        "INITIATED",
        "SUCCESS",
        "FAILED",
        "RETURNED",
    }


@pytest.mark.parametrize(
    "dispatch_map",
    [
        CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT,
        CASEWORKER_TICKET_UPSERT_BY_DIALECT,
    ],
    ids=["insert", "upsert"],
)
@pytest.mark.parametrize(
    ("dialect", "claim_expression", "citizen_hash_expression", "session_expression"),
    [
        (DatabaseDialect.SQLITE, ":claim_id", ":tokenized_citizen_id", ":session_id"),
        (
            DatabaseDialect.POSTGRESQL,
            "CAST(:claim_id AS TEXT)",
            "CAST(:tokenized_citizen_id AS VARCHAR(64))",
            "CAST(:session_id AS TEXT)",
        ),
    ],
    ids=["sqlite", "postgres"],
)
def test_caseworker_ticket_insert_and_upsert_guard_foreign_claim_ownership(
    dispatch_map: dict[DatabaseDialect, str],
    dialect: DatabaseDialect,
    claim_expression: str,
    citizen_hash_expression: str,
    session_expression: str,
) -> None:
    """Verifies ticket INSERT/UPSERT templates guard full claim_id ownership without truncation."""
    dialect_sql = dispatch_map[dialect]
    escaped_claim = re.escape(claim_expression)
    escaped_hash = re.escape(citizen_hash_expression)
    escaped_session = re.escape(session_expression)
    guard_pattern = (
        rf"NOT\s+EXISTS\s*\(\s*SELECT\s+1\s+FROM\s+application_governance_ledger\s+AS\s+"
        rf"(?P<alias>\w+)\s+WHERE\s+(?P=alias)\.claim_id\s*=\s*{escaped_claim}\s+"
        rf"AND\s*\(\s*LOWER\((?P=alias)\.tokenized_identity_hash\)\s*!=\s*{escaped_hash}\s+"
        rf"OR\s+(?P=alias)\.session_id\s*!=\s*{escaped_session}\s*\)\s*\)"
    )

    assert f"{claim_expression} IS NULL" in dialect_sql
    assert re.search(guard_pattern, dialect_sql) is not None
    assert "CAST(:claim_id AS VARCHAR" not in dialect_sql


@pytest.mark.parametrize(
    ("dispatch_map", "owner_parameter"),
    [
        (CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT, "tokenized_citizen_id"),
        (CASEWORKER_TICKET_UPSERT_BY_DIALECT, "tokenized_citizen_id"),
        (GOVERNANCE_UPSERT_BY_DIALECT, "tokenized_identity_hash"),
    ],
    ids=["ticket-insert", "ticket-upsert", "governance-upsert"],
)
@pytest.mark.parametrize("dialect", [DatabaseDialect.SQLITE, DatabaseDialect.POSTGRESQL])
def test_ticket_and_governance_writes_guard_foreign_session_ownership(
    dispatch_map: dict[DatabaseDialect, str],
    owner_parameter: str,
    dialect: DatabaseDialect,
) -> None:
    """Verifies ticket and governance templates guard both session tables without truncation."""
    dialect_sql = dispatch_map[dialect]
    session_expression = (
        "CAST(:session_id AS TEXT)" if dialect == DatabaseDialect.POSTGRESQL else ":session_id"
    )
    owner_expression = (
        f"CAST(:{owner_parameter} AS VARCHAR(64))"
        if dialect == DatabaseDialect.POSTGRESQL
        else f":{owner_parameter}"
    )
    escaped_session = re.escape(session_expression)
    escaped_owner = re.escape(owner_expression)
    telemetry_guard = (
        rf"NOT\s+EXISTS\s*\(\s*SELECT\s+1\s+FROM\s+session_telemetry_log\s+AS\s+(?P<alias>\w+)\s+"
        rf"WHERE\s+(?P=alias)\.session_id\s*=\s*{escaped_session}\s+"
        rf"AND\s+LOWER\((?P=alias)\.tokenized_phone_hash\)\s*!=\s*{escaped_owner}\s*\)"
    )
    ticket_guard = (
        rf"NOT\s+EXISTS\s*\(\s*SELECT\s+1\s+FROM\s+caseworker_review_queue\s+AS\s+(?P<alias>\w+)"
        rf"\s+WHERE\s+(?P=alias)\.session_id\s*=\s*{escaped_session}\s+"
        rf"AND\s+LOWER\((?P=alias)\.tokenized_citizen_id\)\s*!=\s*{escaped_owner}\s*\)"
    )

    assert re.search(telemetry_guard, dialect_sql) is not None
    assert re.search(ticket_guard, dialect_sql) is not None
    assert "CAST(:canonical_district AS VARCHAR" not in dialect_sql
    assert "CAST(:canonical_survey_number AS VARCHAR" not in dialect_sql
    assert "CAST(:disbursement_txn_id AS VARCHAR" not in dialect_sql


@pytest.mark.parametrize(
    ("dialect", "trimmed_claim_expression", "expected_blank_predicate"),
    [
        (
            DatabaseDialect.SQLITE,
            "TRIM(claim_id, ' ' || char(9) || char(10) || char(11) || char(12) || char(13) || "
            "char(160))",
            "claim_id IS :expected_blank_claim_id",
        ),
        (
            DatabaseDialect.POSTGRESQL,
            r"BTRIM(claim_id, E' \t\n\u000B\f\r\u00A0')",
            "claim_id IS NOT DISTINCT FROM CAST(:expected_blank_claim_id AS TEXT)",
        ),
    ],
    ids=["sqlite", "postgres"],
)
def test_caseworker_ticket_backfill_trims_multichar_whitespace_by_dialect(
    dialect: DatabaseDialect,
    trimmed_claim_expression: str,
    expected_blank_predicate: str,
) -> None:
    """Verifies ticket claim_id backfill trims ASCII/NBSP whitespace and keeps CAS fallback."""
    dialect_sql = BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT[dialect]
    escaped_trim = re.escape(trimmed_claim_expression)
    escaped_expected_blank = re.escape(expected_blank_predicate)
    joined_predicate_pattern = (
        rf"AND\s*\(\s*"
        rf"(?:NULLIF\(\s*{escaped_trim}\s*,\s*''\s*\)\s+IS\s+NULL\s+OR\s+{escaped_expected_blank}"
        rf"|{escaped_expected_blank}\s+OR\s+NULLIF\(\s*{escaped_trim}\s*,\s*''\s*\)\s+IS\s+NULL)"
        rf"\s*\)"
    )

    assert re.search(joined_predicate_pattern, dialect_sql) is not None
    assert r"\v" not in dialect_sql


@pytest.mark.parametrize(
    (
        "dialect",
        "trimmed_claim_expression",
        "expected_raw_bind",
        "expected_trimmed_bind",
    ),
    [
        (
            DatabaseDialect.SQLITE,
            "TRIM(caseworker_review_queue.claim_id, ' ' || char(9) || char(10) || char(11) || "
            "char(12) || char(13) || char(160))",
            ":expected_raw_existing_claim_id",
            ":expected_trimmed_existing_claim_id",
        ),
        (
            DatabaseDialect.POSTGRESQL,
            r"BTRIM(caseworker_review_queue.claim_id, E' \t\n\u000B\f\r\u00A0')",
            "CAST(:expected_raw_existing_claim_id AS TEXT)",
            "CAST(:expected_trimmed_existing_claim_id AS TEXT)",
        ),
    ],
    ids=["sqlite", "postgres"],
)
def test_caseworker_ticket_upsert_guards_persisted_claim_and_blank_claim_id(
    dialect: DatabaseDialect,
    trimmed_claim_expression: str,
    expected_raw_bind: str,
    expected_trimmed_bind: str,
) -> None:
    """Verifies UPSERT DO UPDATE normalizes Unicode blank/padded claim_id and guards ownership."""
    dialect_sql = CASEWORKER_TICKET_UPSERT_BY_DIALECT[dialect]
    escaped_trim = re.escape(trimmed_claim_expression)
    escaped_raw = re.escape(expected_raw_bind)
    escaped_trimmed = re.escape(expected_trimmed_bind)
    effective_claim_pattern = (
        rf"CASE\s+WHEN\s+caseworker_review_queue\.claim_id\s*=\s*{escaped_raw}\s+"
        rf"THEN\s+{escaped_trimmed}\s+"
        rf"ELSE\s+NULLIF\(\s*{escaped_trim}\s*,\s*''\s*\)\s+END"
    )
    coalesce_pattern = (
        rf"claim_id\s*=\s*COALESCE\(\s*{effective_claim_pattern}\s*,\s*excluded\.claim_id\s*\)"
    )
    persisted_claim_guard = (
        rf"AND\s*\(\s*{effective_claim_pattern}\s+IS\s+NULL\s+"
        rf"OR\s+NOT\s+EXISTS\s*\(\s*SELECT\s+1\s+FROM\s+application_governance_ledger\s+AS\s+"
        rf"(?P<alias>\w+)\s+WHERE\s+(?P=alias)\.claim_id\s*=\s*{effective_claim_pattern}\s+"
        rf"AND\s*\(\s*"
        rf"LOWER\((?P=alias)\.tokenized_identity_hash\)\s*!=\s*excluded\.tokenized_citizen_id\s+"
        rf"OR\s+(?P=alias)\.session_id\s*!=\s*excluded\.session_id\s*"
        rf"\)\s*\)\s*\)"
    )

    assert re.search(coalesce_pattern, dialect_sql) is not None
    assert re.search(persisted_claim_guard, dialect_sql) is not None
    assert ":expected_blank_claim_id" not in dialect_sql
    assert r"\v" not in dialect_sql


def test_postgres_schema_enforces_composite_session_owner_foreign_keys() -> None:
    """Verifies PostgreSQL schema defines composite session-owner UNIQUE and NOT VALID FKs."""
    postgres_ddl = "\n".join(load_schema_ddl_statements(DatabaseDialect.POSTGRESQL))
    unique_owner_pattern = (
        r"CONSTRAINT\s+uq_session_telemetry_owner\s+"
        r"UNIQUE\s*\(\s*session_id\s*,\s*tokenized_phone_hash\s*\)"
    )
    ticket_fk_pattern = (
        r"ADD\s+CONSTRAINT\s+caseworker_review_queue_session_owner_fkey\s+"
        r"FOREIGN\s+KEY\s*\(\s*session_id\s*,\s*tokenized_citizen_id\s*\)\s+"
        r"REFERENCES\s+session_telemetry_log\s*\(\s*session_id\s*,\s*tokenized_phone_hash\s*\)\s+"
        r"ON\s+UPDATE\s+CASCADE\s+NOT\s+VALID"
    )
    governance_fk_pattern = (
        r"ADD\s+CONSTRAINT\s+application_governance_ledger_session_owner_fkey\s+"
        r"FOREIGN\s+KEY\s*\(\s*session_id\s*,\s*tokenized_identity_hash\s*\)\s+"
        r"REFERENCES\s+session_telemetry_log\s*\(\s*session_id\s*,\s*tokenized_phone_hash\s*\)\s+"
        r"ON\s+UPDATE\s+CASCADE\s+NOT\s+VALID"
    )

    assert re.search(unique_owner_pattern, postgres_ddl) is not None
    assert re.search(ticket_fk_pattern, postgres_ddl) is not None
    assert re.search(governance_fk_pattern, postgres_ddl) is not None


def test_postgres_schema_normalizes_legacy_blank_and_padded_ticket_claim_id() -> None:
    """Verifies PostgreSQL startup migration trims legacy blank/padded ticket claim_id rows."""
    postgres_ddl = "\n".join(load_schema_ddl_statements(DatabaseDialect.POSTGRESQL))
    trimmed_claim = re.escape(r"BTRIM(claim_id, E' \t\n\u000B\f\r\u00A0')")
    migration_pattern = (
        rf"UPDATE\s+caseworker_review_queue\s+"
        rf"SET\s+claim_id\s*=\s*NULLIF\(\s*{trimmed_claim}\s*,\s*''\s*\)\s+"
        rf"WHERE\s+claim_id\s+IS\s+NOT\s+NULL\s+"
        rf"AND\s+claim_id\s+IS\s+DISTINCT\s+FROM\s+NULLIF\(\s*{trimmed_claim}\s*,\s*''\s*\)"
    )

    assert re.search(migration_pattern, postgres_ddl) is not None


def test_postgres_disbursement_settlement_update_casts_nullable_expected_status() -> None:
    """Verifies PostgreSQL CAS update casts :expected_disbursement_status AS TEXT for NULL rows."""
    postgres_sql = DISBURSEMENT_UPDATE_BY_DIALECT[DatabaseDialect.POSTGRESQL]

    assert (
        "disbursement_status IS NOT DISTINCT FROM CAST(:expected_disbursement_status AS TEXT)"
        in postgres_sql
    )
