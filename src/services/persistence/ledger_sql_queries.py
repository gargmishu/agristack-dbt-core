"""Parameterized SQL DML/DQL Templates for SQLite 3 and PostgreSQL 16+ Ledger Backends.

Centralizes all relational SQL templates and dialect dispatch tables used by
`LedgerPersistenceService` so query auditing, cross-dialect parity reviews, and schema
evolution remain isolated from transactional execution logic.

See: decisions/step0.4_database_schema_design.md
See: decisions/step4.5_database_persistence_and_analytical_deduplication.md
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Final

from src.data_models.common import ApplicationStatus, DisbursementStatus
from src.services.persistence.schema_ddl_loader import DatabaseDialect

__all__ = [
    "BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT",
    "CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT",
    "CASEWORKER_TICKET_UPSERT_BY_DIALECT",
    "DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL",
    "DISBURSEMENT_UPDATE_BY_DIALECT",
    "EXTRACTION_INSERT_BY_DIALECT",
    "FETCH_ALL_AUDIT_HISTORY_SQL",
    "FETCH_ALL_CITIZEN_CLAIMS_SQL",
    "FETCH_ALL_EXTRACTION_TURNS_SQL",
    "FETCH_ALL_GOVERNANCE_CLAIMS_SQL",
    "FETCH_APPROVED_CLAIMS_FOR_RECONCILIATION_BY_DIALECT",
    "FETCH_APPROVED_CLAIMS_SQL",
    "FETCH_CASEWORKER_SESSION_OWNERS_SQL",
    "FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL",
    "FETCH_CASEWORKER_TICKETS_SQL",
    "FETCH_CASEWORKER_TICKET_SQL",
    "FETCH_CLAIM_BY_ID_SQL",
    "FETCH_GOVERNANCE_AUDIT_HISTORY_SQL",
    "FETCH_LATEST_CITIZEN_CLAIM_SQL",
    "FETCH_LATEST_SESSION_CLAIM_SQL",
    "FETCH_NEXT_ATTEMPT_COUNT_SQL",
    "FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL",
    "FETCH_RECENT_SESSIONS_SQL",
    "FETCH_SESSION_EXTRACTED_ENTITIES_SQL",
    "FETCH_SESSION_OWNER_SQL",
    "GOVERNANCE_UPSERT_BY_DIALECT",
    "NORMALIZE_LEGACY_HMAC_TOKEN_STATEMENTS",
    "OPEN_CASEWORKER_TICKET_STATUSES",
    "POSTGRES_LIST_TABLES_SQL",
    "POSTGRES_LIST_TRIGGERS_SQL",
    "READINESS_PING_SQL",
    "REQUIRED_AUDIT_TRIGGERS_BY_DIALECT",
    "REQUIRED_LEDGER_TABLES",
    "SESSION_TELEMETRY_UPSERT_BY_DIALECT",
    "SQLITE_LIST_TABLES_SQL",
    "SQLITE_LIST_TRIGGERS_SQL",
    "SQLITE_NORMALIZE_LEGACY_TICKET_CLAIM_ID_SQL",
    "SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL",
    "TERMINAL_DISBURSEMENT_STATUSES",
]

TERMINAL_DISBURSEMENT_STATUSES: Final[tuple[DisbursementStatus, ...]] = (
    DisbursementStatus.SUCCESS,
    DisbursementStatus.FAILED,
    DisbursementStatus.RETURNED,
)
_IMMUTABLE_METADATA_DISBURSEMENT_STATUSES: Final[tuple[DisbursementStatus, ...]] = (
    DisbursementStatus.INITIATED,
    *TERMINAL_DISBURSEMENT_STATUSES,
)
OPEN_CASEWORKER_TICKET_STATUSES: Final[tuple[ApplicationStatus, ...]] = (
    ApplicationStatus.UNDER_REVIEW,
    ApplicationStatus.INFO_REQUESTED,
)


def _format_sql_string_tuple(values: Sequence[StrEnum]) -> str:
    """Formats a non-empty tuple of trusted StrEnum members into a SQL IN (...) literal."""
    return "(" + ", ".join(f"'{value}'" for value in values) + ")"


_TERMINAL_DISBURSEMENT_STATUSES_SQL: Final[str] = _format_sql_string_tuple(
    TERMINAL_DISBURSEMENT_STATUSES
)
_IMMUTABLE_METADATA_DISBURSEMENT_STATUSES_SQL: Final[str] = _format_sql_string_tuple(
    _IMMUTABLE_METADATA_DISBURSEMENT_STATUSES
)
_OPEN_CASEWORKER_TICKET_STATUSES_SQL: Final[str] = _format_sql_string_tuple(
    OPEN_CASEWORKER_TICKET_STATUSES
)

REQUIRED_LEDGER_TABLES: Final[tuple[str, ...]] = (
    "session_telemetry_log",
    "session_extraction_details",
    "application_governance_ledger",
    "application_governance_ledger_history",
    "caseworker_review_queue",
)

REQUIRED_AUDIT_TRIGGERS_BY_DIALECT: Final[dict[DatabaseDialect, tuple[str, ...]]] = {
    DatabaseDialect.SQLITE: (
        "trg_audit_governance_ledger_insert",
        "trg_audit_governance_ledger_update",
        "trg_prevent_governance_history_update",
        "trg_prevent_governance_history_delete",
        "trg_prevent_governance_ledger_delete",
        "trg_prevent_approved_claim_downgrade",
    ),
    DatabaseDialect.POSTGRESQL: (
        "trg_audit_governance_ledger_insert",
        "trg_audit_governance_ledger_update",
        "trg_prevent_governance_ledger_history_mutation",
        "trg_prevent_governance_ledger_delete",
        "trg_prevent_approved_claim_downgrade",
    ),
}

READINESS_PING_SQL: Final[str] = "SELECT 1"
SQLITE_LIST_TABLES_SQL: Final[str] = "SELECT name FROM sqlite_master WHERE type = 'table'"
SQLITE_LIST_TRIGGERS_SQL: Final[str] = "SELECT name FROM sqlite_master WHERE type = 'trigger'"
POSTGRES_LIST_TABLES_SQL: Final[str] = (
    "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
)
POSTGRES_LIST_TRIGGERS_SQL: Final[str] = (
    "SELECT DISTINCT trigger_name FROM information_schema.triggers "
    "WHERE trigger_schema = current_schema()"
)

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
    tokenized_phone_hash = excluded.tokenized_phone_hash,
    session_status = excluded.session_status,
    completed_at = COALESCE(excluded.completed_at, session_telemetry_log.completed_at)
WHERE LOWER(session_telemetry_log.tokenized_phone_hash) = excluded.tokenized_phone_hash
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
    tokenized_phone_hash = excluded.tokenized_phone_hash,
    session_status = excluded.session_status,
    completed_at = COALESCE(excluded.completed_at, session_telemetry_log.completed_at)
WHERE LOWER(session_telemetry_log.tokenized_phone_hash) = excluded.tokenized_phone_hash
"""

SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL: Final[str] = """
    UPDATE session_extraction_details
    SET processing_state = 'SUPERSEDED'
    WHERE session_id = :session_id
      AND attempt_id < :attempt_id
      AND processing_state = 'STAGED'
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
    )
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
    )
"""

_GOVERNANCE_CLAIM_SELECT_COLUMNS: Final[str] = """\
        claim_id,
        session_id,
        tokenized_identity_hash,
        active_season,
        disbursement_txn_id,
        application_status,
        claimant_eligibility_status,
        governance_action,
        disbursement_status,
        evaluated_at,
        governance_metadata"""

_GOVERNANCE_CLAIM_PRIORITY_ORDER_BY: Final[str] = """\
        CASE application_status
            WHEN 'APPROVED' THEN 0
            WHEN 'UNDER_REVIEW' THEN 1
            WHEN 'INFO_REQUESTED' THEN 1
            ELSE 2
        END ASC,
        evaluated_at DESC,
        claim_id DESC"""

_DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_TEMPLATE: Final[str] = """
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
        evaluated_at,
        disbursement_status,
        governance_metadata,
        ROW_NUMBER() OVER (
            PARTITION BY session_id
            ORDER BY
__CLAIM_PRIORITY_ORDER_BY__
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

DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL: Final[str] = (
    _DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_TEMPLATE.replace(
        "__CLAIM_PRIORITY_ORDER_BY__", _GOVERNANCE_CLAIM_PRIORITY_ORDER_BY
    )
)


_PRESERVED_ACTIVE_SEASON_SQL: Final[str] = (
    "COALESCE(application_governance_ledger.active_season, excluded.active_season)"
)
_PRESERVED_DISBURSEMENT_TXN_ID_SQL: Final[str] = (
    "COALESCE(application_governance_ledger.disbursement_txn_id, excluded.disbursement_txn_id)"
)

_GOVERNANCE_LEDGER_INSERT_COLUMNS: Final[tuple[str, ...]] = (
    "claim_id",
    "session_id",
    "payload_id",
    "tokenized_identity_hash",
    "active_season",
    "canonical_district",
    "canonical_survey_number",
    "disbursement_txn_id",
    "application_status",
    "claimant_eligibility_status",
    "governance_action",
    "evaluated_at",
    "disbursement_status",
    "governance_metadata",
)

# Chesterton's Fence: PostgreSQL/psycopg3 raises IndeterminateDatatype when untyped or None bind
# parameters appear inside an INSERT ... SELECT ... WHERE projection/predicate (unlike VALUES,
# which inherits column types directly). Cast variable-length text columns as TEXT (never
# VARCHAR(N)) so >N-char inputs fail closed on implicit assignment instead of truncating silently.
_POSTGRES_GOVERNANCE_BIND_CASTS: Final[dict[str, str]] = {
    "claim_id": "TEXT",
    "session_id": "TEXT",
    "payload_id": "TEXT",
    "tokenized_identity_hash": "VARCHAR(64)",
    "active_season": "TEXT",
    "canonical_district": "TEXT",
    "canonical_survey_number": "TEXT",
    "disbursement_txn_id": "TEXT",
    "application_status": "TEXT",
    "claimant_eligibility_status": "TEXT",
    "governance_action": "TEXT",
    "evaluated_at": "TIMESTAMPTZ",
    "disbursement_status": "TEXT",
    "governance_metadata": "JSONB",
}


def _format_bind_expression(
    column_name: str,
    *,
    dialect: DatabaseDialect,
    postgres_casts: dict[str, str],
) -> str:
    """Formats a SQL bind expression, applying explicit PostgreSQL CASTs where required."""
    if dialect == DatabaseDialect.POSTGRESQL:
        cast_type = postgres_casts.get(column_name)
        if cast_type is not None:
            return f"CAST(:{column_name} AS {cast_type})"
    return f":{column_name}"


def _format_text_bind(parameter_name: str, *, dialect: DatabaseDialect) -> str:
    """Formats a nullable TEXT bind parameter with explicit PostgreSQL CAST."""
    if dialect == DatabaseDialect.POSTGRESQL:
        return f"CAST(:{parameter_name} AS TEXT)"
    return f":{parameter_name}"


def _format_insert_select_clauses(
    columns: tuple[str, ...],
    *,
    dialect: DatabaseDialect,
    postgres_casts: dict[str, str],
) -> tuple[str, str]:
    """Formats aligned INSERT column and SELECT bind blocks for INSERT ... SELECT statements."""
    columns_block = ",\n".join(f"        {column}" for column in columns)
    select_block = ",\n".join(
        "        " + _format_bind_expression(column, dialect=dialect, postgres_casts=postgres_casts)
        for column in columns
    )
    return columns_block, select_block


_SESSION_OWNERSHIP_NOT_EXISTS_TEMPLATE: Final[str] = """\
NOT EXISTS (
        SELECT 1
        FROM session_telemetry_log AS existing_session
        WHERE existing_session.session_id = __SESSION_ID_EXPRESSION__
          AND LOWER(existing_session.tokenized_phone_hash) != __OWNER_HASH_EXPRESSION__
    )
      AND NOT EXISTS (
          SELECT 1
          FROM caseworker_review_queue AS existing_session_ticket
          WHERE existing_session_ticket.session_id = __SESSION_ID_EXPRESSION__
            AND LOWER(existing_session_ticket.tokenized_citizen_id)
                != __OWNER_HASH_EXPRESSION__
      )"""


def _build_session_ownership_not_exists_sql(
    *,
    session_expression: str,
    owner_hash_expression: str,
) -> str:
    """Builds dual-table NOT EXISTS predicates blocking cross-citizen session TOCTOU races."""
    return _SESSION_OWNERSHIP_NOT_EXISTS_TEMPLATE.replace(
        "__SESSION_ID_EXPRESSION__", session_expression
    ).replace("__OWNER_HASH_EXPRESSION__", owner_hash_expression)


# Chesterton's Fence: Both NOT EXISTS session-ownership guards live inside INSERT ... SELECT ...
# WHERE to close cross-citizen session-ownership TOCTOU races under PostgreSQL READ COMMITTED
# (complementing the schema-level composite session-owner FK for REPEATABLE READ/SERIALIZABLE).
# Checking caseworker_review_queue remains necessary for legacy NOT VALID FK tickets lacking
# telemetry rows.
_GOVERNANCE_LEDGER_UPSERT_TEMPLATE: Final[str] = (
    """
    INSERT INTO application_governance_ledger (
__INSERT_COLUMNS__
    )
    SELECT
