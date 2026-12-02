-- 145_voc_capa_bridge.sql — durable, disabled-by-default VoC → CAPA bridge
--
-- CAPA Wizard remains CAPA source of truth. These tables store only export
-- intent, canonical linkage, and a read-only cached snapshot.
-- Contract: docs/CAPA-HANDOFF-CONTRACT.md (voc-capa-bridge.v1).

BEGIN;

ALTER TABLE voc_complaints.case
    ADD COLUMN capa_department TEXT,
    ADD COLUMN capa_is_systemic BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN capa_root_cause_draft TEXT,
    ADD COLUMN capa_root_cause_depth TEXT,
    ADD COLUMN capa_supporting_evidence_links JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN capa_owner_email TEXT,
    ADD COLUMN capa_due_date DATE,
    ADD COLUMN capa_customers_affected INTEGER NOT NULL DEFAULT 1,
    ADD COLUMN capa_monetary_impact NUMERIC(14,2),
    ADD COLUMN capa_sla_breaches TEXT NOT NULL DEFAULT '',
    ADD COLUMN capa_iap_action_applied TEXT,
    ADD COLUMN capa_penalty_type TEXT,
    ADD COLUMN capa_penalty_amount_inr INTEGER,
    ADD COLUMN capa_penalty_points_applied INTEGER,
    ADD COLUMN capa_evidence_excerpt TEXT,
    ADD COLUMN capa_auto_export BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN capa_corrective_action_captured_at TIMESTAMPTZ,
    ADD CONSTRAINT case_capa_department_check
            CHECK (capa_department IS NULL OR capa_department IN
                ('Logistics', 'Lab', 'Phlebotomy', 'Tech', 'Billing', 'Other')),
    ADD CONSTRAINT case_capa_root_cause_depth_check
            CHECK (capa_root_cause_depth IS NULL OR capa_root_cause_depth IN
                ('SURFACE', 'OPERATIONAL', 'SYSTEMIC')),
    ADD CONSTRAINT case_capa_root_cause_pair_check
            CHECK ((capa_root_cause_draft IS NULL) = (capa_root_cause_depth IS NULL)),
    ADD CONSTRAINT case_capa_evidence_array_check
            CHECK (jsonb_typeof(capa_supporting_evidence_links) = 'array'),
    ADD CONSTRAINT case_capa_customers_affected_check
            CHECK (capa_customers_affected BETWEEN 1 AND 100000),
    ADD CONSTRAINT case_capa_monetary_impact_check
            CHECK (capa_monetary_impact IS NULL OR capa_monetary_impact >= 0),
    ADD CONSTRAINT case_capa_penalty_type_check
            CHECK (capa_penalty_type IS NULL OR capa_penalty_type IN
                ('Integrity', 'Attitude', 'Fatal', 'Non-Fatal')),
    ADD CONSTRAINT case_capa_penalty_amount_check
            CHECK (capa_penalty_amount_inr IS NULL OR
                capa_penalty_amount_inr BETWEEN 0 AND 1000000),
    ADD CONSTRAINT case_capa_penalty_points_check
            CHECK (capa_penalty_points_applied IS NULL OR capa_penalty_points_applied >= 0),
    ADD CONSTRAINT case_capa_evidence_excerpt_check
            CHECK (capa_evidence_excerpt IS NULL OR
                char_length(capa_evidence_excerpt) <= 4000);

