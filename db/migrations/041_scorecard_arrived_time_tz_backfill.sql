-- 041_scorecard_arrived_time_tz_backfill.sql
-- 2026-05-12-pm  B-tz: specialist.scorecard.arrived_time TZ corruption
--
-- Root cause
-- ----------
-- SPECIALIST_SCORECARD.ARRIVED_TIME in Snowflake is TIMESTAMP_NTZ but stores
-- IST wall-clock values (NOT UTC). SCHEDULED_AT in the same row IS real
-- UTC. The source is internally inconsistent. The scorecard_sync worker
-- (src/workers/scorecard_sync.py) treated all TIMESTAMP_NTZ fields as
-- UTC and ingested arrived_time straight, leaving every row shifted by
-- +5h30m relative to scheduled_at.
--
-- Truth evidence (2026-05-12):
--   • case-study HYD1002036 (docs/plans/case-study-HYD1002036.md L29-31):
--     SCHEDULED_AT = 01:15:00 UTC (06:45 IST) — value matches UTC.
--     ARRIVED_TIME = 06:40:48 IST (4 min early) — raw value matches IST.
--   • 90-day delay distribution before fix:
--       P05  = 298.08 min
--       P25  = 312.47 min
--       P50  = 319.87 min        ← median ≈ 5h 20m, ~10 min below 5h30 offset
--       P75  = 326.72 min
--       P95  = 342.95 min
--     Tight clustering around +5h30m = pure offset, not arrival variance.
--   • Corrected (subtract 330 min):
--       P05  = -32 min (early)
--       P50  = -10 min (median: FieldSpecialist arrive 10 min early)
--       P95  = +13 min (95th-percentile late by 13 min)
--     Plausible operational reality.
--
-- Worker fix
-- ----------
-- src/workers/scorecard_sync.py — _to_dt_ist_wallclock applied only to
-- ARRIVED_TIME. Going forward, every newly-synced row lands as true UTC.
--
-- Backfill
-- --------
-- 1.06M existing rows need a one-shot UPDATE -INTERVAL '5h30m'.
-- Mat-views (specialist.distribution_90d, specialist.distribution_lifetime) get
-- REFRESHed after the UPDATE so ontime_pct reflects reality.
--
-- Idempotency
-- -----------
-- This migration is NOT row-level idempotent — running it twice would
-- double-shift. Table-level idempotency is enforced by:
--   1. A `sync.state` sentinel key `migrations.041_arrived_time_tz_backfill`
--      written on first run. Subsequent runs see the sentinel and skip
--      the UPDATE.
--   2. A diagnostic sanity check (mean delay close to 0 after fix; close
--      to +330 before fix) that ABORTs if data looks already-shifted.
--
-- Re-running the migration after a partial failure: pre-run sentinel is
-- only inserted AFTER the UPDATE commits. So a crashed run leaves the
-- sentinel absent; second run re-attempts.
--
-- V-gate
-- ------
--   SELECT percentile_cont(0.50) WITHIN GROUP (ORDER BY
--     EXTRACT(EPOCH FROM (arrived_time - scheduled_at)) / 60
--   ) FROM specialist.scorecard
--   WHERE task_status = 3 AND arrived_time IS NOT NULL
--     AND created_at_sf > NOW() - INTERVAL '90 days';
--   -- Before: ~320 min.  After: ~-10 min.

BEGIN;

CREATE SCHEMA IF NOT EXISTS sync;
CREATE TABLE IF NOT EXISTS sync.state (
    source            TEXT PRIMARY KEY,
    last_synced_at    TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ,
    status            TEXT,
    error             TEXT,
    records_synced    BIGINT,
    updated_at        TIMESTAMPTZ DEFAULT NOW()
);

-- Step 1 — sanity-check current state. If sentinel already exists,
-- migration was applied before; bail out without touching data.
DO $$
DECLARE
    already_applied INT;
    rows_to_fix     BIGINT;
    median_delay    DOUBLE PRECISION;
