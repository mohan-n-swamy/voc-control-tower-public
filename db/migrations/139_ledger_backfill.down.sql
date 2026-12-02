-- 139_ledger_backfill.down.sql
-- Rollback only the 139 marker. The backfilled rows (033/035/037/107/108/109/127/
-- 130/131/132/133) and the 096/097 rename are NOT reverted — those migrations are
-- genuinely applied to the schema; removing their ledger rows would just re-introduce
-- the drift this migration fixed. If you truly need to undo, do it by hand with full
-- knowledge of why.

BEGIN;
DELETE FROM migrations.applied WHERE name = '139_ledger_backfill';
COMMIT;
