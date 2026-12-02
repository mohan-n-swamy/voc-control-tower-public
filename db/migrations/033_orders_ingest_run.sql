-- 033_orders_ingest_run.sql
-- Run ledger for the orders_sync worker (E4 — orders.b2c_demographics mirror).
--
-- Sole writer: `orders_sync` worker (nightly 04:00 IST).
-- mode values:  'nightly' | 'full_resync'
-- status values: 'running' | 'ok' | 'partial' | 'error' | 'dry_run'
--
-- V-gate: SELECT * FROM orders.ingest_run ORDER BY started_at DESC LIMIT 1
--   → most-recent run; status IN ('ok','partial') and finished_at IS NOT NULL after normal run.
-- G-guard: orders.ingest_run.status='error' for last 24h → investigate orders_sync logs.
--
-- orders schema created by 029_specialist_360_schema.sql — already exists.

CREATE TABLE IF NOT EXISTS orders.ingest_run (
    run_id          BIGSERIAL PRIMARY KEY,
    source          TEXT NOT NULL DEFAULT 'snowflake:GOLD.B2C.AT_HOME_ORDERS',
    mode            TEXT NOT NULL,              -- 'nightly' | 'full_resync'
    started_at      TIMESTAMPTZ NOT NULL,
    finished_at     TIMESTAMPTZ,
    rows_read       INT,
    rows_upserted   INT,
    rows_skipped    INT,
    status          TEXT NOT NULL DEFAULT 'running',
    -- 'running' | 'ok' | 'partial' | 'error' | 'dry_run'
    error           TEXT                        -- set when status='error'
);

CREATE INDEX IF NOT EXISTS idx_orders_ingest_run_started
    ON orders.ingest_run(started_at DESC);
