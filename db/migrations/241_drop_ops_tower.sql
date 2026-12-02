-- 241_drop_ops_tower.sql — retire the Operations Control Tower (spec 219), 2026-10-16.
--
-- Mohan, 2026-10-16: drop the whole tower from VoC — code, UI link, timers, database.
-- Archived first:
--   code  git tags archive/ops-control-tower-main-2026-10-16 (bc4bf95b) and
--         archive/ops-control-tower-branch-2026-10-16 (4042a962, unmerged branch tip)
--   data  VPS /root/archive/ops-tower-2026-10-16.dump (pg_dump -n ops_tower -Fc, 23 tables;
--         sha256 beside it). Restore: pg_restore -d voc_control_tower <dump>
--   units VPS /root/archive/ops-tower-units/ (the six systemd files)
--
-- Migrations 233–239 stay in the tree as history. CASCADE reaches only ops_tower.* objects:
-- nothing outside the schema depends on it (no views, functions or roles were created
-- outside it). The hub_org / specialist_wbr grants that 233 gave voc_metrics_writer are kept:
-- that role is M28's, not the tower's.
BEGIN;

DROP SCHEMA IF EXISTS ops_tower CASCADE;

INSERT INTO migrations.applied(name) VALUES ('241_drop_ops_tower') ON CONFLICT DO NOTHING;

COMMIT;