__SELECT_EXPRESSIONS__
    WHERE __SESSION_OWNERSHIP_GUARDS__
    ON CONFLICT(claim_id) DO UPDATE SET
        -- Intentionally preserve the original persisted season (existing before excluded)
        -- so cross-season officer reviews or late reconciliations never rewrite claim history.
        active_season = __PRESERVED_ACTIVE_SEASON__,
        -- Preserve non-NULL promoted parcel columns on APPROVED claims so replays never
        -- desynchronize columns from preserved metadata or evict uq_approved_parcel_season.
        canonical_district = CASE
            WHEN application_governance_ledger.application_status = 'APPROVED'
            THEN COALESCE(
                application_governance_ledger.canonical_district,
                excluded.canonical_district
            )
            ELSE COALESCE(
                excluded.canonical_district,
                application_governance_ledger.canonical_district
            )
        END,
        canonical_survey_number = CASE
            WHEN application_governance_ledger.application_status = 'APPROVED'
            THEN COALESCE(
                application_governance_ledger.canonical_survey_number,
                excluded.canonical_survey_number
            )
            ELSE COALESCE(
                excluded.canonical_survey_number,
                application_governance_ledger.canonical_survey_number
            )
        END,
        -- Preserve an already-allocated disbursement_txn_id so replays or duplicate reviews
        -- never overwrite an existing NPCI/PFMS clearing reference.
        disbursement_txn_id = __PRESERVED_DISBURSEMENT_TXN_ID__,
        application_status = excluded.application_status,
        -- Prevent downgrading eligibility status on an already-APPROVED claim row.
        claimant_eligibility_status = CASE
            WHEN application_governance_ledger.application_status = 'APPROVED'
            THEN application_governance_ledger.claimant_eligibility_status
            ELSE excluded.claimant_eligibility_status
        END,
        governance_action = excluded.governance_action,
        evaluated_at = excluded.evaluated_at,
        -- Enforce monotonic forward-only disbursement status transitions matching
        -- LedgerPersistenceService._is_valid_disbursement_transition.
        disbursement_status = CASE
            WHEN application_governance_ledger.disbursement_status
                IN __TERMINAL_DISBURSEMENT_STATUSES__
            THEN application_governance_ledger.disbursement_status
            WHEN application_governance_ledger.disbursement_status = 'INITIATED'
                AND excluded.disbursement_status = 'PENDING'
            THEN application_governance_ledger.disbursement_status
            ELSE COALESCE(
                excluded.disbursement_status,
                application_governance_ledger.disbursement_status
            )
        END,
        governance_metadata = __UPSERT_METADATA_EXPRESSION__
    WHERE LOWER(application_governance_ledger.tokenized_identity_hash)
        = excluded.tokenized_identity_hash
      AND application_governance_ledger.session_id = excluded.session_id
