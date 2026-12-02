-- 173_voc_complaints_fetch_call_job.down.sql
-- Reverse migration. Refuses if durable job rows or fetch_calls_auto audit
-- rows exist (mirrors 147's provenance guard), then restores the pre-173
-- action_type CHECK and drops the ledger.

BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied WHERE name = '173_voc_complaints_fetch_call_job'
    ) THEN
        RAISE EXCEPTION 'migration 173 rollback refused: ownership marker is missing';
    END IF;
    IF EXISTS (SELECT 1 FROM voc_complaints.fetch_call_job LIMIT 1) THEN
        RAISE EXCEPTION 'migration 173 rollback refused: fetch_call_job contains durable data';
    END IF;
    IF EXISTS (
        SELECT 1 FROM voc_complaints.case_action
         WHERE action_type = 'fetch_calls_auto' LIMIT 1
    ) THEN
        RAISE EXCEPTION 'migration 173 rollback refused: fetch_calls_auto audit rows exist';
    END IF;
END
$do$;

DROP TABLE IF EXISTS voc_complaints.fetch_call_job;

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

DELETE FROM migrations.applied WHERE name = '173_voc_complaints_fetch_call_job';

COMMIT;
