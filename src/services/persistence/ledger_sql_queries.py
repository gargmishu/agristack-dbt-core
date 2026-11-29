"""Parameterized SQL DML/DQL Templates for SQLite 3 and PostgreSQL 16+ Ledger Backends.

Centralizes all relational SQL templates and dialect dispatch tables used by
`LedgerPersistenceService` so query auditing, cross-dialect parity reviews, and schema
evolution remain isolated from transactional execution logic.

See: decisions/step0.4_database_schema_design.md
See: decisions/step4.5_database_persistence_and_analytical_deduplication.md
"""

from __future__ import annotations

from typing import Final

from src.services.persistence.schema_ddl_loader import DatabaseDialect

__all__ = [
    "CASEWORKER_TICKET_UPSERT_BY_DIALECT",
    "DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL",
    "DISBURSEMENT_UPDATE_BY_DIALECT",
    "EXTRACTION_INSERT_BY_DIALECT",
    "FETCH_ALL_AUDIT_HISTORY_SQL",
    "FETCH_ALL_CITIZEN_CLAIMS_SQL",
    "FETCH_ALL_EXTRACTION_TURNS_SQL",
    "FETCH_ALL_GOVERNANCE_CLAIMS_SQL",
    "FETCH_APPROVED_CLAIMS_SQL",
    "FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL",
    "FETCH_CASEWORKER_TICKETS_SQL",
    "FETCH_CASEWORKER_TICKET_SQL",
    "FETCH_GOVERNANCE_AUDIT_HISTORY_SQL",
    "FETCH_LATEST_CITIZEN_CLAIM_SQL",
    "FETCH_NEXT_ATTEMPT_COUNT_SQL",
    "FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL",
    "FETCH_RECENT_SESSIONS_SQL",
    "FETCH_SESSION_EXTRACTED_ENTITIES_SQL",
    "GOVERNANCE_UPSERT_BY_DIALECT",
    "POSTGRES_LIST_TABLES_SQL",
    "POSTGRES_LIST_TRIGGERS_SQL",
    "READINESS_PING_SQL",
    "REQUIRED_AUDIT_TRIGGERS_BY_DIALECT",
    "REQUIRED_LEDGER_TABLES",
    "SESSION_TELEMETRY_UPSERT_BY_DIALECT",
    "SQLITE_LIST_TABLES_SQL",
    "SQLITE_LIST_TRIGGERS_SQL",
    "SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL",
]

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
    ),
    DatabaseDialect.POSTGRESQL: (
        "trg_audit_governance_ledger_insert",
        "trg_audit_governance_ledger_update",
        "trg_prevent_governance_ledger_history_mutation",
        "trg_prevent_governance_ledger_delete",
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

DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL: Final[str] = """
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


_GOVERNANCE_LEDGER_UPSERT_TEMPLATE: Final[str] = """
    INSERT INTO application_governance_ledger (
        claim_id,
        session_id,
        payload_id,
        tokenized_identity_hash,
        active_season,
        canonical_district,
        canonical_survey_number,
        disbursement_txn_id,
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
        :active_season,
        :canonical_district,
        :canonical_survey_number,
        :disbursement_txn_id,
        :application_status,
        :claimant_eligibility_status,
        :governance_action,
        __EVALUATED_AT_EXPR__,
        :disbursement_status,
        __METADATA_EXPR__
    ) ON CONFLICT(claim_id) DO UPDATE SET
        -- Intentionally preserve the original persisted season (existing before excluded)
        -- so cross-season officer reviews or late reconciliations never rewrite claim history.
        active_season = COALESCE(
            application_governance_ledger.active_season,
            excluded.active_season
        ),
        canonical_district = COALESCE(
            excluded.canonical_district,
            application_governance_ledger.canonical_district
        ),
        canonical_survey_number = COALESCE(
            excluded.canonical_survey_number,
            application_governance_ledger.canonical_survey_number
        ),
        disbursement_txn_id = COALESCE(
            excluded.disbursement_txn_id,
            application_governance_ledger.disbursement_txn_id
        ),
        application_status = excluded.application_status,
        governance_action = excluded.governance_action,
        evaluated_at = excluded.evaluated_at,
        disbursement_status = COALESCE(
            excluded.disbursement_status,
            application_governance_ledger.disbursement_status
        ),
        governance_metadata = __UPSERT_METADATA_EXPR__
"""


def _build_governance_ledger_upsert_sql(
    *,
    evaluated_at_expr: str,
    metadata_expr: str,
    upsert_metadata_expr: str,
) -> str:
    """Builds the dialect-parameterized governance ledger upsert SQL template."""
    return (
        _GOVERNANCE_LEDGER_UPSERT_TEMPLATE.replace("__EVALUATED_AT_EXPR__", evaluated_at_expr)
        .replace("__METADATA_EXPR__", metadata_expr)
        .replace("__UPSERT_METADATA_EXPR__", upsert_metadata_expr)
    )


_GOVERNANCE_LEDGER_UPSERT_SQL: Final[str] = _build_governance_ledger_upsert_sql(
    evaluated_at_expr=":evaluated_at",
    metadata_expr=":governance_metadata",
    upsert_metadata_expr=(
        "json_set(excluded.governance_metadata, '$.active_season', "
        "COALESCE(application_governance_ledger.active_season, excluded.active_season))"
    ),
)

_POSTGRES_GOVERNANCE_LEDGER_UPSERT_SQL: Final[str] = _build_governance_ledger_upsert_sql(
    evaluated_at_expr="CAST(:evaluated_at AS TIMESTAMPTZ)",
    metadata_expr="CAST(:governance_metadata AS JSONB)",
    upsert_metadata_expr=(
        "jsonb_set(excluded.governance_metadata, '{active_season}', "
        "to_jsonb(COALESCE(application_governance_ledger.active_season, "
        "excluded.active_season)), true)"
    ),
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

FETCH_LATEST_CITIZEN_CLAIM_SQL: Final[str] = """\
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

FETCH_ALL_CITIZEN_CLAIMS_SQL: Final[str] = """\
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

FETCH_ALL_GOVERNANCE_CLAIMS_SQL: Final[str] = """\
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
        governance_metadata = __METADATA_EXPR__
    WHERE claim_id = :claim_id\
"""

_UPDATE_DISBURSEMENT_SETTLEMENT_SQL: Final[str] = _UPDATE_DISBURSEMENT_SETTLEMENT_TEMPLATE.replace(
    "__METADATA_EXPR__", ":governance_metadata"
)

_POSTGRES_UPDATE_DISBURSEMENT_SETTLEMENT_SQL: Final[str] = (
    _UPDATE_DISBURSEMENT_SETTLEMENT_TEMPLATE.replace(
        "__METADATA_EXPR__", "CAST(:governance_metadata AS JSONB)"
    )
)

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

_CASEWORKER_TICKET_SELECT_COLUMNS: Final[str] = """\
        escalation_case_id,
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

FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL: Final[str] = (
    "    SELECT\n"
    f"{_CASEWORKER_TICKET_SELECT_COLUMNS}\n"
    "    FROM caseworker_review_queue\n"
    "    WHERE session_id = :session_id\n"
    "      AND case_status IN ('UNDER_REVIEW', 'INFO_REQUESTED')\n"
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
    DatabaseDialect.SQLITE: _GOVERNANCE_LEDGER_UPSERT_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_GOVERNANCE_LEDGER_UPSERT_SQL,
}
DISBURSEMENT_UPDATE_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _UPDATE_DISBURSEMENT_SETTLEMENT_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_UPDATE_DISBURSEMENT_SETTLEMENT_SQL,
}
CASEWORKER_TICKET_UPSERT_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: _UPSERT_CASEWORKER_TICKET_SQL,
    DatabaseDialect.POSTGRESQL: _POSTGRES_UPSERT_CASEWORKER_TICKET_SQL,
}
