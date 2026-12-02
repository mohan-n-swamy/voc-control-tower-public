BEGIN;

DROP TABLE ops_tower.hub_lab;
DELETE FROM ops_tower.source_pull WHERE source_key = 'hub_lab';
ALTER TABLE ops_tower.source_pull DROP CONSTRAINT source_pull_source_key_check;
ALTER TABLE ops_tower.source_pull ADD CONSTRAINT source_pull_source_key_check
    CHECK (source_key IN ('citadel_results', 'citadel_receipts', 'lab_queue',
                         'golden_flow', 'wbr_order_fact', 'logistics_legs',
                         'tracer', 'line_engine'));
DELETE FROM migrations.applied WHERE name = '236_ops_tower_hub_lab';

COMMIT;
