-- NULL means this period predates evidence capture and needs a worker refresh.
BEGIN;
ALTER TABLE golden_flow.order_detail ADD COLUMN IF NOT EXISTS evidence jsonb;
COMMENT ON COLUMN golden_flow.order_detail.evidence IS
    'Versioned source evidence and rules from the rollup refresh. All serialized timestamps are explicit IST. NULL = not captured.';
INSERT INTO migrations.applied(name) VALUES ('232_golden_flow_evidence') ON CONFLICT DO NOTHING;
COMMIT;
