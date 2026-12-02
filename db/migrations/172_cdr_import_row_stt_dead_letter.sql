-- 172_cdr_import_row_stt_dead_letter.sql
-- Found 2026-07-22 via first live voc-ct-cdr-stt-backfill run: the STT
-- backfill selects oldest-first (ORDER BY import_row_id ASC) with no failure
-- marker, so ~2.7K May-era rows whose recording URLs are permanently 403
-- (host-locked bucket, documented 2026-05-16) were re-selected and re-failed
-- every run — starving all NEW rows (whose URLs fetch fine, verified live).
--
-- Fix: dead-letter column. cdr_stt_llm_backfill sets stt_download_failed_at
-- when the recording download 403s, and its row selectors skip marked rows.
--
-- Idempotent (IF NOT EXISTS; GRANT re-runs fine).

BEGIN;

ALTER TABLE cdr.import_row
    ADD COLUMN IF NOT EXISTS stt_download_failed_at timestamptz;

-- voc_orchestrator runs the backfill unit (DATABASE_URL in the unit file) and
-- must be able to set the marker.
GRANT UPDATE ON cdr.import_row TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('172_cdr_import_row_stt_dead_letter')
ON CONFLICT (name) DO NOTHING;

COMMIT;
