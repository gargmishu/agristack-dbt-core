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
import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from src.config.service_settings import get_active_crop_season, get_database_url
from src.data_models.disbursement import DisbursementCallbackPayload
from src.domain.taxonomy import (
    canonicalize_district_key,
    format_masked_farmer_id,
    is_restart_application_reply,
    resolve_citizen_survey_display,
)
from src.services.persistence.ledger_sql_queries import (
    CASEWORKER_TICKET_UPSERT_BY_DIALECT,
    DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL,
    DISBURSEMENT_UPDATE_BY_DIALECT,
    EXTRACTION_INSERT_BY_DIALECT,
    FETCH_ALL_AUDIT_HISTORY_SQL,
    FETCH_ALL_CITIZEN_CLAIMS_SQL,
    FETCH_ALL_EXTRACTION_TURNS_SQL,
    FETCH_ALL_GOVERNANCE_CLAIMS_SQL,
    FETCH_APPROVED_CLAIMS_SQL,
    FETCH_CASEWORKER_TICKET_SQL,
    FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL,
    FETCH_CASEWORKER_TICKETS_SQL,
    FETCH_GOVERNANCE_AUDIT_HISTORY_SQL,
    FETCH_LATEST_CITIZEN_CLAIM_SQL,
    FETCH_NEXT_ATTEMPT_COUNT_SQL,
    FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL,
    FETCH_RECENT_SESSIONS_SQL,
    FETCH_SESSION_EXTRACTED_ENTITIES_SQL,
    GOVERNANCE_UPSERT_BY_DIALECT,
    POSTGRES_LIST_TABLES_SQL,
    POSTGRES_LIST_TRIGGERS_SQL,
    READINESS_PING_SQL,
    REQUIRED_AUDIT_TRIGGERS_BY_DIALECT,
    REQUIRED_LEDGER_TABLES,
    SESSION_TELEMETRY_UPSERT_BY_DIALECT,
    SQLITE_LIST_TABLES_SQL,
    SQLITE_LIST_TRIGGERS_SQL,
    SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL,
)
from src.services.persistence.schema_ddl_loader import (
    DatabaseDialect,
    detect_database_dialect,
    load_schema_ddl_statements,
)

__all__ = [
    "CaseworkerTicketRow",
    "DatabaseDialect",
    "LedgerPersistenceService",
    "LedgerReadinessReport",
    "detect_database_dialect",
    "load_schema_ddl_statements",
]

_EXPECTED_TOKEN_HEX_LENGTH: Final[int] = 64
_SQLITE_BUSY_TIMEOUT_MS: Final[int] = 5000
_MIN_SEASON_LENGTH: Final[int] = 4
_MAX_SEASON_LENGTH: Final[int] = 64
_MAX_PROMOTED_COLUMN_LENGTH: Final[int] = 128
_LEGACY_DEFAULT_SEASON: Final[str] = "KHARIF-2026"
_TERMINAL_DISBURSEMENT_STATUSES: Final[frozenset[str]] = frozenset(
    {"SUCCESS", "FAILED", "RETURNED"}
)
_RETRYABLE_DISBURSEMENT_STATUSES: Final[frozenset[str]] = frozenset({"FAILED", "RETURNED"})
# SQLite lacks CREATE OR REPLACE for triggers/views; derive DROP statements from sqlite_schema.sql
# headers and execute BEFORE column migration/backfill so stale triggers cannot block upgrades or
# emit synthetic CAG audit history rows.
_SQLITE_TRIGGER_OR_VIEW_HEADER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^CREATE\s+(TRIGGER|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
    re.IGNORECASE,
)
_FETCH_LATEST_CITIZEN_CLAIM_SQL: Final[str] = FETCH_LATEST_CITIZEN_CLAIM_SQL
_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)


@dataclass(frozen=True)
class CaseworkerTicketRow:
    """Serialized Zero-PII relational row for `caseworker_review_queue` persistence writes."""

    escalation_case_id: str
    session_id: str
    payload_id: str
    tokenized_citizen_id: str
    case_status: str
    case_payload_json: str
    review_audit_json: str
    staged_at: str
    updated_at: str | None = None


