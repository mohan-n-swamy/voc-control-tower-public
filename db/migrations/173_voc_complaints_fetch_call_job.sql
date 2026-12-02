-- 173_voc_complaints_fetch_call_job.sql
-- 2026-07-23 — on-demand per-case "Fetch calls & transcribe" job ledger.
--
-- Locked design (Mohan 2026-07-23): transcription is fully ON-DEMAND — no
-- bulk/batch STT anywhere. Two triggers run the same chain:
--   1. Agent presses "Fetch calls" on the case page
--      (voc_complaints_api POST /v1/voc/case/{id}/fetch-calls — async 202).
--   2. src/workers/cdr_case_watch.py (5-min timer) auto-fires the chain a few
--      minutes after a workbench click-to-call so the fresh recording lands.
-- Both write one row here per run; the GET poll endpoint reads it back.
--
-- Table: voc_complaints.fetch_call_job
--   job_id         BIGINT IDENTITY PK
--   voc_case_id    FK → voc_complaints.case (CASCADE with the case)
--   status         running | done | failed
--   stage          coarse progress marker (queued → resolving → scanning →
--                  importing → transcribing → summarizing → case_summary →
--                  done / failed_<where>) — drives the UI progress line
--   days           TelephonyProvider CDR days scanned (API serves last 15 max)
--   counts         JSONB counters: days_scanned, rows_matched, rows_imported,
--                  transcribed, summarized, failed, case_summary_refired
--   error          terminal error text when status='failed'
--   created_by     actor email (manual) or 'cdr_case_watch' (auto)
--   trigger_source 'manual' | 'auto_watch'
--
-- Also adds case_action action_type 'fetch_calls_auto' — the watcher's
-- completion marker so it does not re-fire for the same dial.
--
-- Role: voc_orchestrator (the complaints-api service role AND the watcher's
-- docker-run DATABASE_URL role — single-writer canon).
--
-- Rollback: 173_voc_complaints_fetch_call_job.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

-- New audit action type for the watcher's completion marker.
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
        'click_to_call_requested','request_id_parsed','dossier_synthesized',
        'fetch_calls_auto'
    ));

CREATE TABLE IF NOT EXISTS voc_complaints.fetch_call_job (
    job_id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    voc_case_id    BIGINT NOT NULL REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','failed')),
    stage          TEXT NOT NULL DEFAULT 'queued',
    days           INT NOT NULL DEFAULT 3 CHECK (days BETWEEN 1 AND 15),
    counts         JSONB NOT NULL DEFAULT '{}'::jsonb,
    error          TEXT,
    created_by     TEXT NOT NULL,
    trigger_source TEXT NOT NULL DEFAULT 'manual' CHECK (trigger_source IN ('manual','auto_watch')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at    TIMESTAMPTZ
);

COMMENT ON TABLE voc_complaints.fetch_call_job IS
    'On-demand fetch-calls job ledger (mig 173). One row per manual (case-page '
    '"Fetch calls") or auto (cdr_case_watch after click-to-call) run of the '
    'scan → import → STT → LLM → case-summary chain. Polled by GET '
    '/v1/voc/case/{id}/fetch-calls/{job_id}.';

-- Recent jobs per case (poll + 409 already-running check).
CREATE INDEX IF NOT EXISTS idx_fetch_call_job_case_created
    ON voc_complaints.fetch_call_job (voc_case_id, created_at DESC);

-- One active job per case is enforced at the API layer; this index makes the
-- in-flight lookup cheap (watcher also probes it before firing).
CREATE INDEX IF NOT EXISTS idx_fetch_call_job_running
    ON voc_complaints.fetch_call_job (voc_case_id)
    WHERE status = 'running';

-- ===========================================================================
-- GRANTs — voc_orchestrator reads + writes (complaints-api endpoint and the
-- cdr_case_watch docker-run both connect as voc_orchestrator). IDENTITY
-- column → no sequence grant needed. Schema USAGE held since mig 076.
-- ===========================================================================

GRANT SELECT, INSERT, UPDATE ON voc_complaints.fetch_call_job TO voc_orchestrator;

-- ===========================================================================
-- Self-record
-- ===========================================================================

INSERT INTO migrations.applied(name)
VALUES ('173_voc_complaints_fetch_call_job')
ON CONFLICT (name) DO NOTHING;

COMMIT;
