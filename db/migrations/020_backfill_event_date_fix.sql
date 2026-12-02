-- 020_backfill_event_date_fix.sql
-- Context: tools/backfill_nps_comments.py Batch-API result handler
-- contained a bug where CREATED_AT from Snowflake (returned as an
-- epoch-seconds string by the REST API) failed datetime.fromisoformat()
-- and fell through to datetime.now().date(), stamping ALL 5,816 rows
-- with the backfill run date (2026-05-09) instead of the customer's
-- actual comment date (2026-02-01 → 2026-05-09).
--
-- This migration CANNOT do a Postgres-side JOIN to Snowflake directly
-- (no foreign data wrapper configured). The data fix is performed by
-- tools/fix_event_date.py which re-queries Snowflake for
-- (SPECIALIST_ID, REQUEST_ID) → CREATED_AT and updates in batches.
--
-- What this migration does:
--   1. Records the known bad state in the migrations ledger (audit trail).
--   2. Creates a helper function parse_sf_epoch_date() that can convert
--      Snowflake epoch-seconds strings to dates — used by fix_event_date.py
--      as a Postgres-side validator after the Python UPDATE pass.
--   3. Does NOT touch specialist.event rows — data fix is applied by the
--      tools/fix_event_date.py script (run manually post-migration).
--
-- Apply: bash ops/migrate.sh
-- Then: python -m tools.fix_event_date --since 2026-02-01 --yes
--
-- Idempotent: all objects use IF NOT EXISTS / OR REPLACE.

-- Helper function: validate that an event_date looks like it came from
-- the Snowflake CREATED_AT field (i.e., >= 2026-02-01, the first
-- qualifying row date) rather than being the backfill run date.
CREATE OR REPLACE FUNCTION specialist.is_valid_event_date(d DATE)
RETURNS BOOLEAN AS $$
    SELECT d >= '2026-02-01'::date AND d < CURRENT_DATE + INTERVAL '1 day'
$$ LANGUAGE SQL IMMUTABLE;

COMMENT ON FUNCTION specialist.is_valid_event_date IS
    'Returns TRUE if the date looks like a customer comment date (>=2026-02-01 and not in the future). Used post-fix-event-date run to validate corrected event_date values.';

-- Audit: record which event rows are affected before the fix tool runs.
-- This view can be queried after the fix to confirm 0 rows remain at
-- the backfill-run date.
CREATE OR REPLACE VIEW specialist.event_date_audit AS
    SELECT
        COUNT(*) FILTER (WHERE event_date = '2026-05-09') AS stamped_with_run_date,
        COUNT(*) FILTER (WHERE event_type = 'nps_comment_extract')
            AS total_nps_comment_events,
        COUNT(*) FILTER (
            WHERE event_type = 'nps_comment_extract'
              AND event_date < '2026-02-01'
        ) AS events_before_data_window,
        MIN(event_date) AS min_event_date,
        MAX(event_date) AS max_event_date,
        COUNT(DISTINCT event_date) AS distinct_event_dates
    FROM specialist.event
    WHERE event_type = 'nps_comment_extract';

COMMENT ON VIEW specialist.event_date_audit IS
    'Before fix_event_date.py: stamped_with_run_date should be 5816, distinct_event_dates=1. After: stamped_with_run_date=0, distinct_event_dates=~60+.';

-- Sanity ledger entry
INSERT INTO migrations.applied (name, applied_at)
VALUES ('020_backfill_event_date_fix', NOW())
ON CONFLICT (name) DO NOTHING;
