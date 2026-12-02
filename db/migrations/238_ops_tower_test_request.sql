-- 238_ops_tower_test_request.sql — one TEST population for every tower path (spec 219, 2026-09-27).
--
-- ops_tower.test_request holds TOWER_TEST_REQUESTS (src/lib/wbr_test_filter.tower_test_cte: the
-- WBR rule plus the tower's documented extension) for the window of the last hub sync. The hub
-- worker replaces it each night; late share, VPP and the tracer read it, and the 10-minute lab pull
-- reads its orders in ops_tower.test_order (D-B: the intraday jobs never build the set in Snowflake).
-- Writer voc_metrics_writer; reader voc_orchestrator. No state column, so no codes.
--
-- Tube outcome 1895 'Test order' (E1a: place 18, tube outcome): the tracer closes an open case
-- whose request is TEST with this outcome and an append-only event, never a delete.
BEGIN;

CREATE TABLE ops_tower.test_request (
    request_id   TEXT        PRIMARY KEY,   -- OMS alnum request id, e.g. HYD9000123
    last_seen_on DATE,                      -- newest scorecard-row or task day behind the call; NULL = undated
    computed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE ops_tower.test_request IS
  'TEST orders (TOWER_TEST_REQUESTS, src/lib/wbr_test_filter) for the last hub-sync window; replaced each run.';
COMMENT ON COLUMN ops_tower.test_request.last_seen_on IS
  'Newest day of the scorecard row or task that made the request TEST, as stored in Snowflake; NULL when undated. The live lab pull embeds only ids whose day can fall in its window (TEST_SINCE_MARGIN).';

GRANT SELECT, INSERT, DELETE ON ops_tower.test_request TO voc_metrics_writer;
GRANT SELECT ON ops_tower.test_request TO voc_orchestrator;

-- The OMS order ids of those requests, mapped through Citadel SAMPLES in the same nightly statement
-- (wbr_test_filter.tower_test_orders_cte). The 10-minute lab pull embeds them and matches them on
-- TEST_SAMPLE_MAPPING.OMS_ORDER_ID, so it scans no SAMPLES (verifier round 1: +0.42 GB a run keyed by
-- request). Replaced with its request rows (ON DELETE CASCADE); last_seen_on is the request's.
CREATE TABLE ops_tower.test_order (
    request_id TEXT NOT NULL REFERENCES ops_tower.test_request (request_id) ON DELETE CASCADE,
    order_id   TEXT NOT NULL,   -- OMS order id, 11 alnum characters
    PRIMARY KEY (request_id, order_id)
);
COMMENT ON TABLE ops_tower.test_order IS
  'Orders of the TEST requests in ops_tower.test_request (src/lib/wbr_test_filter); replaced with them each run.';

GRANT SELECT, INSERT, DELETE ON ops_tower.test_order TO voc_metrics_writer;
GRANT SELECT ON ops_tower.test_order TO voc_orchestrator;

INSERT INTO ops_tower.code (code, place, place_name, alias, description, sort_order)
VALUES (1895, 18, 'tube outcome', 'Test order',
        'Closed by the tracer: the order is TEST (src/lib/wbr_test_filter)', 95);

ALTER TABLE ops_tower.vial_case_tube
    DROP CONSTRAINT vial_case_tube_outcome_code_check;
ALTER TABLE ops_tower.vial_case_tube
    ADD CONSTRAINT vial_case_tube_outcome_code_check
    CHECK (outcome_code IS NULL OR outcome_code BETWEEN 1810 AND 1895);

INSERT INTO migrations.applied(name) VALUES ('238_ops_tower_test_request') ON CONFLICT DO NOTHING;

COMMIT;
