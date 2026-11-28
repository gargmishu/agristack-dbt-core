"""Relational Ledger Persistence Service for Sovereign DPI Pilot Deployments.

Implements dual-backend relational persistence supporting both PostgreSQL (Supabase/Neon/MeghRaj)
and persistent SQLite ('sqlite:///./agristack_pilot.db') via SQLAlchemy 2.0 Core. Enforces
Zero-Trust PII invariants (64-character SHA-256 HMAC tokens), terminal JSONB check constraints,
immutable audit history triggers, and window-function analytical deduplication.

See: decisions/step0.4_database_schema_design.md
See: decisions/step4.5_database_persistence_and_analytical_deduplication.md
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import StaticPool

from src.config.service_settings import get_active_crop_season, get_database_url
from src.data_models.disbursement import DisbursementCallbackPayload
from src.services.ai.vernacular_entity_parser import VernacularEntityParser

__all__ = [
    "DatabaseDialect",
    "LedgerPersistenceService",
    "LedgerReadinessReport",
    "detect_database_dialect",
    "load_schema_ddl_statements",
]

_EXPECTED_TOKEN_HEX_LENGTH: Final[int] = 64
_TERMINAL_DISBURSEMENT_STATUSES: Final[frozenset[str]] = frozenset(
    {"SUCCESS", "FAILED", "RETURNED"}
)
_DOLLAR_QUOTE_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"\$[A-Za-z_0-9]*\$")
_SQL_IDENTIFIER_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_SQLITE_URL_PREFIXES: Final[tuple[str, ...]] = ("sqlite:", "sqlite+")
_POSTGRESQL_URL_PREFIXES: Final[tuple[str, ...]] = (
    "postgresql:",
    "postgresql+",
    "postgres:",
    "postgres+",
)


class DatabaseDialect(StrEnum):
    """Supported relational ledger persistence backends."""

    SQLITE = "sqlite"
    POSTGRESQL = "postgresql"


_SCHEMA_FILENAME_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: "sqlite_schema.sql",
    DatabaseDialect.POSTGRESQL: "postgres_schema.sql",
}

_REQUIRED_LEDGER_TABLES: Final[tuple[str, ...]] = (
    "session_telemetry_log",
    "session_extraction_details",
    "application_governance_ledger",
    "application_governance_ledger_history",
    "caseworker_review_queue",
)

_REQUIRED_AUDIT_TRIGGERS_BY_DIALECT: Final[dict[DatabaseDialect, tuple[str, ...]]] = {
    DatabaseDialect.SQLITE: (
        "trg_audit_governance_ledger_insert",
        "trg_audit_governance_ledger_update",
        "trg_prevent_governance_history_update",
        "trg_prevent_governance_history_delete",
    ),
    DatabaseDialect.POSTGRESQL: (
        "trg_audit_governance_ledger_insert",
        "trg_audit_governance_ledger_update",
        "trg_prevent_governance_ledger_history_mutation",
    ),
}

_READINESS_PING_SQL: Final[str] = "SELECT 1"
_SQLITE_LIST_TABLES_SQL: Final[str] = "SELECT name FROM sqlite_master WHERE type = 'table'"
_SQLITE_LIST_TRIGGERS_SQL: Final[str] = "SELECT name FROM sqlite_master WHERE type = 'trigger'"
_POSTGRES_LIST_TABLES_SQL: Final[str] = (
    "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
)
_POSTGRES_LIST_TRIGGERS_SQL: Final[str] = (
    "SELECT DISTINCT trigger_name FROM information_schema.triggers "
    "WHERE trigger_schema = current_schema()"
)


@dataclass(frozen=True)
class LedgerReadinessReport:
    """Result of a lightweight DB ping plus immutable governance table/trigger audit."""

    is_ready: bool
    dialect: str
    db_reachable: bool
    missing_tables: tuple[str, ...] = ()
    missing_triggers: tuple[str, ...] = ()
    error_detail: str | None = None


def detect_database_dialect(database_url: str) -> DatabaseDialect:
    """Determines the relational database dialect from a SQLAlchemy connection URL.

    Args:
        database_url: SQLAlchemy database URL (e.g., 'sqlite:///...' or
            'postgresql+psycopg://...').

    Returns:
        Matching DatabaseDialect enum member.

    Raises:
        ValueError: If the URL scheme is empty or not a supported SQLite/PostgreSQL dialect.
    """
    normalized_url = database_url.strip().lower()
    if normalized_url.startswith(_SQLITE_URL_PREFIXES):
        return DatabaseDialect.SQLITE
    if normalized_url.startswith(_POSTGRESQL_URL_PREFIXES):
        return DatabaseDialect.POSTGRESQL
    raise ValueError(
        f"Unsupported relational database URL dialect: '{database_url}'. "
        "Expected a 'sqlite://' or 'postgresql://' connection URI."
    )


@lru_cache(maxsize=2)
def load_schema_ddl_statements(dialect: DatabaseDialect) -> tuple[str, ...]:
    """Loads and splits idempotent DDL statements for the requested database dialect.

    Preserves PostgreSQL dollar-quoted (`$$ ... $$`) PL/pgSQL trigger functions and SQLite
    `CREATE TRIGGER ... BEGIN ... END;` blocks without splitting internal semicolons.

    Args:
        dialect: Target relational database dialect (SQLite or PostgreSQL).

    Returns:
        Ordered tuple of executable SQL DDL statements terminating with ';'.
    """
    schema_filename = _SCHEMA_FILENAME_BY_DIALECT[dialect]
    schema_path = Path(__file__).with_name("schema") / schema_filename
    raw_schema_text = schema_path.read_text(encoding="utf-8")
    return _split_sql_statements(raw_schema_text)


# Upsert query for session telemetry log
_SESSION_TELEMETRY_LOG_UPSERT: Final[str] = """
INSERT INTO session_telemetry_log (
    session_id,
    tokenized_phone_hash,
    ingress_channel,
    session_status,
    created_at,
    completed_at
) VALUES (
    :session_id,
    :tokenized_phone_hash,
    :ingress_channel,
    :session_status,
    :created_at,
    :completed_at
)
ON CONFLICT(session_id) DO UPDATE SET
    session_status = excluded.session_status,
    completed_at = COALESCE(excluded.completed_at, session_telemetry_log.completed_at)
"""

_POSTGRES_SESSION_TELEMETRY_LOG_UPSERT: Final[str] = """
INSERT INTO session_telemetry_log (
    session_id,
    tokenized_phone_hash,
    ingress_channel,
    session_status,
    created_at,
    completed_at
) VALUES (
    :session_id,
    :tokenized_phone_hash,
    :ingress_channel,
    :session_status,
    CAST(:created_at AS TIMESTAMPTZ),
    CAST(:completed_at AS TIMESTAMPTZ)
)
ON CONFLICT(session_id) DO UPDATE SET
    session_status = excluded.session_status,
    completed_at = COALESCE(excluded.completed_at, session_telemetry_log.completed_at)
"""

# SQL templates for extraction details
_SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL: Final[str] = """
    UPDATE session_extraction_details
    SET processing_state = 'SUPERSEDED'
    WHERE session_id = :session_id
      AND attempt_id < :attempt_id
      AND processing_state = 'STAGED'
    -- Ensure only staged rows prior to the current attempt are superseded
