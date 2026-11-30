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
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final, TypeAlias, TypeVar

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, RowMapping
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.elements import TextClause

from src.config.service_settings import get_active_crop_season, get_database_url
from src.data_models.common import ApplicationStatus, DisbursementStatus, GovernanceAction
from src.data_models.disbursement import DisbursementCallbackPayload
from src.domain.taxonomy import (
    INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY,
    build_canonical_parcel_key,
    build_legacy_claim_id,
    canonicalize_district_key,
    canonicalize_survey_key,
    clean_optional_text,
    format_masked_farmer_id,
    is_restart_application_reply,
    normalize_optional_claim_id,
    normalize_required_claim_id,
)
from src.errors.service_errors import DuplicateApprovedClaimError, SessionOwnershipMismatchError
from src.services.persistence.ledger_sql_queries import (
    BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT,
    CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT,
    CASEWORKER_TICKET_UPSERT_BY_DIALECT,
    DEDUPLICATED_CITIZEN_JOURNEY_FUNNEL_SQL,
    DISBURSEMENT_UPDATE_BY_DIALECT,
    EXTRACTION_INSERT_BY_DIALECT,
    FETCH_ALL_AUDIT_HISTORY_SQL,
    FETCH_ALL_CITIZEN_CLAIMS_SQL,
    FETCH_ALL_EXTRACTION_TURNS_SQL,
    FETCH_ALL_GOVERNANCE_CLAIMS_SQL,
    FETCH_APPROVED_CLAIMS_FOR_RECONCILIATION_BY_DIALECT,
    FETCH_APPROVED_CLAIMS_SQL,
    FETCH_CASEWORKER_SESSION_OWNERS_SQL,
    FETCH_CASEWORKER_TICKET_SQL,
    FETCH_CASEWORKER_TICKETS_BY_STATUS_SQL,
    FETCH_CASEWORKER_TICKETS_SQL,
    FETCH_CLAIM_BY_ID_SQL,
    FETCH_GOVERNANCE_AUDIT_HISTORY_SQL,
    FETCH_LATEST_CITIZEN_CLAIM_SQL,
    FETCH_LATEST_SESSION_CLAIM_SQL,
    FETCH_NEXT_ATTEMPT_COUNT_SQL,
    FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL,
    FETCH_RECENT_SESSIONS_SQL,
    FETCH_SESSION_EXTRACTED_ENTITIES_SQL,
    FETCH_SESSION_OWNER_SQL,
    GOVERNANCE_UPSERT_BY_DIALECT,
    NORMALIZE_LEGACY_HMAC_TOKEN_STATEMENTS,
    OPEN_CASEWORKER_TICKET_STATUSES,
    POSTGRES_LIST_TABLES_SQL,
    POSTGRES_LIST_TRIGGERS_SQL,
    READINESS_PING_SQL,
    REQUIRED_AUDIT_TRIGGERS_BY_DIALECT,
    REQUIRED_LEDGER_TABLES,
    SESSION_TELEMETRY_UPSERT_BY_DIALECT,
    SQLITE_LIST_TABLES_SQL,
    SQLITE_LIST_TRIGGERS_SQL,
    SQLITE_NORMALIZE_LEGACY_TICKET_CLAIM_ID_SQL,
    SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL,
    TERMINAL_DISBURSEMENT_STATUSES,
)
from src.services.persistence.schema_ddl_loader import (
    DatabaseDialect,
    detect_database_dialect,
    load_schema_ddl_statements,
)

__all__ = [
    "AtomicTurnCommitResult",
    "CaseworkerTicketRow",
    "DatabaseDialect",
    "DuplicateApprovedClaimError",
    "ExtractionAttemptWrite",
    "GovernanceDecisionWrite",
    "LedgerPersistenceService",
    "LedgerReadinessReport",
    "SessionOwnershipMismatchError",
    "SessionTelemetryWrite",
    "detect_database_dialect",
    "load_schema_ddl_statements",
]

_EXPECTED_TOKEN_HEX_LENGTH: Final[int] = 64
_SQLITE_BUSY_TIMEOUT_MS: Final[int] = 5000
_MAX_ATOMIC_TURN_RETRIES: Final[int] = 6
_MIN_SEASON_LENGTH: Final[int] = 4
_MAX_SEASON_LENGTH: Final[int] = 64
_MAX_PROMOTED_COLUMN_LENGTH: Final[int] = 128
_LEGACY_DEFAULT_SEASON: Final[str] = "KHARIF-2026"
_LedgerRowMapping: TypeAlias = RowMapping | Mapping[str, object]
_LEGACY_LAND_KEY_SQL_LIST: Final[str] = ", ".join(
    f"'{land_key}'" for land_key in sorted(INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY)
)
_TERMINAL_DISBURSEMENT_STATUSES: Final[frozenset[DisbursementStatus]] = frozenset(
    TERMINAL_DISBURSEMENT_STATUSES
)
_RETRYABLE_DISBURSEMENT_STATUSES: Final[frozenset[DisbursementStatus]] = frozenset(
    {
        DisbursementStatus.FAILED,
        DisbursementStatus.RETURNED,
    }
)
_CLOSED_TICKET_STATUSES: Final[frozenset[ApplicationStatus]] = frozenset(
    {
        ApplicationStatus.APPROVED,
        ApplicationStatus.REJECTED,
    }
)
# SQLite lacks CREATE OR REPLACE for triggers/views; derive DROP statements from sqlite_schema.sql
# headers and execute BEFORE column migration/backfill so stale triggers cannot block upgrades or
# emit synthetic CAG audit history rows.
_SQLITE_TRIGGER_OR_VIEW_HEADER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^CREATE\s+(TRIGGER|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
    re.IGNORECASE,
)
_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)
_RetryReturnType = TypeVar("_RetryReturnType")
_ClaimMappingType = TypeVar("_ClaimMappingType", bound=_LedgerRowMapping)


class _ConcurrentTicketSlotRaceError(Exception):
    """Rollback signal for concurrent ticket insert, snapshot-invisible, or backfill races."""


@dataclass(frozen=True)
class _TicketSlotDecision:
    """Resolved caseworker ticket slot action inside a relational transaction."""

    should_insert: bool
    canonical_case_id: str
    reusable_claim_id: str | None = None
    existing_ticket_status: ApplicationStatus | None = None
    needs_claim_id_backfill: bool = False
    expected_blank_claim_id: str | None = None


@dataclass(frozen=True)
class _WriteIntegrityTranslationContext:
    """Post-rollback session-owner IntegrityError translation context for ledger writes."""

    session_id: str
    normalized_owner_token: str


@dataclass(frozen=True)
class _ReconciliationClaimSnapshot:
    """Immutable snapshot of an APPROVED claim row selected for callback reconciliation."""

    claim_id: str
    disbursement_status: str | None
    stored_column_txn_id: str | None
    raw_governance_metadata: str
    metadata_dict: Mapping[str, object]


@dataclass(frozen=True)
class _DisbursementReconciliationPlan:
    """Resolved 3-way callback plan: rejected, zero-write idempotent match, or CAS update."""

    reconciled: bool
    update_parameters: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if self.reconciled and self.update_parameters is not None:
            raise ValueError("Already-reconciled plans must not carry update_parameters.")


_REJECTED_RECONCILIATION_PLAN: Final[_DisbursementReconciliationPlan] = (
    _DisbursementReconciliationPlan(reconciled=False)
)
_ALREADY_RECONCILED_PLAN: Final[_DisbursementReconciliationPlan] = _DisbursementReconciliationPlan(
    reconciled=True
)


class _IntegrityConflictKind(StrEnum):
    """Normalized database UNIQUE constraint conflict categories across SQLite and PostgreSQL."""

    DUPLICATE_CITIZEN_SEASON = "duplicate_citizen_season"
    DUPLICATE_PARCEL_SEASON = "duplicate_parcel_season"
    ATTEMPT_CONFLICT = "attempt_conflict"
    OPEN_TICKET_CONFLICT = "open_ticket_conflict"


_INTEGRITY_CONFLICT_RULES: Final[
    tuple[tuple[_IntegrityConflictKind, str, tuple[str, ...]], ...]
] = (
    (
        _IntegrityConflictKind.DUPLICATE_CITIZEN_SEASON,
        "uq_approved_citizen_season",
        (
            "application_governance_ledger.tokenized_identity_hash",
            "application_governance_ledger.active_season",
        ),
    ),
    (
        _IntegrityConflictKind.DUPLICATE_PARCEL_SEASON,
        "uq_approved_parcel_season",
        (
            "application_governance_ledger.canonical_district",
            "application_governance_ledger.canonical_survey_number",
        ),
    ),
    (
        _IntegrityConflictKind.ATTEMPT_CONFLICT,
        "uq_session_attempt",
        (
            "session_extraction_details.session_id",
            "session_extraction_details.attempt_id",
        ),
    ),
    (
        _IntegrityConflictKind.OPEN_TICKET_CONFLICT,
        "uq_open_caseworker_ticket_per_session",
        ("caseworker_review_queue.session_id",),
    ),
)
_POSTGRES_FOREIGN_KEY_VIOLATION_SQLSTATE: Final[str] = "23503"
_POSTGRES_UNIQUE_VIOLATION_SQLSTATE: Final[str] = "23505"
_INTEGRITY_CONFLICT_BY_INDEX_NAME: Final[Mapping[str, _IntegrityConflictKind]] = MappingProxyType(
    {
        index_name: conflict_kind
        for conflict_kind, index_name, _sqlite_column_markers in _INTEGRITY_CONFLICT_RULES
    }
)
_DUPLICATE_CLAIM_CONFLICTS: Final[frozenset[_IntegrityConflictKind]] = frozenset(
    {
        _IntegrityConflictKind.DUPLICATE_CITIZEN_SEASON,
        _IntegrityConflictKind.DUPLICATE_PARCEL_SEASON,
    }
)
_RETRYABLE_ATOMIC_CONFLICTS: Final[frozenset[_IntegrityConflictKind]] = frozenset(
    {
        _IntegrityConflictKind.ATTEMPT_CONFLICT,
        _IntegrityConflictKind.OPEN_TICKET_CONFLICT,
    }
)
_OPEN_TICKET_STATUSES: Final[frozenset[ApplicationStatus]] = frozenset(
    OPEN_CASEWORKER_TICKET_STATUSES
)


@dataclass(frozen=True)
class SessionTelemetryWrite:
    """Typed session telemetry payload for atomic turn persistence."""

    session_id: str
    tokenized_phone_hash: str
    ingress_channel: str
    session_status: str
    created_at: str | None = None
    completed_at: str | None = None


