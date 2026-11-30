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
    completed_at TIMESTAMPTZ,
    CONSTRAINT uq_session_telemetry_owner UNIQUE (session_id, tokenized_phone_hash)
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
    active_season VARCHAR(64) NOT NULL DEFAULT 'KHARIF-2026'
        CONSTRAINT chk_active_season_length CHECK (length(trim(active_season)) >= 4),
    canonical_district VARCHAR(128),
    canonical_survey_number VARCHAR(128),
    disbursement_txn_id VARCHAR(128),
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

-- Gate promoted column additions + initial legacy metadata backfills so each runs strictly ONCE
-- on schema upgrades (before partial UNIQUE indexes and before trg_audit_governance_ledger_update
-- watches disbursement_txn_id), followed by an idempotent zero-write steady-state normalization
-- pass that performs zero updates and emits zero synthetic audit rows on already-normalized DBs.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'application_governance_ledger'
          AND column_name = 'active_season'
    ) THEN
        ALTER TABLE application_governance_ledger
            ADD COLUMN active_season VARCHAR(64) NOT NULL DEFAULT 'KHARIF-2026';
        UPDATE application_governance_ledger
        SET active_season = UPPER(TRIM(governance_metadata->>'active_season'))
        WHERE governance_metadata ? 'active_season'
          AND length(trim(governance_metadata->>'active_season')) BETWEEN 4 AND 64
          AND UPPER(TRIM(governance_metadata->>'active_season')) <> 'KHARIF-2026';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'application_governance_ledger'
          AND column_name = 'disbursement_txn_id'
    ) THEN
        ALTER TABLE application_governance_ledger
            ADD COLUMN disbursement_txn_id VARCHAR(128);
        UPDATE application_governance_ledger
        SET disbursement_txn_id = NULLIF(TRIM(governance_metadata->>'disbursement_txn_id'), '')
        WHERE disbursement_txn_id IS NULL
          AND governance_metadata ? 'disbursement_txn_id'
          AND length(trim(governance_metadata->>'disbursement_txn_id')) BETWEEN 1 AND 128;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'application_governance_ledger'
          AND column_name = 'canonical_district'
    ) THEN
        ALTER TABLE application_governance_ledger
            ADD COLUMN canonical_district VARCHAR(128);
        UPDATE application_governance_ledger
        SET canonical_district = CASE LOWER(TRIM(governance_metadata->>'verified_district'))
            WHEN 'संगरूर' THEN 'sangrur'
            WHEN 'करनाल' THEN 'karnal'
            WHEN 'पुणे' THEN 'pune'
            WHEN 'नाशिक' THEN 'nashik'
            WHEN 'नासिक' THEN 'nashik'
            WHEN 'बाराबंकी' THEN 'barabanki'
            WHEN 'बरनाला' THEN 'barnala'
            ELSE LOWER(TRIM(governance_metadata->>'verified_district'))
        END
        WHERE canonical_district IS NULL
          AND governance_metadata ? 'verified_district'
          AND length(trim(governance_metadata->>'verified_district')) BETWEEN 1 AND 128;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'application_governance_ledger'
          AND column_name = 'canonical_survey_number'
    ) THEN
        ALTER TABLE application_governance_ledger
            ADD COLUMN canonical_survey_number VARCHAR(128);
        UPDATE application_governance_ledger
        SET canonical_survey_number = TRIM(governance_metadata->>'verified_survey_number')
        WHERE canonical_survey_number IS NULL
          AND governance_metadata ? 'verified_survey_number'
          AND length(trim(governance_metadata->>'verified_survey_number')) BETWEEN 1 AND 128;
    END IF;

    -- Single-source idempotent normalization for legacy LAND-REC-* keys, mixed-case values,
    -- empty/whitespace strings, and Devanagari digits via two-stage CTE + IS DISTINCT FROM so
    -- steady-state restarts perform zero no-op writes while uq_approved_parcel_season blocks
    -- cross-script duplicates.
    WITH cleaned_surveys AS (
        SELECT
            claim_id,
            UPPER(
                BTRIM(
                    translate(canonical_survey_number, '०१२३४५६७८९', '0123456789'),
                    E' \t\n\r'
                )
            ) AS cleaned_survey
        FROM application_governance_ledger
        WHERE canonical_survey_number IS NOT NULL
    ),
    normalized_surveys AS (
        SELECT
            claim_id,
            NULLIF(
                CASE cleaned_survey
                    WHEN 'LAND-REC-1002' THEN '124/2A'
                    WHEN 'LAND-REC-2004' THEN '45/1B'
                    WHEN 'LAND-REC-2088' THEN '88/3A'
                    WHEN 'LAND-REC-2202' THEN '202/1B'
                    WHEN 'LAND-REC-3006' THEN '99/4C'
                    WHEN 'LAND-REC-4008' THEN '104/2'
                    ELSE cleaned_survey
                END,
                ''
            ) AS next_survey
        FROM cleaned_surveys
    )
    UPDATE application_governance_ledger AS ledger
    SET canonical_survey_number = normalized_surveys.next_survey
    FROM normalized_surveys
    WHERE ledger.claim_id = normalized_surveys.claim_id
      AND ledger.canonical_survey_number IS DISTINCT FROM normalized_surveys.next_survey;