"""

_INSERT_SESSION_EXTRACTION_DETAILS_SQL: Final[str] = """
    INSERT INTO session_extraction_details (
        payload_id,
        session_id,
        attempt_id,
        raw_unstructured_text,
        extraction_confidence,
        extracted_district,
        extracted_crop_type,
        extracted_survey_number,
        processing_state,
        created_at
    ) VALUES (
        :payload_id,
        :session_id,
        :attempt_id,
        :raw_unstructured_text,
        :extraction_confidence,
        :extracted_district,
        :extracted_crop_type,
        :extracted_survey_number,
        :processing_state,
        :created_at
    ) ON CONFLICT(session_id, attempt_id) DO UPDATE SET
        -- Use UNIQUE (session_id, attempt_id) conflict to upsert attempt data safely
        payload_id = excluded.payload_id,
        raw_unstructured_text = excluded.raw_unstructured_text,
        extraction_confidence = excluded.extraction_confidence,
        extracted_district = excluded.extracted_district,
        extracted_crop_type = excluded.extracted_crop_type,
        extracted_survey_number = excluded.extracted_survey_number,
        processing_state = excluded.processing_state,
        created_at = excluded.created_at
"""

_POSTGRES_INSERT_SESSION_EXTRACTION_DETAILS_SQL: Final[str] = """
    INSERT INTO session_extraction_details (
        payload_id,
        session_id,
        attempt_id,
        raw_unstructured_text,
        extraction_confidence,
        extracted_district,
        extracted_crop_type,
        extracted_survey_number,
        processing_state,
        created_at
    ) VALUES (
        :payload_id,
        :session_id,
        :attempt_id,
        :raw_unstructured_text,
        :extraction_confidence,
        :extracted_district,
        :extracted_crop_type,
        :extracted_survey_number,
        :processing_state,
        CAST(:created_at AS TIMESTAMPTZ)
    ) ON CONFLICT(session_id, attempt_id) DO UPDATE SET
        payload_id = excluded.payload_id,
        raw_unstructured_text = excluded.raw_unstructured_text,
        extraction_confidence = excluded.extraction_confidence,
        extracted_district = excluded.extracted_district,
        extracted_crop_type = excluded.extracted_crop_type,
        extracted_survey_number = excluded.extracted_survey_number,
        processing_state = excluded.processing_state,
        created_at = excluded.created_at
"""
# SQL template for the deduplicated citizen journey funnel
_DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL: Final[str] = """
WITH ranked_extractions AS (
    SELECT
        payload_id,
        session_id,
        attempt_id AS total_conversational_turns,
        extraction_confidence AS final_extraction_confidence,
        extracted_district,
        extracted_crop_type,
        extracted_survey_number,
        processing_state,
        ROW_NUMBER() OVER (
            PARTITION BY session_id
            ORDER BY attempt_id DESC
        ) AS row_rank
    FROM session_extraction_details
),
deduplicated_extractions AS (
    SELECT *
    FROM ranked_extractions
    WHERE row_rank = 1
),
ranked_ledger AS (
    SELECT
        claim_id,
        session_id,
        payload_id,
        tokenized_identity_hash,
        application_status,
        claimant_eligibility_status,
        governance_action,
        disbursement_status,
        governance_metadata,
        ROW_NUMBER() OVER (
            PARTITION BY session_id
            ORDER BY claim_id DESC
        ) AS ledger_rank
    FROM application_governance_ledger
),
deduplicated_ledger AS (
    SELECT *
    FROM ranked_ledger
    WHERE ledger_rank = 1
)
SELECT
    session_log.session_id,
    session_log.tokenized_phone_hash,
    session_log.ingress_channel,
    session_log.session_status,
    session_log.created_at AS session_started_at,
    session_log.completed_at AS session_completed_at,
    extractions.total_conversational_turns,
    extractions.final_extraction_confidence,
    extractions.extracted_district,
    extractions.extracted_crop_type,
    extractions.extracted_survey_number,
    ledger.claim_id,
    ledger.application_status,
    ledger.claimant_eligibility_status,
    ledger.governance_action,
    ledger.disbursement_status,
    ledger.governance_metadata
FROM session_telemetry_log AS session_log
LEFT JOIN deduplicated_extractions AS extractions
    ON session_log.session_id = extractions.session_id
LEFT JOIN deduplicated_ledger AS ledger
    ON session_log.session_id = ledger.session_id
ORDER BY session_log.created_at ASC
"""

# SQL template for governance ledger upsert
_GOVERNANCE_LEDGER_UPSERT_SQL: Final[str] = """
    INSERT INTO application_governance_ledger (
        claim_id,
        session_id,
        payload_id,
        tokenized_identity_hash,
        application_status,
        claimant_eligibility_status,
        governance_action,
        evaluated_at,
        disbursement_status,
        governance_metadata
    ) VALUES (
        :claim_id,
        :session_id,
        :payload_id,
        :tokenized_identity_hash,
        :application_status,
        :claimant_eligibility_status,
        :governance_action,
        :evaluated_at,
        :disbursement_status,
        :governance_metadata
    ) ON CONFLICT(claim_id) DO UPDATE SET
        application_status = excluded.application_status,
        governance_action = excluded.governance_action,
        evaluated_at = excluded.evaluated_at,
        disbursement_status = COALESCE(
            excluded.disbursement_status,
            application_governance_ledger.disbursement_status
        ),
        governance_metadata = excluded.governance_metadata
"""

_POSTGRES_GOVERNANCE_LEDGER_UPSERT_SQL: Final[str] = """
    INSERT INTO application_governance_ledger (
        claim_id,
        session_id,
        payload_id,
        tokenized_identity_hash,
        application_status,
        claimant_eligibility_status,
        governance_action,
        evaluated_at,
        disbursement_status,
        governance_metadata
    ) VALUES (
        :claim_id,
        :session_id,
        :payload_id,
        :tokenized_identity_hash,
        :application_status,
        :claimant_eligibility_status,
        :governance_action,
        CAST(:evaluated_at AS TIMESTAMPTZ),
        :disbursement_status,
        CAST(:governance_metadata AS JSONB)
    ) ON CONFLICT(claim_id) DO UPDATE SET
        application_status = excluded.application_status,
        governance_action = excluded.governance_action,
        evaluated_at = excluded.evaluated_at,
        disbursement_status = COALESCE(
            excluded.disbursement_status,
            application_governance_ledger.disbursement_status
        ),
        governance_metadata = excluded.governance_metadata
"""

# SQL template for fetching the immutable audit trail for a claim
_FETCH_GOVERNANCE_AUDIT_HISTORY_SQL: Final[str] = """\
    SELECT
        history_id,
        claim_id,
        previous_application_status,
        new_application_status,
        governance_action,
        actor_id,
        changed_at
    FROM application_governance_ledger_history
    WHERE claim_id = :claim_id
    ORDER BY changed_at ASC, history_id ASC\
"""

_FETCH_APPROVED_CLAIMS_SQL: Final[str] = """\
    SELECT
        claim_id,
        tokenized_identity_hash,
        disbursement_status,
        governance_metadata
    FROM application_governance_ledger
    WHERE application_status = 'APPROVED'\