@dataclass(frozen=True)
class ExtractionAttemptWrite:
    """Typed append-only extraction attempt payload for atomic turn persistence."""

    payload_id: str
    raw_unstructured_text: str
    extraction_confidence: float
    processing_state: str
    extracted_district: str | None = None
    extracted_crop_type: str | None = None
    extracted_survey_number: str | None = None
    created_at: str | None = None


@dataclass(frozen=True)
class GovernanceDecisionWrite:
    """Typed governance ledger decision payload for atomic turn persistence."""

    claim_id: str
    payload_id: str
    tokenized_identity_hash: str
    application_status: str
    claimant_eligibility_status: str
    governance_action: str
    evaluated_at: str | None = None
    disbursement_status: str | None = None
    governance_metadata: dict[str, object] | None = None
    active_season: str | None = None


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
    claim_id: str | None = None
    updated_at: str | None = None


@dataclass(frozen=True)
class AtomicTurnCommitResult:
    """Authoritative server-allocated identifiers returned after an atomic turn commit."""

    allocated_attempt_id: int | None = None
    canonical_case_id: str | None = None
    canonical_claim_id: str | None = None
    caseworker_ticket_staged: bool = False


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

    def __init__(
        self,
        database_url: str | None = None,
        *,
        engine: Engine | None = None,
    ) -> None:
        """Initializes the persistence service and ensures schema tables and triggers exist.

        Args:
            database_url: Optional database connection URI. Defaults to configured DATABASE_URL
                or local SQLite ('sqlite:///./agristack_pilot.db').
            engine: Optional pre-configured SQLAlchemy Engine (useful for dialect or fault
                injection tests without patching module globals).
        """
        resolved_database_url = database_url or get_database_url()
        self._database_url: Final[str] = resolved_database_url
        self._dialect: Final[DatabaseDialect] = detect_database_dialect(resolved_database_url)

        is_in_memory_sqlite = (
            self._dialect == DatabaseDialect.SQLITE and ":memory:" in resolved_database_url
        )
        if engine is not None:
            self._database_engine: Engine = engine
        elif is_in_memory_sqlite:
            self._database_engine = create_engine(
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

        if self._dialect == DatabaseDialect.SQLITE and engine is None:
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

    def assert_session_owner(
        self,
        *,
        session_id: str,
        tokenized_phone_hash: str,
    ) -> None:
        """Verifies session_id is either new or owned by the same citizen HMAC token.

        Raises:
            ValueError: If `tokenized_phone_hash` fails 64-char Zero-Trust validation.
            SessionOwnershipMismatchError: If `session_id` is already bound to another citizen
                in `session_telemetry_log` or legacy `caseworker_review_queue` rows.
        """
        normalized_token = self._normalize_token(
            tokenized_phone_hash, field_name="tokenized_phone_hash"
        )
        with self.database_engine.connect() as database_connection:
            self._assert_session_owner_in_transaction(
                database_connection=database_connection,
                session_id=session_id,
                normalized_token=normalized_token,
            )

    def persist_orchestration_turn_atomic(
        self,
        *,
        telemetry: SessionTelemetryWrite,
        extraction: ExtractionAttemptWrite | None = None,
        governance: GovernanceDecisionWrite | None = None,
        caseworker_ticket: CaseworkerTicketRow | None = None,
    ) -> AtomicTurnCommitResult:
        """Atomically persists telemetry, extraction, governance, and review ticket in FK order.

        Executes all writes inside a single database transaction:
        1. `session_telemetry_log` (with atomic cross-citizen session ownership guard)
        2. `session_extraction_details` (server-side atomic `attempt_id`, strict append-only)
        3. `application_governance_ledger` (promoted season/parcel/TXN columns)
        4. `caseworker_review_queue` (preserving single open ticket per session)

        Retries transient concurrent conflicts on `(session_id, attempt_id)` or
        `uq_open_caseworker_ticket_per_session`, and rolls back speculative governance writes to
        retry cleanly on concurrent `escalation_case_id` `DO NOTHING` / snapshot-invisible races
        and legacy `claim_id IS NULL` backfill or ticket-closure races. Preserves existing tickets
        on replay without clobbering officer review audit or citizen clarification history, and
        backfills `caseworker_review_queue.claim_id` when reusing an open `claim_id IS NULL` row.

        Returns:
            `AtomicTurnCommitResult` with the allocated `attempt_id`, resolved
            `canonical_case_id`, `canonical_claim_id` (`None` when replaying a closed legacy
            `claim_id IS NULL` ticket or when no governance write was requested), and
            `caseworker_ticket_staged` (`False` whenever an existing ticket was reused).

        Raises:
            SessionOwnershipMismatchError: If `session_id` or `escalation_case_id` is already
                bound to another citizen, `claim_id` belongs to another citizen or session, or
                cross-table citizen tokens disagree.
            ValueError: If any token fails 64-char Zero-Trust validation, `governance.claim_id`
                is empty/whitespace-only or contains ASCII control characters,
                `caseworker_ticket.claim_id` contains ASCII control characters,
                `caseworker_ticket` targets a different `session_id`, or `escalation_case_id`
                belongs to a different session of the same citizen.
            DuplicateApprovedClaimError: If a concurrent or duplicate `APPROVED` claim violates
                `uq_approved_citizen_season` or `uq_approved_parcel_season`.
            IntegrityError: If persistence fails due to a non-retryable schema/CHECK violation
                or if bounded `(session_id, attempt_id)` or open-ticket-per-session UNIQUE
                conflict retries exhaust.
            RuntimeError: If bounded concurrent ticket-slot, snapshot-invisible, or
                legacy-backfill race retries exhaust without observing a definitive outcome.
        """
        normalized_telemetry, normalized_governance, normalized_ticket = (
            self._validate_and_normalize_atomic_turn(
                telemetry=telemetry,
                governance=governance,
                caseworker_ticket=caseworker_ticket,
            )
        )

        return self._run_with_conflict_retry(
            operation=lambda: self._execute_atomic_turn_transaction(
                telemetry=normalized_telemetry,
                extraction=extraction,
                governance=normalized_governance,
                caseworker_ticket=normalized_ticket,
            ),
            retryable_conflicts=_RETRYABLE_ATOMIC_CONFLICTS,
            max_attempts=_MAX_ATOMIC_TURN_RETRIES,
            error_context=_WriteIntegrityTranslationContext(
                session_id=normalized_telemetry.session_id,
                normalized_owner_token=normalized_telemetry.tokenized_phone_hash,
            ),
        )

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
        """Upserts a citizen session record in session_telemetry_log with ownership enforcement.

        Raises:
            ValueError: If `tokenized_phone_hash` fails 64-char Zero-Trust validation.
            SessionOwnershipMismatchError: If `session_id` already belongs to another citizen.
            IntegrityError: If persistence fails due to a schema or CHECK constraint violation.
        """
        normalized_token = self._normalize_token(
            tokenized_phone_hash, field_name="tokenized_phone_hash"
        )
        telemetry = SessionTelemetryWrite(
            session_id=session_id,
            tokenized_phone_hash=normalized_token,
            ingress_channel=ingress_channel,
            session_status=session_status,
            created_at=created_at,
            completed_at=completed_at,
        )
        with self.database_engine.begin() as database_connection:
            self._upsert_session_telemetry_in_transaction(
                database_connection=database_connection,
                telemetry=telemetry,
            )

    def record_extraction_attempt(  # noqa: PLR0913
        self,
        *,
        payload_id: str,
        session_id: str,
        attempt_id: int | None = None,
        raw_unstructured_text: str,
        extraction_confidence: float,
        processing_state: str,
        extracted_district: str | None = None,
        extracted_crop_type: str | None = None,
        extracted_survey_number: str | None = None,
        created_at: str | None = None,
    ) -> int:
        """Appends an immutable extraction turn in session_extraction_details.

        When `attempt_id` is omitted, allocates `COALESCE(MAX(attempt_id), 0) + 1` atomically
        inside the write transaction and retries on concurrent `(session_id, attempt_id)` races.
        When `attempt_id` is explicitly supplied, executes a strict append-only INSERT that raises
        `IntegrityError` instead of overwriting any existing turn.
        """
        extraction = ExtractionAttemptWrite(
            payload_id=payload_id,
            raw_unstructured_text=raw_unstructured_text,
            extraction_confidence=extraction_confidence,
            processing_state=processing_state,
            extracted_district=extracted_district,
            extracted_crop_type=extracted_crop_type,
            extracted_survey_number=extracted_survey_number,
            created_at=created_at,
        )

        def _insert_once() -> int:
            with self.database_engine.begin() as database_connection:
                return self._insert_extraction_attempt_in_transaction(
                    database_connection=database_connection,
                    session_id=session_id,
                    extraction=extraction,
                    explicit_attempt_id=attempt_id,
                )

        return self._run_with_conflict_retry(
            operation=_insert_once,
            retryable_conflicts=(
                frozenset({_IntegrityConflictKind.ATTEMPT_CONFLICT})
                if attempt_id is None
                else frozenset()
            ),
            max_attempts=_MAX_ATOMIC_TURN_RETRIES if attempt_id is None else 1,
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
        """Persists or updates a governance decision in application_governance_ledger.

        Raises:
            ValueError: If `tokenized_identity_hash` fails 64-char Zero-Trust validation or
                `claim_id` is empty, whitespace-only, or contains ASCII control characters.
            SessionOwnershipMismatchError: If `session_id` belongs to another citizen or
                `claim_id` already belongs to another citizen or session.
            DuplicateApprovedClaimError: If an `APPROVED` claim violates
                `uq_approved_citizen_season` or `uq_approved_parcel_season`.
            IntegrityError: If persistence fails due to a schema, FK, or CHECK violation.
        """
        normalized_token = self._normalize_token(
            tokenized_identity_hash, field_name="tokenized_identity_hash"
        )
        normalized_claim_id = normalize_required_claim_id(claim_id)
        governance = GovernanceDecisionWrite(
            claim_id=normalized_claim_id,
            payload_id=payload_id,
            tokenized_identity_hash=normalized_token,
            application_status=application_status,
            claimant_eligibility_status=claimant_eligibility_status,
            governance_action=governance_action,
            evaluated_at=evaluated_at,
            disbursement_status=disbursement_status,
            governance_metadata=governance_metadata,
            active_season=active_season,
        )

        def _record_once() -> None:
            with self.database_engine.begin() as database_connection:
                self._write_governance_decision_in_transaction(
                    database_connection=database_connection,
                    session_id=session_id,
                    governance=governance,
                )

        self._execute_single_attempt_write(
            operation=_record_once,
            error_context=_WriteIntegrityTranslationContext(
                session_id=session_id,
                normalized_owner_token=normalized_token,
            ),
        )

    def fetch_approved_payouts_ledger(self) -> set[tuple[str, str]]:
        """Returns active (tokenized_identity_hash, active_season) APPROVED claims.

        Excludes FAILED and RETURNED disbursements to stay consistent with
        `uq_approved_citizen_season` and allow legitimate post-failure retries.
        """
        return {
            (str(row_mapping["tokenized_identity_hash"]).strip().lower(), resolved_season)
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
            raw_district = clean_optional_text(
                row_mapping.get("canonical_district")
            ) or clean_optional_text(metadata_dict.get("verified_district"))
            raw_survey = clean_optional_text(
                row_mapping.get("canonical_survey_number")
            ) or clean_optional_text(metadata_dict.get("verified_survey_number"))
            parcel_key = build_canonical_parcel_key(raw_district, raw_survey, resolved_season)
            if parcel_key is not None:
                approved_parcels.add(parcel_key)
        return approved_parcels

    def stage_caseworker_ticket_if_open_slot(
        self,
        ticket_row: CaseworkerTicketRow,
    ) -> tuple[bool, str]:
        """Stages a ticket if the session has no open ticket, else returns the existing ticket ID.

        Uses an insert-only `ON CONFLICT(escalation_case_id) DO NOTHING` write so replays and
        concurrent same-citizen staging races never clobber officer review audit history, citizen
        clarification replies, or lifecycle status. Under snapshot isolation where a conflicting
        row is not visible to the current transaction, rolls back and retries in a fresh snapshot.

        Returns:
            Tuple `(was_staged, canonical_case_id)`.

        Raises:
            SessionOwnershipMismatchError: If `session_id` or `escalation_case_id` belongs to a
                different citizen (including under concurrent `escalation_case_id` write races),
                or if `ticket_row.claim_id` or a reused persisted ticket's `claim_id` matches a
                committed governance claim owned by another citizen or session (simultaneous
                uncommitted cross-table races require FK-ordered
                `persist_orchestration_turn_atomic` with `governance`).
            ValueError: If `tokenized_citizen_id` is malformed, `ticket_row.claim_id` contains
                ASCII control characters, or `escalation_case_id` belongs to a different
                `session_id`.
            IntegrityError: If persistence fails due to a non-slot constraint violation (e.g.,
                invalid status or malformed JSON) or if bounded open-ticket-per-session UNIQUE
                retries exhaust.
            RuntimeError: If bounded concurrent ticket-slot or snapshot-invisible race retries
                exhaust without observing a definitive slot outcome.
        """
        normalized_ticket = self._normalize_ticket_row(ticket_row)

        def _stage_once() -> tuple[bool, str]:
            with self.database_engine.begin() as database_connection:
                slot_decision = self._resolve_caseworker_ticket_slot_in_transaction(
                    database_connection=database_connection,
                    ticket_row=normalized_ticket,
                )
                if not slot_decision.should_insert:
                    return False, slot_decision.canonical_case_id
                was_inserted = self._insert_caseworker_ticket_if_absent_in_transaction(
                    database_connection=database_connection,
                    ticket_row=normalized_ticket,
                )
                return was_inserted, normalized_ticket.escalation_case_id

        return self._run_with_conflict_retry(
            operation=_stage_once,
            retryable_conflicts=frozenset({_IntegrityConflictKind.OPEN_TICKET_CONFLICT}),
            max_attempts=_MAX_ATOMIC_TURN_RETRIES,
            error_context=_WriteIntegrityTranslationContext(
                session_id=normalized_ticket.session_id,
                normalized_owner_token=normalized_ticket.tokenized_citizen_id,
            ),
        )

    def upsert_caseworker_ticket(self, ticket_row: CaseworkerTicketRow) -> None:
        """Persists or updates an officer HITL review ticket in caseworker_review_queue.

        Raises:
            ValueError: If `tokenized_citizen_id` fails 64-char Zero-Trust validation,
                `ticket_row.claim_id` contains ASCII control characters (including NUL bytes),
                or `escalation_case_id` belongs to a different session of the same citizen.
            SessionOwnershipMismatchError: If `session_id` or `escalation_case_id` belongs to
                another citizen (including under concurrent `escalation_case_id` write races), or
                if `ticket_row.claim_id` or an existing persisted ticket's `claim_id` matches a
                committed governance claim owned by another citizen or session (simultaneous
                uncommitted cross-table races require FK-ordered
                `persist_orchestration_turn_atomic` with `governance`).
            IntegrityError: If persistence fails due to a schema, FK, UNIQUE, or CHECK violation.
        """
        normalized_ticket = self._normalize_ticket_row(ticket_row)

        def _upsert_once() -> None:
            with self.database_engine.begin() as database_connection:
                self._upsert_caseworker_ticket_in_transaction(
                    database_connection=database_connection,
                    ticket_row=normalized_ticket,
                )

        self._execute_single_attempt_write(
            operation=_upsert_once,
            error_context=_WriteIntegrityTranslationContext(
                session_id=normalized_ticket.session_id,
                normalized_owner_token=normalized_ticket.tokenized_citizen_id,
            ),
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
        """Reconciles a synchronous or asynchronous payment callback with atomic CAS protection.

        Returns:
            `True` if the claim transitioned or was already reconciled with matching settlement
            fields (comparing `cleared_at` as UTC instants without issuing a redundant write);
            `False` if no matching APPROVED claim exists, the transition or terminal settlement
            metadata conflicts, or bounded SQLite CAS retries exhaust.
        """
        select_query = text(FETCH_APPROVED_CLAIMS_FOR_RECONCILIATION_BY_DIALECT[self.dialect])
        update_query = text(DISBURSEMENT_UPDATE_BY_DIALECT[self.dialect])

        if self.dialect == DatabaseDialect.SQLITE:
            return self._reconcile_disbursement_callback_sqlite(
                select_query=select_query,
                update_query=update_query,
                callback_payload=callback_payload,
            )

        with self.database_engine.begin() as database_connection:
            plan = self._build_disbursement_reconciliation_plan(
                database_connection=database_connection,
                select_query=select_query,
                callback_payload=callback_payload,
            )
            if plan.update_parameters is None:
                return plan.reconciled
            update_result = database_connection.execute(update_query, plan.update_parameters)
            return update_result.rowcount == 1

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
        """Fetches the immutable SQL trigger audit trail for a claim.

        Leading and trailing whitespace is trimmed from `claim_id` before querying.

        Raises:
            ValueError: If `claim_id` is empty, whitespace-only, or contains ASCII control
                characters (including NUL bytes).
        """
        normalized_claim_id = normalize_required_claim_id(claim_id)
        audit_query = text(FETCH_GOVERNANCE_AUDIT_HISTORY_SQL)
        with self.database_engine.begin() as database_connection:
            query_result = database_connection.execute(
                audit_query, {"claim_id": normalized_claim_id}
            )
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

    def fetch_claim_by_id(self, claim_id: str) -> dict[str, object] | None:
        """Fetches a single governance ledger claim row and parsed metadata by immutable ID.

        Leading and trailing whitespace is trimmed from `claim_id` before querying; returns
        `None` when `claim_id` is empty, whitespace-only, contains ASCII control characters
        (including NUL bytes), or matches no persisted claim.
        """
        try:
            normalized_claim_id = normalize_optional_claim_id(claim_id)
        except ValueError:
            return None
        if normalized_claim_id is None:
            return None
        with self.database_engine.connect() as database_connection:
            first_row = (
                database_connection.execute(
                    text(FETCH_CLAIM_BY_ID_SQL),
                    {"claim_id": normalized_claim_id},
                )
                .mappings()
                .first()
            )
            if first_row is None:
                return None
            return self._hydrate_claim_record(first_row)

    def fetch_claim_for_ticket(
        self,
        *,
        claim_id: str | None,
        session_id: str,
        tokenized_identity_hash: str,
    ) -> dict[str, object] | None:
        """Resolves the governance claim linked to a ticket, strictly scoped to citizen & session.

        Trims standard leading and trailing whitespace from `claim_id`. When an explicit
        non-blank `claim_id` is provided, queries strictly by that immutable ID and verifies both
        citizen and session ownership — returning `None` without fallback if the explicit ID is
        unmatched, belongs to another citizen/session, or contains ASCII control characters.
        When `claim_id` is `None`, empty, or standard whitespace-only (such as legacy tickets
        upgraded before `caseworker_review_queue.claim_id` was populated), falls back strictly
        within `(session_id, tokenized_identity_hash)` via `claim-{session_id}` and then the
        latest claim recorded for that exact session — never leaking a prior-season claim.

        Raises:
            ValueError: If `tokenized_identity_hash` fails 64-char Zero-Trust validation.
        """
        normalized_token = self._normalize_token(
            tokenized_identity_hash, field_name="tokenized_identity_hash"
        )
        try:
            cleaned_claim_id = normalize_optional_claim_id(claim_id)
        except ValueError:
            return None
        if cleaned_claim_id is not None:
            explicit_claim = self.fetch_claim_by_id(cleaned_claim_id)
            return self._match_claim_owner(
                explicit_claim,
                session_id=session_id,
                normalized_token=normalized_token,
            )

        legacy_claim = self.fetch_claim_by_id(build_legacy_claim_id(session_id))
        matched_legacy = self._match_claim_owner(
            legacy_claim,
            session_id=session_id,
            normalized_token=normalized_token,
        )
        if matched_legacy is not None:
            return matched_legacy

        return self._fetch_latest_session_claim(
            session_id=session_id,
            normalized_token=normalized_token,
        )

    def fetch_latest_citizen_claim(self, tokenized_identity_hash: str) -> dict[str, object] | None:
        """Fetches the most recent governance claim record for a tokenized citizen identity."""
        normalized_token = self._normalize_token(
            tokenized_identity_hash, field_name="tokenized_identity_hash"
        )
        latest_claim_query = text(FETCH_LATEST_CITIZEN_CLAIM_SQL)
        with self.database_engine.connect() as database_connection:
            first_row = (
                database_connection.execute(
                    latest_claim_query,
                    {"tokenized_identity_hash": normalized_token},
                )
                .mappings()
                .first()
            )
            if first_row is None:
                return None
            return self._hydrate_claim_record(first_row)

    def fetch_all_citizen_claims(
        self,
        tokenized_identity_hash: str,
        *,
        limit: int = 5,
    ) -> list[dict[str, object]]:
        """Fetches all recent governance claims across all seasons for a citizen token."""
        normalized_token = self._normalize_token(
            tokenized_identity_hash, field_name="tokenized_identity_hash"
        )
        all_claims_query = text(FETCH_ALL_CITIZEN_CLAIMS_SQL)
        results: list[dict[str, object]] = []
        with self.database_engine.connect() as database_connection:
            rows = database_connection.execute(
                all_claims_query,
                {
                    "tokenized_identity_hash": normalized_token,
                    "limit_rows": max(1, limit),
                },
            ).mappings()
            for row_mapping in rows:
                results.append(self._hydrate_claim_record(row_mapping))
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
                normalized_claim = self._hydrate_claim_record(claim_row)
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
    ) -> Iterator[tuple[_LedgerRowMapping, dict[str, object], str]]:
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

    def _reconcile_disbursement_callback_sqlite(
        self,
        *,
        select_query: TextClause,
        update_query: TextClause,
        callback_payload: DisbursementCallbackPayload,
    ) -> bool:
        """Reconciles callbacks on WAL-mode SQLite via split read and metadata-guarded CAS."""
        # Separate read and CAS write transactions on WAL-mode SQLite so concurrent callbacks
        # never attempt to upgrade a stale DEFERRED read snapshot (SQLITE_BUSY_SNAPSHOT).
        for _ in range(_MAX_ATOMIC_TURN_RETRIES):
            with self.database_engine.connect() as read_connection:
                plan = self._build_disbursement_reconciliation_plan(
                    database_connection=read_connection,
                    select_query=select_query,
                    callback_payload=callback_payload,
                )
            if plan.update_parameters is None:
                return plan.reconciled
            with self.database_engine.begin() as write_connection:
                update_result = write_connection.execute(update_query, plan.update_parameters)
                if update_result.rowcount == 1:
                    return True
        return False

    @classmethod
    def _find_reconciliation_claim_row(
        cls,
        *,
        database_connection: Connection,
        select_query: TextClause,
        target_txn_id: str,
    ) -> _ReconciliationClaimSnapshot | None:
        """Finds the matching APPROVED claim snapshot for a disbursement transaction ID."""
        for row_mapping in database_connection.execute(
            select_query, {"target_txn_id": target_txn_id}
        ).mappings():
            raw_governance_metadata = row_mapping["governance_metadata"]
            metadata_dict = cls._parse_metadata_dictionary(raw_governance_metadata)
            stored_column_txn_id = clean_optional_text(row_mapping.get("disbursement_txn_id"))
            stored_txn_id = stored_column_txn_id or clean_optional_text(
                metadata_dict.get("disbursement_txn_id")
            )
            if stored_txn_id == target_txn_id:
                raw_current_status = row_mapping["disbursement_status"]
                current_status = str(raw_current_status) if raw_current_status is not None else None
                return _ReconciliationClaimSnapshot(
                    claim_id=str(row_mapping["claim_id"]),
                    disbursement_status=current_status,
                    stored_column_txn_id=stored_column_txn_id,
                    raw_governance_metadata=str(raw_governance_metadata),
                    metadata_dict=metadata_dict,
                )
        return None

    def _build_disbursement_reconciliation_plan(
        self,
        *,
        database_connection: Connection,
        select_query: TextClause,
        callback_payload: DisbursementCallbackPayload,
    ) -> _DisbursementReconciliationPlan:
        """Selects the matching APPROVED claim and constructs a CAS update or zero-write plan."""
        target_txn_id = callback_payload.disbursement_txn_id
        target_status = callback_payload.disbursement_status
        claim_snapshot = self._find_reconciliation_claim_row(
            database_connection=database_connection,
            select_query=select_query,
            target_txn_id=target_txn_id,
        )
        if claim_snapshot is None:
            return _REJECTED_RECONCILIATION_PLAN

        current_status = claim_snapshot.disbursement_status
        if not self._is_valid_disbursement_transition(current_status, target_status):
            return _REJECTED_RECONCILIATION_PLAN

        updated_metadata = dict(claim_snapshot.metadata_dict)
        if not self._apply_callback_settlement_metadata(
            metadata_dict=updated_metadata,
            current_status=current_status,
            callback_payload=callback_payload,
        ):
            return _REJECTED_RECONCILIATION_PLAN

        column_unchanged = (
            current_status is not None
            and current_status.strip().upper() == target_status
            and claim_snapshot.stored_column_txn_id == target_txn_id
        )
        if column_unchanged and updated_metadata == claim_snapshot.metadata_dict:
            return _ALREADY_RECONCILED_PLAN

        update_parameters: dict[str, object] = {
            "claim_id": claim_snapshot.claim_id,
            "expected_disbursement_status": current_status,
            "disbursement_status": target_status,
            "disbursement_txn_id": target_txn_id,
            "governance_metadata": json.dumps(updated_metadata),
        }
        if self.dialect == DatabaseDialect.SQLITE:
            update_parameters["expected_governance_metadata"] = (
                claim_snapshot.raw_governance_metadata
            )
        return _DisbursementReconciliationPlan(
            reconciled=False,
            update_parameters=update_parameters,
        )

    @staticmethod
    def _parse_utc_instant(raw_timestamp: str) -> datetime | None:
        """Parses an ISO-8601 timestamp into a UTC-aware datetime, returning None if unparseable."""
        try:
            parsed_timestamp = datetime.fromisoformat(raw_timestamp)
        except ValueError:
            return None
        if parsed_timestamp.tzinfo is None:
            return parsed_timestamp.replace(tzinfo=UTC)
        return parsed_timestamp.astimezone(UTC)

    @classmethod
    def _settlement_field_matches(
        cls,
        *,
        field_key: str,
        existing_value: str,
        incoming_value: str | None,
    ) -> bool:
        """Compares settled callback fields, parsing cleared_at as UTC instants when valid."""
        if field_key == "cleared_at" and incoming_value is not None:
            existing_instant = cls._parse_utc_instant(existing_value)
            incoming_instant = cls._parse_utc_instant(incoming_value)
            if existing_instant is not None and incoming_instant is not None:
                return existing_instant == incoming_instant
        return existing_value == incoming_value

    @classmethod
    def _has_terminal_settlement_conflict(
        cls,
        metadata_dict: Mapping[str, object],
        incoming_fields: Mapping[str, str | None],
    ) -> bool:
        """Returns True if any already-settled UTR/timestamp/reason disagrees with the callback."""
        for field_key, incoming_value in incoming_fields.items():
            existing_value = clean_optional_text(metadata_dict.get(field_key))
            if existing_value is None:
                continue
            if not cls._settlement_field_matches(
                field_key=field_key,
                existing_value=existing_value,
                incoming_value=incoming_value,
            ):
                return True
        return False

    @classmethod
    def _apply_callback_settlement_metadata(
        cls,
        *,
        metadata_dict: dict[str, object],
        current_status: str | None,
        callback_payload: DisbursementCallbackPayload,
    ) -> bool:
        """Applies callback settlement metadata; fails closed on conflicting terminal replays."""
        cleared_at_utc = (
            callback_payload.cleared_at.astimezone(UTC)
            if callback_payload.cleared_at.tzinfo is not None
            else callback_payload.cleared_at.replace(tzinfo=UTC)
        )
        incoming_fields: dict[str, str | None] = {
            "bank_reference_id": callback_payload.bank_reference_id,
            "cleared_at": cleared_at_utc.isoformat(),
            "failure_reason_code": callback_payload.failure_reason_code,
        }
        is_terminal = (
            current_status is not None
            and current_status.strip().upper() in _TERMINAL_DISBURSEMENT_STATUSES
        )
        if is_terminal and cls._has_terminal_settlement_conflict(metadata_dict, incoming_fields):
            return False
        if not is_terminal and callback_payload.disbursement_status == DisbursementStatus.SUCCESS:
            metadata_dict.pop("failure_reason_code", None)
        for field_key, incoming_value in incoming_fields.items():
            if incoming_value is None:
                continue
            if not is_terminal or clean_optional_text(metadata_dict.get(field_key)) is None:
                metadata_dict[field_key] = incoming_value
        return True

    @staticmethod
    def _resolve_write_season(
        *,
        explicit_season: str | None,
        metadata_payload: Mapping[str, object],
    ) -> str:
        """Resolves a normalized active_season string for governance ledger writes."""
        cleaned_explicit = clean_optional_text(explicit_season)
        if cleaned_explicit is not None:
            return cleaned_explicit.upper()
        cleaned_metadata = clean_optional_text(metadata_payload.get("active_season"))
        if cleaned_metadata is not None:
            return cleaned_metadata.upper()
        return get_active_crop_season().strip().upper()

    @staticmethod
    def _extract_stored_season(
        row_mapping: _LedgerRowMapping,
        metadata_dict: Mapping[str, object],
    ) -> str | None:
        """Reads explicit persisted active_season without falling back to today's calendar."""
        column_season = clean_optional_text(row_mapping.get("active_season"))
        if column_season is not None:
            return column_season.upper()
        metadata_season = clean_optional_text(metadata_dict.get("active_season"))
        if metadata_season is not None:
            return metadata_season.upper()
        return None

    @staticmethod
    def _canonicalize_district_value(raw_value: object) -> str | None:
        """Normalizes a district string via canonical taxonomy rules, or returns None."""
        cleaned = clean_optional_text(raw_value)
        if cleaned is None:
            return None
        return canonicalize_district_key(cleaned).strip().lower() or None

    @staticmethod
    def _canonicalize_survey_value(raw_value: object) -> str | None:
        """Normalizes a survey/Khasra string via canonical taxonomy rules, or returns None."""
        cleaned = clean_optional_text(raw_value)
        if cleaned is None:
            return None
        return canonicalize_survey_key(cleaned) or None

    @classmethod
    def _normalize_token(cls, token_value: str, *, field_name: str) -> str:
        """Validates 64-char Zero-Trust token length and canonicalizes hex casing to lowercase."""
        cls._validate_token_length(token_value, field_name=field_name)
        return token_value.lower()

    @staticmethod
    def _validate_token_length(token_value: str, *, field_name: str) -> None:
        """Enforces Zero-Trust 64-character HMAC token length before database writes/queries."""
        if len(token_value) != _EXPECTED_TOKEN_HEX_LENGTH:
            raise ValueError(
                f"Zero-Trust violation: {field_name} must be exactly "
                f"{_EXPECTED_TOKEN_HEX_LENGTH} hex chars, got {len(token_value)}."
            )

    @classmethod
    def _normalize_ticket_row(cls, ticket_row: CaseworkerTicketRow) -> CaseworkerTicketRow:
        """Normalizes citizen HMAC token and trims/nullifies optional claim_id on a ticket row."""
        return replace(
            ticket_row,
            tokenized_citizen_id=cls._normalize_token(
                ticket_row.tokenized_citizen_id,
                field_name="tokenized_citizen_id",
            ),
            claim_id=normalize_optional_claim_id(ticket_row.claim_id),
        )

    @classmethod
    def _validate_and_normalize_atomic_turn(
        cls,
        *,
        telemetry: SessionTelemetryWrite,
        governance: GovernanceDecisionWrite | None,
        caseworker_ticket: CaseworkerTicketRow | None,
    ) -> tuple[
        SessionTelemetryWrite,
        GovernanceDecisionWrite | None,
        CaseworkerTicketRow | None,
    ]:
        """Normalizes tokens and claim IDs onto frozen write DTOs and validates ownership."""
        normalized_phone_hash = cls._normalize_token(
            telemetry.tokenized_phone_hash,
            field_name="tokenized_phone_hash",
        )
        normalized_telemetry = replace(telemetry, tokenized_phone_hash=normalized_phone_hash)
        normalized_governance: GovernanceDecisionWrite | None = None
        if governance is not None:
            normalized_identity = cls._normalize_token(
                governance.tokenized_identity_hash,
                field_name="tokenized_identity_hash",
            )
            if normalized_identity != normalized_phone_hash:
                raise SessionOwnershipMismatchError(
                    f"Governance claim identity does not match session '{telemetry.session_id}' "
                    "owner."
                )
            normalized_governance = replace(
                governance,
                claim_id=normalize_required_claim_id(governance.claim_id),
                tokenized_identity_hash=normalized_identity,
            )

        normalized_ticket: CaseworkerTicketRow | None = None
        if caseworker_ticket is not None:
            candidate_ticket = cls._normalize_ticket_row(caseworker_ticket)
            if candidate_ticket.session_id != telemetry.session_id:
                raise ValueError(
                    "Caseworker ticket session_id does not match telemetry session_id."
                )
            if candidate_ticket.tokenized_citizen_id != normalized_phone_hash:
                raise SessionOwnershipMismatchError(
                    f"Caseworker ticket identity does not match session '{telemetry.session_id}' "
                    "owner."
                )
            normalized_ticket = candidate_ticket

        return normalized_telemetry, normalized_governance, normalized_ticket

    @staticmethod
    def _extract_integrity_error_detail(
        integrity_error: IntegrityError,
    ) -> tuple[str, str, str]:
        """Returns normalized (sqlstate, constraint_name, lowercase_primary_line) from error.

        Restricting text matching to the first non-empty line prevents PostgreSQL `DETAIL:` key
        payloads or SQLAlchemy `[parameters:]` blocks from spoofing constraint classification.
        """
        original_error = integrity_error.orig
        sqlstate = str(
            getattr(original_error, "sqlstate", None) or getattr(original_error, "pgcode", "") or ""
        ).strip()
        diagnostics = getattr(original_error, "diag", None)
        constraint_name = str(getattr(diagnostics, "constraint_name", "") or "").strip().lower()
        message_text = str(original_error or integrity_error).lower()
        primary_line = next((line for line in message_text.splitlines() if line.strip()), "")
        return sqlstate, constraint_name, primary_line

    @classmethod
    def _is_foreign_key_integrity_error(cls, integrity_error: IntegrityError) -> bool:
        """Returns True when integrity_error represents a SQLite or PostgreSQL FK violation."""
        sqlstate, constraint_name, primary_line = cls._extract_integrity_error_detail(
            integrity_error
        )
        if sqlstate:
            return sqlstate == _POSTGRES_FOREIGN_KEY_VIOLATION_SQLSTATE
        if constraint_name:
            return constraint_name.endswith("_fkey")
        return "foreign key" in primary_line or "_session_owner_fkey" in primary_line

    @classmethod
    def _classify_integrity_error(
        cls,
        integrity_error: IntegrityError,
    ) -> _IntegrityConflictKind | None:
        """Classifies SQLite and PostgreSQL unique constraint violations via declarative rules."""
        sqlstate, constraint_name, primary_line = cls._extract_integrity_error_detail(
            integrity_error
        )
        if sqlstate and sqlstate != _POSTGRES_UNIQUE_VIOLATION_SQLSTATE:
            return None
        if constraint_name:
            return _INTEGRITY_CONFLICT_BY_INDEX_NAME.get(constraint_name)
        is_sqlite_unique = "unique constraint failed:" in primary_line
        is_unique_primary_line = (
            is_sqlite_unique
            or "unique constraint" in primary_line
            or "duplicate key" in primary_line
        )
        if not is_unique_primary_line:
            return None
        for conflict_kind, index_name, sqlite_column_markers in _INTEGRITY_CONFLICT_RULES:
            if (
                is_sqlite_unique and all(marker in primary_line for marker in sqlite_column_markers)
            ) or index_name in primary_line:
                return conflict_kind
        return None

    def _raise_if_session_owner_foreign_key_conflict(
        self,
        integrity_error: IntegrityError,
        error_context: _WriteIntegrityTranslationContext | None,
    ) -> None:
        """Translates session-owner FK conflicts on a fresh snapshot into ownership mismatch.

        Chesterton's Fence: Under PostgreSQL REPEATABLE READ/SERIALIZABLE (and narrow READ
        COMMITTED races), a transaction's WHERE NOT EXISTS guard can miss a concurrent commit
        observed by RI_FKey_check_ins on the composite session-owner FK. Re-checking ownership on
        a fresh read connection after rollback separates foreign session owners
        (SessionOwnershipMismatchError) from truly missing sessions (IntegrityError).
        """
        if error_context is None or not self._is_foreign_key_integrity_error(integrity_error):
            return
        with self.database_engine.connect() as fresh_connection:
            try:
                self._assert_session_owner_in_transaction(
                    database_connection=fresh_connection,
                    session_id=error_context.session_id,
                    normalized_token=error_context.normalized_owner_token,
                )
            except SessionOwnershipMismatchError as ownership_error:
                raise ownership_error from integrity_error

    def _raise_if_duplicate_approved_claim(
        self,
        integrity_error: IntegrityError,
        *,
        claim_id: str,
        resolved_season: str,
    ) -> None:
        """Translates partial UNIQUE duplicate-claim conflicts into DuplicateApprovedClaimError."""
        conflict_kind = self._classify_integrity_error(integrity_error)
        if conflict_kind not in _DUPLICATE_CLAIM_CONFLICTS:
            return
        raise DuplicateApprovedClaimError(
            "Concurrent or duplicate APPROVED claim rejected by ledger UNIQUE index "
            f"({conflict_kind}) for season '{resolved_season}'.",
            claim_id=claim_id,
            active_season=resolved_season,
            conflict_scope=str(conflict_kind),
        ) from integrity_error

    def _execute_single_attempt_write(
        self,
        *,
        operation: Callable[[], _RetryReturnType],
        error_context: _WriteIntegrityTranslationContext,
    ) -> _RetryReturnType:
        """Executes a single-attempt write transaction with post-rollback error translation."""
        try:
            return operation()
        except IntegrityError as integrity_error:
            self._raise_if_session_owner_foreign_key_conflict(integrity_error, error_context)
            raise

    def _run_with_conflict_retry(
        self,
        *,
        operation: Callable[[], _RetryReturnType],
        retryable_conflicts: frozenset[_IntegrityConflictKind],
        max_attempts: int,
        error_context: _WriteIntegrityTranslationContext | None = None,
    ) -> _RetryReturnType:
        """Executes a write operation with bounded conflict retries and error translation."""
        for retry_index in range(max_attempts):
            try:
                return operation()
            except _ConcurrentTicketSlotRaceError:
                if retry_index + 1 < max_attempts:
                    continue
                raise RuntimeError("Concurrent ticket slot race retry limit exhausted.") from None
            except IntegrityError as integrity_error:
                conflict_kind = self._classify_integrity_error(integrity_error)
                if conflict_kind in retryable_conflicts and retry_index + 1 < max_attempts:
                    continue
                self._raise_if_session_owner_foreign_key_conflict(integrity_error, error_context)
                raise
        raise RuntimeError("Persistence write retry loop exhausted unexpectedly.")

    def _execute_atomic_turn_transaction(
        self,
        *,
        telemetry: SessionTelemetryWrite,
        extraction: ExtractionAttemptWrite | None,
        governance: GovernanceDecisionWrite | None,
        caseworker_ticket: CaseworkerTicketRow | None,
    ) -> AtomicTurnCommitResult:
        """Executes one FK-ordered atomic turn transaction across all required ledger tables."""
        with self.database_engine.begin() as database_connection:
            self._upsert_session_telemetry_in_transaction(
                database_connection=database_connection,
                telemetry=telemetry,
            )

            allocated_attempt_id = (
                self._insert_extraction_attempt_in_transaction(
                    database_connection=database_connection,
                    session_id=telemetry.session_id,
                    extraction=extraction,
                    explicit_attempt_id=None,
                )
                if extraction is not None
                else None
            )

            slot_decision = (
                self._resolve_caseworker_ticket_slot_in_transaction(
                    database_connection=database_connection,
                    ticket_row=caseworker_ticket,
                )
                if caseworker_ticket is not None
                else None
            )
            canonical_case_id = (
                slot_decision.canonical_case_id if slot_decision is not None else None
            )
            canonical_claim_id = self._resolve_canonical_claim_id(governance, slot_decision)
            self._commit_governance_for_slot(
                database_connection=database_connection,
                session_id=telemetry.session_id,
                governance=governance,
                slot_decision=slot_decision,
                canonical_claim_id=canonical_claim_id,
            )
            caseworker_ticket_staged = self._persist_or_backfill_ticket_slot(
                database_connection=database_connection,
                caseworker_ticket=caseworker_ticket,
                slot_decision=slot_decision,
                canonical_claim_id=canonical_claim_id,
            )

        return AtomicTurnCommitResult(
            allocated_attempt_id=allocated_attempt_id,
            canonical_case_id=canonical_case_id,
            canonical_claim_id=canonical_claim_id,
            caseworker_ticket_staged=caseworker_ticket_staged,
        )

    def _commit_governance_for_slot(
        self,
        *,
        database_connection: Connection,
        session_id: str,
        governance: GovernanceDecisionWrite | None,
        slot_decision: _TicketSlotDecision | None,
        canonical_claim_id: str | None,
    ) -> None:
        """Persists governance unless reusing a closed ticket or verified existing claim.

        When reusing an existing ticket (closed, open linked, or open legacy `claim_id IS NULL`),
        verifies ownership of both `canonical_claim_id` and `governance.claim_id` before skipping
        the governance write so a foreign `claim_id` fails closed with
        `SessionOwnershipMismatchError`.
        """
        if governance is None:
            return
        if slot_decision is not None and not slot_decision.should_insert:
            existing_canonical_claim = self._fetch_verified_claim_in_transaction(
                database_connection=database_connection,
                claim_id=canonical_claim_id,
                session_id=session_id,
                normalized_token=governance.tokenized_identity_hash,
            )
            if governance.claim_id != canonical_claim_id:
                self._fetch_verified_claim_in_transaction(
                    database_connection=database_connection,
                    claim_id=governance.claim_id,
                    session_id=session_id,
                    normalized_token=governance.tokenized_identity_hash,
                )
            if (
                slot_decision.existing_ticket_status in _CLOSED_TICKET_STATUSES
                or existing_canonical_claim is not None
            ):
                return
        effective_governance = self._reconcile_governance_with_ticket_slot(
            governance=governance,
            slot_decision=slot_decision,
            canonical_claim_id=canonical_claim_id,
        )
        self._write_governance_decision_in_transaction(
            database_connection=database_connection,
            session_id=session_id,
            governance=effective_governance,
        )

    def _persist_or_backfill_ticket_slot(
        self,
        *,
        database_connection: Connection,
        caseworker_ticket: CaseworkerTicketRow | None,
        slot_decision: _TicketSlotDecision | None,
        canonical_claim_id: str | None,
    ) -> bool:
        """Inserts a new ticket (signaling race rollback on conflict) or backfills NULL claim_id."""
        if (
            caseworker_ticket is not None
            and slot_decision is not None
            and slot_decision.should_insert
        ):
            was_inserted = self._insert_caseworker_ticket_if_absent_in_transaction(
                database_connection=database_connection,
                ticket_row=caseworker_ticket,
            )
            if not was_inserted:
                # Roll back any speculative governance write and retry against the committed ticket.
                raise _ConcurrentTicketSlotRaceError
            return True
        if (
            slot_decision is not None
            and slot_decision.needs_claim_id_backfill
            and canonical_claim_id is not None
        ):
            backfill_result = database_connection.execute(
                text(BACKFILL_CASEWORKER_TICKET_CLAIM_ID_BY_DIALECT[self.dialect]),
                {
                    "claim_id": canonical_claim_id,
                    "escalation_case_id": slot_decision.canonical_case_id,
                    "expected_blank_claim_id": slot_decision.expected_blank_claim_id,
                },
            )
            if backfill_result.rowcount == 0:
                # Ticket closed or was backfilled concurrently; roll back speculative claim & retry.
                raise _ConcurrentTicketSlotRaceError
        return False

    @staticmethod
    def _resolve_canonical_claim_id(
        governance: GovernanceDecisionWrite | None,
        slot_decision: _TicketSlotDecision | None,
    ) -> str | None:
        """Selects reused ticket claim_id when present, or None on closed NULL-claim replays."""
        if (
            slot_decision is not None
            and not slot_decision.should_insert
            and (
                slot_decision.existing_ticket_status in _CLOSED_TICKET_STATUSES
                or slot_decision.reusable_claim_id is not None
            )
        ):
            return slot_decision.reusable_claim_id
        return governance.claim_id if governance is not None else None

    @staticmethod
    def _reconcile_governance_with_ticket_slot(
        *,
        governance: GovernanceDecisionWrite,
        slot_decision: _TicketSlotDecision | None,
        canonical_claim_id: str | None,
    ) -> GovernanceDecisionWrite:
        """Aligns governance claim_id and escalation_case_id when creating a claim for a slot."""
        if slot_decision is None:
            return governance
        existing_metadata = governance.governance_metadata or {}
        case_changed = slot_decision.canonical_case_id != existing_metadata.get(
            "escalation_case_id"
        )
        claim_changed = canonical_claim_id is not None and canonical_claim_id != governance.claim_id
        if not case_changed and not claim_changed:
            return governance
        synced_metadata = dict(existing_metadata)
        synced_metadata["escalation_case_id"] = slot_decision.canonical_case_id
        return replace(
            governance,
            claim_id=canonical_claim_id or governance.claim_id,
            governance_metadata=synced_metadata,
        )

    def _upsert_session_telemetry_in_transaction(
        self,
        *,
        database_connection: Connection,
        telemetry: SessionTelemetryWrite,
    ) -> None:
        """Upserts session telemetry while rejecting cross-citizen session hijacking atomically.

        Precondition:
            `telemetry` has been normalized via `record_session_telemetry` or
            `_validate_and_normalize_atomic_turn` (validated lowercase 64-char
            `tokenized_phone_hash`).
        """
        normalized_phone_hash = telemetry.tokenized_phone_hash
        self._assert_session_owner_in_transaction(
            database_connection=database_connection,
            session_id=telemetry.session_id,
            normalized_token=normalized_phone_hash,
        )

        effective_created_at = telemetry.created_at or datetime.now(UTC).isoformat()
        upsert_result = database_connection.execute(
            text(SESSION_TELEMETRY_UPSERT_BY_DIALECT[self.dialect]),
            {
                "session_id": telemetry.session_id,
                "tokenized_phone_hash": normalized_phone_hash,
                "ingress_channel": telemetry.ingress_channel,
                "session_status": telemetry.session_status,
                "created_at": effective_created_at,
                "completed_at": telemetry.completed_at,
            },
        )
        # Guard against concurrent first-insert hijack races where another citizen committed first.
        if upsert_result.rowcount == 0:
            raise SessionOwnershipMismatchError(
                f"Session '{telemetry.session_id}' is already bound to a different citizen."
            )

    def _insert_extraction_attempt_in_transaction(
        self,
        *,
        database_connection: Connection,
        session_id: str,
        extraction: ExtractionAttemptWrite,
        explicit_attempt_id: int | None,
    ) -> int:
        """Allocates or validates attempt_id, supersedes STAGED turns, and appends immutably."""
        if explicit_attempt_id is None:
            next_attempt = database_connection.execute(
                text(FETCH_NEXT_ATTEMPT_COUNT_SQL),
                {"session_id": session_id},
            ).scalar()
            allocated_attempt_id = int(next_attempt) if next_attempt is not None else 1
        else:
            allocated_attempt_id = explicit_attempt_id

        effective_created_at = extraction.created_at or datetime.now(UTC).isoformat()
        database_connection.execute(
            text(SUPERSEDE_SESSION_EXTRACTION_DETAILS_SQL),
            {"session_id": session_id, "attempt_id": allocated_attempt_id},
        )
        database_connection.execute(
            text(EXTRACTION_INSERT_BY_DIALECT[self.dialect]),
            {
                "payload_id": extraction.payload_id,
                "session_id": session_id,
                "attempt_id": allocated_attempt_id,
                "raw_unstructured_text": extraction.raw_unstructured_text,
                "extraction_confidence": extraction.extraction_confidence,
                "extracted_district": extraction.extracted_district,
                "extracted_crop_type": extraction.extracted_crop_type,
                "extracted_survey_number": extraction.extracted_survey_number,
                "processing_state": extraction.processing_state,
                "created_at": effective_created_at,
            },
        )
        return allocated_attempt_id

    def _write_governance_decision_in_transaction(
        self,
        *,
        database_connection: Connection,
        session_id: str,
        governance: GovernanceDecisionWrite,
    ) -> None:
        """Executes governance ledger write with promoted canonical season, parcel, and TXN.

        Precondition:
            `governance` has been normalized via `record_governance_decision` or
            `_validate_and_normalize_atomic_turn` (trimmed non-empty `claim_id` and validated
            lowercase 64-char `tokenized_identity_hash`).
        """
        self._assert_session_owner_in_transaction(
            database_connection=database_connection,
            session_id=session_id,
            normalized_token=governance.tokenized_identity_hash,
        )
        effective_evaluated_at = governance.evaluated_at or datetime.now(UTC).isoformat()
        metadata_payload: dict[str, object] = dict(governance.governance_metadata or {})
        resolved_season = self._resolve_write_season(
            explicit_season=governance.active_season,
            metadata_payload=metadata_payload,
        )
        # Chesterton's Fence: Read the persisted active_season before executing the upsert to
        # match ON CONFLICT(claim_id) DO UPDATE's COALESCE(existing, excluded) preservation.
        # This lookup cannot be deferred into `except IntegrityError` because PostgreSQL marks
        # the transaction aborted (25P02) after a constraint failure; it is gated on APPROVED
        # because only APPROVED writes can violate the partial uq_approved_* unique indexes.
        effective_error_season = resolved_season
        if governance.application_status.strip().upper() == ApplicationStatus.APPROVED:
            existing_claim = self._fetch_verified_claim_in_transaction(
                database_connection=database_connection,
                claim_id=governance.claim_id,
                session_id=session_id,
                normalized_token=governance.tokenized_identity_hash,
            )
            persisted_season = (
                clean_optional_text(existing_claim.get("active_season"))
                if existing_claim is not None
                else None
            )
            if persisted_season is not None:
                effective_error_season = persisted_season.upper()
        metadata_payload["active_season"] = resolved_season
        canonical_district = self._canonicalize_district_value(
            metadata_payload.get("verified_district")
        )
        canonical_survey = self._canonicalize_survey_value(
            metadata_payload.get("verified_survey_number")
        )
        resolved_txn_id = clean_optional_text(metadata_payload.get("disbursement_txn_id"))
        try:
            upsert_result = database_connection.execute(
                text(GOVERNANCE_UPSERT_BY_DIALECT[self.dialect]),
                {
                    "claim_id": governance.claim_id,
                    "session_id": session_id,
                    "payload_id": governance.payload_id,
                    "tokenized_identity_hash": governance.tokenized_identity_hash,
                    "active_season": resolved_season,
                    "canonical_district": canonical_district,
                    "canonical_survey_number": canonical_survey,
                    "disbursement_txn_id": resolved_txn_id,
                    "application_status": governance.application_status,
                    "claimant_eligibility_status": governance.claimant_eligibility_status,
                    "governance_action": governance.governance_action,
                    "evaluated_at": effective_evaluated_at,
                    "disbursement_status": governance.disbursement_status,
                    "governance_metadata": json.dumps(metadata_payload),
                },
            )
        except IntegrityError as integrity_error:
            # Partial UNIQUE index violations need no post-rollback DB inspection (unlike FK
            # checks); translating here uses the reconciled claim_id and engine.begin() rolls back.
            self._raise_if_duplicate_approved_claim(
                integrity_error,
                claim_id=governance.claim_id,
                resolved_season=effective_error_season,
            )
            raise
        # Fail closed if WHERE NOT EXISTS or ON CONFLICT blocked a cross-citizen/session write.
        if upsert_result.rowcount == 0:
            self._assert_session_owner_in_transaction(
                database_connection=database_connection,
                session_id=session_id,
                normalized_token=governance.tokenized_identity_hash,
            )
            raise SessionOwnershipMismatchError(
                f"Governance claim '{governance.claim_id}' belongs to a different citizen or "
                "session."
            )

    @staticmethod
    def _extract_expected_blank_claim_id(raw_claim_id: object) -> str | None:
        """Returns raw non-None claim_id when Python treats it as blank whitespace, else None."""
        if raw_claim_id is None or clean_optional_text(raw_claim_id) is not None:
            return None
        return str(raw_claim_id)

    @classmethod
    def _select_ticket_slot_decision(
        cls,
        *,
        ticket_row: CaseworkerTicketRow,
        same_ticket: _LedgerRowMapping | None,
        open_ticket: _LedgerRowMapping | None,
    ) -> _TicketSlotDecision:
        """Single source of truth for ticket replay preservation & open-slot reuse decisions.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row` (lowercase 64-char
            `tokenized_citizen_id` and trimmed/nullable `claim_id`), and any non-None
            `same_ticket` or `open_ticket` has already passed ownership verification via
            `_verify_persisted_ticket_owner_in_transaction`.
        """
        existing_ticket = same_ticket if same_ticket is not None else open_ticket
        if existing_ticket is not None:
            existing_status = ApplicationStatus(str(existing_ticket["case_status"]).strip().upper())
            raw_claim_id = existing_ticket.get("claim_id")
            stored_claim_id = clean_optional_text(raw_claim_id)
            needs_claim_id_backfill = (
                stored_claim_id is None and existing_status in _OPEN_TICKET_STATUSES
            )
            return _TicketSlotDecision(
                should_insert=False,
                canonical_case_id=str(existing_ticket["escalation_case_id"]),
                reusable_claim_id=stored_claim_id,
                existing_ticket_status=existing_status,
                needs_claim_id_backfill=needs_claim_id_backfill,
                expected_blank_claim_id=(
                    cls._extract_expected_blank_claim_id(raw_claim_id)
                    if needs_claim_id_backfill
                    else None
                ),
            )

        return _TicketSlotDecision(
            should_insert=True,
            canonical_case_id=ticket_row.escalation_case_id,
            reusable_claim_id=ticket_row.claim_id,
        )

    @staticmethod
    def _assert_session_owner_in_transaction(
        *,
        database_connection: Connection,
        session_id: str,
        normalized_token: str,
    ) -> None:
        """Verifies session_id ownership across both session_telemetry_log and legacy tickets.

        Precondition:
            `normalized_token` is a pre-validated, lowercase 64-char HMAC token.
        """
        session_owner = database_connection.execute(
            text(FETCH_SESSION_OWNER_SQL),
            {"session_id": session_id},
        ).scalar()
        if session_owner is not None and str(session_owner).strip().lower() != normalized_token:
            raise SessionOwnershipMismatchError(
                f"Session '{session_id}' is already bound to a different citizen."
            )

        existing_session_owners = database_connection.execute(
            text(FETCH_CASEWORKER_SESSION_OWNERS_SQL),
            {"session_id": session_id},
        ).scalars()
        for existing_owner in existing_session_owners:
            if (
                existing_owner is not None
                and str(existing_owner).strip().lower() != normalized_token
            ):
                raise SessionOwnershipMismatchError(
                    f"Session '{session_id}' is already bound to a different citizen."
                )

    @classmethod
    def _fetch_verified_claim_in_transaction(
        cls,
        *,
        database_connection: Connection,
        claim_id: str | None,
        session_id: str,
        normalized_token: str,
    ) -> _LedgerRowMapping | None:
        """Returns the existing claim row if owned by (session_id, normalized_token), else None.

        Precondition:
            `normalized_token` is a pre-validated, lowercase 64-char HMAC token.

        Raises:
            SessionOwnershipMismatchError: If `claim_id` already exists in
                `application_governance_ledger` under a different citizen or session.
        """
        cleaned_claim_id = clean_optional_text(claim_id)
        if cleaned_claim_id is None:
            return None
        existing_claim = (
            database_connection.execute(
                text(FETCH_CLAIM_BY_ID_SQL),
                {"claim_id": cleaned_claim_id},
            )
            .mappings()
            .first()
        )
        if existing_claim is None:
            return None
        if (
            cls._match_claim_owner(
                existing_claim,
                session_id=session_id,
                normalized_token=normalized_token,
            )
            is None
        ):
            raise SessionOwnershipMismatchError(
                f"Governance claim '{cleaned_claim_id}' belongs to a different citizen or session."
            )
        return existing_claim

    @classmethod
    def _verify_persisted_ticket_owner_in_transaction(
        cls,
        *,
        database_connection: Connection,
        persisted_ticket: _LedgerRowMapping,
        ticket_row: CaseworkerTicketRow,
    ) -> None:
        """Verifies citizen, session, and persisted claim_id ownership of a fetched ticket row.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row` (lowercase 64-char
            `tokenized_citizen_id` and trimmed/nullable `claim_id`).

        Raises:
            SessionOwnershipMismatchError: If `persisted_ticket` belongs to a different citizen,
                or if its persisted `claim_id` exists in `application_governance_ledger` under
                another citizen or session.
            ValueError: If `persisted_ticket` belongs to a different `session_id` of the same
                citizen.
        """
        persisted_case_id = str(persisted_ticket["escalation_case_id"])
        stored_citizen = str(persisted_ticket["tokenized_citizen_id"]).strip().lower()
        if stored_citizen != ticket_row.tokenized_citizen_id:
            raise SessionOwnershipMismatchError(
                f"Ticket '{persisted_case_id}' belongs to a different citizen."
            )
        if str(persisted_ticket["session_id"]) != ticket_row.session_id:
            raise ValueError(f"Ticket '{persisted_case_id}' belongs to a different session.")
        cls._fetch_verified_claim_in_transaction(
            database_connection=database_connection,
            claim_id=clean_optional_text(persisted_ticket.get("claim_id")),
            session_id=ticket_row.session_id,
            normalized_token=ticket_row.tokenized_citizen_id,
        )

    @classmethod
    def _fetch_verified_ticket_in_transaction(
        cls,
        *,
        database_connection: Connection,
        ticket_row: CaseworkerTicketRow,
    ) -> _LedgerRowMapping | None:
        """Verifies session, ticket, and claim ownership and returns any existing ticket row.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row` (lowercase 64-char
            `tokenized_citizen_id` and trimmed/nullable `claim_id`).

        Returns:
            Existing `caseworker_review_queue` row mapping for `ticket_row.escalation_case_id`
            when present and owned by the same citizen and session, else `None`.

        Raises:
            SessionOwnershipMismatchError: If `session_id` or `escalation_case_id` belongs to a
                different citizen, or if `ticket_row.claim_id` or the persisted ticket's `claim_id`
                exists in `application_governance_ledger` under another citizen or session.
            ValueError: If `escalation_case_id` belongs to a different session of the same citizen.
        """
        cls._assert_session_owner_in_transaction(
            database_connection=database_connection,
            session_id=ticket_row.session_id,
            normalized_token=ticket_row.tokenized_citizen_id,
        )
        cls._fetch_verified_claim_in_transaction(
            database_connection=database_connection,
            claim_id=ticket_row.claim_id,
            session_id=ticket_row.session_id,
            normalized_token=ticket_row.tokenized_citizen_id,
        )

        same_ticket = (
            database_connection.execute(
                text(FETCH_CASEWORKER_TICKET_SQL),
                {"escalation_case_id": ticket_row.escalation_case_id},
            )
            .mappings()
            .first()
        )
        if same_ticket is not None:
            cls._verify_persisted_ticket_owner_in_transaction(
                database_connection=database_connection,
                persisted_ticket=same_ticket,
                ticket_row=ticket_row,
            )
        return same_ticket

    @classmethod
    def _resolve_caseworker_ticket_slot_in_transaction(
        cls,
        *,
        database_connection: Connection,
        ticket_row: CaseworkerTicketRow,
    ) -> _TicketSlotDecision:
        """Determines whether to insert ticket_row or reuse an existing open/reviewed ticket.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row` (lowercase 64-char
            `tokenized_citizen_id` and trimmed/nullable `claim_id`).
        """
        same_ticket = cls._fetch_verified_ticket_in_transaction(
            database_connection=database_connection,
            ticket_row=ticket_row,
        )
        open_ticket = (
            None
            if same_ticket is not None
            else (
                database_connection.execute(
                    text(FETCH_OPEN_CASEWORKER_TICKET_FOR_SESSION_SQL),
                    {"session_id": ticket_row.session_id},
                )
                .mappings()
                .first()
            )
        )
        if open_ticket is not None:
            # Re-verify citizen, session, and persisted claim_id ownership because open_ticket is
            # fetched in a separate statement and could reflect a concurrent READ COMMITTED write.
            cls._verify_persisted_ticket_owner_in_transaction(
                database_connection=database_connection,
                persisted_ticket=open_ticket,
                ticket_row=ticket_row,
            )
        slot_decision = cls._select_ticket_slot_decision(
            ticket_row=ticket_row,
            same_ticket=same_ticket,
            open_ticket=open_ticket,
        )
        if slot_decision.should_insert or slot_decision.reusable_claim_id is not None:
            return slot_decision
        # Preserve 1:1 parity for legacy tickets upgraded before claim_id became populated so
        # replays or second escalations bind to the deterministic claim-{session_id} row.
        legacy_claim_id = build_legacy_claim_id(ticket_row.session_id)
        legacy_claim = (
            database_connection.execute(
                text(FETCH_CLAIM_BY_ID_SQL),
                {"claim_id": legacy_claim_id},
            )
            .mappings()
            .first()
        )
        if (
            cls._match_claim_owner(
                legacy_claim,
                session_id=ticket_row.session_id,
                normalized_token=ticket_row.tokenized_citizen_id,
            )
            is not None
        ):
            return replace(slot_decision, reusable_claim_id=legacy_claim_id)
        return slot_decision

    @staticmethod
    def _build_caseworker_ticket_bind_parameters(
        ticket_row: CaseworkerTicketRow,
    ) -> dict[str, object]:
        """Builds parameterized SQL bind dictionary for caseworker_review_queue writes.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row` (lowercase 64-char
            `tokenized_citizen_id` and trimmed/nullable `claim_id`).
        """
        return {
            "escalation_case_id": ticket_row.escalation_case_id,
            "claim_id": ticket_row.claim_id,
            "session_id": ticket_row.session_id,
            "payload_id": ticket_row.payload_id,
            "tokenized_citizen_id": ticket_row.tokenized_citizen_id,
            "case_status": ticket_row.case_status,
            "case_payload_json": ticket_row.case_payload_json,
            "review_audit_json": ticket_row.review_audit_json,
            "staged_at": ticket_row.staged_at,
            "updated_at": ticket_row.updated_at or datetime.now(UTC).isoformat(),
        }

    def _insert_caseworker_ticket_if_absent_in_transaction(
        self,
        *,
        database_connection: Connection,
        ticket_row: CaseworkerTicketRow,
    ) -> bool:
        """Inserts a ticket via DO NOTHING; re-verifies ownership or raises race rollback signal.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row`.

        Returns True when inserted, False when a verified same-citizen/same-session row already
        exists. Raises `SessionOwnershipMismatchError` or `ValueError` on foreign ownership, or
        `_ConcurrentTicketSlotRaceError` when a conflicting row is invisible to the active snapshot.
        """
        self._fetch_verified_ticket_in_transaction(
            database_connection=database_connection,
            ticket_row=ticket_row,
        )
        insert_result = database_connection.execute(
            text(CASEWORKER_TICKET_INSERT_IF_ABSENT_BY_DIALECT[self.dialect]),
            self._build_caseworker_ticket_bind_parameters(ticket_row),
        )
        if insert_result.rowcount == 0:
            conflicting_ticket = self._fetch_verified_ticket_in_transaction(
                database_connection=database_connection,
                ticket_row=ticket_row,
            )
            if conflicting_ticket is None:
                # Under PostgreSQL REPEATABLE READ/SERIALIZABLE snapshots, a concurrently
                # committed conflicting row is invisible to SELECT; roll back and retry.
                raise _ConcurrentTicketSlotRaceError
            return False
        return True

    def _upsert_caseworker_ticket_in_transaction(
        self,
        *,
        database_connection: Connection,
        ticket_row: CaseworkerTicketRow,
    ) -> None:
        """Executes the dialect-appropriate caseworker_review_queue upsert on an open connection.

        Precondition:
            `ticket_row` has been normalized via `_normalize_ticket_row`.
        """
        existing_ticket = self._fetch_verified_ticket_in_transaction(
            database_connection=database_connection,
            ticket_row=ticket_row,
        )
        raw_existing_claim_id = existing_ticket.get("claim_id") if existing_ticket else None
        expected_raw_existing_claim_id = (
            str(raw_existing_claim_id) if raw_existing_claim_id is not None else None
        )
        expected_trimmed_existing_claim_id = clean_optional_text(raw_existing_claim_id)
        bind_parameters = self._build_caseworker_ticket_bind_parameters(ticket_row)
        bind_parameters["expected_raw_existing_claim_id"] = expected_raw_existing_claim_id
        bind_parameters["expected_trimmed_existing_claim_id"] = expected_trimmed_existing_claim_id
        upsert_result = database_connection.execute(
            text(CASEWORKER_TICKET_UPSERT_BY_DIALECT[self.dialect]),
            bind_parameters,
        )
        # Guard against concurrent TOCTOU races where another citizen/session committed first.
        if upsert_result.rowcount == 0:
            self._fetch_verified_ticket_in_transaction(
                database_connection=database_connection,
                ticket_row=ticket_row,
            )
            raise SessionOwnershipMismatchError(
                f"Ticket '{ticket_row.escalation_case_id}' belongs to a different citizen or "
                "session."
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
        max_column_length = _MAX_PROMOTED_COLUMN_LENGTH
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
                f"OR length(canonical_district) <= {max_column_length})",
            ),
            (
                "application_governance_ledger",
                "canonical_survey_number",
                "TEXT CHECK (canonical_survey_number IS NULL "
                f"OR length(canonical_survey_number) <= {max_column_length})",
            ),
            (
                "application_governance_ledger",
                "disbursement_txn_id",
                "TEXT CHECK (disbursement_txn_id IS NULL "
                f"OR length(disbursement_txn_id) <= {max_column_length})",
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
                f"TEXT CHECK (claim_id IS NULL OR length(claim_id) <= {max_column_length})",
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
        cls._normalize_sqlite_legacy_rows(database_connection)

    @staticmethod
    def _normalize_sqlite_legacy_rows(database_connection: Connection) -> None:
        """Normalizes legacy mixed-case HMAC tokens and blank or padded ticket claim_id values."""
        for statement in NORMALIZE_LEGACY_HMAC_TOKEN_STATEMENTS:
            database_connection.execute(text(statement))
        database_connection.execute(text(SQLITE_NORMALIZE_LEGACY_TICKET_CLAIM_ID_SQL))

    @classmethod
    def _backfill_sqlite_promoted_columns(
        cls,
        database_connection: Connection,
        *,
        backfill_default_season: bool,
    ) -> None:
        """Backfills promoted season, parcel, and TXN columns from legacy JSON metadata.

        Only backfills `active_season` from `'KHARIF-2026'` when `active_season` was newly added
        during migration; steady-state startups scan only rows with NULL promoted columns or
        un-normalized Devanagari digits, mapped `LAND-REC-*` keys, or mixed-case values in
        `canonical_survey_number`.
        """
        select_clause = (
            "SELECT claim_id, active_season, canonical_district, "
            "canonical_survey_number, disbursement_txn_id, governance_metadata "
            "FROM application_governance_ledger"
        )
        if not backfill_default_season:
            whitespace_sql = "' ' || char(9) || char(10) || char(13)"
            select_clause += (
                " WHERE canonical_district IS NULL"
                " OR canonical_survey_number IS NULL"
                " OR disbursement_txn_id IS NULL"
                " OR canonical_survey_number GLOB '*[०-९]*'"
                f" OR TRIM(canonical_survey_number, {whitespace_sql}) = ''"
                f" OR UPPER(TRIM(canonical_survey_number, {whitespace_sql})) IN"
                f" ({_LEGACY_LAND_KEY_SQL_LIST})"
                " OR canonical_survey_number <> UPPER(TRIM(canonical_survey_number,"
                f" {whitespace_sql}))"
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
        row_mapping: _LedgerRowMapping,
        *,
        backfill_default_season: bool,
    ) -> dict[str, object] | None:
        """Computes backfilled promoted column values for one legacy row, or None if unchanged."""
        metadata_dict = cls._parse_metadata_dictionary(row_mapping["governance_metadata"])
        current_season = (clean_optional_text(row_mapping["active_season"]) or "").upper()
        next_season = current_season
        if backfill_default_season and current_season == _LEGACY_DEFAULT_SEASON:
            metadata_season = clean_optional_text(metadata_dict.get("active_season"))
            if (
                metadata_season is not None
                and _MIN_SEASON_LENGTH <= len(metadata_season) <= _MAX_SEASON_LENGTH
            ):
                next_season = metadata_season.upper()

        current_district = row_mapping["canonical_district"]
        next_district = (
            current_district
            if clean_optional_text(current_district) is not None
            else cls._bounded_promoted_value(
                cls._canonicalize_district_value(metadata_dict.get("verified_district"))
            )
        )
        current_survey = row_mapping["canonical_survey_number"]
        next_survey = (
            cls._bounded_promoted_value(cls._canonicalize_survey_value(current_survey))
            if clean_optional_text(current_survey) is not None
            else cls._bounded_promoted_value(
                cls._canonicalize_survey_value(metadata_dict.get("verified_survey_number"))
            )
        )
        current_txn_id = row_mapping["disbursement_txn_id"]
        next_txn_id = (
            current_txn_id
            if clean_optional_text(current_txn_id) is not None
            else cls._bounded_promoted_value(
                clean_optional_text(metadata_dict.get("disbursement_txn_id"))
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

    def _fetch_latest_session_claim(
        self,
        *,
        session_id: str,
        normalized_token: str,
    ) -> dict[str, object] | None:
        """Fetches the highest-priority governance claim strictly within one citizen session."""
        with self.database_engine.connect() as database_connection:
            first_row = (
                database_connection.execute(
                    text(FETCH_LATEST_SESSION_CLAIM_SQL),
                    {
                        "session_id": session_id,
                        "tokenized_identity_hash": normalized_token,
                    },
                )
                .mappings()
                .first()
            )
            if first_row is None:
                return None
            return self._hydrate_claim_record(first_row)

    @classmethod
    def _hydrate_claim_record(cls, row_mapping: _LedgerRowMapping) -> dict[str, object]:
        """Normalizes a governance ledger row and parses its governance_metadata JSON dict."""
        claim_record = cls._normalize_row_values(row_mapping)
        claim_record["governance_metadata"] = cls._parse_metadata_dictionary(
            row_mapping["governance_metadata"]
        )
        return claim_record

    @staticmethod
    def _match_claim_owner(
        claim_record: _ClaimMappingType | None,
        *,
        session_id: str,
        normalized_token: str,
    ) -> _ClaimMappingType | None:
        """Returns claim_record only when both persisted citizen token and session_id match."""
        if claim_record is None:
            return None
        stored_owner = clean_optional_text(claim_record.get("tokenized_identity_hash"))
        stored_session = clean_optional_text(claim_record.get("session_id"))
        if (
            stored_owner is None
            or stored_owner.lower() != normalized_token
            or stored_session != session_id
        ):
            return None
        return claim_record

    @staticmethod
    def _bounded_promoted_value(candidate: str | None) -> str | None:
        """Returns candidate if within promoted column VARCHAR(128) ceiling, else None."""
        if candidate is None or len(candidate) > _MAX_PROMOTED_COLUMN_LENGTH:
            return None
        return candidate

    @staticmethod
    def _normalize_row_values(row_mapping: _LedgerRowMapping) -> dict[str, object]:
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
        target_status: DisbursementStatus,
    ) -> bool:
        """Enforces monotonic forward-only disbursement state transitions."""
        if current_status is None:
            return True
        normalized_current = current_status.strip().upper()
        if normalized_current == target_status:
            return True
        if normalized_current in _TERMINAL_DISBURSEMENT_STATUSES:
            return False
        return not (
            normalized_current == DisbursementStatus.INITIATED
            and target_status == DisbursementStatus.PENDING
        )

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
        elif application_status == ApplicationStatus.REJECTED:
            gate3_state = "FAILED"
        elif application_status == ApplicationStatus.UNDER_REVIEW:
            gate3_state = "ACTIVE"
        else:
            gate3_state = "DONE"

        if application_status == ApplicationStatus.UNDER_REVIEW:
            hitl_state = "ACTIVE"
        elif governance_action in {GovernanceAction.MANUAL_APPROVE, GovernanceAction.MANUAL_REJECT}:
            hitl_state = "DONE"
        else:
            hitl_state = "SKIPPED"

        if disbursement_status == DisbursementStatus.SUCCESS:
            payment_state = "DONE"
        elif disbursement_status in _RETRYABLE_DISBURSEMENT_STATUSES:
            payment_state = "FAILED"
        elif disbursement_status in {DisbursementStatus.PENDING, DisbursementStatus.INITIATED}:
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
