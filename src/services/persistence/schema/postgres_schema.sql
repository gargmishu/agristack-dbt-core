-- ==============================================================================
-- Runtime PostgreSQL 16+ Idempotent Schema for Sovereign Staging & Production
-- Canonical Conceptual Spec: design-specs/step2-data-schemas/schema.sql
-- Runtime SQLite 3 Equivalent: src/services/persistence/schema/sqlite_schema.sql
-- ==============================================================================

-- ==============================================================================
-- 1. TABLE DEFINITIONS & ZERO-TRUST / TERMINAL GOVERNANCE CONSTRAINTS
-- ==============================================================================

CREATE TABLE IF NOT EXISTS session_telemetry_log (
    session_id TEXT PRIMARY KEY,
    tokenized_phone_hash VARCHAR(64) NOT NULL CHECK (length(tokenized_phone_hash) = 64),
    ingress_channel TEXT NOT NULL
        CHECK (ingress_channel IN ('WHATSAPP', 'IVR_VOICE', 'USSD', 'SMS')),
    session_status TEXT NOT NULL
        CHECK (session_status IN ('ACTIVE', 'PENDING', 'COMPLETED', 'ABANDONED', 'TIMEOUT')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS session_extraction_details (
    payload_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES session_telemetry_log(session_id) ON DELETE CASCADE,
    attempt_id INTEGER NOT NULL CHECK (attempt_id > 0),
    raw_unstructured_text TEXT NOT NULL,
    extraction_confidence DOUBLE PRECISION NOT NULL
        CHECK (extraction_confidence >= 0.0 AND extraction_confidence <= 1.0),
    extracted_district TEXT,
    extracted_crop_type TEXT,
    extracted_survey_number TEXT,
    processing_state TEXT NOT NULL
        CHECK (processing_state IN ('STAGED', 'SUPERSEDED', 'COMMITTED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_session_attempt UNIQUE (session_id, attempt_id)
);

ALTER TABLE session_extraction_details
    ADD COLUMN IF NOT EXISTS extracted_survey_number TEXT;

CREATE TABLE IF NOT EXISTS application_governance_ledger (
    claim_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES session_telemetry_log(session_id),
    payload_id TEXT NOT NULL REFERENCES session_extraction_details(payload_id),
    tokenized_identity_hash VARCHAR(64) NOT NULL CHECK (length(tokenized_identity_hash) = 64),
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
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    disbursement_status TEXT CHECK (
        disbursement_status IS NULL
        OR disbursement_status IN ('PENDING', 'INITIATED', 'SUCCESS', 'FAILED', 'RETURNED')
    ),
    governance_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT chk_approval_amount_type CHECK (
        governance_metadata->'approval_amount' IS NULL
        OR jsonb_typeof(governance_metadata->'approval_amount') = 'number'
    ),
    CONSTRAINT chk_rejection_reason_type CHECK (
        governance_metadata->'rejection_reason' IS NULL
        OR jsonb_typeof(governance_metadata->'rejection_reason') = 'string'
    ),
    CONSTRAINT chk_approval_requires_amount CHECK (
        governance_action NOT IN ('AUTO_APPROVE', 'AUTOMATED_PAYOUT', 'MANUAL_APPROVE')
        OR (governance_metadata ? 'approval_amount')
    ),
    CONSTRAINT chk_rejection_requires_reason CHECK (
        governance_action NOT IN ('AUTO_REJECT', 'MANUAL_REJECT')
        OR (governance_metadata ? 'rejection_reason')
    ),
    CONSTRAINT chk_crop_verification_source_enum CHECK (
        governance_metadata->'crop_verification_source' IS NULL
        OR governance_metadata->>'crop_verification_source' IN (
            'AGRISTACK_DCS',
            'AGRISTACK_DCS_WINDS'
        )
    )
);

CREATE TABLE IF NOT EXISTS application_governance_ledger_history (
    history_id BIGSERIAL PRIMARY KEY,
    claim_id TEXT NOT NULL
        REFERENCES application_governance_ledger(claim_id) ON DELETE CASCADE,
    previous_application_status TEXT,
    new_application_status TEXT NOT NULL,
    governance_action TEXT NOT NULL,
    actor_id VARCHAR(100) NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS caseworker_review_queue (
    escalation_case_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    payload_id TEXT NOT NULL,
    tokenized_citizen_id VARCHAR(64) NOT NULL CHECK (length(tokenized_citizen_id) = 64),
    case_status TEXT NOT NULL
        CHECK (case_status IN ('UNDER_REVIEW', 'INFO_REQUESTED', 'APPROVED', 'REJECTED')),
    case_payload_json JSONB NOT NULL,
    review_audit_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    staged_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==============================================================================
-- 2. INDEXES (Idempotent Operational & Analytical Lookup Indexes)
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

CREATE INDEX IF NOT EXISTS idx_governance_history_claim_time
    ON application_governance_ledger_history (claim_id, changed_at DESC);

-- ==============================================================================
-- 3. IMMUTABLE CAG AUDIT TRIGGER FUNCTIONS & TRIGGERS
-- ==============================================================================

CREATE OR REPLACE FUNCTION log_governance_ledger_history()
RETURNS TRIGGER AS $$
DECLARE
    previous_status TEXT;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        previous_status := OLD.application_status;
    ELSE
        previous_status := NULL;
    END IF;

    INSERT INTO application_governance_ledger_history (
        claim_id,
        previous_application_status,
        new_application_status,
        governance_action,
        actor_id,
        changed_at
    ) VALUES (
        NEW.claim_id,
        previous_status,
        NEW.application_status,
        NEW.governance_action,
        COALESCE(NEW.governance_metadata->>'reviewer_id', 'SYSTEM:DEFAULT'),
        COALESCE(NEW.evaluated_at, NOW())
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER trg_audit_governance_ledger_insert
    AFTER INSERT ON application_governance_ledger
    FOR EACH ROW
    EXECUTE FUNCTION log_governance_ledger_history();

CREATE OR REPLACE TRIGGER trg_audit_governance_ledger_update
    AFTER UPDATE OF application_status, governance_action ON application_governance_ledger
    FOR EACH ROW
    WHEN (
        OLD.application_status IS DISTINCT FROM NEW.application_status
        OR OLD.governance_action IS DISTINCT FROM NEW.governance_action
    )
    EXECUTE FUNCTION log_governance_ledger_history();

CREATE OR REPLACE FUNCTION prevent_governance_ledger_history_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Audit history table is append-only and cannot be updated or deleted.';
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER trg_prevent_governance_ledger_history_mutation
    BEFORE UPDATE OR DELETE ON application_governance_ledger_history
    FOR EACH ROW
    EXECUTE FUNCTION prevent_governance_ledger_history_mutation();

-- ==============================================================================
-- 4. DEDUPLICATION & ANALYTICAL VIEWS
-- ==============================================================================

CREATE OR REPLACE VIEW staging_committed_extractions AS
SELECT *
FROM session_extraction_details
WHERE processing_state = 'COMMITTED';

CREATE OR REPLACE VIEW staging_flattened_governance_ledger AS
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
    (governance_metadata->>'approval_amount')::DOUBLE PRECISION AS approval_amount,
    governance_metadata->>'rejection_reason' AS rejection_reason,
    governance_metadata->>'reviewer_id' AS reviewer_id,
    governance_metadata->>'review_notes' AS review_notes,
    governance_metadata->>'fraud_flag_code' AS fraud_flag_code,
    governance_metadata->>'disbursement_txn_id' AS disbursement_txn_id,
    governance_metadata->>'crop_verification_source' AS crop_verification_source
FROM application_governance_ledger;

CREATE OR REPLACE VIEW citizen_journey_funnel AS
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
            ORDER BY claim_id DESC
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
