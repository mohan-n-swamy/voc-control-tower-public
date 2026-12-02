-- 061_ozonetel_init.sql
-- 2026-05-14  M11 W1 — TelephonyProvider_stt_summary
--
-- Purpose
-- -------
-- Establishes the `TelephonyProvider` schema as the canonical home for STT + call-summary
-- output. Two existing tables (`nps.recording`, `nps.transcript`) are relocated
-- via ALTER TABLE SET SCHEMA (zero data copy; FKs preserved by PG OID tracking;
-- paid Whisper / OpenAI / Groq output PRESERVED atomically). One new table
-- (`TelephonyProvider.call_summary`) is created for Claude-generated narrative summaries.
--
-- Spec: docs/plans/TelephonyProvider-spec.md
-- Stress-test: .stress-test-temp/2026-05-14-TelephonyProvider/{iteration-1,iteration-2,final}.md
--
-- Single-writer canon (invariant #1):
--   - voc_telephony is the canonical writer of all 3 tables.
--   - voc_orchestrator gets INSERT on call_recording + transcript ONLY (documented
--     transitional exception — orchestrator's S3-paste hot path writes inline). NO
--     INSERT on call_summary. M16 voc_complaints rebuild retires this exception.
--
-- Rollback: 061_ozonetel_init.down.sql

BEGIN;

-- ===========================================================================
-- 1. Role
-- ===========================================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_telephony') THEN
    CREATE ROLE voc_telephony WITH LOGIN PASSWORD '${VOC_PG_TELEPHONY_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- 2. Schema
-- ===========================================================================
CREATE SCHEMA IF NOT EXISTS TelephonyProvider AUTHORIZATION voc_telephony;

-- ===========================================================================
-- 3. Relocate existing tables (zero data copy; FKs preserved via PG OID)
--    nps.recording  → TelephonyProvider.call_recording (renamed)
--    nps.transcript → TelephonyProvider.transcript
-- ===========================================================================

ALTER TABLE nps.recording SET SCHEMA TelephonyProvider;
ALTER TABLE TelephonyProvider.recording RENAME TO call_recording;
ALTER SEQUENCE TelephonyProvider.recording_recording_id_seq RENAME TO call_recording_recording_id_seq;

ALTER TABLE nps.transcript SET SCHEMA TelephonyProvider;
-- transcript_transcript_id_seq moved automatically with table in PG 15+; verify with \ds in Stage 4.

-- Indexes move with their tables. UNIQUE(file_hash) preserved (load-bearing cache key).

-- Existing FKs that survive automatically (PG tracks by OID):
--   TelephonyProvider.transcript.recording_id REFERENCES TelephonyProvider.call_recording(recording_id)
--   nps.extraction.transcript_id     REFERENCES TelephonyProvider.transcript(transcript_id)
--   workbench.transcript_edit.transcript_id REFERENCES TelephonyProvider.transcript(transcript_id) ON DELETE SET NULL
--   nps.callback_queue.transcript_id is a denormalized BIGINT (no FK), unaffected.

-- ===========================================================================
-- 4. New table — TelephonyProvider.call_summary
-- ===========================================================================
CREATE TABLE IF NOT EXISTS TelephonyProvider.call_summary (
    summary_id          BIGSERIAL PRIMARY KEY,
    transcript_id       BIGINT NOT NULL UNIQUE REFERENCES TelephonyProvider.transcript(transcript_id) ON DELETE CASCADE,
    recording_id        BIGINT NOT NULL REFERENCES TelephonyProvider.call_recording(recording_id) ON DELETE CASCADE,
    queue_id            BIGINT NOT NULL REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    request_id          TEXT,
    specialist_id           BIGINT REFERENCES specialist.master(specialist_id),
    customer_id         BIGINT,  -- logical FK to customer_360.customer; no PG FK (composite read-path)
    summary_text        TEXT NOT NULL,
    key_quote           TEXT,
    sentiment           TEXT NOT NULL CHECK (sentiment IN ('positive','neutral','mixed','negative','distressed')),
    next_action_hint    TEXT NOT NULL CHECK (next_action_hint IN ('no_action','capa_trigger','callback','escalate','wrong_person')),
    confidence          REAL NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
    llm_provider        TEXT NOT NULL,
    llm_model           TEXT NOT NULL,
    tokens_in           INT,
    tokens_out          INT,
    cached_tokens_in    INT,
    cost_usd            NUMERIC(10,6),
    generated_at        TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_call_summary_request  ON TelephonyProvider.call_summary(request_id);
CREATE INDEX IF NOT EXISTS idx_call_summary_specialist   ON TelephonyProvider.call_summary(specialist_id, generated_at DESC);
CREATE INDEX IF NOT EXISTS idx_call_summary_customer ON TelephonyProvider.call_summary(customer_id, generated_at DESC);

-- ===========================================================================
-- 5. Ownership transfer (post-move: ensure voc_telephony owns the moved tables
--    so default privileges + future ALTERs flow through cleanly)
-- ===========================================================================
ALTER TABLE TelephonyProvider.call_recording  OWNER TO voc_telephony;
ALTER TABLE TelephonyProvider.transcript      OWNER TO voc_telephony;
ALTER SEQUENCE TelephonyProvider.call_recording_recording_id_seq OWNER TO voc_telephony;
ALTER SEQUENCE TelephonyProvider.transcript_transcript_id_seq    OWNER TO voc_telephony;
-- call_summary already owned by voc_telephony via schema AUTHORIZATION

-- ===========================================================================
-- 6. GRANTs — single-writer canon
--    Primary writer: voc_telephony (all 3 tables)
--    Transitional exception: voc_orchestrator (INSERT on call_recording + transcript)
-- ===========================================================================

GRANT USAGE ON SCHEMA TelephonyProvider TO voc_telephony;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA TelephonyProvider TO voc_telephony;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA TelephonyProvider TO voc_telephony;
ALTER DEFAULT PRIVILEGES IN SCHEMA TelephonyProvider GRANT ALL ON TABLES    TO voc_telephony;
ALTER DEFAULT PRIVILEGES IN SCHEMA TelephonyProvider GRANT ALL ON SEQUENCES TO voc_telephony;

-- ---------------------------------------------------------------------------
-- Transitional exception: voc_orchestrator's live S3-paste hot path inside
-- src/services/voc_orchestrator/routes/recording.py writes call_recording +
-- transcript inline. Documented in spec §6. M16 voc_complaints rebuild
-- refactors to async dispatch and retires this grant.
-- G-guard G1 enforces the EXACT writer-set {voc_telephony, voc_orchestrator}.
-- ---------------------------------------------------------------------------
GRANT USAGE ON SCHEMA TelephonyProvider TO voc_orchestrator;
GRANT INSERT, UPDATE ON TelephonyProvider.call_recording TO voc_orchestrator;
GRANT INSERT, UPDATE ON TelephonyProvider.transcript     TO voc_orchestrator;
GRANT USAGE ON SEQUENCE TelephonyProvider.call_recording_recording_id_seq TO voc_orchestrator;
GRANT USAGE ON SEQUENCE TelephonyProvider.transcript_transcript_id_seq    TO voc_orchestrator;
-- NOTE: voc_orchestrator deliberately gets NO INSERT on TelephonyProvider.call_summary
-- (canon single-writer for the new table).

-- ---------------------------------------------------------------------------
-- REVOKE inline writes from legacy worker roles (voc_stt_worker, voc_cdr_import).
-- These workers will be redeployed under voc_telephony credentials in the same
-- release. Until then they retain SELECT for read-only compat.
-- ---------------------------------------------------------------------------
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA TelephonyProvider FROM voc_stt_worker;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA TelephonyProvider FROM voc_cdr_import;

-- ===========================================================================
-- 7. Reader fan-out — SELECT to all voc_* readers
-- ===========================================================================
GRANT USAGE ON SCHEMA TelephonyProvider TO
  voc_llm_extract, voc_case_summary, voc_specialist_sync, voc_sheet_sync,
  voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker, voc_cdr_import,
  voc_email_dispatch, voc_specialist_360, voc_coc_catalog, voc_hub_org,
  voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_customer_360,
  voc_training;

GRANT SELECT ON ALL TABLES IN SCHEMA TelephonyProvider TO
  voc_llm_extract, voc_case_summary, voc_specialist_sync, voc_sheet_sync,
  voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker, voc_cdr_import,
  voc_email_dispatch, voc_specialist_360, voc_coc_catalog, voc_hub_org,
  voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_customer_360,
  voc_training;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_telephony IN SCHEMA TelephonyProvider
  GRANT SELECT ON TABLES TO
    voc_llm_extract, voc_case_summary, voc_specialist_sync, voc_sheet_sync,
    voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker, voc_cdr_import,
    voc_email_dispatch, voc_specialist_360, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_customer_360,
    voc_training;

REVOKE ALL ON SCHEMA TelephonyProvider FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA TelephonyProvider FROM PUBLIC;

-- ===========================================================================
-- 8. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name) VALUES ('061_ozonetel_init') ON CONFLICT DO NOTHING;

COMMIT;
