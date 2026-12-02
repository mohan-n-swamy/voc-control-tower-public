-- Migration 097: CDR-native transcript + LLM summary tables
--
-- Context: 3,727 answered CDR rows in cdr.import_row have call_status='Answered'
-- and talk_time_s > 0 but zero have queue_id (B2B outbound calls outside the
-- NPS callback queue). The existing TelephonyProvider.transcript and TelephonyProvider.call_summary
-- tables require a queue_id FK — unusable for these CDR-only calls.
--
-- Solution: parallel tables keyed on cdr.import_row_id (no queue_id dependency).
-- Worker: src/workers/cdr_stt_llm_backfill.py
-- API:    /v1/voc/case/{id}/call-attempts returns transcript + summary fields.
--
-- Idempotent: IF NOT EXISTS guards on all CREATE statements.

-- ─── cdr.call_transcript ──────────────────────────────────────────────────────
-- One row per answered CDR call that has been STT-processed.
-- file_hash UNIQUE prevents re-spending on duplicate recordings.

CREATE TABLE IF NOT EXISTS cdr.call_transcript (
  transcript_id      BIGSERIAL PRIMARY KEY,
  import_row_id      BIGINT NOT NULL REFERENCES cdr.import_row(import_row_id) ON DELETE CASCADE,
  file_hash          TEXT NOT NULL,            -- SHA-256 of MP3 bytes (dedup key)
  raw_text           TEXT,                     -- full labeled transcript (Agent/Customer)
  raw_text_redacted  TEXT,                     -- PII-scrubbed version fed to LLM
  language           TEXT DEFAULT 'en',
  stt_provider       TEXT,                     -- 'groq' | 'openai'
  stt_model          TEXT,
  duration_s         INTEGER,
  transcribed_at     TIMESTAMPTZ DEFAULT NOW(),
  purge_at           TIMESTAMPTZ               -- set to NOW() + 90d at insert
);

-- One transcript per CDR row (1:1)
CREATE UNIQUE INDEX IF NOT EXISTS uidx_cdr_transcript_row
  ON cdr.call_transcript(import_row_id);

-- Hash-based dedup across files (same recording fetched twice = one STT call)
CREATE UNIQUE INDEX IF NOT EXISTS uidx_cdr_transcript_hash
  ON cdr.call_transcript(file_hash);

-- ─── cdr.call_summary_llm ────────────────────────────────────────────────────
-- One row per answered CDR call that has been LLM-summarized.
-- import_row_id UNIQUE prevents double-summarizing.

CREATE TABLE IF NOT EXISTS cdr.call_summary_llm (
  summary_id         BIGSERIAL PRIMARY KEY,
  import_row_id      BIGINT NOT NULL REFERENCES cdr.import_row(import_row_id) ON DELETE CASCADE,
  transcript_id      BIGINT REFERENCES cdr.call_transcript(transcript_id) ON DELETE CASCADE,
  summary_text       TEXT,                     -- 1-3 sentence BLUF summary
  call_outcome       TEXT,                     -- enum: resolved | escalated | callback_needed | no_contact
  customer_sentiment TEXT,                     -- enum: positive | neutral | negative
  key_issues         JSONB,                    -- array of short issue strings (max 5)
  tokens_in          INTEGER,
  tokens_out         INTEGER,
  cost_usd           NUMERIC(10,6),
  synthesized_at     TIMESTAMPTZ DEFAULT NOW()
);

-- One summary per CDR row (1:1)
CREATE UNIQUE INDEX IF NOT EXISTS uidx_cdr_summary_row
  ON cdr.call_summary_llm(import_row_id);

-- ─── Grants ──────────────────────────────────────────────────────────────────
-- voc_orchestrator: read-only for the /call-attempts API endpoint
GRANT USAGE ON SCHEMA cdr TO voc_orchestrator;
GRANT SELECT ON cdr.call_transcript, cdr.call_summary_llm TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE cdr.call_transcript_transcript_id_seq TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE cdr.call_summary_llm_summary_id_seq TO voc_orchestrator;

-- voc_cdr_worker: write role for the backfill worker (src/workers/cdr_stt_llm_backfill.py)
-- This role does not exist yet; create if absent, then grant.
-- Workers connect via DATABASE_URL (voc_orchestrator), so we grant INSERT to that role.
-- Note: voc_orchestrator already has USAGE on cdr schema (from migration 096).
GRANT INSERT, UPDATE, SELECT ON cdr.call_transcript, cdr.call_summary_llm TO voc_orchestrator;
GRANT USAGE ON SEQUENCE cdr.call_transcript_transcript_id_seq TO voc_orchestrator;
GRANT USAGE ON SEQUENCE cdr.call_summary_llm_summary_id_seq TO voc_orchestrator;