""".replace("__PRESERVED_ACTIVE_SEASON__", _PRESERVED_ACTIVE_SEASON_SQL)
    .replace("__PRESERVED_DISBURSEMENT_TXN_ID__", _PRESERVED_DISBURSEMENT_TXN_ID_SQL)
    .replace("__TERMINAL_DISBURSEMENT_STATUSES__", _TERMINAL_DISBURSEMENT_STATUSES_SQL)
)


def _build_governance_metadata_merge_sql(shallow_merge_expression: str) -> str:
    """Builds the dialect-shared append-only shallow metadata merge CASE expression.

    Chesterton's Fence: On any already-APPROVED or in-flight/settled disbursement row
    (`INITIATED`, `SUCCESS`, `FAILED`, `RETURNED`), merge `(excluded, existing)` shallowly
    with **existing keys strictly winning** (right-hand precedence in PostgreSQL
    `excluded || existing`, mirrored identically via `json_each`/`json_group_object` on
    SQLite instead of RFC 7396 `json_patch`, which would delete existing `null`-valued keys
    and recursively merge nested objects). This preserves `approval_amount`,
    `bank_reference_id`, `cleared_at`, `disbursement_txn_id`, `null` markers, and nested
    dicts verbatim while still permitting additive new CAG audit keys (e.g. `audit_note`).
    """
    return (
        "CASE "
        "WHEN application_governance_ledger.application_status = 'APPROVED' "
        "OR application_governance_ledger.disbursement_status "
        f"IN {_IMMUTABLE_METADATA_DISBURSEMENT_STATUSES_SQL} "
        f"THEN {shallow_merge_expression} "
        "ELSE excluded.governance_metadata "
        "END"
    )


# Chesterton's Fence: SQLite json_each() emits JSON booleans as SQL integers 1/0 and nested
# objects/arrays as raw JSON text. Re-wrapping 'true'/'false'/'object'/'array' via json(...)
# prevents json_group_object() from silently corrupting booleans to 1/0 or double-encoding
# nested objects and arrays as quoted JSON strings.
_SQLITE_SHALLOW_METADATA_MERGE_EXPRESSION: Final[str] = (
    "(SELECT json_group_object("
    "key, "
    "CASE type "
    "WHEN 'true' THEN json('true') "
    "WHEN 'false' THEN json('false') "
    "WHEN 'object' THEN json(value) "
    "WHEN 'array' THEN json(value) "
    "ELSE value "
    "END) "
    "FROM ("
    "SELECT key, value, type "
    "FROM json_each(application_governance_ledger.governance_metadata) "
    "UNION ALL "
    "SELECT excluded_entry.key, excluded_entry.value, excluded_entry.type "
    "FROM json_each(excluded.governance_metadata) AS excluded_entry "
    "WHERE NOT EXISTS ("
    "SELECT 1 "
    "FROM json_each(application_governance_ledger.governance_metadata) AS existing_entry "
    "WHERE existing_entry.key = excluded_entry.key"
    ")))"
)

_SQLITE_MERGED_METADATA_EXPRESSION: Final[str] = _build_governance_metadata_merge_sql(
    _SQLITE_SHALLOW_METADATA_MERGE_EXPRESSION
)

_POSTGRES_MERGED_METADATA_EXPRESSION: Final[str] = _build_governance_metadata_merge_sql(
    "excluded.governance_metadata || application_governance_ledger.governance_metadata"
)

# Chesterton's Fence: Re-stamp promoted active_season and disbursement_txn_id columns back onto
# governance_metadata after the merge so column and JSON stay synchronized across non-APPROVED
# updates, legacy rows missing JSON keys, and NULL-to-allocated disbursement_txn_id transitions
# (evaluated once per dialect; SQLite json_patch with a single non-null key or '{}' leaves all
# existing null-valued keys and nested objects in the merged target untouched).
_UPSERT_METADATA_EXPRESSION_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: (
        "json_patch("
        f"json_set({_SQLITE_MERGED_METADATA_EXPRESSION}, '$.active_season', "
        f"{_PRESERVED_ACTIVE_SEASON_SQL}), "
        f"CASE WHEN {_PRESERVED_DISBURSEMENT_TXN_ID_SQL} IS NOT NULL "
        f"THEN json_object('disbursement_txn_id', {_PRESERVED_DISBURSEMENT_TXN_ID_SQL}) "
        "ELSE '{}' END)"
    ),
    DatabaseDialect.POSTGRESQL: (
        f"jsonb_set({_POSTGRES_MERGED_METADATA_EXPRESSION}, '{{active_season}}', "
        f"to_jsonb({_PRESERVED_ACTIVE_SEASON_SQL}), true) || "
        f"CASE WHEN {_PRESERVED_DISBURSEMENT_TXN_ID_SQL} IS NOT NULL "
        f"THEN jsonb_build_object('disbursement_txn_id', {_PRESERVED_DISBURSEMENT_TXN_ID_SQL}) "
        "ELSE '{}'::jsonb END"
    ),
}


def _build_governance_ledger_upsert_sql(*, dialect: DatabaseDialect) -> str:
    """Builds the dialect-parameterized governance ledger upsert SQL with session-owner guards."""
    columns_block, select_block = _format_insert_select_clauses(
        _GOVERNANCE_LEDGER_INSERT_COLUMNS,
        dialect=dialect,
        postgres_casts=_POSTGRES_GOVERNANCE_BIND_CASTS,
    )
    session_ownership_guards = _build_session_ownership_not_exists_sql(
        session_expression=_format_bind_expression(
            "session_id", dialect=dialect, postgres_casts=_POSTGRES_GOVERNANCE_BIND_CASTS
        ),
        owner_hash_expression=_format_bind_expression(
            "tokenized_identity_hash",
            dialect=dialect,
            postgres_casts=_POSTGRES_GOVERNANCE_BIND_CASTS,
        ),
    )
    return (
        _GOVERNANCE_LEDGER_UPSERT_TEMPLATE.replace("__INSERT_COLUMNS__", columns_block)
        .replace("__SELECT_EXPRESSIONS__", select_block)
        .replace("__SESSION_OWNERSHIP_GUARDS__", session_ownership_guards)
        .replace(
            "__UPSERT_METADATA_EXPRESSION__",
            _UPSERT_METADATA_EXPRESSION_BY_DIALECT[dialect],
        )
    )


_GOVERNANCE_AUDIT_HISTORY_SELECT_COLUMNS: Final[str] = """\
        history_id,
        claim_id,
        previous_application_status,
        new_application_status,
        previous_disbursement_status,
        new_disbursement_status,
        metadata_changed,
        governance_action,
        actor_id,
        changed_at"""

FETCH_GOVERNANCE_AUDIT_HISTORY_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_AUDIT_HISTORY_SELECT_COLUMNS}\n"
    "    FROM application_governance_ledger_history\n"
    "    WHERE claim_id = :claim_id\n"
    "    ORDER BY changed_at ASC, history_id ASC"
)

FETCH_APPROVED_CLAIMS_SQL: Final[str] = """\
    SELECT
        claim_id,
        tokenized_identity_hash,
        active_season,
        canonical_district,
        canonical_survey_number,
        disbursement_txn_id,
        disbursement_status,
        governance_metadata
    FROM application_governance_ledger
    WHERE application_status = 'APPROVED'\
