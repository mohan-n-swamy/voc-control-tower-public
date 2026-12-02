-- 024_callback_queue_vpp_grooming_recording.sql
--
-- Stage 1 widened flagging + Stage 3 S3 paste recovery state.
-- Adds three columns to nps.callback_queue supporting:
--
--   vpp_text TEXT
--     Verbatim VPP customer comment text (SPECIALIST_NEEDLE_PRICK_EXPERIENCE pain
--     experience field). Carries the raw patient words, not the Wong-Baker score.
--     Nullable — populated only when the VPP row triggers queue insertion.
--
--   grooming_fail BOOLEAN DEFAULT FALSE
--     TRUE when SPECIALIST_APPEARANCE = 'No' (grooming / uniform non-compliance).
--     Part of the widened Stage-1 composite gate:
--       NPS <= 3  OR  VPP bad (vpp_pain_flag)  OR  grooming_fail = TRUE
--     (HLD §3.1a, LLD §2.2 state machine — queue_insert gate).
--
--   recording_stage TEXT
--     Mid-chain reload recovery state for the Stage-3 S3 paste workflow.
--     The investigator pastes an TelephonyProvider S3 mp3 URL on the case page; the backend
--     runs a chained background worker: fetch_audio → STT (Whisper) → LLM extract.
--     Each step writes its stage name here so that a page reload can resume polling
--     from the correct step rather than re-kicking the full chain.
--     Values (LLD §2.2, HLD §5.9 case-page Section 12):
--       'fetching_audio'   — S3 download in progress
--       'transcribing'     — Groq Whisper STT running
--       'paraphrasing'     — LLM extraction (llm_extract_worker) running
--       'done'             — chain complete; transcript + extraction rows written
--       'failed_<step>'    — e.g. 'failed_transcribing' (step suffix = failed step)
--     NULL = not yet in an S3 chain (normal for Paths 1 + 2 pre-recording stage).
--
-- External-complaint columns (external_source, external_url, external_request_id):
--   NOT added here. LLD §7 (migrations table) explicitly defers these to
--   migration 030_callback_queue_external.sql (β migrations, Path 3). Omitting
--   from 024 to stay in strict pilot-α scope. Surfaced as an open question — see
--   report at the bottom of this file.
--
-- Index:
--   Composite partial index on (grooming_fail, vpp_text) filtered to
--   status IN ('pending', 'queued'). Per LLD §2 migration 024 spec.
--   grooming_fail = TRUE scans are the primary access pattern for the widened
--   queue-inspector view; including vpp_text in the index supports covering
--   queries that read the VPP text alongside the fail flag without a heap fetch.
--
-- Grants:
--   voc_orchestrator already has SELECT, INSERT, UPDATE on nps.callback_queue
--   (008_roles_and_grants.sql line 79). No new GRANT required — existing table
--   grant covers new columns automatically in PostgreSQL.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS; CREATE INDEX IF NOT EXISTS.

ALTER TABLE nps.callback_queue
    ADD COLUMN IF NOT EXISTS vpp_text       TEXT,
    ADD COLUMN IF NOT EXISTS grooming_fail  BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS recording_stage TEXT;

-- Composite partial index — grooming/VPP queue inspector pattern
-- (status filter keeps the index small; most rows age out of pending/queued quickly)
CREATE INDEX IF NOT EXISTS idx_cbq_grooming_vpp_active
    ON nps.callback_queue (grooming_fail, vpp_text)
    WHERE status IN ('pending', 'queued');

-- Sanity check
DO $$
DECLARE
    missing TEXT := '';
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'nps' AND table_name = 'callback_queue'
          AND column_name = 'vpp_text'
    ) THEN missing := missing || ' vpp_text'; END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'nps' AND table_name = 'callback_queue'
          AND column_name = 'grooming_fail'
    ) THEN missing := missing || ' grooming_fail'; END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'nps' AND table_name = 'callback_queue'
          AND column_name = 'recording_stage'
    ) THEN missing := missing || ' recording_stage'; END IF;

    IF missing <> '' THEN
        RAISE EXCEPTION '024: columns missing from nps.callback_queue:%', missing;
    ELSE
        RAISE NOTICE '024: nps.callback_queue gained vpp_text, grooming_fail, recording_stage.';
    END IF;
END $$;

-- Record in migrations.applied (idempotency ledger)
INSERT INTO migrations.applied (name, applied_at)
VALUES ('024_callback_queue_vpp_grooming_recording', NOW())
ON CONFLICT (name) DO NOTHING;

-- ── Open question (surfaced, not guessed) ─────────────────────────────────────
-- External-complaint columns (external_source TEXT, external_url TEXT,
-- external_request_id TEXT) referenced in the plan as "Path 3 — Manual external
-- (social media + sleuthed request_id)" are NOT in this migration.
-- LLD §7 explicitly assigns them to migration 030_callback_queue_external.sql
-- (β, deferred). Pilot-α scope = Paths 1 + 2 only. Adding them here without
-- explicit confirmation would widen Path 3 scope prematurely.
-- ─────────────────────────────────────────────────────────────────────────────
