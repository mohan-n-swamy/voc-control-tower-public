-- The drop is not reversible from SQL. To bring the data back, restore the archive:
--   pg_restore -d voc_control_tower /root/archive/ops-tower-2026-10-16.dump
-- (code: git tag archive/ops-control-tower-main-2026-10-16). This file only clears
-- the ledger row so 241 can be re-applied after a restore.
BEGIN;
DELETE FROM migrations.applied WHERE name = '241_drop_ops_tower';
COMMIT;
