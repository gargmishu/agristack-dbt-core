-- ==============================================================================
-- Runtime SQLite 3 Schema for Local & Pilot Execution
-- Canonical PostgreSQL Parity: src/services/persistence/schema/postgres_schema.sql
-- ==============================================================================

-- ==============================================================================
-- 1. TABLE DEFINITIONS & ZERO-TRUST / TERMINAL GOVERNANCE CONSTRAINTS
-- ==============================================================================

CREATE TABLE IF NOT EXISTS session_telemetry_log (
    session_id TEXT PRIMARY KEY,
    tokenized_phone_hash TEXT NOT NULL CHECK (length(tokenized_phone_hash) = 64),
    ingress_channel TEXT NOT NULL
        CHECK (ingress_channel IN ('WHATSAPP', 'IVR_VOICE', 'USSD', 'SMS')),
    session_status TEXT NOT NULL
        CHECK (session_status IN ('ACTIVE', 'PENDING', 'COMPLETED', 'ABANDONED', 'TIMEOUT')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    -- Chesterton's Fence: Required as the composite FK target for cross-citizen session-owner
    -- enforcement on application_governance_ledger and caseworker_review_queue.
    UNIQUE (session_id, tokenized_phone_hash)
);

CREATE TABLE IF NOT EXISTS session_extraction_details (
    payload_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES session_telemetry_log(session_id) ON DELETE CASCADE,
    attempt_id INTEGER NOT NULL CHECK (attempt_id > 0),
    raw_unstructured_text TEXT NOT NULL,
    extraction_confidence REAL NOT NULL
        CHECK (extraction_confidence >= 0.0 AND extraction_confidence <= 1.0),
    extracted_district TEXT,
    extracted_crop_type TEXT,
    extracted_survey_number TEXT,
    processing_state TEXT NOT NULL
        CHECK (processing_state IN ('STAGED', 'SUPERSEDED', 'COMMITTED')),
    created_at TEXT NOT NULL,
    UNIQUE (session_id, attempt_id)
);

CREATE TABLE IF NOT EXISTS application_governance_ledger (
    claim_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES session_telemetry_log(session_id),
    payload_id TEXT NOT NULL REFERENCES session_extraction_details(payload_id),
    tokenized_identity_hash TEXT NOT NULL CHECK (length(tokenized_identity_hash) = 64),
    active_season TEXT NOT NULL DEFAULT 'KHARIF-2026'
        CHECK (length(trim(active_season)) >= 4 AND length(active_season) <= 64),
    canonical_district TEXT
        CHECK (canonical_district IS NULL OR length(canonical_district) <= 128),
    canonical_survey_number TEXT
        CHECK (canonical_survey_number IS NULL OR length(canonical_survey_number) <= 128),
    disbursement_txn_id TEXT
        CHECK (disbursement_txn_id IS NULL OR length(disbursement_txn_id) <= 128),
    application_status TEXT NOT NULL CHECK (
        application_status IN (
            'DRAFT',
            'SUBMITTED',
            'UNDER_REVIEW',
            'INFO_REQUESTED',
            'APPROVED',
            'REJECTED',
            'APPEALED'
        )
    ),
    claimant_eligibility_status TEXT NOT NULL CHECK (
        claimant_eligibility_status IN (
            'PENDING_VERIFICATION',
            'ELIGIBLE',
            'INELIGIBLE',
            'REQUIRES_REVIEW'
        )
    ),
    governance_action TEXT NOT NULL CHECK (
        governance_action IN (
            'AUTOMATED_PAYOUT',
            'AUTO_APPROVE',
            'AUTO_REJECT',
            'HUMAN_REVIEW',
            'ROUTE_FOR_MANUAL_REVIEW',
            'REQUEST_MORE_INFO',
            'MANUAL_APPROVE',
            'MANUAL_REJECT'
        )
    ),
    evaluated_at TEXT NOT NULL,
    disbursement_status TEXT CHECK (
        disbursement_status IS NULL
        OR disbursement_status IN ('PENDING', 'INITIATED', 'SUCCESS', 'FAILED', 'RETURNED')
    ),
    governance_metadata TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(governance_metadata)),
    CHECK (
        json_type(governance_metadata, '$.approval_amount') IS NULL
        OR json_type(governance_metadata, '$.approval_amount') IN ('integer', 'real')
    ),
    CHECK (
        json_type(governance_metadata, '$.rejection_reason') IS NULL
        OR json_type(governance_metadata, '$.rejection_reason') = 'text'
    ),
    CHECK (
        governance_action NOT IN ('AUTO_APPROVE', 'AUTOMATED_PAYOUT', 'MANUAL_APPROVE')
        OR json_extract(governance_metadata, '$.approval_amount') IS NOT NULL
    ),
    CHECK (
        governance_action NOT IN ('AUTO_REJECT', 'MANUAL_REJECT')
        OR json_extract(governance_metadata, '$.rejection_reason') IS NOT NULL
    ),
    CHECK (
        json_extract(governance_metadata, '$.crop_verification_source') IS NULL
        OR json_extract(governance_metadata, '$.crop_verification_source') IN (
            'AGRISTACK_DCS',
            'AGRISTACK_DCS_WINDS'
        )
    ),
    -- Chesterton's Fence: Enforces cross-citizen session-owner binding at the schema layer;
    -- ON UPDATE CASCADE keeps legacy mixed-case HMAC lowercase normalization non-breaking without
    -- firing trg_audit_governance_ledger_update (which does not watch tokenized_identity_hash).
    FOREIGN KEY (session_id, tokenized_identity_hash)
        REFERENCES session_telemetry_log(session_id, tokenized_phone_hash)
        ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS application_governance_ledger_history (
    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL
        REFERENCES application_governance_ledger(claim_id) ON DELETE RESTRICT,
    previous_application_status TEXT,
    new_application_status TEXT NOT NULL,
    previous_disbursement_status TEXT,
    new_disbursement_status TEXT,
    metadata_changed INTEGER NOT NULL DEFAULT 0 CHECK (metadata_changed IN (0, 1)),
    governance_action TEXT NOT NULL,
    actor_id TEXT NOT NULL
        CHECK (length(trim(actor_id)) > 0 AND length(actor_id) <= 128),
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS caseworker_review_queue (
    escalation_case_id TEXT PRIMARY KEY,
    claim_id TEXT CHECK (claim_id IS NULL OR length(claim_id) <= 128),
    -- SQLite ALTER TABLE cannot add foreign keys to existing databases in place; upgraded files
    -- preserve referential integrity via FK-ordered atomic writes while fresh DBs enforce it here.
    session_id TEXT NOT NULL REFERENCES session_telemetry_log(session_id),
    payload_id TEXT NOT NULL,
    tokenized_citizen_id TEXT NOT NULL CHECK (length(tokenized_citizen_id) = 64),
    case_status TEXT NOT NULL
        CHECK (case_status IN ('UNDER_REVIEW', 'INFO_REQUESTED', 'APPROVED', 'REJECTED')),
    case_payload_json TEXT NOT NULL CHECK (json_valid(case_payload_json)),
    review_audit_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(review_audit_json)),
    staged_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    -- Chesterton's Fence: Enforces cross-citizen session-owner binding at the schema layer;
    -- ON UPDATE CASCADE keeps legacy mixed-case HMAC lowercase normalization non-breaking.
    FOREIGN KEY (session_id, tokenized_citizen_id)
        REFERENCES session_telemetry_log(session_id, tokenized_phone_hash)
        ON UPDATE CASCADE
);

-- ==============================================================================
-- 2. INDEXES (Operational, Analytical & Partial Anti-Double-Dipping Indexes)
-- ==============================================================================

CREATE INDEX IF NOT EXISTS idx_active_session_resume
    ON session_telemetry_log (tokenized_phone_hash, created_at DESC)
    WHERE session_status = 'ACTIVE';

CREATE INDEX IF NOT EXISTS idx_session_extraction_session_attempt
    ON session_extraction_details (session_id, attempt_id DESC);

CREATE INDEX IF NOT EXISTS idx_application_governance_session
    ON application_governance_ledger (session_id, evaluated_at DESC);

CREATE INDEX IF NOT EXISTS idx_governance_identity_lookup
    ON application_governance_ledger (tokenized_identity_hash, evaluated_at DESC);

CREATE INDEX IF NOT EXISTS idx_governance_application_status
    ON application_governance_ledger (application_status);

CREATE INDEX IF NOT EXISTS idx_governance_history_claim_time
    ON application_governance_ledger_history (claim_id, changed_at DESC);

CREATE INDEX IF NOT EXISTS idx_caseworker_queue_status_staged
    ON caseworker_review_queue (case_status, staged_at);

CREATE UNIQUE INDEX IF NOT EXISTS uq_approved_citizen_season
    ON application_governance_ledger (tokenized_identity_hash, active_season)
    WHERE application_status = 'APPROVED'
      AND COALESCE(disbursement_status, 'PENDING') NOT IN ('FAILED', 'RETURNED');

CREATE UNIQUE INDEX IF NOT EXISTS uq_approved_parcel_season
    ON application_governance_ledger (canonical_district, canonical_survey_number, active_season)
    WHERE application_status = 'APPROVED'
      AND canonical_district IS NOT NULL
      AND canonical_survey_number IS NOT NULL
      AND COALESCE(disbursement_status, 'PENDING') NOT IN ('FAILED', 'RETURNED');

CREATE UNIQUE INDEX IF NOT EXISTS uq_disbursement_txn_id
    ON application_governance_ledger (disbursement_txn_id)
    WHERE disbursement_txn_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_open_caseworker_ticket_per_session
    ON caseworker_review_queue (session_id)
    WHERE case_status IN ('UNDER_REVIEW', 'INFO_REQUESTED');

-- ==============================================================================
-- 3. IMMUTABLE CAG AUDIT TRIGGERS
-- ==============================================================================

CREATE TRIGGER IF NOT EXISTS trg_audit_governance_ledger_insert
AFTER INSERT ON application_governance_ledger
BEGIN
    INSERT INTO application_governance_ledger_history (
        claim_id,
        previous_application_status,
        new_application_status,
        previous_disbursement_status,
        new_disbursement_status,
        metadata_changed,
        governance_action,
        actor_id,
        changed_at
    ) VALUES (
        NEW.claim_id,
        NULL,
        NEW.application_status,
        NULL,
        NEW.disbursement_status,
        0,
        NEW.governance_action,
        COALESCE(
            NULLIF(trim(CAST(json_extract(NEW.governance_metadata, '$.reviewer_id') AS TEXT)), ''),
            'SYSTEM:DEFAULT'
        ),
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_governance_ledger_update
AFTER UPDATE OF
    application_status,
    governance_action,
    disbursement_status,
    disbursement_txn_id,
    governance_metadata
ON application_governance_ledger
WHEN OLD.application_status IS NOT NEW.application_status
  OR OLD.governance_action IS NOT NEW.governance_action
  OR OLD.disbursement_status IS NOT NEW.disbursement_status
  OR OLD.disbursement_txn_id IS NOT NEW.disbursement_txn_id
  OR OLD.governance_metadata IS NOT NEW.governance_metadata
BEGIN
    INSERT INTO application_governance_ledger_history (
        claim_id,
        previous_application_status,
        new_application_status,
        previous_disbursement_status,
        new_disbursement_status,
        metadata_changed,
        governance_action,
        actor_id,
        changed_at
    ) VALUES (
        NEW.claim_id,
        OLD.application_status,
        NEW.application_status,
        OLD.disbursement_status,
        NEW.disbursement_status,
        -- Use IIF() rather than CASE ... END: schema_ddl_loader.py tracks trigger BEGIN/END
        -- nesting by counting END tokens and would split prematurely on a nested CASE END.
        IIF(OLD.governance_metadata IS NOT NEW.governance_metadata, 1, 0),
        NEW.governance_action,
        COALESCE(
            NULLIF(trim(CAST(json_extract(NEW.governance_metadata, '$.reviewer_id') AS TEXT)), ''),
            'SYSTEM:DEFAULT'
        ),
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_prevent_governance_history_update
BEFORE UPDATE ON application_governance_ledger_history
BEGIN
    SELECT RAISE(ABORT, 'Audit history table is append-only and cannot be updated.');
END;

CREATE TRIGGER IF NOT EXISTS trg_prevent_governance_history_delete
BEFORE DELETE ON application_governance_ledger_history
BEGIN
    SELECT RAISE(ABORT, 'Audit history table is append-only and cannot be deleted.');
END;

CREATE TRIGGER IF NOT EXISTS trg_prevent_governance_ledger_delete
BEFORE DELETE ON application_governance_ledger
BEGIN
    SELECT RAISE(ABORT, 'Governance ledger rows are immutable and cannot be deleted.');
END;

CREATE TRIGGER IF NOT EXISTS trg_prevent_approved_claim_downgrade
BEFORE UPDATE OF application_status, governance_action ON application_governance_ledger
WHEN OLD.application_status = 'APPROVED'
  AND (
      NEW.application_status <> 'APPROVED'
      OR NEW.governance_action NOT IN ('AUTO_APPROVE', 'AUTOMATED_PAYOUT', 'MANUAL_APPROVE')
  )
BEGIN
    SELECT RAISE(ABORT, 'Terminal APPROVED governance claims cannot be downgraded.');
END;

-- ==============================================================================
-- 4. DEDUPLICATION & ANALYTICAL VIEWS (24-Column PostgreSQL Parity)
-- ==============================================================================

CREATE VIEW IF NOT EXISTS staging_committed_extractions AS
SELECT *
FROM session_extraction_details
WHERE processing_state = 'COMMITTED';

CREATE VIEW IF NOT EXISTS staging_flattened_governance_ledger AS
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
    CAST(json_extract(governance_metadata, '$.approval_amount') AS REAL) AS approval_amount,
    json_extract(governance_metadata, '$.rejection_reason') AS rejection_reason,
    json_extract(governance_metadata, '$.reviewer_id') AS reviewer_id,
    json_extract(governance_metadata, '$.review_notes') AS review_notes,
    json_extract(governance_metadata, '$.fraud_flag_code') AS fraud_flag_code,
    COALESCE(
        disbursement_txn_id,
        json_extract(governance_metadata, '$.disbursement_txn_id')
    ) AS disbursement_txn_id,
    json_extract(governance_metadata, '$.crop_verification_source') AS crop_verification_source
FROM application_governance_ledger;

CREATE VIEW IF NOT EXISTS citizen_journey_funnel AS
WITH ranked_extractions AS (
    SELECT
        payload_id,
        session_id,
        attempt_id,
        extracted_district,
        extracted_crop_type,
        extracted_survey_number,
        extraction_confidence,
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
        approval_amount,
        rejection_reason,
        fraud_flag_code,
        disbursement_txn_id,
        crop_verification_source,
        ROW_NUMBER() OVER (
            PARTITION BY session_id
            ORDER BY
                CASE application_status
                    WHEN 'APPROVED' THEN 0
                    WHEN 'UNDER_REVIEW' THEN 1
                    WHEN 'INFO_REQUESTED' THEN 1
                    ELSE 2
                END ASC,
                evaluated_at DESC,
                claim_id DESC
        ) AS ledger_rank
    FROM staging_flattened_governance_ledger
),
deduplicated_ledger AS (
    SELECT *
    FROM ranked_ledger
    WHERE ledger_rank = 1
)
SELECT
    t.session_id,
    t.tokenized_phone_hash,
    t.ingress_channel,
    t.session_status,
    t.created_at AS session_started_at,
    t.completed_at AS session_completed_at,
    e.payload_id,
    e.attempt_id AS total_conversational_turns,
    e.extracted_district,
    e.extracted_crop_type,
    e.extracted_survey_number,
    e.extraction_confidence AS final_extraction_confidence,
    g.claim_id,
    g.tokenized_identity_hash,
    g.application_status,
    g.claimant_eligibility_status,
    g.governance_action,
    g.evaluated_at,
    g.disbursement_status,
    g.approval_amount,
    g.rejection_reason,
    g.fraud_flag_code,
    g.disbursement_txn_id,
    g.crop_verification_source
FROM session_telemetry_log AS t
LEFT JOIN deduplicated_extractions AS e
    ON t.session_id = e.session_id
LEFT JOIN deduplicated_ledger AS g
    ON t.session_id = g.session_id;