@dataclass(frozen=True)
class LedgerReadinessReport:
    """Result of a lightweight DB ping plus immutable governance table/trigger audit."""

    is_ready: bool
    dialect: str
    db_reachable: bool
    missing_tables: tuple[str, ...] = ()
    missing_triggers: tuple[str, ...] = ()
    error_detail: str | None = None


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

        is_in_memory_sqlite = (
            self._dialect == DatabaseDialect.SQLITE and ":memory:" in resolved_database_url
        )
        if is_in_memory_sqlite:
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

        if self._dialect == DatabaseDialect.SQLITE:
            self._register_sqlite_pragmas(
                self._database_engine,
                enable_wal_mode=not is_in_memory_sqlite,
            )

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
        """Upserts a citizen session record in session_telemetry_log with zero-PII enforcement."""
        self._validate_token_length(tokenized_phone_hash, field_name="tokenized_phone_hash")
        effective_created_at = created_at or datetime.now(UTC).isoformat()
        upsert_query = text(SESSION_TELEMETRY_UPSERT_BY_DIALECT[self.dialect])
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
        """Persists a conversational extraction turn in session_extraction_details."""
        effective_created_at = created_at or datetime.now(UTC).isoformat()
        supersede_sql = text(SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL)
        insertion_sql = text(EXTRACTION_INSERT_BY_DIALECT[self.dialect])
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
        active_season: str | None = None,
    ) -> None:
        """Persists or updates a governance decision in application_governance_ledger."""
        self._validate_token_length(tokenized_identity_hash, field_name="tokenized_identity_hash")
        effective_evaluated_at = evaluated_at or datetime.now(UTC).isoformat()
        metadata_payload: dict[str, object] = dict(governance_metadata or {})
        resolved_season = self._resolve_write_season(
            explicit_season=active_season,
            metadata_payload=metadata_payload,
        )
        metadata_payload["active_season"] = resolved_season
        canonical_district = self._canonicalize_district_value(
            metadata_payload.get("verified_district")
        )
        canonical_survey = self._canonicalize_survey_value(
            metadata_payload.get("verified_survey_number")
        )
        resolved_txn_id = self._clean_optional_text(metadata_payload.get("disbursement_txn_id"))
        metadata_json_string = json.dumps(metadata_payload)
        upsert_sql = text(GOVERNANCE_UPSERT_BY_DIALECT[self.dialect])
        with self.database_engine.begin() as database_connection:
            database_connection.execute(
                upsert_sql,
                {
                    "claim_id": claim_id,
                    "session_id": session_id,
                    "payload_id": payload_id,
                    "tokenized_identity_hash": tokenized_identity_hash,
                    "active_season": resolved_season,
                    "canonical_district": canonical_district,
                    "canonical_survey_number": canonical_survey,
                    "disbursement_txn_id": resolved_txn_id,
                    "application_status": application_status,
                    "claimant_eligibility_status": claimant_eligibility_status,
                    "governance_action": governance_action,
                    "evaluated_at": effective_evaluated_at,
                    "disbursement_status": disbursement_status,
                    "governance_metadata": metadata_json_string,
                },
            )

    def fetch_approved_payouts_ledger(self) -> set[tuple[str, str]]:
        """Returns active (tokenized_identity_hash, active_season) APPROVED claims.

        Excludes FAILED and RETURNED disbursements to stay consistent with
        `uq_approved_citizen_season` and allow legitimate post-failure retries.
        """
        return {
            (str(row_mapping["tokenized_identity_hash"]), resolved_season)
            for row_mapping, _metadata_dict, resolved_season in self._iter_active_approved_claims()
        }

    def fetch_approved_parcels_ledger(self) -> set[tuple[str, str, str]]:
        """Returns active normalized (district, survey_number, season) APPROVED parcels.

        Excludes FAILED and RETURNED disbursements to match `uq_approved_parcel_season`,
        and unconditionally applies canonical taxonomy normalization to both promoted columns
        and legacy JSON metadata fallbacks.
        """
        approved_parcels: set[tuple[str, str, str]] = set()
        for row_mapping, metadata_dict, resolved_season in self._iter_active_approved_claims():
            district_key = self._canonicalize_district_value(
                row_mapping.get("canonical_district")
            ) or self._canonicalize_district_value(metadata_dict.get("verified_district"))
            survey_key = self._canonicalize_survey_value(
                row_mapping.get("canonical_survey_number")
            ) or self._canonicalize_survey_value(metadata_dict.get("verified_survey_number"))
            if not district_key or not survey_key:
                continue
            approved_parcels.add((district_key, survey_key, resolved_season))
        return approved_parcels

    def stage_caseworker_ticket_if_open_slot(
        self,
        ticket_row: CaseworkerTicketRow,
    ) -> tuple[bool, str]:
        """Stages a ticket if the session has no open ticket, else returns the existing ticket ID.

        Preserves existing tickets with the same `escalation_case_id` that have already advanced
        beyond `UNDER_REVIEW` (`INFO_REQUESTED`, `APPROVED`, `REJECTED`) so replays never clobber
        officer review audit history or revert lifecycle status.

        Returns:
            Tuple `(was_staged, canonical_case_id)`. Raises `IntegrityError` if persistence fails
            due to a non-slot constraint violation (e.g., invalid status or malformed JSON).
        """
        existing_same_ticket = self.fetch_caseworker_ticket(ticket_row.escalation_case_id)
        if existing_same_ticket is not None:
            existing_status = str(existing_same_ticket["case_status"]).strip().upper()
            if existing_status != "UNDER_REVIEW":
                return False, ticket_row.escalation_case_id

        # Retry once if a racing open ticket closes between uq_open_caseworker_ticket_per_session
        # conflict detection and the follow-up open-ticket lookup.
        for attempt_index in range(2):
            existing_open_ticket = self.fetch_open_caseworker_ticket_for_session(
                ticket_row.session_id
            )
            if existing_open_ticket is not None:
                existing_case_id = str(existing_open_ticket["escalation_case_id"])
                if existing_case_id != ticket_row.escalation_case_id:
                    return False, existing_case_id
            try:
                self.upsert_caseworker_ticket(ticket_row)
            except IntegrityError:
                concurrent_ticket = self.fetch_open_caseworker_ticket_for_session(
                    ticket_row.session_id
                )
                if concurrent_ticket is not None:
                    concurrent_case_id = str(concurrent_ticket["escalation_case_id"])
                    if concurrent_case_id != ticket_row.escalation_case_id:
                        return False, concurrent_case_id
                if attempt_index == 0:
                    continue
                raise
            return True, ticket_row.escalation_case_id
        raise RuntimeError("Unreachable: open-slot staging retry loop exhausted without outcome.")

    def upsert_caseworker_ticket(self, ticket_row: CaseworkerTicketRow) -> None:
        """Persists or updates an officer HITL review ticket in caseworker_review_queue."""
        self._validate_token_length(
            ticket_row.tokenized_citizen_id, field_name="tokenized_citizen_id"
        )
        effective_updated_at = ticket_row.updated_at or datetime.now(UTC).isoformat()
        upsert_query = text(CASEWORKER_TICKET_UPSERT_BY_DIALECT[self.dialect])
        with self.database_engine.begin() as database_connection:
            database_connection.execute(
                upsert_query,
                {
                    "escalation_case_id": ticket_row.escalation_case_id,
                    "session_id": ticket_row.session_id,
                    "payload_id": ticket_row.payload_id,
                    "tokenized_citizen_id": ticket_row.tokenized_citizen_id,
                    "case_status": ticket_row.case_status,
                    "case_payload_json": ticket_row.case_payload_json,
                    "review_audit_json": ticket_row.review_audit_json,
                    "staged_at": ticket_row.staged_at,
                    "updated_at": effective_updated_at,
                },
            )

    def fetch_caseworker_ticket(self, escalation_case_id: str) -> dict[str, object] | None:
        """Fetches a single officer review ticket row from caseworker_review_queue."""
        ticket_query = text(FETCH_CASEWORKER_TICKET_SQL)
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

    def fetch_open_caseworker_ticket_for_session(self, session_id: str) -> dict[str, object] | None:
        """Returns the active open (UNDER_REVIEW/INFO_REQUESTED) ticket for a session, if any."""
        ticket_query = text(FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL)
        with self.database_engine.connect() as database_connection:
            row = (
                database_connection.execute(
                    ticket_query,
                    {"session_id": session_id},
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
                    text(FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL),
                    {"case_status": case_status},
                ).mappings()
            else:
                rows = database_connection.execute(text(FETCH_CASEWORKER_TICKETS_SQL)).mappings()
            return [self._normalize_row_values(row) for row in rows]

    def fetch_next_attempt_count(self, session_id: str) -> int:
        """Returns the 1-indexed conversational attempt number for the next turn of a session."""
        attempt_query = text(FETCH_NEXT_ATTEMPT_COUNT_SQL)
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(
                attempt_query, {"session_id": session_id}
            ).scalar()
            return int(query_result) if query_result is not None else 1

    def reconcile_disbursement_callback(
        self, callback_payload: DisbursementCallbackPayload
    ) -> bool:
        """Reconciles an asynchronous NPCI APBS / PFMS payment callback monotonically."""
        target_txn_id = str(callback_payload.disbursement_txn_id)
        target_status = callback_payload.disbursement_status.value.upper()
        select_query = text(FETCH_APPROVED_CLAIMS_SQL)
        update_query = text(DISBURSEMENT_UPDATE_BY_DIALECT[self.dialect])

        with self.database_engine.begin() as database_connection:
            for row_mapping in database_connection.execute(select_query).mappings():
                metadata_dict = self._parse_metadata_dictionary(row_mapping["governance_metadata"])
                stored_txn_id = row_mapping.get("disbursement_txn_id") or metadata_dict.get(
                    "disbursement_txn_id"
                )
                if stored_txn_id != target_txn_id:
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
                        "disbursement_txn_id": target_txn_id,
                        "governance_metadata": json.dumps(metadata_dict),
                    },
                )
                return True

        return False

    def fetch_deduplicated_citizen_journey_funnel(self) -> list[dict[str, object]]:
        """Executes the window-deduplicated Citizen Journey Funnel query across all sessions."""
        funnel_query = text(DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL)
        with self.database_engine.connect() as database_connection:
            funnel_rows: list[dict[str, object]] = []
            for row_mapping in database_connection.execute(funnel_query).mappings():
                row_dict = self._normalize_row_values(row_mapping)
                metadata_dict = self._parse_metadata_dictionary(row_dict.get("governance_metadata"))
                row_dict["crop_verification_source"] = metadata_dict.get("crop_verification_source")
                row_dict["crop_verification_status"] = metadata_dict.get("crop_verification_status")
                funnel_rows.append(row_dict)
            return funnel_rows

    def fetch_governance_audit_history(self, claim_id: str) -> list[dict[str, object]]:
        """Fetches the immutable SQL trigger audit trail for a claim."""
        if not claim_id:
            raise ValueError("claim_id must be a non-empty string")
        audit_query = text(FETCH_GOVERNANCE_AUDIT_HISTORY_SQL)
        with self.database_engine.begin() as database_connection:
            query_result = database_connection.execute(audit_query, {"claim_id": claim_id})
            return [self._normalize_row_values(row) for row in query_result.mappings()]

    def fetch_prior_session_entities(self, session_id: str) -> dict[str, str]:
        """Returns accumulated non-empty district, crop_name, and survey_number from prior turns."""
        extraction_query = text(FETCH_SESSION_EXTRACTED_ENTITIES_SQL)
        accumulated_entities: dict[str, str] = {}
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(extraction_query, {"session_id": session_id})
            for row_mapping in query_result.mappings():
                raw_confidence = row_mapping["extraction_confidence"]
                if raw_confidence is not None and float(raw_confidence) == 0.0:
                    return {}
                raw_text = str(row_mapping["raw_unstructured_text"] or "")
                if raw_text and is_restart_application_reply(raw_text):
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
        extraction_query = text(FETCH_SESSION_EXTRACTED_ENTITIES_SQL)
        prior_turns_since_restart = 0
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(extraction_query, {"session_id": session_id})
            for row_mapping in query_result.mappings():
                raw_text = str(row_mapping["raw_unstructured_text"] or "")
                if raw_text and is_restart_application_reply(raw_text):
                    prior_turns_since_restart = 0
                    continue
                prior_turns_since_restart += 1
        return prior_turns_since_restart + 1

    def fetch_latest_citizen_claim(self, tokenized_identity_hash: str) -> dict[str, object] | None:
        """Fetches the most recent governance claim record for a tokenized citizen identity."""
        self._validate_token_length(tokenized_identity_hash, field_name="tokenized_identity_hash")
        latest_claim_query = text(FETCH_LATEST_CITIZEN_CLAIM_SQL)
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
        self._validate_token_length(tokenized_identity_hash, field_name="tokenized_identity_hash")
        all_claims_query = text(FETCH_ALL_CITIZEN_CLAIMS_SQL)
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
        """Assembles the complete cross-table lifecycle timeline for all recent sessions."""
        clamped_limit = max(1, min(limit, 500))
        with self.database_engine.connect() as database_connection:
            session_rows = [
                self._normalize_row_values(row)
                for row in database_connection.execute(
                    text(FETCH_RECENT_SESSIONS_SQL),
                    {"limit_rows": clamped_limit},
                ).mappings()
            ]
            if not session_rows:
                return []

            turns_by_session: dict[str, list[dict[str, object]]] = {}
            for turn_row in database_connection.execute(
                text(FETCH_ALL_EXTRACTION_TURNS_SQL)
            ).mappings():
                normalized_turn = self._normalize_row_values(turn_row)
                turns_by_session.setdefault(str(normalized_turn["session_id"]), []).append(
                    normalized_turn
                )

            claims_by_session: dict[str, dict[str, object]] = {}
            for claim_row in database_connection.execute(
                text(FETCH_ALL_GOVERNANCE_CLAIMS_SQL)
            ).mappings():
                normalized_claim = self._normalize_row_values(claim_row)
                normalized_claim["governance_metadata"] = self._parse_metadata_dictionary(
                    claim_row["governance_metadata"]
                )
                claims_by_session.setdefault(str(normalized_claim["session_id"]), normalized_claim)

            history_by_claim: dict[str, list[dict[str, object]]] = {}
            for history_row in database_connection.execute(
                text(FETCH_ALL_AUDIT_HISTORY_SQL)
            ).mappings():
                normalized_history = self._normalize_row_values(history_row)
                history_by_claim.setdefault(str(normalized_history["claim_id"]), []).append(
                    normalized_history
                )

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
                    "masked_farmer_id": format_masked_farmer_id(token_hash),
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
        extraction_query = text(FETCH_SESSION_EXTRACTED_ENTITIES_SQL)
        with self.database_engine.connect() as database_connection:
            query_result = database_connection.execute(extraction_query, {"session_id": session_id})
            for row_mapping in query_result.mappings():
                raw_confidence = row_mapping["extraction_confidence"]
                if raw_confidence is not None and float(raw_confidence) == 0.0:
                    return True
        return False

    def check_readiness(self) -> LedgerReadinessReport:
        """Runs SELECT 1 and verifies required governance tables and immutability triggers exist."""
        required_triggers = REQUIRED_AUDIT_TRIGGERS_BY_DIALECT[self.dialect]
        try:
            with self.database_engine.connect() as database_connection:
                ping_value = database_connection.execute(text(READINESS_PING_SQL)).scalar()
                if ping_value != 1:
                    return LedgerReadinessReport(
                        is_ready=False,
                        dialect=str(self.dialect),
                        db_reachable=False,
                        missing_tables=REQUIRED_LEDGER_TABLES,
                        missing_triggers=required_triggers,
                        error_detail="Database connectivity probe returned unexpected value.",
                    )

                existing_tables, existing_triggers = self._fetch_schema_objects(database_connection)
        except Exception as database_error:
            return LedgerReadinessReport(
                is_ready=False,
                dialect=str(self.dialect),
                db_reachable=False,
                missing_tables=REQUIRED_LEDGER_TABLES,
                missing_triggers=required_triggers,
                error_detail=f"Database connectivity check failed: {type(database_error).__name__}",
            )

        missing_tables = tuple(
            table_name for table_name in REQUIRED_LEDGER_TABLES if table_name not in existing_tables
        )
        missing_triggers = tuple(
            trigger_name
            for trigger_name in required_triggers
            if trigger_name not in existing_triggers
        )
        is_ready = not missing_tables and not missing_triggers
        error_detail = (
            None
            if is_ready
            else "Required immutable governance tables or triggers are missing from the ledger."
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

    @staticmethod
    def _register_sqlite_pragmas(database_engine: Engine, *, enable_wal_mode: bool) -> None:
        """Registers SQLite connection pragmas (foreign keys, busy timeout, and WAL mode)."""

        @event.listens_for(database_engine, "connect")
        def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: object) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys = ON")
                cursor.execute(f"PRAGMA busy_timeout = {_SQLITE_BUSY_TIMEOUT_MS}")
                if enable_wal_mode:
                    cursor.execute("PRAGMA journal_mode = WAL")
            finally:
                cursor.close()

    def _iter_active_approved_claims(
        self,
    ) -> Iterator[tuple[Mapping[Any, object], dict[str, object], str]]:
        """Yields active (row, parsed_metadata, stored_season) excluding FAILED/RETURNED rows."""
        payouts_query = text(FETCH_APPROVED_CLAIMS_SQL)
        with self.database_engine.connect() as database_connection:
            for row_mapping in database_connection.execute(payouts_query).mappings():
                normalized_disbursement = (
                    str(row_mapping.get("disbursement_status") or "").strip().upper()
                )
                if normalized_disbursement in _RETRYABLE_DISBURSEMENT_STATUSES:
                    continue
                metadata_dict = self._parse_metadata_dictionary(row_mapping["governance_metadata"])
                resolved_season = self._extract_stored_season(row_mapping, metadata_dict)
                if resolved_season is None:
                    _LOGGER.error(
                        "Skipping approved ledger row '%s' missing explicit active_season.",
                        row_mapping["claim_id"],
                    )
                    continue
                yield row_mapping, metadata_dict, resolved_season

    @staticmethod
    def _clean_optional_text(raw_value: object) -> str | None:
        """Returns stripped non-empty text representation or None."""
        if raw_value is None:
            return None
        cleaned = str(raw_value).strip()
        return cleaned or None

    @classmethod
    def _resolve_write_season(
        cls,
        *,
        explicit_season: str | None,
        metadata_payload: Mapping[str, object],
    ) -> str:
        """Resolves a normalized active_season string for governance ledger writes."""
        cleaned_explicit = cls._clean_optional_text(explicit_season)
        if cleaned_explicit is not None:
            return cleaned_explicit.upper()
        cleaned_metadata = cls._clean_optional_text(metadata_payload.get("active_season"))
        if cleaned_metadata is not None:
            return cleaned_metadata.upper()
        return get_active_crop_season().strip().upper()

    @classmethod
    def _extract_stored_season(
        cls,
        row_mapping: Mapping[Any, object],
        metadata_dict: Mapping[str, object],
    ) -> str | None:
        """Reads explicit persisted active_season without falling back to today's calendar."""
        column_season = cls._clean_optional_text(row_mapping.get("active_season"))
        if column_season is not None:
            return column_season.upper()
        metadata_season = cls._clean_optional_text(metadata_dict.get("active_season"))
        if metadata_season is not None:
            return metadata_season.upper()
        return None

    @classmethod
    def _canonicalize_district_value(cls, raw_value: object) -> str | None:
        """Normalizes a district string via canonical taxonomy rules, or returns None."""
        cleaned = cls._clean_optional_text(raw_value)
        if cleaned is None:
            return None
        return canonicalize_district_key(cleaned).strip().lower() or None

    @classmethod
    def _canonicalize_survey_value(cls, raw_value: object) -> str | None:
        """Normalizes a survey/Khasra string via canonical taxonomy rules, or returns None."""
        cleaned = cls._clean_optional_text(raw_value)
        if cleaned is None:
            return None
        resolved_survey = resolve_citizen_survey_display(cleaned) or cleaned
        return resolved_survey.strip().upper() or None

    @staticmethod
    def _validate_token_length(token_value: str, *, field_name: str) -> None:
        """Enforces Zero-Trust 64-character HMAC token length before database writes/queries."""
        if len(token_value) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: {field_name} must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(token_value)}."
            )

    def _fetch_schema_objects(
        self,
        database_connection: Connection,
    ) -> tuple[set[str], set[str]]:
        """Returns sets of lowercase table names and trigger names in the active database schema."""
        tables_sql = (
            POSTGRES_LIST_TABLES_SQL
            if self.dialect == DatabaseDialect.POSTGRESQL
            else SQLITE_LIST_TABLES_SQL
        )
        triggers_sql = (
            POSTGRES_LIST_TRIGGERS_SQL
            if self.dialect == DatabaseDialect.POSTGRESQL
            else SQLITE_LIST_TRIGGERS_SQL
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
            if self._dialect == DatabaseDialect.SQLITE:
                table_statements = [
                    statement
                    for statement in ddl_statements
                    if statement.lstrip().upper().startswith("CREATE TABLE")
                ]
                dependent_statements = [
                    statement
                    for statement in ddl_statements
                    if not statement.lstrip().upper().startswith("CREATE TABLE")
                ]
                for statement in table_statements:
                    database_connection.execute(text(statement))
                for drop_statement in self._build_sqlite_recreate_drops(dependent_statements):
                    database_connection.execute(text(drop_statement))
                self._ensure_sqlite_migrated_columns(database_connection)
                for statement in dependent_statements:
                    database_connection.execute(text(statement))
                return
            for statement in ddl_statements:
                database_connection.execute(text(statement))

    @staticmethod
    def _build_sqlite_recreate_drops(dependent_statements: Sequence[str]) -> tuple[str, ...]:
        """Derives DROP TRIGGER/VIEW IF EXISTS statements directly from sqlite_schema.sql."""
        drops: list[str] = []
        for statement in dependent_statements:
            header_match = _SQLITE_TRIGGER_OR_VIEW_HEADER_PATTERN.match(statement.lstrip())
            if header_match is not None:
                object_kind = header_match.group(1).upper()
                object_name = header_match.group(2)
                drops.append(f"DROP {object_kind} IF EXISTS {object_name}")
        return tuple(drops)

    @classmethod
    def _ensure_sqlite_migrated_columns(cls, database_connection: Connection) -> None:
        """Adds newly promoted columns and backfills legacy metadata on SQLite pilot databases."""
        max_col = _MAX_PROMOTED_COLUMN_LENGTH
        migrations: Final[tuple[tuple[str, str, str], ...]] = (
            ("session_extraction_details", "extracted_survey_number", "TEXT"),
            (
                "application_governance_ledger",
                "active_season",
                f"TEXT NOT NULL DEFAULT '{_LEGACY_DEFAULT_SEASON}' "
                f"CHECK (length(trim(active_season)) >= {_MIN_SEASON_LENGTH} "
                f"AND length(active_season) <= {_MAX_SEASON_LENGTH})",
            ),
            (
                "application_governance_ledger",
                "canonical_district",
                "TEXT CHECK (canonical_district IS NULL "
                f"OR length(canonical_district) <= {max_col})",
            ),
            (
                "application_governance_ledger",
                "canonical_survey_number",
                "TEXT CHECK (canonical_survey_number IS NULL "
                f"OR length(canonical_survey_number) <= {max_col})",
            ),
            (
                "application_governance_ledger",
                "disbursement_txn_id",
                "TEXT CHECK (disbursement_txn_id IS NULL "
                f"OR length(disbursement_txn_id) <= {max_col})",
            ),
            ("application_governance_ledger_history", "previous_disbursement_status", "TEXT"),
            ("application_governance_ledger_history", "new_disbursement_status", "TEXT"),
            (
                "application_governance_ledger_history",
                "metadata_changed",
                "INTEGER NOT NULL DEFAULT 0 CHECK (metadata_changed IN (0, 1))",
            ),
            (
                "caseworker_review_queue",
                "claim_id",
                f"TEXT CHECK (claim_id IS NULL OR length(claim_id) <= {max_col})",
            ),
        )
        columns_by_table: dict[str, set[str]] = {}
        added_columns: set[tuple[str, str]] = set()
        for table_name, column_name, column_ddl in migrations:
            if table_name not in columns_by_table:
                column_rows = database_connection.execute(
                    text(f"PRAGMA table_info({table_name})")
                ).mappings()
                columns_by_table[table_name] = {str(row["name"]) for row in column_rows}
            if column_name not in columns_by_table[table_name]:
                database_connection.execute(
                    text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_ddl}")
                )
                columns_by_table[table_name].add(column_name)
                added_columns.add((table_name, column_name))
        cls._backfill_sqlite_promoted_columns(
            database_connection,
            backfill_default_season=(
                ("application_governance_ledger", "active_season") in added_columns
            ),
        )

    @classmethod
    def _backfill_sqlite_promoted_columns(
        cls,
        database_connection: Connection,
        *,
        backfill_default_season: bool,
    ) -> None:
        """Backfills promoted season, parcel, and TXN columns from legacy JSON metadata.

        Only backfills `active_season` from `'KHARIF-2026'` when `active_season` was newly added
        during migration; steady-state startups scan only rows with NULL promoted columns.
        """
        select_clause = (
            "SELECT claim_id, active_season, canonical_district, "
            "canonical_survey_number, disbursement_txn_id, governance_metadata "
            "FROM application_governance_ledger"
        )
        if not backfill_default_season:
            select_clause += (
                " WHERE canonical_district IS NULL"
                " OR canonical_survey_number IS NULL"
                " OR disbursement_txn_id IS NULL"
            )
        legacy_rows = database_connection.execute(text(select_clause)).mappings()
        update_sql = text(
            "UPDATE application_governance_ledger "
            "SET active_season = :active_season, "
            "canonical_district = :canonical_district, "
            "canonical_survey_number = :canonical_survey_number, "
            "disbursement_txn_id = :disbursement_txn_id "
            "WHERE claim_id = :claim_id"
        )
        for row_mapping in legacy_rows:
            updated_parameters = cls._compute_sqlite_backfilled_row(
                row_mapping,
                backfill_default_season=backfill_default_season,
            )
            if updated_parameters is not None:
                database_connection.execute(update_sql, updated_parameters)

    @classmethod
    def _compute_sqlite_backfilled_row(
        cls,
        row_mapping: Mapping[Any, object],
        *,
        backfill_default_season: bool,
    ) -> dict[str, object] | None:
        """Computes backfilled promoted column values for one legacy row, or None if unchanged."""
        metadata_dict = cls._parse_metadata_dictionary(row_mapping["governance_metadata"])
        current_season = (cls._clean_optional_text(row_mapping["active_season"]) or "").upper()
        next_season = current_season
        if backfill_default_season and current_season == _LEGACY_DEFAULT_SEASON:
            metadata_season = cls._clean_optional_text(metadata_dict.get("active_season"))
            if (
                metadata_season is not None
                and _MIN_SEASON_LENGTH <= len(metadata_season) <= _MAX_SEASON_LENGTH
            ):
                next_season = metadata_season.upper()

        current_district = row_mapping["canonical_district"]
        next_district = (
            current_district
            if cls._clean_optional_text(current_district) is not None
            else cls._bounded_promoted_value(
                cls._canonicalize_district_value(metadata_dict.get("verified_district"))
            )
        )
        current_survey = row_mapping["canonical_survey_number"]
        next_survey = (
            current_survey
            if cls._clean_optional_text(current_survey) is not None
            else cls._bounded_promoted_value(
                cls._canonicalize_survey_value(metadata_dict.get("verified_survey_number"))
            )
        )
        current_txn_id = row_mapping["disbursement_txn_id"]
        next_txn_id = (
            current_txn_id
            if cls._clean_optional_text(current_txn_id) is not None
            else cls._bounded_promoted_value(
                cls._clean_optional_text(metadata_dict.get("disbursement_txn_id"))
            )
        )
        if (
            next_season == current_season
            and next_district == current_district
            and next_survey == current_survey
            and next_txn_id == current_txn_id
        ):
            return None
        return {
            "claim_id": str(row_mapping["claim_id"]),
            "active_season": next_season,
            "canonical_district": next_district,
            "canonical_survey_number": next_survey,
            "disbursement_txn_id": next_txn_id,
        }

    @staticmethod
    def _bounded_promoted_value(candidate: str | None) -> str | None:
        """Returns candidate if within promoted column VARCHAR(128) ceiling, else None."""
        if candidate is None or len(candidate) > _MAX_PROMOTED_COLUMN_LENGTH:
            return None
        return candidate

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
