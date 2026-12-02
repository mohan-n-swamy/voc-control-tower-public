-- 143_golden_flow_writer_delete.sql — grant DELETE on golden_flow.rollup to the worker (spec 062)
-- The golden_flow_sync worker (role voc_metrics_writer) gained a self-healing prune step
-- (spec 062 PR #77): before UPSERT it DELETEs a period's channel rows whose dimension_value
-- isn't in the current run's emitted set (so stale/vanished channel buckets can't linger).
-- The role had INSERT + UPDATE (for the UPSERT) but NOT DELETE — backfill 2026-07-07 failed
-- "permission denied for table rollup". Least-privilege: DELETE only on this one table.
BEGIN;

GRANT DELETE ON golden_flow.rollup TO voc_metrics_writer;

INSERT INTO migrations.applied(name)
VALUES ('143_golden_flow_writer_delete')
ON CONFLICT DO NOTHING;

COMMIT;
