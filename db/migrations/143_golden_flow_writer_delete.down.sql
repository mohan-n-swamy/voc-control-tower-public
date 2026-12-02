-- 143_golden_flow_writer_delete.down.sql — rollback
BEGIN;

REVOKE DELETE ON golden_flow.rollup FROM voc_metrics_writer;
DELETE FROM migrations.applied WHERE name = '143_golden_flow_writer_delete';

COMMIT;
