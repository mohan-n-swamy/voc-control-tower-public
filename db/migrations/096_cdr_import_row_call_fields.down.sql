-- Reverses 096_cdr_import_row_call_fields.sql
-- Drops the five call-metadata columns added to cdr.import_row,
-- the partial index on (customer_phone, call_started_at),
-- and the voc_orchestrator grants on the cdr schema.
-- Safe to re-run: DROP ... IF EXISTS throughout.
--
-- Data note: dropping these columns permanently destroys any imported
-- call_status / call_started_at / talk_time_s / agent_name / agent_email
-- data. Only apply in a rollback drill on a non-production database.

BEGIN;

-- 1. Drop the partial index added by 096
DROP INDEX IF EXISTS cdr.idx_cdr_row_phone_answered;

-- 2. Remove the five added columns
ALTER TABLE cdr.import_row
    DROP COLUMN IF EXISTS call_status,
    DROP COLUMN IF EXISTS call_started_at,
    DROP COLUMN IF EXISTS talk_time_s,
    DROP COLUMN IF EXISTS agent_name,
    DROP COLUMN IF EXISTS agent_email;

-- 3. Revoke the voc_orchestrator grants on cdr schema and tables
--    (Note: 097 also grants USAGE on cdr to voc_orchestrator;
--     only revoke if 097 has already been rolled back. Ordering:
--     run 097.down.sql before 096.down.sql to avoid FK issues.)
REVOKE SELECT ON cdr.import_row, cdr.import_file FROM voc_orchestrator;
REVOKE USAGE ON SCHEMA cdr FROM voc_orchestrator;

COMMIT;
