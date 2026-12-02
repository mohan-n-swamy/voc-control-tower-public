-- 204 down — DERIVED from V2-EXIT lld §1: "drops the two indexes, the table, and the
-- ledger row. Does not drop specialist_wbr (owned by migration 200)."
BEGIN;
DROP INDEX IF EXISTS specialist_wbr.idx_outcome_event_specialist_at;
DROP INDEX IF EXISTS specialist_wbr.idx_outcome_event_state;
DROP TABLE IF EXISTS specialist_wbr.outcome_event;
DELETE FROM migrations.applied WHERE name = '204_v2_exit_outcome_event';
COMMIT;