END
$$;

CREATE TABLE IF NOT EXISTS application_governance_ledger_history (
    history_id BIGSERIAL PRIMARY KEY,
    claim_id TEXT NOT NULL
        REFERENCES application_governance_ledger(claim_id) ON DELETE RESTRICT,
    previous_application_status TEXT,
    new_application_status TEXT NOT NULL,
    previous_disbursement_status TEXT,
    new_disbursement_status TEXT,
    metadata_changed BOOLEAN NOT NULL DEFAULT FALSE,
    governance_action TEXT NOT NULL,
    actor_id VARCHAR(128) NOT NULL
        CONSTRAINT chk_actor_id_nonempty CHECK (length(trim(actor_id)) > 0),
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE application_governance_ledger_history
    ADD COLUMN IF NOT EXISTS previous_disbursement_status TEXT;

ALTER TABLE application_governance_ledger_history
    ADD COLUMN IF NOT EXISTS new_disbursement_status TEXT;

ALTER TABLE application_governance_ledger_history
    ADD COLUMN IF NOT EXISTS metadata_changed BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE application_governance_ledger_history
    ALTER COLUMN actor_id TYPE VARCHAR(128);

-- Idempotent constraint upgrades for existing legacy PostgreSQL deployments.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'application_governance_ledger'::regclass
          AND conname = 'chk_active_season_length'
    ) THEN
        ALTER TABLE application_governance_ledger
            ADD CONSTRAINT chk_active_season_length CHECK (length(trim(active_season)) >= 4);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'application_governance_ledger_history'::regclass
          AND conname = 'chk_actor_id_nonempty'
    ) THEN
        ALTER TABLE application_governance_ledger_history
            ADD CONSTRAINT chk_actor_id_nonempty
            CHECK (length(trim(actor_id)) > 0) NOT VALID;
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'application_governance_ledger_history'::regclass
          AND conname = 'application_governance_ledger_history_claim_id_fkey'
          AND confdeltype = 'c'
    ) THEN
        ALTER TABLE application_governance_ledger_history
            DROP CONSTRAINT application_governance_ledger_history_claim_id_fkey;
        ALTER TABLE application_governance_ledger_history
            ADD CONSTRAINT application_governance_ledger_history_claim_id_fkey
            FOREIGN KEY (claim_id)
            REFERENCES application_governance_ledger(claim_id)
            ON DELETE RESTRICT;
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS caseworker_review_queue (
    escalation_case_id TEXT PRIMARY KEY,
    claim_id VARCHAR(128),
    session_id TEXT NOT NULL REFERENCES session_telemetry_log(session_id),
    payload_id TEXT NOT NULL,
    tokenized_citizen_id VARCHAR(64) NOT NULL CHECK (length(tokenized_citizen_id) = 64),
    case_status TEXT NOT NULL
        CHECK (case_status IN ('UNDER_REVIEW', 'INFO_REQUESTED', 'APPROVED', 'REJECTED')),
    case_payload_json JSONB NOT NULL,
    review_audit_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    staged_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE caseworker_review_queue
    ADD COLUMN IF NOT EXISTS claim_id VARCHAR(128);

-- Use NOT VALID on upgrade so legacy tickets/claims predating FK-ordered atomic writes do not
-- fail deployment while strictly enforcing composite session-owner FKs on all new writes.
-- Chesterton's Fence: Composite (session_id, owner_token) FKs close the PostgreSQL MVCC snapshot
-- split between INSERT ... SELECT ... WHERE NOT EXISTS and AFTER INSERT RI_FKey_check_ins across
-- READ COMMITTED, REPEATABLE READ, and SERIALIZABLE isolation levels, while ON UPDATE CASCADE
-- keeps legacy mixed-case HMAC lowercase normalization non-breaking (and
-- trg_audit_governance_ledger_update does not watch tokenized_identity_hash, so zero synthetic
-- CAG history rows are emitted). Also normalize legacy blank/padded ticket claim_id values.
DO $$
BEGIN
    UPDATE session_telemetry_log
    SET tokenized_phone_hash = LOWER(tokenized_phone_hash)
    WHERE tokenized_phone_hash <> LOWER(tokenized_phone_hash);

    UPDATE application_governance_ledger
    SET tokenized_identity_hash = LOWER(tokenized_identity_hash)
    WHERE tokenized_identity_hash <> LOWER(tokenized_identity_hash);

    UPDATE caseworker_review_queue
    SET tokenized_citizen_id = LOWER(tokenized_citizen_id)
    WHERE tokenized_citizen_id <> LOWER(tokenized_citizen_id);

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'session_telemetry_log'::regclass
          AND contype = 'u'
          AND conname = 'uq_session_telemetry_owner'
    ) THEN
        ALTER TABLE session_telemetry_log
            ADD CONSTRAINT uq_session_telemetry_owner
            UNIQUE (session_id, tokenized_phone_hash);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'caseworker_review_queue'::regclass
          AND contype = 'f'
          AND conname = 'caseworker_review_queue_session_id_fkey'
    ) THEN
        ALTER TABLE caseworker_review_queue
            ADD CONSTRAINT caseworker_review_queue_session_id_fkey
            FOREIGN KEY (session_id)
            REFERENCES session_telemetry_log(session_id)
            NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'caseworker_review_queue'::regclass
          AND contype = 'f'
          AND conname = 'caseworker_review_queue_session_owner_fkey'
    ) THEN
        ALTER TABLE caseworker_review_queue
            ADD CONSTRAINT caseworker_review_queue_session_owner_fkey
            FOREIGN KEY (session_id, tokenized_citizen_id)
            REFERENCES session_telemetry_log(session_id, tokenized_phone_hash)
            ON UPDATE CASCADE
            NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'application_governance_ledger'::regclass
          AND contype = 'f'
          AND conname = 'application_governance_ledger_session_owner_fkey'
    ) THEN
        ALTER TABLE application_governance_ledger
            ADD CONSTRAINT application_governance_ledger_session_owner_fkey
            FOREIGN KEY (session_id, tokenized_identity_hash)
            REFERENCES session_telemetry_log(session_id, tokenized_phone_hash)
            ON UPDATE CASCADE
            NOT VALID;
    END IF;

    -- Chesterton's Fence: Bare BTRIM(col) strips only ASCII space (0x20), and `<>` skips
    -- blank rows because NULLIF(..., '') evaluates to NULL under three-valued logic. Use
    -- \u000B (never \v, which PostgreSQL E'...' treats as literal 'v') and IS DISTINCT FROM.
    UPDATE caseworker_review_queue
    SET claim_id = NULLIF(BTRIM(claim_id, E' \t\n\u000B\f\r\u00A0'), '')
    WHERE claim_id IS NOT NULL
      AND claim_id IS DISTINCT FROM NULLIF(BTRIM(claim_id, E' \t\n\u000B\f\r\u00A0'), '');
