-- 032_training_ingest_run.sql
-- Run-ledger table for the mple_sync worker.
--
-- Choice rationale: option (a) — new training.ingest_run table.
--   Penalty-schema's `penalty.ingest_run` is schema-specific (source, mode values
--   are penalty-domain strings). Reusing it would pollute its source enum and make
--   alerting / auditing ambiguous.  A sibling table under the training schema keeps
--   each ingest domain self-contained — the same pattern used by every other worker
--   in this codebase.  Migration is 20 lines; the benefit (audit trail, error alerting,
--   idempotent watermark) is permanent.
--
-- Sole writer: mple_sync worker (nightly 05:00 IST).
-- Status values: 'running' | 'ok' | 'partial' | 'error' | 'dry_run'
-- Mode values:   'nightly' | 'full_resync'
-- Source values: 'mple_csv:aggregate' | 'mple_csv:history_<type>'
--
-- V-gate: SELECT * FROM training.ingest_run ORDER BY started_at DESC LIMIT 1
--   → most-recent run; status IN ('ok','partial') and finished_at IS NOT NULL after normal run.
-- G-guard: training.ingest_run.status='error' for last 24h → existing email-on-error hook.

-- training schema created by 029_specialist_360_schema.sql — guard is idempotent
CREATE SCHEMA IF NOT EXISTS training;

CREATE TABLE IF NOT EXISTS training.ingest_run (
    run_id          BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL,
    -- 'mple_csv:aggregate' | 'mple_csv:history_roleplay' | etc.
    mode            TEXT NOT NULL,              -- 'nightly' | 'full_resync'
    started_at      TIMESTAMPTZ NOT NULL,
    finished_at     TIMESTAMPTZ,
    rows_read       INT,
    rows_upserted   INT,
    rows_skipped    INT,                        -- CSV rows with missing required fields
    rows_unresolved INT,                        -- employee_code → specialist_id bridge failures
    status          TEXT NOT NULL DEFAULT 'running',
    -- 'running' | 'ok' | 'partial' | 'error' | 'dry_run'
    error           TEXT                        -- first fatal error message, or NULL
);

CREATE INDEX IF NOT EXISTS idx_training_ingest_run_started
    ON training.ingest_run(started_at DESC);

CREATE INDEX IF NOT EXISTS idx_training_ingest_run_status
    ON training.ingest_run(status, started_at DESC);

-- ============================================================
-- Migration ledger
-- ============================================================
INSERT INTO migrations.applied(name) VALUES ('032_training_ingest_run') ON CONFLICT DO NOTHING;
