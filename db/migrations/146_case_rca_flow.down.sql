-- 146_case_rca_flow.down.sql
BEGIN;

DELETE FROM voc_complaints.sync_state WHERE source = 'dossier_synth';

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
        'sheet_gap_backfill'::text
    ]));
ALTER TABLE voc_complaints.sync_state
    DROP COLUMN batch_ref;

ALTER TABLE adhoc.complaint
    DROP COLUMN channel_source;

DROP TABLE voc_complaints.case_rca;

ALTER TABLE voc_complaints.case
    DROP COLUMN rca_complete_at,
    DROP COLUMN rca_skip_reason,
    DROP COLUMN rca_disposition,
    DROP COLUMN dossier_synthesized_at,
    DROP COLUMN sheet_presence,
    DROP COLUMN sheet_reconciled_at,
    DROP COLUMN request_id_source;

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
        'TelephonyProvider_s3_attached','recording_transcribed','call_summary_generated'
    ));

DELETE FROM migrations.applied WHERE name = '146_case_rca_flow';

COMMIT;
