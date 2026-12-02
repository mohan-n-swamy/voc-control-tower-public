-- Rollback 197 — drop the test-record marking.
-- Safe: is_test is additive and nothing depends on it structurally. The marks
-- themselves are recoverable by re-running the 197 backfill, and the pre-flag
-- snapshot of all 423 specialist.master rows is preserved outside the DB.

BEGIN;

DROP TRIGGER IF EXISTS trg_mark_test_master ON specialist.master;
DROP FUNCTION IF EXISTS specialist.mark_test_master();

DROP INDEX IF EXISTS specialist.idx_master_real_active;
DROP INDEX IF EXISTS people.idx_people_employee_real;
DROP INDEX IF EXISTS training.idx_user_registry_real;

ALTER TABLE specialist.master          DROP COLUMN IF EXISTS is_test;
ALTER TABLE people.employee        DROP COLUMN IF EXISTS is_test;
ALTER TABLE training.user_registry DROP COLUMN IF EXISTS is_test;

DROP FUNCTION IF EXISTS public.looks_like_test_record(TEXT[]);

COMMIT;