"""

_FETCH_NEXT_ATTEMPT_COUNT_SQL: Final[str] = """\
    SELECT COALESCE(MAX(attempt_id), 0) + 1 AS next_attempt_id
    FROM session_extraction_details
    WHERE session_id = :session_id\
"""

_FETCH_SESSION_EXTRACTED_ENTITIES_SQL: Final[str] = """\
    SELECT
        extracted_district,
        extracted_crop_type,
        extracted_survey_number,
        extraction_confidence,
        raw_unstructured_text
    FROM session_extraction_details
    WHERE session_id = :session_id
    ORDER BY attempt_id ASC\
"""

_FETCH_LATEST_CITIZEN_CLAIM_SQL: Final[str] = """\
    SELECT
        claim_id,
        session_id,
        application_status,
        claimant_eligibility_status,
        governance_action,
        disbursement_status,
        evaluated_at,
        governance_metadata
    FROM application_governance_ledger
    WHERE tokenized_identity_hash = :tokenized_identity_hash
    ORDER BY
        CASE application_status
            WHEN 'APPROVED' THEN 0
            WHEN 'UNDER_REVIEW' THEN 1
            ELSE 2
        END ASC,
        evaluated_at DESC,
        claim_id DESC
    LIMIT 1\
"""

_FETCH_ALL_CITIZEN_CLAIMS_SQL: Final[str] = """\
    SELECT
        claim_id,
        session_id,
        application_status,
        claimant_eligibility_status,
        governance_action,
        disbursement_status,
        evaluated_at,
        governance_metadata
    FROM application_governance_ledger
    WHERE tokenized_identity_hash = :tokenized_identity_hash
    ORDER BY
        CASE application_status
            WHEN 'APPROVED' THEN 0
            WHEN 'UNDER_REVIEW' THEN 1
            ELSE 2
        END ASC,
        evaluated_at DESC,
        claim_id DESC
    LIMIT :limit_rows\
"""

_FETCH_RECENT_SESSIONS_SQL: Final[str] = """\
    SELECT
        session_id,
        tokenized_phone_hash,
        ingress_channel,
        session_status,
        created_at,
        completed_at
    FROM session_telemetry_log
    ORDER BY created_at DESC, session_id DESC
    LIMIT :limit_rows\
"""

_FETCH_ALL_EXTRACTION_TURNS_SQL: Final[str] = """\
    SELECT
        payload_id,
        session_id,
        attempt_id,
        raw_unstructured_text,
        extraction_confidence,
        extracted_district,
        extracted_crop_type,
        extracted_survey_number,
        processing_state,
        created_at
    FROM session_extraction_details
    ORDER BY session_id ASC, attempt_id ASC\
"""

_FETCH_ALL_GOVERNANCE_CLAIMS_SQL: Final[str] = """\
    SELECT
        claim_id,
        session_id,
        payload_id,
        tokenized_identity_hash,
        application_status,
        claimant_eligibility_status,
        governance_action,
        evaluated_at,
        disbursement_status,
        governance_metadata
    FROM application_governance_ledger
    ORDER BY evaluated_at DESC, claim_id DESC\
"""

_FETCH_ALL_AUDIT_HISTORY_SQL: Final[str] = """\
    SELECT
        history_id,
        claim_id,
        previous_application_status,
        new_application_status,
        governance_action,
        actor_id,
        changed_at
    FROM application_governance_ledger_history
    ORDER BY changed_at ASC, history_id ASC\
"""

_UPDATE_DISBURSEMENT_SETTLEMENT_SQL: Final[str] = """\
    UPDATE application_governance_ledger
    SET disbursement_status = :disbursement_status,
        governance_metadata = :governance_metadata
    WHERE claim_id = :claim_id\
"""

_POSTGRES_UPDATE_DISBURSEMENT_SETTLEMENT_SQL: Final[str] = """\
    UPDATE application_governance_ledger
    SET disbursement_status = :disbursement_status,
        governance_metadata = CAST(:governance_metadata AS JSONB)
    WHERE claim_id = :claim_id\
"""

_UPSERT_CASEWORKER_TICKET_SQL: Final[str] = """\
    INSERT INTO caseworker_review_queue (
        escalation_case_id,
        session_id,
        payload_id,
        tokenized_citizen_id,
        case_status,
        case_payload_json,
        review_audit_json,
        staged_at,
        updated_at
    ) VALUES (
        :escalation_case_id,
        :session_id,
        :payload_id,
        :tokenized_citizen_id,
        :case_status,
        :case_payload_json,
        :review_audit_json,
        :staged_at,
        :updated_at
    ) ON CONFLICT(escalation_case_id) DO UPDATE SET
        case_status = excluded.case_status,
        case_payload_json = excluded.case_payload_json,
        review_audit_json = excluded.review_audit_json,
        updated_at = excluded.updated_at\
"""

_POSTGRES_UPSERT_CASEWORKER_TICKET_SQL: Final[str] = """\
    INSERT INTO caseworker_review_queue (
        escalation_case_id,
        session_id,
        payload_id,
        tokenized_citizen_id,
        case_status,
        case_payload_json,
        review_audit_json,
        staged_at,
        updated_at
    ) VALUES (
        :escalation_case_id,
        :session_id,
        :payload_id,
        :tokenized_citizen_id,
        :case_status,
        CAST(:case_payload_json AS JSONB),
        CAST(:review_audit_json AS JSONB),
        CAST(:staged_at AS TIMESTAMPTZ),
        CAST(:updated_at AS TIMESTAMPTZ)
    ) ON CONFLICT(escalation_case_id) DO UPDATE SET
        case_status = excluded.case_status,
        case_payload_json = excluded.case_payload_json,
        review_audit_json = excluded.review_audit_json,
        updated_at = excluded.updated_at\
"""

_FETCH_CASEWORKER_TICKET_SQL: Final[str] = """\
    SELECT
        escalation_case_id,
        session_id,
        payload_id,
        tokenized_citizen_id,
        case_status,
        case_payload_json,
        review_audit_json,
        staged_at,
        updated_at
    FROM caseworker_review_queue
    WHERE escalation_case_id = :escalation_case_id\
"""

_FETCH_CASEWORKER_TICKETS_SQL: Final[str] = """\
    SELECT
        escalation_case_id,
        session_id,
        payload_id,
        tokenized_citizen_id,
        case_status,
        case_payload_json,
        review_audit_json,
        staged_at,
        updated_at
    FROM caseworker_review_queue
    ORDER BY staged_at ASC, escalation_case_id ASC\
"""

_FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL: Final[str] = """\
    SELECT
        escalation_case_id,
        session_id,
        payload_id,
        tokenized_citizen_id,
        case_status,
        case_payload_json,
        review_audit_json,
        staged_at,
        updated_at
    FROM caseworker_review_queue
    WHERE case_status = :case_status
    ORDER BY staged_at ASC, escalation_case_id ASC\