"""

FETCH_SESSION_OWNER_SQL: Final[str] = """\
    SELECT tokenized_phone_hash
    FROM session_telemetry_log
    WHERE session_id = :session_id\
"""

FETCH_NEXT_ATTEMPT_COUNT_SQL: Final[str] = """\
    SELECT COALESCE(MAX(attempt_id), 0) + 1 AS next_attempt_id
    FROM session_extraction_details
    WHERE session_id = :session_id\
"""

FETCH_SESSION_EXTRACTED_ENTITIES_SQL: Final[str] = """\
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

FETCH_CLAIM_BY_ID_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_CLAIM_SELECT_COLUMNS}\n"
    "    FROM application_governance_ledger\n"
    "    WHERE claim_id = :claim_id"
)

FETCH_LATEST_CITIZEN_CLAIM_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_CLAIM_SELECT_COLUMNS}\n"
    "    FROM application_governance_ledger\n"
    "    WHERE tokenized_identity_hash = :tokenized_identity_hash\n"
    "    ORDER BY\n"
    f"{_GOVERNANCE_CLAIM_PRIORITY_ORDER_BY}\n"
    "    LIMIT 1"
)

FETCH_LATEST_SESSION_CLAIM_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_CLAIM_SELECT_COLUMNS}\n"
    "    FROM application_governance_ledger\n"
    "    WHERE session_id = :session_id\n"
    "      AND LOWER(tokenized_identity_hash) = :tokenized_identity_hash\n"
    "    ORDER BY\n"
    f"{_GOVERNANCE_CLAIM_PRIORITY_ORDER_BY}\n"
    "    LIMIT 1"
)

FETCH_ALL_CITIZEN_CLAIMS_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_CLAIM_SELECT_COLUMNS}\n"
    "    FROM application_governance_ledger\n"
    "    WHERE tokenized_identity_hash = :tokenized_identity_hash\n"
    "    ORDER BY\n"
    f"{_GOVERNANCE_CLAIM_PRIORITY_ORDER_BY}\n"
    "    LIMIT :limit_rows"
)

FETCH_RECENT_SESSIONS_SQL: Final[str] = """\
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

FETCH_ALL_EXTRACTION_TURNS_SQL: Final[str] = """\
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

FETCH_ALL_GOVERNANCE_CLAIMS_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_CLAIM_SELECT_COLUMNS},\n"
    "        payload_id\n"
    "    FROM application_governance_ledger\n"
    "    ORDER BY\n"
    f"{_GOVERNANCE_CLAIM_PRIORITY_ORDER_BY}"
)

FETCH_ALL_AUDIT_HISTORY_SQL: Final[str] = (
    "    SELECT\n"
    f"{_GOVERNANCE_AUDIT_HISTORY_SELECT_COLUMNS}\n"
    "    FROM application_governance_ledger_history\n"
    "    ORDER BY changed_at ASC, history_id ASC"
)

_UPDATE_DISBURSEMENT_SETTLEMENT_TEMPLATE: Final[str] = """\
    UPDATE application_governance_ledger
    SET disbursement_status = :disbursement_status,
        disbursement_txn_id = COALESCE(disbursement_txn_id, :disbursement_txn_id),
        governance_metadata = __METADATA_EXPRESSION__
    WHERE claim_id = :claim_id
      AND __EXPECTED_STATUS_PREDICATE__\
"""

# Chesterton's Fence: Bare SQL TRIM(col) / BTRIM(col) strips only ASCII space (0x20),
# diverging from Python str.strip() (used by clean_optional_text). Explicitly strip space,
# tab (0x09), LF (0x0A), VT (0x0B), FF (0x0C), CR (0x0D), and NBSP (0xA0). Use \u000B (never
# \v) in PostgreSQL E'...' strings because PostgreSQL Table 4.1 treats \v as literal 'v'.
_SQLITE_WHITESPACE_CHARACTERS_SQL: Final[str] = (
    "' ' || char(9) || char(10) || char(11) || char(12) || char(13) || char(160)"
)
_POSTGRES_WHITESPACE_CHARACTERS_SQL: Final[str] = r"E' \t\n\u000B\f\r\u00A0'"


def _format_trimmed_sql_column(column_expression: str, *, dialect: DatabaseDialect) -> str:
    """Formats a dialect-appropriate SQL expression trimming ASCII whitespace and NBSP."""
    if dialect == DatabaseDialect.POSTGRESQL:
        return f"BTRIM({column_expression}, {_POSTGRES_WHITESPACE_CHARACTERS_SQL})"
    return f"TRIM({column_expression}, {_SQLITE_WHITESPACE_CHARACTERS_SQL})"


# Chesterton's Fence: Retain OR __EXPECTED_BLANK_PREDICATE__ alongside
# NULLIF(__TRIMMED_CLAIM_ID__, '') IS NULL because Python str.strip() treats exotic Unicode
# whitespace beyond the 7 SQL-trimmed characters (e.g. \u2003, \u3000) as blank; matching the
# exact observed blank value keeps backfill atomic without retry exhaustion. PostgreSQL casts
# :expected_blank_claim_id AS TEXT to avoid psycopg3 IndeterminateDatatype when it is None.
_BACKFILL_CASEWORKER_TICKET_CLAIM_ID_TEMPLATE: Final[str] = """\
    UPDATE caseworker_review_queue
    SET claim_id = :claim_id
    WHERE escalation_case_id = :escalation_case_id
      AND (
          NULLIF(__TRIMMED_CLAIM_ID__, '') IS NULL
          OR __EXPECTED_BLANK_PREDICATE__
      )
      AND case_status IN __OPEN_TICKET_STATUSES__\
""".replace("__OPEN_TICKET_STATUSES__", _OPEN_CASEWORKER_TICKET_STATUSES_SQL)


