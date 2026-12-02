-- 146_case_rca_flow.sql — 066 RCA flow substrate
BEGIN;

CREATE TABLE voc_complaints.case_rca (
    rca_id       BIGSERIAL PRIMARY KEY,
    voc_case_id  BIGINT NOT NULL REFERENCES voc_complaints.case(voc_case_id),
    seq          INT NOT NULL CHECK (seq BETWEEN 1 AND 7),
    why_question TEXT NOT NULL,
    answer       TEXT NOT NULL,
    factor_tag   TEXT CHECK (factor_tag IN
        ('process','training','people','equipment','communication','external','systemic')),
    created_by   TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (voc_case_id, seq)
);

ALTER TABLE voc_complaints.case
    ADD COLUMN rca_complete_at TIMESTAMPTZ,
    ADD COLUMN rca_skip_reason TEXT,
    ADD COLUMN rca_disposition TEXT CHECK (rca_disposition IN
        ('rca_sufficient','needs_detailed_capa')),
    ADD COLUMN dossier_synthesized_at TIMESTAMPTZ,
    ADD COLUMN sheet_presence TEXT CHECK (sheet_presence IN ('writer','manual','absent')),
    ADD COLUMN sheet_reconciled_at TIMESTAMPTZ,
    ADD COLUMN request_id_source TEXT CHECK (request_id_source IN
        ('source_field','parsed_text','manual_link'));

ALTER TABLE adhoc.complaint
    ADD COLUMN channel_source TEXT CHECK (channel_source IN
        ('email','whatsapp','call','walk_in','other'));

ALTER TABLE voc_complaints.sync_state
    ADD COLUMN batch_ref TEXT;

ALTER TABLE voc_complaints.sync_state
    DROP CONSTRAINT IF EXISTS sync_state_source_check;
ALTER TABLE voc_complaints.sync_state
    ADD CONSTRAINT sync_state_source_check
    CHECK (source = ANY (ARRAY[
        'nps_flagged'::text,
        'social'::text,
        'adhoc'::text,
        'TelephonyProvider'::text,
        'freshdesk_webhook'::text,
        'legacy_sheet'::text,
        'reflector'::text,
        'sheet_writer'::text,
        'sheet_gap_backfill'::text,
        'dossier_synth'::text
    ]));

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
        'click_to_call_requested','request_id_parsed'
    ));

GRANT SELECT, INSERT, UPDATE, DELETE ON voc_complaints.case_rca TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE voc_complaints.case_rca_rca_id_seq TO voc_orchestrator;
GRANT UPDATE (rca_complete_at, rca_skip_reason, rca_disposition, dossier_synthesized_at)
    ON voc_complaints.case TO voc_orchestrator;
GRANT UPDATE (sheet_presence, sheet_reconciled_at) ON voc_complaints.case TO voc_aggregator;
GRANT SELECT ON voc_complaints.case_rca
    TO voc_aggregator, voc_specialist_360, voc_customer_360, voc_case_summary;

INSERT INTO migrations.applied(name)
VALUES ('146_case_rca_flow');

COMMIT;