CREATE TABLE voc_complaints.capa_export_outbox (
    outbox_id          BIGSERIAL PRIMARY KEY,
    voc_case_id        BIGINT NOT NULL UNIQUE
                       REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    contract_version   TEXT NOT NULL DEFAULT 'voc-capa-bridge.v1'
                       CHECK (contract_version = 'voc-capa-bridge.v1'),
    idempotency_key    TEXT NOT NULL UNIQUE,
    payload_hash       TEXT NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    payload            JSONB NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    state              TEXT NOT NULL DEFAULT 'pending'
                       CHECK (state IN ('pending', 'delivering', 'retry', 'delivered', 'dead')),
    attempts           INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at    TIMESTAMPTZ,
    last_error         TEXT,
    requested_by       TEXT NOT NULL,
    request_id         TEXT,
    requested_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_at          TIMESTAMPTZ,
    locked_by          TEXT,
    delivered_at       TIMESTAMPTZ,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_capa_export_outbox_due
    ON voc_complaints.capa_export_outbox (next_attempt_at, requested_at)
    WHERE state IN ('pending', 'retry');

CREATE INDEX idx_capa_export_outbox_dead
    ON voc_complaints.capa_export_outbox (updated_at DESC)
    WHERE state = 'dead';

CREATE TABLE voc_complaints.capa_link (
    voc_case_id                    BIGINT PRIMARY KEY
                                   REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    capa_id                        TEXT NOT NULL,
    capa_number                    TEXT NOT NULL,
    capa_url                       TEXT NOT NULL,
    linked_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    remote_updated_at              TIMESTAMPTZ,
    remote_due_date                DATE,
    remote_status                  TEXT CHECK (remote_status IS NULL OR remote_status IN
                                   ('DRAFT', 'IN_PROGRESS', 'AWAITING_VERIFY', 'CLOSED', 'REOPENED')),
    preventive_action_published_at TIMESTAMPTZ,
    all_actions_closed_at          TIMESTAMPTZ,
    breached_at                    TIMESTAMPTZ,
    sync_lock_token                UUID,
    sync_locked_at                 TIMESTAMPTZ,
    updated_at                     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT capa_link_sync_lock_pair_check
        CHECK ((sync_lock_token IS NULL) = (sync_locked_at IS NULL))
);

CREATE UNIQUE INDEX idx_capa_link_remote_id
    ON voc_complaints.capa_link (capa_id);

CREATE UNIQUE INDEX idx_capa_link_number
    ON voc_complaints.capa_link (capa_number);

CREATE TABLE voc_complaints.capa_snapshot (
    voc_case_id       BIGINT PRIMARY KEY
                      REFERENCES voc_complaints.capa_link(voc_case_id) ON DELETE CASCADE,
    payload           JSONB CHECK (payload IS NULL OR jsonb_typeof(payload) = 'object'),
    etag              TEXT,
    remote_updated_at TIMESTAMPTZ,
    synced_at         TIMESTAMPTZ,
    last_error        TEXT,
    last_error_at     TIMESTAMPTZ,
    sync_attempts     INTEGER NOT NULL DEFAULT 0 CHECK (sync_attempts >= 0),
    sync_next_attempt_at TIMESTAMPTZ,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

GRANT UPDATE (
    capa_department,
    capa_is_systemic,
    capa_root_cause_draft,
    capa_root_cause_depth,
    capa_supporting_evidence_links,
    capa_owner_email,
    capa_due_date,
    capa_customers_affected,
    capa_monetary_impact,
    capa_sla_breaches,
    capa_iap_action_applied,
    capa_penalty_type,
    capa_penalty_amount_inr,
    capa_penalty_points_applied,
    capa_evidence_excerpt,
    capa_auto_export,
    capa_corrective_action_captured_at,
    corrective_action,
    preventive_action,
    last_human_edit_at,
    last_action_at
) ON voc_complaints.case TO voc_orchestrator;

GRANT SELECT, INSERT
    ON voc_complaints.capa_export_outbox,
       voc_complaints.capa_link,
       voc_complaints.capa_snapshot
    TO voc_orchestrator;

GRANT UPDATE (
    state, attempts, next_attempt_at, last_error,
    locked_at, locked_by, delivered_at, updated_at
) ON voc_complaints.capa_export_outbox TO voc_orchestrator;

GRANT UPDATE (
    capa_url, remote_updated_at, remote_due_date, remote_status,
    preventive_action_published_at, all_actions_closed_at, breached_at,
    sync_lock_token, sync_locked_at, updated_at
) ON voc_complaints.capa_link TO voc_orchestrator;

GRANT UPDATE (
    payload, etag, remote_updated_at, synced_at,
    last_error, last_error_at, sync_attempts, sync_next_attempt_at, updated_at
) ON voc_complaints.capa_snapshot TO voc_orchestrator;

GRANT USAGE, SELECT ON SEQUENCE voc_complaints.capa_export_outbox_outbox_id_seq
    TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('145_voc_capa_bridge');

COMMIT;