def _build_backfill_caseworker_ticket_claim_id_sql(*, dialect: DatabaseDialect) -> str:
    """Builds dialect-appropriate backfill SQL for NULL or whitespace-only ticket claim_id."""
    trimmed_claim_id = _format_trimmed_sql_column("claim_id", dialect=dialect)
    expected_blank_bind = _format_text_bind("expected_blank_claim_id", dialect=dialect)
    expected_blank_predicate = (
        f"claim_id IS NOT DISTINCT FROM {expected_blank_bind}"
        if dialect == DatabaseDialect.POSTGRESQL
        else f"claim_id IS {expected_blank_bind}"
    )
    return _BACKFILL_CASEWORKER_TICKET_CLAIM_ID_TEMPLATE.replace(
        "__TRIMMED_CLAIM_ID__", trimmed_claim_id
    ).replace("__EXPECTED_BLANK_PREDICATE__", expected_blank_predicate)


# On WAL-mode SQLite, reconcile_disbursement_callback splits read and CAS write transactions;
# matching the exact read governance_metadata guarantees any concurrent metadata or UTR write
# returns rowcount=0 and retries against the committed snapshot.
_UPDATE_DISBURSEMENT_SETTLEMENT_SQL: Final[str] = (
    _UPDATE_DISBURSEMENT_SETTLEMENT_TEMPLATE.replace(
        "__METADATA_EXPRESSION__", ":governance_metadata"
    ).replace(
        "__EXPECTED_STATUS_PREDICATE__",
        "((:expected_disbursement_status IS NULL AND disbursement_status IS NULL)\n"
        "          OR disbursement_status = :expected_disbursement_status)",
    )
    + "\n      AND governance_metadata = :expected_governance_metadata"
)

# Cast :expected_disbursement_status explicitly as TEXT on PostgreSQL so psycopg3 does not raise
# IndeterminateDatatype when reconciling an APPROVED claim whose disbursement_status is NULL.
_POSTGRES_UPDATE_DISBURSEMENT_SETTLEMENT_SQL: Final[str] = (
    _UPDATE_DISBURSEMENT_SETTLEMENT_TEMPLATE.replace(
        "__METADATA_EXPRESSION__", "CAST(:governance_metadata AS JSONB)"
    ).replace(
        "__EXPECTED_STATUS_PREDICATE__",
        "disbursement_status IS NOT DISTINCT FROM CAST(:expected_disbursement_status AS TEXT)",
    )
)

_CASEWORKER_TICKET_INSERT_COLUMNS: Final[tuple[str, ...]] = (
    "escalation_case_id",
    "claim_id",
    "session_id",
    "payload_id",
    "tokenized_citizen_id",
    "case_status",
    "case_payload_json",
    "review_audit_json",
    "staged_at",
    "updated_at",
)

# Chesterton's Fence: PostgreSQL/psycopg3 raises IndeterminateDatatype when untyped or None bind
# parameters appear inside an INSERT ... SELECT ... WHERE projection/predicate (unlike VALUES,
# which inherits column types directly). Only claim_id, session_id, and tokenized_citizen_id are
# referenced in the WHERE ownership guard (so sibling text columns escalation_case_id, payload_id,
# and case_status rely on target-column inference). Specifically cast :claim_id AS TEXT rather
# than VARCHAR(128): an explicit VARCHAR(128) cast silently truncates >128-char IDs and compares
# truncated prefixes against application_governance_ledger.claim_id (TEXT), whereas TEXT keeps
# exact comparison and preserves PostgreSQL's fail-closed implicit assignment check on INSERT.
_POSTGRES_TICKET_BIND_CASTS: Final[dict[str, str]] = {
    "claim_id": "TEXT",
    "session_id": "TEXT",
    "tokenized_citizen_id": "VARCHAR(64)",
    "case_payload_json": "JSONB",
    "review_audit_json": "JSONB",
    "staged_at": "TIMESTAMPTZ",
    "updated_at": "TIMESTAMPTZ",
}

# Chesterton's Fence: Both NOT EXISTS session-ownership guards live inside INSERT ... SELECT ...
# WHERE to close cross-citizen session-ownership TOCTOU races under PostgreSQL READ COMMITTED
# (complementing the schema-level composite session-owner FK for REPEATABLE READ/SERIALIZABLE).
# Checking caseworker_review_queue remains required for legacy NOT VALID FK rows lacking telemetry.
_CASEWORKER_TICKET_INSERT_SELECT_TEMPLATE: Final[str] = """\
    INSERT INTO caseworker_review_queue (
__INSERT_COLUMNS__
    )
    SELECT
__SELECT_EXPRESSIONS__
    WHERE (
        __CLAIM_ID_EXPRESSION__ IS NULL
        OR NOT EXISTS (
            SELECT 1
            FROM application_governance_ledger AS existing_claim
            WHERE existing_claim.claim_id = __CLAIM_ID_EXPRESSION__
              AND (
                  LOWER(existing_claim.tokenized_identity_hash) != __CITIZEN_HASH_EXPRESSION__
                  OR existing_claim.session_id != __SESSION_ID_EXPRESSION__
              )
        )
    )
      AND __SESSION_OWNERSHIP_GUARDS__"""


