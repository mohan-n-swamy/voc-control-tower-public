-- 142_golden_flow_prune_stale_channels.down.sql — rollback
-- The deleted stale channel rows are pre-062 artifacts; they cannot be reconstructed
-- (the new worker never emits them). Rollback only removes the ledger row — re-running the
-- pre-062 worker would be the only way to recreate the old buckets, which is not desired.
BEGIN;

DELETE FROM migrations.applied WHERE name = '142_golden_flow_prune_stale_channels';

COMMIT;
