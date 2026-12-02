-- Current main lab per hub, refreshed nightly from 28 days of requests.
BEGIN;

CREATE TABLE ops_tower.hub_lab (
    hub_id      BIGINT PRIMARY KEY,
    lab_id      INT NOT NULL,
    requests    INT NOT NULL CHECK (requests > 0),
    share       NUMERIC NOT NULL CHECK (share > 0 AND share <= 1),
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE ops_tower.source_pull DROP CONSTRAINT source_pull_source_key_check;
ALTER TABLE ops_tower.source_pull ADD CONSTRAINT source_pull_source_key_check
    CHECK (source_key IN ('citadel_results', 'citadel_receipts', 'lab_queue',
                         'golden_flow', 'wbr_order_fact', 'logistics_legs',
                         'tracer', 'line_engine', 'hub_lab'));

GRANT SELECT, INSERT, UPDATE, DELETE ON ops_tower.hub_lab TO voc_metrics_writer;
GRANT SELECT ON ops_tower.hub_lab TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('236_ops_tower_hub_lab') ON CONFLICT DO NOTHING;

COMMIT;