def _build_caseworker_ticket_insert_select_sql(*, dialect: DatabaseDialect) -> str:
    """Builds the dialect-appropriate ticket INSERT ... SELECT with claim and session guards."""
    columns_block, select_block = _format_insert_select_clauses(
        _CASEWORKER_TICKET_INSERT_COLUMNS,
        dialect=dialect,
        postgres_casts=_POSTGRES_TICKET_BIND_CASTS,
    )
    citizen_hash_expression = _format_bind_expression(
        "tokenized_citizen_id", dialect=dialect, postgres_casts=_POSTGRES_TICKET_BIND_CASTS
    )
    session_expression = _format_bind_expression(
        "session_id", dialect=dialect, postgres_casts=_POSTGRES_TICKET_BIND_CASTS
    )
    session_ownership_guards = _build_session_ownership_not_exists_sql(
        session_expression=session_expression,
        owner_hash_expression=citizen_hash_expression,
    )
    return (
        _CASEWORKER_TICKET_INSERT_SELECT_TEMPLATE.replace("__INSERT_COLUMNS__", columns_block)
        .replace("__SELECT_EXPRESSIONS__", select_block)
        .replace(
            "__CLAIM_ID_EXPRESSION__",
            _format_bind_expression(
                "claim_id", dialect=dialect, postgres_casts=_POSTGRES_TICKET_BIND_CASTS
            ),
        )
        .replace("__CITIZEN_HASH_EXPRESSION__", citizen_hash_expression)
        .replace("__SESSION_ID_EXPRESSION__", session_expression)
        .replace("__SESSION_OWNERSHIP_GUARDS__", session_ownership_guards)
    )


# Scope DO NOTHING strictly to (escalation_case_id) — never bare ON CONFLICT DO NOTHING —
# so concurrent uq_open_caseworker_ticket_per_session violations still raise IntegrityError
# and trigger _run_with_conflict_retry for open-slot contention.
_CASEWORKER_TICKET_DO_NOTHING_CLAUSE: Final[str] = " ON CONFLICT(escalation_case_id) DO NOTHING"

# Chesterton's Fence: Re-check persisted_claim ownership on DO UPDATE to block upserts from
# inheriting a legacy or concurrently claimed foreign persisted claim_id. Collapsing the CAS
# match into (expected_raw_existing_claim_id, expected_trimmed_existing_claim_id) handles NULL,
# exotic Unicode blanks (e.g. \u2003, \u3000 -> trimmed=None), Unicode-padded IDs, and concurrent
# overwrites via one shared __EFFECTIVE_EXISTING_CLAIM_ID__ expression.
_CASEWORKER_TICKET_UPSERT_CONFLICT_TEMPLATE: Final[
    str
] = """ ON CONFLICT(escalation_case_id) DO UPDATE SET
        claim_id = COALESCE(
            __EFFECTIVE_EXISTING_CLAIM_ID__,
            excluded.claim_id
        ),
        case_status = excluded.case_status,
        case_payload_json = excluded.case_payload_json,
        review_audit_json = excluded.review_audit_json,
        updated_at = excluded.updated_at
    WHERE LOWER(caseworker_review_queue.tokenized_citizen_id) = excluded.tokenized_citizen_id
      AND caseworker_review_queue.session_id = excluded.session_id
      AND (
          __EFFECTIVE_EXISTING_CLAIM_ID__ IS NULL
          OR NOT EXISTS (
              SELECT 1
              FROM application_governance_ledger AS persisted_claim
              WHERE persisted_claim.claim_id = __EFFECTIVE_EXISTING_CLAIM_ID__
                AND (
                    LOWER(persisted_claim.tokenized_identity_hash) != excluded.tokenized_citizen_id
                    OR persisted_claim.session_id != excluded.session_id
                )
          )
      )"""


def _build_caseworker_ticket_upsert_conflict_clause(*, dialect: DatabaseDialect) -> str:
    """Builds dialect-appropriate ON CONFLICT DO UPDATE clause with trimmed claim_id guards."""
    trimmed_existing_claim_id = _format_trimmed_sql_column(
        "caseworker_review_queue.claim_id", dialect=dialect
    )
    expected_raw_expression = _format_text_bind("expected_raw_existing_claim_id", dialect=dialect)
    expected_trimmed_expression = _format_text_bind(
        "expected_trimmed_existing_claim_id", dialect=dialect
    )
    effective_existing_claim_id = (
        "CASE "
        f"WHEN caseworker_review_queue.claim_id = {expected_raw_expression} "
        f"THEN {expected_trimmed_expression} "
        f"ELSE NULLIF({trimmed_existing_claim_id}, '') "
        "END"
    )
    return _CASEWORKER_TICKET_UPSERT_CONFLICT_TEMPLATE.replace(
        "__EFFECTIVE_EXISTING_CLAIM_ID__", effective_existing_claim_id
    )


def _build_caseworker_ticket_insert_if_absent_sql(*, dialect: DatabaseDialect) -> str:
    """Builds dialect-appropriate insert-if-absent SQL for caseworker_review_queue."""
    return (
        _build_caseworker_ticket_insert_select_sql(dialect=dialect)
        + _CASEWORKER_TICKET_DO_NOTHING_CLAUSE
    )


def _build_caseworker_ticket_upsert_sql(*, dialect: DatabaseDialect) -> str:
    """Builds dialect-appropriate ownership-guarded upsert SQL for caseworker_review_queue."""
    return _build_caseworker_ticket_insert_select_sql(
        dialect=dialect
    ) + _build_caseworker_ticket_upsert_conflict_clause(dialect=dialect)


_CASEWORKER_TICKET_SELECT_COLUMNS: Final[str] = """\
        escalation_case_id,
        claim_id,
        session_id,
        payload_id,
        tokenized_citizen_id,
        case_status,
        case_payload_json,
        review_audit_json,
        staged_at,
        updated_at"""

FETCH_CASEWORKER_TICKET_SQL: Final[str] = (
    "    SELECT\n"
    f"{_CASEWORKER_TICKET_SELECT_COLUMNS}\n"
    "    FROM caseworker_review_queue\n"
    "    WHERE escalation_case_id = :escalation_case_id"
)

FETCH_CASEWORKER_SESSION_OWNERS_SQL: Final[str] = """\
    SELECT DISTINCT tokenized_citizen_id
    FROM caseworker_review_queue
    WHERE session_id = :session_id\
"""

FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL: Final[str] = (
    "    SELECT\n"
    f"{_CASEWORKER_TICKET_SELECT_COLUMNS}\n"
    "    FROM caseworker_review_queue\n"
    "    WHERE session_id = :session_id\n"
    f"      AND case_status IN {_OPEN_CASEWORKER_TICKET_STATUSES_SQL}\n"
    "    ORDER BY staged_at ASC, escalation_case_id ASC\n"
    "    LIMIT 1"
)

FETCH_CASEWORKER_TICKETS_SQL: Final[str] = (
    "    SELECT\n"
    f"{_CASEWORKER_TICKET_SELECT_COLUMNS}\n"
    "    FROM caseworker_review_queue\n"
    "    ORDER BY staged_at ASC, escalation_case_id ASC"
)

FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL: Final[str] = (
    "    SELECT\n"
    f"{_CASEWORKER_TICKET_SELECT_COLUMNS}\n"
    "    FROM caseworker_review_queue\n"
    "    WHERE case_status = :case_status\n"
    "    ORDER BY staged_at ASC, escalation_case_id ASC"
)

SESSION_TELEMETRY_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _SESSION_TELEMETRY_LOG_UPSERT,
    DatabaseDialect.POSTGRESQL: _POSTGRES_SESSION_TELEMETRY_LOG_UPSERT,
}
EXTRACTION_INSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _INSERT_SESSION_EXTRACTION_DETAILS_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_INSERT_SESSION_EXTRACTION_DETAILS_SQL,
}
GOVERNANCE_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _build_governance_ledger_upsert_sql(dialect=DatabaseDialect.SQLITE),
    DatabaseDialect.POSTGRESQL: _build_governance_ledger_upsert_sql(
        dialect=DatabaseDialect.POSTGRESQL
    ),
}
DISBURSEMENT_UPDATE_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _UPDATE_DISBURSEMENT_SETTLEMENT_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_UPDATE_DISBURSEMENT_SETTLEMENT_SQL,
}
_SQLITE_FETCH_CLAIM_FOR_RECONCILIATION_SQL: Final[str] = (
    f"{FETCH_APPROVED_CLAIMS_SQL}\n"
    "      AND (\n"
    "          disbursement_txn_id = :target_txn_id\n"
    "          OR (\n"
    "              disbursement_txn_id IS NULL\n"
    "              AND json_extract(governance_metadata, '$.disbursement_txn_id')"
    " = :target_txn_id\n"
    "          )\n"
    "      )\n"
    "    ORDER BY claim_id ASC"
)
_POSTGRES_FETCH_CLAIM_FOR_RECONCILIATION_SQL: Final[str] = (
    f"{FETCH_APPROVED_CLAIMS_SQL}\n"
    "      AND (\n"
    "          disbursement_txn_id = :target_txn_id\n"
    "          OR (\n"
    "              disbursement_txn_id IS NULL\n"
    "              AND governance_metadata->>'disbursement_txn_id' = :target_txn_id\n"
    "          )\n"
    "      )\n"
    "    ORDER BY claim_id ASC\n"
    "    FOR UPDATE"
)
FETCH_APPROVED_CLAIMS_FOR_RECONCILIATION_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _SQLITE_FETCH_CLAIM_FOR_RECONCILIATION_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_FETCH_CLAIM_FOR_RECONCILIATION_SQL,
}
BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _build_backfill_caseworker_ticket_claim_id_sql(
        dialect=DatabaseDialect.SQLITE
    ),
    DatabaseDialect.POSTGRESQL: _build_backfill_caseworker_ticket_claim_id_sql(
        dialect=DatabaseDialect.POSTGRESQL
    ),
}
CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _build_caseworker_ticket_insert_if_absent_sql(
        dialect=DatabaseDialect.SQLITE
    ),
    DatabaseDialect.POSTGRESQL: _build_caseworker_ticket_insert_if_absent_sql(
        dialect=DatabaseDialect.POSTGRESQL
    ),
}
CASEWORKER_TICKET_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _build_caseworker_ticket_upsert_sql(dialect=DatabaseDialect.SQLITE),
    DatabaseDialect.POSTGRESQL: _build_caseworker_ticket_upsert_sql(
        dialect=DatabaseDialect.POSTGRESQL
    ),
}

# Chesterton's Fence: Use SQLite NULL-safe `IS NOT` instead of `<>` because
# NULLIF(TRIM(...), '') produces NULL for whitespace-only rows, which `<>` would silently skip
# under SQL three-valued logic while still keeping steady-state startups zero-write.
SQLITE_NORMALIZE_LEGACY_TICKET_CLAIM_ID_SQL: Final[str] = (
    "UPDATE caseworker_review_queue "
    "SET claim_id = NULLIF(__TRIMMED_CLAIM_ID__, '') "
    "WHERE claim_id IS NOT NULL "
    "AND claim_id IS NOT NULLIF(__TRIMMED_CLAIM_ID__, '')"
).replace(
    "__TRIMMED_CLAIM_ID__",
    _format_trimmed_sql_column("claim_id", dialect=DatabaseDialect.SQLITE),
)

NORMALIZE_LEGACY_HMAC_TOKEN_STATEMENTS: Final[tuple[str, ...]] = (
    (
        "UPDATE session_telemetry_log "
        "SET tokenized_phone_hash = LOWER(tokenized_phone_hash) "
        "WHERE tokenized_phone_hash <> LOWER(tokenized_phone_hash)"
    ),
    (
        "UPDATE application_governance_ledger "
        "SET tokenized_identity_hash = LOWER(tokenized_identity_hash) "
        "WHERE tokenized_identity_hash <> LOWER(tokenized_identity_hash)"
    ),
    (
        "UPDATE caseworker_review_queue "
        "SET tokenized_citizen_id = LOWER(tokenized_citizen_id) "
        "WHERE tokenized_citizen_id <> LOWER(tokenized_citizen_id)"
    ),
)
