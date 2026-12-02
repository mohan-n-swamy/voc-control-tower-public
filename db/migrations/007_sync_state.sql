-- 007_sync_state.sql
-- sync schema: state table for per-source sync watermarks.
-- Written by all cron sync workers; no single sole-writer (multi-writer by design).

CREATE SCHEMA IF NOT EXISTS sync;

-- ============================================================
-- sync.state — per-source sync watermark + health
-- ============================================================
CREATE TABLE IF NOT EXISTS sync.state (
    source          TEXT PRIMARY KEY,                   -- 'snowflake.specialist_master' / 'snowflake.scorecard' / 'sheets.voc' / ...
    last_synced_at  TIMESTAMPTZ,                        -- when last sync completed successfully
    last_record_at  TIMESTAMPTZ,                        -- timestamp of the most recent source record processed
    last_cursor     TEXT,                               -- opaque pagination cursor (source-specific)
    finished_at     TIMESTAMPTZ,                        -- alias for last_synced_at kept for human readability
    status          TEXT,                               -- 'ok' / 'partial' / 'error' / 'running'
    error           TEXT,                               -- last error message if status='error'
    records_synced  INT,
    inserted_at     TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);

INSERT INTO migrations.applied(name) VALUES ('007_sync_state') ON CONFLICT DO NOTHING;