"""

_SESSION_TELEMETRY_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _SESSION_TELEMETRY_LOG_UPSERT,
    DatabaseDialect.POSTGRESQL: _POSTGRES_SESSION_TELEMETRY_LOG_UPSERT,
}
_EXTRACTION_INSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _INSERT_SESSION_EXTRACTION_DETAILS_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_INSERT_SESSION_EXTRACTION_DETAILS_SQL,
}
_GOVERNANCE_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _GOVERNANCE_LEDGER_UPSERT_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_GOVERNANCE_LEDGER_UPSERT_SQL,
}
_DISBURSEMENT_UPDATE_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _UPDATE_DISBURSEMENT_SETTLEMENT_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_UPDATE_DISBURSEMENT_SETTLEMENT_SQL,
}
_CASEWORKER_TICKET_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _UPSERT_CASEWORKER_TICKET_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_UPSERT_CASEWORKER_TICKET_SQL,
}


class LedgerPersistenceService:
    """Relational persistence service for AgriStack DBT sessions, turns, and governance ledgers."""

    def __init__(self, database_url: str | None = None) -> None:
        """Initializes the persistence service and ensures schema tables and triggers exist.

        Args:
            database_url: Optional database connection URI. Defaults to configured DATABASE_URL
                or local SQLite ('sqlite:///./agristack_pilot.db').
        """
        resolved_database_url = database_url or get_database_url()
        self._database_url: Final[str] = resolved_database_url
        self._dialect: Final[DatabaseDialect] = detect_database_dialect(resolved_database_url)

        if self._dialect == DatabaseDialect.SQLITE and ":memory:" in resolved_database_url:
            self._database_engine: Engine = create_engine(
                resolved_database_url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
        elif self._dialect == DatabaseDialect.SQLITE:
            self._database_engine = create_engine(
                resolved_database_url,
                connect_args={"check_same_thread": False},
            )
        else:
            self._database_engine = create_engine(resolved_database_url, pool_pre_ping=True)

        self._initialize_relational_schema()

    @property
    def database_url(self) -> str:
        """Returns the configured relational database connection URI."""
        return self._database_url

    @property
    def dialect(self) -> DatabaseDialect:
        """Returns the detected SQL dialect for this ledger backend."""
        return self._dialect

    @property
    def database_engine(self) -> Engine:
        """Returns the underlying SQLAlchemy Engine for read-only audit introspection."""
        return self._database_engine

    def dispose(self) -> None:
        """Disposes underlying SQLAlchemy connection pool and closes open handles."""
        self._database_engine.dispose()

    def record_session_telemetry(  # noqa: PLR0913
        self,
        *,
        session_id: str,
        tokenized_phone_hash: str,
        ingress_channel: str,
        session_status: str,
        created_at: str | None = None,
        completed_at: str | None = None,
    ) -> None:
        """Upserts a citizen session record in session_telemetry_log with zero-PII enforcement.

        Args:
            session_id: Unique session identifier.
            tokenized_phone_hash: 64-character SHA-256 HMAC pseudonymous citizen token.
            ingress_channel: Originating carrier channel ('WHATSAPP', 'IVR_VOICE', 'USSD', 'SMS').
            session_status: Lifecycle status ('ACTIVE', 'PENDING', 'COMPLETED', 'ABANDONED').
            created_at: ISO-8601 creation timestamp (defaults to current UTC time).
            completed_at: Optional ISO-8601 completion timestamp.

        Raises:
            ValueError: If tokenized_phone_hash is not a 64-character hexadecimal string.
        """
        if len(tokenized_phone_hash) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: tokenized_phone_hash must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(tokenized_phone_hash)}."
            )

        effective_created_at = created_at or datetime.now(UTC).isoformat()
        upsert_query = text(_SESSION_TELEMETRY_UPSERT_BY_DIALECT[self.dialect])
        with self.database_engine.begin() as database_connection:
            database_connection.execute(
                upsert_query,
                {
                    "session_id": session_id,
                    "tokenized_phone_hash": tokenized_phone_hash,
                    "ingress_channel": ingress_channel,
                    "session_status": session_status,
                    "created_at": effective_created_at,
                    "completed_at": completed_at,
                },
            )

    def record_extraction_attempt(  # noqa: PLR0913
        self,
        *,
        payload_id: str,
        session_id: str,
        attempt_id: int,
        raw_unstructured_text: str,
        extraction_confidence: float,
        processing_state: str,
        extracted_district: str | None = None,
        extracted_crop_type: str | None = None,
        extracted_survey_number: str | None = None,
        created_at: str | None = None,
    ) -> None:
        """Persists a conversational extraction turn in session_extraction_details.

        When a new turn arrives for an active session, any previous 'STAGED' attempts for that
        session are automatically transitioned to 'SUPERSEDED'.

        Args:
            payload_id: Unique extraction payload identifier.
            session_id: Parent session identifier.
            attempt_id: 1-indexed conversational turn number.
            raw_unstructured_text: Sanitized citizen input transcript or text.
            extraction_confidence: AI extraction confidence score in [0.0, 1.0].
            processing_state: Lifecycle state ('STAGED', 'SUPERSEDED', 'COMMITTED').
            extracted_district: Extracted district name if present.
            extracted_crop_type: Extracted crop name if present.
            extracted_survey_number: Extracted cadastral Khasra/survey parcel if present.
            created_at: Optional ISO-8601 timestamp.
        """
        effective_created_at = created_at or datetime.now(UTC).isoformat()

        supersede_sql = text(_SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL)
        insertion_sql = text(_EXTRACTION_INSERT_BY_DIALECT[self.dialect])
        with self.database_engine.begin() as database_connection:
            database_connection.execute(
                supersede_sql,
                {"session_id": session_id, "attempt_id": attempt_id},
            )
            database_connection.execute(
                insertion_sql,
                {
                    "payload_id": payload_id,
                    "session_id": session_id,
                    "attempt_id": attempt_id,
                    "raw_unstructured_text": raw_unstructured_text,
                    "extraction_confidence": extraction_confidence,
                    "extracted_district": extracted_district,
                    "extracted_crop_type": extracted_crop_type,
                    "extracted_survey_number": extracted_survey_number,
                    "processing_state": processing_state,
                    "created_at": effective_created_at,
                },
            )

    def record_governance_decision(  # noqa: PLR0913
        self,
        *,
        claim_id: str,
        session_id: str,
        payload_id: str,
        tokenized_identity_hash: str,
        application_status: str,
        claimant_eligibility_status: str,
        governance_action: str,
        evaluated_at: str | None = None,
        disbursement_status: str | None = None,
        governance_metadata: dict[str, object] | None = None,
    ) -> None:
        """Persists or updates a governance decision in application_governance_ledger.

        Automatically fires immutable SQL audit triggers (trg_audit_governance_ledger_insert /
        trg_audit_governance_ledger_update) into application_governance_ledger_history.

        Args:
            claim_id: Unique claim identifier.
            session_id: Parent session identifier.
            payload_id: Associated extraction payload identifier.
            tokenized_identity_hash: 64-character SHA-256 HMAC citizen identity token.
            application_status: Claim lifecycle status ('APPROVED', 'UNDER_REVIEW', 'REJECTED').
            claimant_eligibility_status: Registry eligibility ('ELIGIBLE', 'INELIGIBLE', etc.).
            governance_action: Gate 3 routing verdict ('AUTO_APPROVE', 'AUTO_REJECT', etc.).
            evaluated_at: ISO-8601 adjudication timestamp.
            disbursement_status: Optional treasury wire clearing status ('PENDING', 'SUCCESS').
            governance_metadata: Structured JSON dictionary with terminal attributes.
        """
        if len(tokenized_identity_hash) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: tokenized_identity_hash must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(tokenized_identity_hash)}."
            )

        effective_evaluated_at = evaluated_at or datetime.now(UTC).isoformat()
        metadata_json_string = json.dumps(governance_metadata or {})

        upsert_sql = text(_GOVERNANCE_UPSERT_BY_DIALECT[self.dialect])
        with self.database_engine.begin() as database_connection:
            database_connection.execute(
                upsert_sql,
                {
                    "claim_id": claim_id,
                    "session_id": session_id,
                    "payload_id": payload_id,
                    "tokenized_identity_hash": tokenized_identity_hash,
                    "application_status": application_status,
                    "claimant_eligibility_status": claimant_eligibility_status,
                    "governance_action": governance_action,
                    "evaluated_at": effective_evaluated_at,
                    "disbursement_status": disbursement_status,
                    "governance_metadata": metadata_json_string,
                },
            )

    def fetch_approved_payouts_ledger(self) -> set[tuple[str, str]]:
        """Returns the set of (tokenized_identity_hash, active_season) for all APPROVED claims."""
        payouts_query = text(_FETCH_APPROVED_CLAIMS_SQL)
        approved_entries: set[tuple[str, str]] = set()
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(payouts_query)
            for row_mapping in query_result.mappings():
                tokenized_hash = str(row_mapping["tokenized_identity_hash"])
                metadata_dict = self._parse_metadata_dictionary(row_mapping["governance_metadata"])
                raw_season = metadata_dict.get("active_season")
                active_season = (
                    str(raw_season).strip()
                    if raw_season is not None and str(raw_season).strip()
                    else get_active_crop_season()
                )
                approved_entries.add((tokenized_hash, active_season))
        return approved_entries

    def fetch_approved_parcels_ledger(self) -> set[tuple[str, str, str]]:
        """Returns normalized (district, survey_number, season) tuples for all APPROVED claims."""
        payouts_query = text(_FETCH_APPROVED_CLAIMS_SQL)
        approved_parcels: set[tuple[str, str, str]] = set()
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(payouts_query)
            for row_mapping in query_result.mappings():
                metadata_dict = self._parse_metadata_dictionary(row_mapping["governance_metadata"])
                raw_district = metadata_dict.get("verified_district")
                raw_survey = metadata_dict.get("verified_survey_number")
                if not raw_district or not raw_survey:
                    continue
                district_key = str(raw_district).strip().lower()
                survey_key = str(raw_survey).strip().upper()
                if not district_key or not survey_key:
                    continue
                raw_season = metadata_dict.get("active_season")
                season_key = (
                    str(raw_season).strip().upper()
                    if raw_season is not None and str(raw_season).strip()
                    else get_active_crop_season().strip().upper()
                )
                approved_parcels.add((district_key, survey_key, season_key))
        return approved_parcels

    def upsert_caseworker_ticket(  # noqa: PLR0913
        self,
        *,
        escalation_case_id: str,
        session_id: str,
        payload_id: str,
        tokenized_citizen_id: str,
        case_status: str,
        case_payload_json: str,
        review_audit_json: str,
        staged_at: str,
        updated_at: str | None = None,
    ) -> None:
        """Persists or updates an officer HITL review ticket in caseworker_review_queue."""
        if len(tokenized_citizen_id) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: tokenized_citizen_id must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(tokenized_citizen_id)}."
            )
        effective_updated_at = updated_at or datetime.now(UTC).isoformat()
        upsert_query = text(_CASEWORKER_TICKET_UPSERT_BY_DIALECT[self.dialect])
        with self.database_engine.begin() as database_connection:
            database_connection.execute(
                upsert_query,
                {
                    "escalation_case_id": escalation_case_id,
                    "session_id": session_id,
                    "payload_id": payload_id,
                    "tokenized_citizen_id": tokenized_citizen_id,
                    "case_status": case_status,
                    "case_payload_json": case_payload_json,
                    "review_audit_json": review_audit_json,
                    "staged_at": staged_at,
                    "updated_at": effective_updated_at,
                },
            )

    def fetch_caseworker_ticket(self, escalation_case_id: str) -> dict[str, object] | None:
        """Fetches a single officer review ticket row from caseworker_review_queue."""
        ticket_query = text(_FETCH_CASEWORKER_TICKET_SQL)
        with self.database_engine.connect() as database_connection:
            row = (
                database_connection.execute(
                    ticket_query,
                    {"escalation_case_id": escalation_case_id},
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            return self._normalize_row_values(row)

    def fetch_caseworker_tickets(
        self,
        *,
        case_status: str | None = None,
    ) -> list[dict[str, object]]:
        """Fetches officer review ticket rows, optionally filtered by lifecycle case_status."""
        with self.database_engine.connect() as database_connection:
            if case_status is not None:
                rows = database_connection.execute(
                    text(_FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL),
                    {"case_status": case_status},
                ).mappings()
            else:
                rows = database_connection.execute(text(_FETCH_CASEWORKER_TICKETS_SQL)).mappings()
            return [self._normalize_row_values(row) for row in rows]

    def fetch_next_attempt_count(self, session_id: str) -> int:
        """Returns the 1-indexed conversational attempt number for the next turn of a session."""
        attempt_query = text(_FETCH_NEXT_ATTEMPT_COUNT_SQL)
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(
                attempt_query, {"session_id": session_id}
            ).scalar()
            return int(query_result) if query_result is not None else 1

    def reconcile_disbursement_callback(
        self, callback_payload: DisbursementCallbackPayload
    ) -> bool:
        """Reconciles an asynchronous NPCI APBS / PFMS payment callback monotonically.

        Args:
            callback_payload: Validated DisbursementCallbackPayload from payment rail webhook.

        Returns:
            True if the matching approved claim was found and updated monotonically;
            False if the transaction ID is unknown or the state transition is invalid.
        """
        target_txn_id = str(callback_payload.disbursement_txn_id)
        target_status = callback_payload.disbursement_status.value.upper()
        select_query = text(_FETCH_APPROVED_CLAIMS_SQL)
        update_query = text(_DISBURSEMENT_UPDATE_BY_DIALECT[self.dialect])

        with self.database_engine.begin() as database_connection:
            query_result = database_connection.execute(select_query)
            for row_mapping in query_result.mappings():
                metadata_dict = self._parse_metadata_dictionary(row_mapping["governance_metadata"])
                if metadata_dict.get("disbursement_txn_id") != target_txn_id:
                    continue

                raw_current_status = row_mapping["disbursement_status"]
                current_status = str(raw_current_status) if raw_current_status is not None else None
                if not self._is_valid_disbursement_transition(current_status, target_status):
                    return False

                metadata_dict["bank_reference_id"] = callback_payload.bank_reference_id
                metadata_dict["cleared_at"] = callback_payload.cleared_at.isoformat()
                if callback_payload.failure_reason_code is not None:
                    metadata_dict["failure_reason_code"] = str(callback_payload.failure_reason_code)

                database_connection.execute(
                    update_query,
                    {
                        "claim_id": str(row_mapping["claim_id"]),
                        "disbursement_status": target_status,
                        "governance_metadata": json.dumps(metadata_dict),
                    },
                )
                return True

        return False

    def fetch_deduplicated_citizen_journey_funnel(self) -> list[dict[str, object]]:
        """Executes the window-deduplicated Citizen Journey Funnel query across all sessions.

        Uses ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY attempt_id DESC) = 1 to ensure
        exactly 1 row per citizen session (zero multi-turn cartesian fan-out).

        Returns:
            A list of dictionaries, each representing a deduplicated citizen‑journey funnel row.
        """
        funnel_query = text(_DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL)
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(funnel_query)
            funnel_rows: list[dict[str, object]] = []
            for row_mapping in query_result.mappings():
                row_dict = self._normalize_row_values(row_mapping)
                metadata_dict = self._parse_metadata_dictionary(row_dict.get("governance_metadata"))
                row_dict["crop_verification_source"] = metadata_dict.get("crop_verification_source")
                row_dict["crop_verification_status"] = metadata_dict.get("crop_verification_status")
                funnel_rows.append(row_dict)
            return funnel_rows

    def fetch_governance_audit_history(self, claim_id: str) -> list[dict[str, object]]:
        """Fetch the immutable audit trail for a claim.

        Args:
            claim_id: Unique claim identifier. Must be a non‑empty string.

        Returns:
            A list of audit‑trail dictionaries ordered by the timestamp (`changed_at`).
        """
        if not claim_id:
            raise ValueError("claim_id must be a non‑empty string")
        audit_query = text(_FETCH_GOVERNANCE_AUDIT_HISTORY_SQL)
        # Use a transaction for a consistent snapshot across databases.
        with self.database_engine.begin() as database_connection:
            query_result = database_connection.execute(audit_query, {"claim_id": claim_id})
            return [self._normalize_row_values(row) for row in query_result.mappings()]

    def fetch_prior_session_entities(self, session_id: str) -> dict[str, str]:
        """Returns accumulated non-empty district, crop_name, and survey_number from prior turns.

        If any turn in the session recorded `0.0` extraction confidence (the Security Zeroing
        invariant for adversarial prompt-injection attempts), the session is treated as tainted
        and returns an empty mapping so prior entities cannot be inherited across turns.

        Args:
            session_id: Unique session identifier.

        Returns:
            Dictionary mapping canonical domain keys ('district', 'crop_name', 'survey_number')
            to extracted values.
        """
        extraction_query = text(_FETCH_SESSION_EXTRACTED_ENTITIES_SQL)
        accumulated_entities: dict[str, str] = {}
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(extraction_query, {"session_id": session_id})
            for row_mapping in query_result.mappings():
                raw_confidence = row_mapping["extraction_confidence"]
                if raw_confidence is not None and float(raw_confidence) == 0.0:
                    return {}
                raw_text = str(row_mapping["raw_unstructured_text"] or "")
                if raw_text and VernacularEntityParser.is_restart_application_reply(raw_text):
                    accumulated_entities.clear()
                    continue
                raw_district = row_mapping["extracted_district"]
                if raw_district is not None and str(raw_district).strip():
                    accumulated_entities["district"] = str(raw_district).strip()
                raw_crop = row_mapping["extracted_crop_type"]
                if raw_crop is not None and str(raw_crop).strip():
                    accumulated_entities["crop_name"] = str(raw_crop).strip()
                raw_survey = row_mapping["extracted_survey_number"]
                if raw_survey is not None and str(raw_survey).strip():
                    accumulated_entities["survey_number"] = str(raw_survey).strip()
        return accumulated_entities

    def fetch_attempts_since_last_restart(self, session_id: str) -> int:
        """Returns the 1-indexed attempt count since the most recent mid-session restart."""
        extraction_query = text(_FETCH_SESSION_EXTRACTED_ENTITIES_SQL)
        prior_turns_since_restart = 0
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(extraction_query, {"session_id": session_id})
            for row_mapping in query_result.mappings():
                raw_text = str(row_mapping["raw_unstructured_text"] or "")
                if raw_text and VernacularEntityParser.is_restart_application_reply(raw_text):
                    prior_turns_since_restart = 0
                    continue
                prior_turns_since_restart += 1
        return prior_turns_since_restart + 1

    def fetch_latest_citizen_claim(self, tokenized_identity_hash: str) -> dict[str, object] | None:
        """Fetches the most recent governance claim record for a tokenized citizen identity.

        Args:
            tokenized_identity_hash: 64-character SHA-256 HMAC citizen identity token.

        Returns:
            Dictionary representing the latest ledger claim (with parsed governance_metadata),
            or None if no claim exists for this citizen token.

        Raises:
            ValueError: If tokenized_identity_hash is not a 64-character hexadecimal string.
        """
        if len(tokenized_identity_hash) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: tokenized_identity_hash must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(tokenized_identity_hash)}."
            )

        latest_claim_query = text(_FETCH_LATEST_CITIZEN_CLAIM_SQL)
        with self.database_engine.connect() as database_connection:
            first_row = (
                database_connection.execute(
                    latest_claim_query,
                    {"tokenized_identity_hash": tokenized_identity_hash},
                )
                .mappings()
                .first()
            )
            if first_row is None:
                return None
            claim_record = self._normalize_row_values(first_row)
            claim_record["governance_metadata"] = self._parse_metadata_dictionary(
                first_row["governance_metadata"]
            )
            return claim_record

    def fetch_all_citizen_claims(
        self,
        tokenized_identity_hash: str,
        *,
        limit: int = 5,
    ) -> list[dict[str, object]]:
        """Fetches all recent governance claims across all seasons for a citizen token."""
        if len(tokenized_identity_hash) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: tokenized_identity_hash must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(tokenized_identity_hash)}."
            )

        all_claims_query = text(_FETCH_ALL_CITIZEN_CLAIMS_SQL)
        results: list[dict[str, object]] = []
        with self.database_engine.connect() as database_connection:
            rows = database_connection.execute(
                all_claims_query,
                {
                    "tokenized_identity_hash": tokenized_identity_hash,
                    "limit_rows": max(1, limit),
                },
            ).mappings()
            for row_mapping in rows:
                claim_record = self._normalize_row_values(row_mapping)
                claim_record["governance_metadata"] = self._parse_metadata_dictionary(
                    row_mapping["governance_metadata"]
                )
                results.append(claim_record)
        return results

    def fetch_all_record_lifecycles(self, *, limit: int = 200) -> list[dict[str, object]]:
        """Assembles the complete cross-table lifecycle timeline for all recent sessions.

        Joins `session_telemetry_log`, `session_extraction_details`,
        `application_governance_ledger`, and `application_governance_ledger_history` into a
        single Zero-PII record snapshot per session for the Record Lifecycle Debugger.
        """
        clamped_limit = max(1, min(limit, 500))
        with self.database_engine.connect() as database_connection:
            session_rows = [
                self._normalize_row_values(row)
                for row in database_connection.execute(
                    text(_FETCH_RECENT_SESSIONS_SQL),
                    {"limit_rows": clamped_limit},
                ).mappings()
            ]
            if not session_rows:
                return []

            turns_by_session: dict[str, list[dict[str, object]]] = {}
            for turn_row in database_connection.execute(
                text(_FETCH_ALL_EXTRACTION_TURNS_SQL)
            ).mappings():
                normalized_turn = self._normalize_row_values(turn_row)
                turn_session_id = str(normalized_turn["session_id"])
                turns_by_session.setdefault(turn_session_id, []).append(normalized_turn)

            claims_by_session: dict[str, dict[str, object]] = {}
            for claim_row in database_connection.execute(
                text(_FETCH_ALL_GOVERNANCE_CLAIMS_SQL)
            ).mappings():
                normalized_claim = self._normalize_row_values(claim_row)
                normalized_claim["governance_metadata"] = self._parse_metadata_dictionary(
                    claim_row["governance_metadata"]
                )
                claim_session_id = str(normalized_claim["session_id"])
                claims_by_session.setdefault(claim_session_id, normalized_claim)

            history_by_claim: dict[str, list[dict[str, object]]] = {}
            for history_row in database_connection.execute(
                text(_FETCH_ALL_AUDIT_HISTORY_SQL)
            ).mappings():
                normalized_history = self._normalize_row_values(history_row)
                history_claim_id = str(normalized_history["claim_id"])
                history_by_claim.setdefault(history_claim_id, []).append(normalized_history)

        lifecycle_records: list[dict[str, object]] = []
        for session_record in session_rows:
            session_id = str(session_record["session_id"])
            token_hash = str(session_record["tokenized_phone_hash"])
            extraction_turns = turns_by_session.get(session_id, [])
            governance_claim = claims_by_session.get(session_id)
            claim_id = str(governance_claim["claim_id"]) if governance_claim is not None else None
            audit_history = history_by_claim.get(claim_id, []) if claim_id else []
            lifecycle_records.append(
                {
                    **session_record,
                    "masked_farmer_id": self._derive_masked_farmer_id(token_hash),
                    "turn_count": len(extraction_turns),
                    "extraction_turns": extraction_turns,
                    "governance_claim": governance_claim,
                    "audit_history": audit_history,
                    "lifecycle_stages": self._compute_lifecycle_stages(
                        extraction_turns=extraction_turns,
                        governance_claim=governance_claim,
                        audit_history=audit_history,
                    ),
                }
            )
        return lifecycle_records

    def is_session_tainted(self, session_id: str) -> bool:
        """Returns True if any prior turn in the session triggered 0.0 Security Zeroing."""
        extraction_query = text(_FETCH_SESSION_EXTRACTED_ENTITIES_SQL)
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(extraction_query, {"session_id": session_id})
            for row_mapping in query_result.mappings():
                raw_confidence = row_mapping["extraction_confidence"]
                if raw_confidence is not None and float(raw_confidence) == 0.0:
                    return True
        return False

    def check_readiness(self) -> LedgerReadinessReport:
        """Runs SELECT 1 and verifies required governance tables and immutability triggers exist.

        Returns:
            LedgerReadinessReport indicating database reachability and audit schema integrity.
        """
        required_triggers = _REQUIRED_AUDIT_TRIGGERS_BY_DIALECT[self.dialect]
        try:
            with self.database_engine.connect() as database_connection:
                ping_value = database_connection.execute(text(_READINESS_PING_SQL)).scalar()
                if ping_value != 1:
                    return LedgerReadinessReport(
                        is_ready=False,
                        dialect=str(self.dialect),
                        db_reachable=False,
                        missing_tables=_REQUIRED_LEDGER_TABLES,
                        missing_triggers=required_triggers,
                        error_detail="Database connectivity probe returned unexpected value.",
                    )

                existing_tables, existing_triggers = self._fetch_schema_objects(database_connection)
        except Exception as database_error:
            return LedgerReadinessReport(
                is_ready=False,
                dialect=str(self.dialect),
                db_reachable=False,
                missing_tables=_REQUIRED_LEDGER_TABLES,
                missing_triggers=required_triggers,
                error_detail=f"Database connectivity check failed: {type(database_error).__name__}",
            )

        missing_tables = tuple(
            table_name
            for table_name in _REQUIRED_LEDGER_TABLES
            if table_name not in existing_tables
        )
        missing_triggers = tuple(
            trigger_name
            for trigger_name in required_triggers
            if trigger_name not in existing_triggers
        )
        is_ready = not missing_tables and not missing_triggers
        error_detail = None
        if not is_ready:
            error_detail = (
                "Required immutable governance tables or triggers are missing from the ledger."
            )
        return LedgerReadinessReport(
            is_ready=is_ready,
            dialect=str(self.dialect),
            db_reachable=True,
            missing_tables=missing_tables,
            missing_triggers=missing_triggers,
            error_detail=error_detail,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _fetch_schema_objects(
        self,
        database_connection: Connection,
    ) -> tuple[set[str], set[str]]:
        """Returns sets of lowercase table names and trigger names in the active database schema."""
        tables_sql = (
            _POSTGRES_LIST_TABLES_SQL
            if self.dialect == DatabaseDialect.POSTGRESQL
            else _SQLITE_LIST_TABLES_SQL
        )
        triggers_sql = (
            _POSTGRES_LIST_TRIGGERS_SQL
            if self.dialect == DatabaseDialect.POSTGRESQL
            else _SQLITE_LIST_TRIGGERS_SQL
        )
        existing_tables = {
            str(row[0]).lower()
            for row in database_connection.execute(text(tables_sql)).fetchall()
            if row and row[0] is not None
        }
        existing_triggers = {
            str(row[0]).lower()
            for row in database_connection.execute(text(triggers_sql)).fetchall()
            if row and row[0] is not None
        }
        return existing_tables, existing_triggers

    def _initialize_relational_schema(self) -> None:
        """Executes dialect-appropriate idempotent DDL to initialize tables, triggers, and views."""
        ddl_statements = load_schema_ddl_statements(self._dialect)
        with self._database_engine.begin() as database_connection:
            for statement in ddl_statements:
                database_connection.execute(text(statement))
            if self._dialect == DatabaseDialect.SQLITE:
                self._ensure_sqlite_survey_number_column(database_connection)

    @staticmethod
    def _ensure_sqlite_survey_number_column(database_connection: Connection) -> None:
        """Adds extracted_survey_number column to legacy SQLite pilot databases if absent."""
        column_rows = database_connection.execute(
            text("PRAGMA table_info(session_extraction_details)")
        ).mappings()
        existing_columns = {str(row["name"]) for row in column_rows}
        if "extracted_survey_number" not in existing_columns:
            database_connection.execute(
                text(
                    "ALTER TABLE session_extraction_details ADD COLUMN extracted_survey_number TEXT"
                )
            )

    @staticmethod
    def _normalize_row_values(row_mapping: Mapping[Any, object]) -> dict[str, object]:
        """Normalizes dialect-native row values (datetime, Decimal) into JSON-safe primitives."""
        normalized: dict[str, object] = {}
        for column_name, column_value in row_mapping.items():
            column_key = str(column_name)
            if isinstance(column_value, datetime):
                normalized[column_key] = column_value.isoformat()
            elif isinstance(column_value, Decimal):
                normalized[column_key] = float(column_value)
            else:
                normalized[column_key] = column_value
        return normalized

    @staticmethod
    def _parse_metadata_dictionary(raw_metadata: object) -> dict[str, object]:
        """Safely parses JSON string or mapping metadata into a mutable dictionary."""
        if isinstance(raw_metadata, dict):
            return dict(raw_metadata)
        if isinstance(raw_metadata, str) and raw_metadata.strip():
            try:
                parsed = json.loads(raw_metadata)
            except ValueError:
                return {}
            if isinstance(parsed, dict):
                return dict(parsed)
        return {}

    @staticmethod
    def _is_valid_disbursement_transition(
        current_status: str | None,
        target_status: str,
    ) -> bool:
        """Enforces monotonic forward-only disbursement state transitions."""
        if current_status is None:
            return True
        normalized_current = current_status.strip().upper()
        if normalized_current == target_status:
            return True
        if normalized_current in _TERMINAL_DISBURSEMENT_STATUSES:
            return False
        return not (normalized_current == "INITIATED" and target_status == "PENDING")

    @staticmethod
    def _derive_masked_farmer_id(tokenized_hash: str) -> str:
        """Builds deterministic non-PII masked Farmer ID suffix from a 64-hex token."""
        tail_hex = tokenized_hash.strip()[-8:]
        try:
            numeric_suffix = f"{int(tail_hex, 16) % 10000:04d}"
        except ValueError:
            numeric_suffix = "0000"
        return f"AGRI-••••{numeric_suffix}"

    @staticmethod
    def _compute_lifecycle_stages(
        *,
        extraction_turns: list[dict[str, object]],
        governance_claim: dict[str, object] | None,
        audit_history: list[dict[str, object]],
    ) -> list[dict[str, str]]:
        """Computes ordered 6-stage lifecycle progression badges for debugger display."""
        has_turns = bool(extraction_turns)
        has_committed_turn = any(
            str(turn.get("processing_state", "")).upper() == "COMMITTED"
            for turn in extraction_turns
        )
        application_status = (
            str(governance_claim.get("application_status", "")).upper()
            if governance_claim is not None
            else ""
        )
        governance_action = (
            str(governance_claim.get("governance_action", "")).upper()
            if governance_claim is not None
            else ""
        )
        disbursement_status = (
            str(governance_claim.get("disbursement_status") or "").upper()
            if governance_claim is not None
            else ""
        )

        extraction_state = "DONE" if has_committed_turn else ("ACTIVE" if has_turns else "SKIPPED")
        if governance_claim is None:
            gate3_state = "PENDING"
        elif application_status == "REJECTED":
            gate3_state = "FAILED"
        elif application_status == "UNDER_REVIEW":
            gate3_state = "ACTIVE"
        else:
            gate3_state = "DONE"

        if application_status == "UNDER_REVIEW":
            hitl_state = "ACTIVE"
        elif governance_action in {"MANUAL_APPROVE", "MANUAL_REJECT"}:
            hitl_state = "DONE"
        else:
            hitl_state = "SKIPPED"

        if disbursement_status == "SUCCESS":
            payment_state = "DONE"
        elif disbursement_status in {"FAILED", "RETURNED"}:
            payment_state = "FAILED"
        elif disbursement_status in {"PENDING", "INITIATED"}:
            payment_state = "ACTIVE"
        else:
            payment_state = "SKIPPED"

        audit_state = "DONE" if audit_history else "PENDING"
        return [
            {"stage": "1. Ingress & HMAC", "state": "DONE"},
            {"stage": "2. Extraction (Gate 2)", "state": extraction_state},
            {"stage": "3. Policy Checks (Gate 3)", "state": gate3_state},
            {"stage": "4. Officer HITL", "state": hitl_state},
            {"stage": "5. NPCI / PFMS Payout", "state": payment_state},
            {"stage": "6. CAG Audit Trail", "state": audit_state},
        ]


# -----------------------------------------------------------------------------
# Private Module Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _consume_non_code_span(sql_text: str, start_index: int) -> int | None:
    """Consumes a SQL comment, single-quoted string, or dollar-quoted block from start_index."""
    if sql_text.startswith("--", start_index):
        newline_index = sql_text.find("\n", start_index + 2)
        return len(sql_text) if newline_index == -1 else newline_index + 1

    if sql_text.startswith("/*", start_index):
        close_index = sql_text.find("*/", start_index + 2)
        return len(sql_text) if close_index == -1 else close_index + 2

    if sql_text[start_index] == "'":
        cursor = start_index + 1
        while cursor < len(sql_text):
            if sql_text[cursor] == "'":
                if cursor + 1 < len(sql_text) and sql_text[cursor + 1] == "'":
                    cursor += 2
                    continue
                return cursor + 1
            cursor += 1
        return len(sql_text)

    if sql_text[start_index] == "$":
        tag_match = _DOLLAR_QUOTE_TAG_PATTERN.match(sql_text, start_index)
        if tag_match is not None:
            dollar_tag = tag_match.group(0)
            close_index = sql_text.find(dollar_tag, tag_match.end())
            return len(sql_text) if close_index == -1 else close_index + len(dollar_tag)

    return None


def _strip_leading_sql_comments(raw_statement: str) -> str:
    """Removes leading whitespace and SQL comment blocks from a candidate statement."""
    cursor = 0
    statement_length = len(raw_statement)
    while cursor < statement_length:
        while cursor < statement_length and raw_statement[cursor].isspace():
            cursor += 1
        if raw_statement.startswith("--", cursor):
            newline_index = raw_statement.find("\n", cursor + 2)
            cursor = statement_length if newline_index == -1 else newline_index + 1
            continue
        if raw_statement.startswith("/*", cursor):
            close_index = raw_statement.find("*/", cursor + 2)
            cursor = statement_length if close_index == -1 else close_index + 2
            continue
        break
    return raw_statement[cursor:].strip()


def _is_create_trigger_header(chunks: list[str]) -> bool:
    """Returns True when buffered SQL begins with a SQLite CREATE [TEMP] TRIGGER statement."""
    cleaned_prefix = _strip_leading_sql_comments("".join(chunks)).upper()
    return cleaned_prefix.startswith(
        ("CREATE TRIGGER", "CREATE TEMP TRIGGER", "CREATE TEMPORARY TRIGGER")
    )


def _split_sql_statements(raw_sql: str) -> tuple[str, ...]:
    """Splits a SQL DDL file into executable statements preserving $$ and BEGIN..END blocks."""
    statements: list[str] = []
    current_chunks: list[str] = []
    trigger_begin_depth = 0
    index = 0
    sql_length = len(raw_sql)

    while index < sql_length:
        span_end = _consume_non_code_span(raw_sql, index)
        if span_end is not None:
            current_chunks.append(raw_sql[index:span_end])
            index = span_end
            continue

        character = raw_sql[index]
        if character.isalpha() or character == "_":
            keyword_match = _SQL_IDENTIFIER_PATTERN.match(raw_sql, index)
            if keyword_match is not None:
                word = keyword_match.group(0)
                upper_word = word.upper()
                if upper_word == "BEGIN" and _is_create_trigger_header(current_chunks):
                    trigger_begin_depth += 1
                elif upper_word == "END" and trigger_begin_depth > 0:
                    trigger_begin_depth -= 1
                current_chunks.append(word)
                index = keyword_match.end()
                continue

        current_chunks.append(character)
        if character == ";" and trigger_begin_depth == 0:
            cleaned_statement = _strip_leading_sql_comments("".join(current_chunks))
            if cleaned_statement:
                statements.append(cleaned_statement)
            current_chunks = []
        index += 1

    trailing_statement = _strip_leading_sql_comments("".join(current_chunks))
    if trailing_statement:
        statements.append(
            trailing_statement if trailing_statement.endswith(";") else f"{trailing_statement};"
        )
    return tuple(statements)
