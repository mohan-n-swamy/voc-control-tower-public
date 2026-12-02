-- 169: freshdesk_recent.fetch_log — add 'run_deadline' + 'timeout' to skipped_reason CHECK enum.
--
-- BUG (found by §9.6 adversarial-verify 2026-07-21, live on prod since the deadline feature landed):
--   src/workers/freshdesk_recent_sync.py writes skipped_reason='run_deadline' (deadline path, ~line 1048)
--   and skipped_reason='timeout' (per-customer timeout path, ~line 1109). Neither value is in the
--   067 CHECK enum → every such INSERT raised a CHECK violation → caught + rolled back (lines 1073-1079)
--   → NO fetch_log row written. Deadline-skipped/timed-out customers had no durable audit row and were
--   re-selected every cycle (interaction.latest IS NULL), starving the batch tail while the run summary
--   falsely reported ok:true.
--
-- Fix: replace the inline CHECK with a named constraint that includes both values.
-- Idempotent: drops any existing skipped_reason CHECK on the table first (name-agnostic), re-adds named.

BEGIN;

-- Drop the existing (auto-named) skipped_reason CHECK constraint(s), whatever they are called.
-- Loop over ALL matching constraints (not LIMIT 1) so a stray second CHECK can't survive and
-- keep rejecting run_deadline after this migration. (§9.6 fix-verify finding, 2026-07-22.)
DO $$
DECLARE
    con_name TEXT;
BEGIN
    FOR con_name IN
        SELECT c.conname
        FROM   pg_constraint c
        JOIN   pg_class      t ON t.oid = c.conrelid
        JOIN   pg_namespace  n ON n.oid = t.relnamespace
        WHERE  n.nspname = 'freshdesk_recent'
          AND  t.relname = 'fetch_log'
          AND  c.contype = 'c'
          AND  pg_get_constraintdef(c.oid) ILIKE '%skipped_reason%'
          AND  pg_get_constraintdef(c.oid) NOT ILIKE '%run_deadline%'   -- skip if already migrated
    LOOP
        EXECUTE format('ALTER TABLE freshdesk_recent.fetch_log DROP CONSTRAINT %I', con_name);
    END LOOP;
END $$;

-- Re-add as a named constraint including run_deadline + timeout (idempotent: skip if present).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fetch_log_skipped_reason_check'
          AND conrelid = 'freshdesk_recent.fetch_log'::regclass
    ) THEN
        ALTER TABLE freshdesk_recent.fetch_log
            ADD CONSTRAINT fetch_log_skipped_reason_check CHECK (
                skipped_reason IS NULL OR skipped_reason IN (
                    'last4_low_entropy', 'nri_phone', 'null_phone',
                    'orphan_request_id', 'fd_5xx', 'fd_429', 'fd_4xx_auth',
                    'unknown_error',
                    'run_deadline', 'timeout'
                )
            );
    END IF;
END $$;

INSERT INTO migrations.applied(name)
VALUES ('169_freshdesk_fetch_log_skipped_reason_add_deadline_timeout')
ON CONFLICT DO NOTHING;

COMMIT;
