-- 187_user_registry_is_active.down.sql — rollback of 187
BEGIN;
DROP INDEX IF EXISTS training.idx_user_registry_active_spine;
ALTER TABLE training.user_registry DROP COLUMN IF EXISTS is_active;
COMMIT;