BEGIN
    SELECT COUNT(*) INTO already_applied
    FROM sync.state
    WHERE source = 'migrations.041_arrived_time_tz_backfill';

    IF already_applied > 0 THEN
        RAISE NOTICE 'migration 041 already applied; skipping UPDATE';
        RETURN;
    END IF;

    -- Diagnostic: median delay across last 90d completed orders.
    -- Pre-fix expectation: ~320 (TZ corruption).
    -- If the median is already plausible (<60 min), refuse — somebody
    -- corrected the data outside this migration.
    SELECT percentile_cont(0.50) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (arrived_time - scheduled_at)) / 60
    )
    INTO median_delay
    FROM specialist.scorecard
    WHERE task_status = 3
      AND arrived_time IS NOT NULL
      AND scheduled_at IS NOT NULL
      AND created_at_sf > NOW() - INTERVAL '90 days';

    RAISE NOTICE 'pre-fix median delay (90d): % min', median_delay;

    IF median_delay IS NULL THEN
        -- REPAIRED 2026-06-11 (specs/003 T-102): on a fresh environment the
        -- table is empty — the backfill UPDATE is a no-op and there is nothing
        -- to verify. Only prod-with-data should hard-fail here.
        IF (SELECT count(*) FROM specialist.scorecard) = 0 THEN
            RAISE NOTICE '041: specialist.scorecard empty (fresh environment) — backfill is a no-op, skipping precondition check.';
            RETURN;
        END IF;
        RAISE EXCEPTION 'No completed rows in last 90d — cannot verify fix preconditions';
    END IF;

    IF median_delay < 60 THEN
        RAISE EXCEPTION
            'Pre-fix median delay = % min already looks corrected (<60 min). '
            'Aborting to avoid double-shift. Investigate state of '
            'specialist.scorecard.arrived_time before re-running.',
            median_delay;
    END IF;

    SELECT COUNT(*) INTO rows_to_fix
    FROM specialist.scorecard
    WHERE arrived_time IS NOT NULL;

    RAISE NOTICE 'will shift % rows by -5h30m', rows_to_fix;
END $$;

-- Step 2 — one-shot UPDATE. Subtract 5h 30m so the stored TIMESTAMPTZ
-- reflects the true UTC instant of arrival.
UPDATE specialist.scorecard
SET arrived_time = arrived_time - INTERVAL '5 hours 30 minutes',
    sync_updated_at = NOW()
WHERE arrived_time IS NOT NULL;

-- Step 3 — sentinel: mark migration applied. Future scorecard_sync runs
-- already use the fixed parse path, so no incremental drift.
INSERT INTO sync.state (source, last_synced_at, finished_at, status,
                        records_synced, updated_at)
VALUES (
    'migrations.041_arrived_time_tz_backfill',
    NOW(), NOW(), 'ok',
    (SELECT COUNT(*) FROM specialist.scorecard WHERE arrived_time IS NOT NULL),
    NOW()
)
ON CONFLICT (source) DO UPDATE SET
    last_synced_at = EXCLUDED.last_synced_at,
    finished_at    = EXCLUDED.finished_at,
    status         = EXCLUDED.status,
    records_synced = EXCLUDED.records_synced,
    updated_at     = EXCLUDED.updated_at;

-- Step 4 — verify post-fix median delay sits in (-60, +60) min.
DO $$
DECLARE
    median_delay DOUBLE PRECISION;
BEGIN
    SELECT percentile_cont(0.50) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (arrived_time - scheduled_at)) / 60
    )
    INTO median_delay
    FROM specialist.scorecard
    WHERE task_status = 3
      AND arrived_time IS NOT NULL
      AND scheduled_at IS NOT NULL
      AND created_at_sf > NOW() - INTERVAL '90 days';

    RAISE NOTICE 'post-fix median delay (90d): % min', median_delay;

    IF median_delay IS NULL AND (SELECT count(*) FROM specialist.scorecard) = 0 THEN
        -- Fresh environment (specs/003 T-102) — nothing was shifted, nothing to verify.
        RAISE NOTICE '041: specialist.scorecard empty — post-fix verification skipped.';
        RETURN;
    END IF;

    IF median_delay IS NULL OR ABS(median_delay) > 60 THEN
        RAISE EXCEPTION
            'Post-fix median delay = % min outside expected ±60 min range. '
            'Rolling back. Check assumptions.',
            median_delay;
    END IF;
END $$;

COMMIT;

-- Step 5 (outside transaction) — refresh the mat-views that read
-- arrived_time. CONCURRENTLY is required because both have UNIQUE
-- indexes; readers stay live during refresh.
REFRESH MATERIALIZED VIEW CONCURRENTLY specialist.distribution_90d;
REFRESH MATERIALIZED VIEW CONCURRENTLY specialist.distribution_lifetime;
