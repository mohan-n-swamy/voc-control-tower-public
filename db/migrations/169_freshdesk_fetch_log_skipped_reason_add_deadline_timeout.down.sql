-- 169 DOWN: revert freshdesk_recent.fetch_log skipped_reason CHECK to the 067 enum
-- (drop run_deadline + timeout). WARNING: if any fetch_log rows already carry
-- 'run_deadline' or 'timeout', this ADD CONSTRAINT will FAIL — clean them first:
--   DELETE FROM freshdesk_recent.fetch_log WHERE skipped_reason IN ('run_deadline','timeout');
-- (house procedure — migrate.sh is forward-only; run this .down.sql manually via psql.)

BEGIN;

DO $$
DECLARE
    con_name TEXT;
BEGIN
    SELECT c.conname INTO con_name
    FROM   pg_constraint c
    JOIN   pg_class      t ON t.oid = c.conrelid
    JOIN   pg_namespace  n ON n.oid = t.relnamespace
    WHERE  n.nspname = 'freshdesk_recent'
      AND  t.relname = 'fetch_log'
      AND  c.contype = 'c'
      AND  pg_get_constraintdef(c.oid) ILIKE '%skipped_reason%'
    LIMIT 1;

    IF con_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE freshdesk_recent.fetch_log DROP CONSTRAINT %I', con_name);
    END IF;
END $$;

ALTER TABLE freshdesk_recent.fetch_log
    ADD CONSTRAINT fetch_log_skipped_reason_check CHECK (
        skipped_reason IS NULL OR skipped_reason IN (
            'last4_low_entropy', 'nri_phone', 'null_phone',
            'orphan_request_id', 'fd_5xx', 'fd_429', 'fd_4xx_auth',
            'unknown_error'
        )
    );

COMMIT;