END
$$;

-- ==============================================================================
-- 2. INDEXES (Idempotent Operational, Analytical & Anti-Double-Dipping Indexes)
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
-- 3. IMMUTABLE CAG AUDIT TRIGGER FUNCTIONS & TRIGGERS
-- ==============================================================================

CREATE OR REPLACE FUNCTION log_governance_ledger_history()
RETURNS TRIGGER AS $$
DECLARE
    previous_status TEXT;
    previous_disbursement TEXT;
    did_metadata_change BOOLEAN;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        previous_status := OLD.application_status;
        previous_disbursement := OLD.disbursement_status;
        did_metadata_change := OLD.governance_metadata IS DISTINCT FROM NEW.governance_metadata;
    ELSE
        previous_status := NULL;
        previous_disbursement := NULL;
        did_metadata_change := FALSE;
    END IF;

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
        previous_status,
        NEW.application_status,
        previous_disbursement,
        NEW.disbursement_status,
        did_metadata_change,
        NEW.governance_action,
        COALESCE(NULLIF(trim(NEW.governance_metadata->>'reviewer_id'), ''), 'SYSTEM:DEFAULT'),
        NOW()
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER trg_audit_governance_ledger_insert
    AFTER INSERT ON application_governance_ledger
    FOR EACH ROW
    EXECUTE FUNCTION log_governance_ledger_history();

CREATE OR REPLACE TRIGGER trg_audit_governance_ledger_update
    AFTER UPDATE OF
        application_status,
        governance_action,
        disbursement_status,
        disbursement_txn_id,
        governance_metadata
    ON application_governance_ledger
    FOR EACH ROW
    WHEN (
        OLD.application_status IS DISTINCT FROM NEW.application_status
        OR OLD.governance_action IS DISTINCT FROM NEW.governance_action
        OR OLD.disbursement_status IS DISTINCT FROM NEW.disbursement_status
        OR OLD.disbursement_txn_id IS DISTINCT FROM NEW.disbursement_txn_id
        OR OLD.governance_metadata IS DISTINCT FROM NEW.governance_metadata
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

CREATE OR REPLACE FUNCTION prevent_governance_ledger_delete()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Governance ledger rows are immutable and cannot be deleted.';
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER trg_prevent_governance_ledger_delete
    BEFORE DELETE ON application_governance_ledger
    FOR EACH ROW
    EXECUTE FUNCTION prevent_governance_ledger_delete();

CREATE OR REPLACE FUNCTION prevent_approved_claim_downgrade()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Terminal APPROVED governance claims cannot be downgraded.';
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER trg_prevent_approved_claim_downgrade
    BEFORE UPDATE OF application_status, governance_action ON application_governance_ledger
    FOR EACH ROW
    WHEN (
        OLD.application_status = 'APPROVED'
        AND (
            NEW.application_status IS DISTINCT FROM 'APPROVED'
            OR NEW.governance_action NOT IN ('AUTO_APPROVE', 'AUTOMATED_PAYOUT', 'MANUAL_APPROVE')
        )
    )
    EXECUTE FUNCTION prevent_approved_claim_downgrade();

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
    COALESCE(
        disbursement_txn_id,
        governance_metadata->>'disbursement_txn_id'
    ) AS disbursement_txn_id,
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
