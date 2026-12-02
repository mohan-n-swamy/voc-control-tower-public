-- 147_dossier_synthesis_audit.sql — atomic async dossier writeback substrate
BEGIN;

ALTER TABLE voc_complaints.case_action DROP CONSTRAINT IF EXISTS case_action_action_type_check;
ALTER TABLE voc_complaints.case_action ADD CONSTRAINT case_action_action_type_check
    CHECK (action_type IN (
        'ingested','status_changed','assigned','unassigned','pre_call_enrichment_viewed',
        'classification_edited','summary_edited','corrective_action_edited',
        'preventive_action_edited','immediate_corrective_action_edited',
        'customer_sentiment_recorded','investigation_notes_edited',
        'sheet_appended','call_attempted','call_completed','email_sent',
        'capa_handoff_started','capa_completed','customer_promised',
        'llm_rerun','transcript_edited','reveal_pii','reopened',
        'penalty_imposed','pip_issued','bip_issued','deroster_triggered',
        'training_assigned','specialist_terminated','freshdesk_status_changed',
        'external_email_dispatched','refund_issued','recollection_scheduled',
        'retest_offered','escalated_to_supervisor','external_custom',
        'request_id_linked','customer_linked','specialist_linked',
        'TelephonyProvider_s3_attached','recording_transcribed','call_summary_generated',
        'rca_edited','rca_completed','sheet_reconciled',
        'click_to_call_requested','request_id_parsed','dossier_synthesized'
    ));

CREATE TABLE voc_complaints.dossier_batch_item (
    custom_id                    TEXT PRIMARY KEY
        CHECK (custom_id ~ '^case-[0-9]+-[0-9a-f]{16}-a[1-3]$'),
    voc_case_id                  BIGINT NOT NULL
        REFERENCES voc_complaints.case(voc_case_id),
    revision_hash                CHAR(16) NOT NULL
        CHECK (revision_hash ~ '^[0-9a-f]{16}$'),
    attempt_no                   SMALLINT NOT NULL CHECK (attempt_no BETWEEN 1 AND 3),
    batch_ref                    TEXT,
    selected_last_action_at      TIMESTAMPTZ NOT NULL,
    selected_last_human_edit_at  TIMESTAMPTZ,
    status                       TEXT NOT NULL DEFAULT 'planned'
        CHECK (status IN ('planned','submitted','applied','stale','failed')),
    reserved_cost_usd            NUMERIC(12,6) NOT NULL DEFAULT 0 CHECK (reserved_cost_usd >= 0),
    actual_cost_usd              NUMERIC(12,6) CHECK (actual_cost_usd >= 0),
    error_text                   TEXT,
    created_at                   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT dossier_batch_item_batch_state_check CHECK (
        (status = 'planned' AND batch_ref IS NULL)
        OR (status <> 'planned' AND batch_ref IS NOT NULL)
    ),
    CONSTRAINT dossier_batch_item_custom_id_fields_check CHECK (
        custom_id = 'case-' || voc_case_id::text || '-' ||
                    revision_hash::text || '-a' || attempt_no::text
    )
);

CREATE INDEX idx_dossier_batch_item_batch_status
    ON voc_complaints.dossier_batch_item (batch_ref, status)
    WHERE batch_ref IS NOT NULL;
CREATE INDEX idx_dossier_batch_item_planned_age
    ON voc_complaints.dossier_batch_item (updated_at)
    WHERE status = 'planned';
CREATE UNIQUE INDEX uq_dossier_batch_item_active_revision
    ON voc_complaints.dossier_batch_item (voc_case_id, revision_hash)
    WHERE status IN ('planned', 'submitted', 'applied');

GRANT SELECT, INSERT ON voc_complaints.dossier_batch_item TO voc_orchestrator;
GRANT UPDATE (batch_ref, status, actual_cost_usd, error_text, updated_at)
    ON voc_complaints.dossier_batch_item TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('147_dossier_synthesis_audit');

COMMIT;
