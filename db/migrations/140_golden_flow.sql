-- 140_golden_flow.sql — Golden Flow v2 rollup storage (spec 061)
-- Wide-format mirrors voc_metrics (mig 086). Writer: voc_metrics_writer (reused single-writer
-- role — golden_flow.* is a NEW surface; voc_metrics single-writer canon is untouched).
BEGIN;

CREATE SCHEMA IF NOT EXISTS golden_flow;

CREATE TABLE IF NOT EXISTS golden_flow.rollup (
    period_type      TEXT        NOT NULL CHECK (period_type IN ('week','month')),
    period_start     DATE        NOT NULL,
    dimension        TEXT        NOT NULL CHECK (dimension IN ('overall','city','channel')),
    dimension_value  TEXT        NOT NULL,
    metric_key       TEXT        NOT NULL,
    metric_value     NUMERIC,
    sample_size      INTEGER,
    computed_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (period_type, period_start, dimension, dimension_value, metric_key)
);

COMMENT ON TABLE golden_flow.rollup IS
  'Golden Flow v2 weekly/monthly rollups (spec 061). period_start = ISO Monday (week) or 1st (month), IST. '
  'metric_keys: total_requests denominator golden_count golden_pct g1_count..g8_count dpmo_g1..dpmo_g8 '
  'nps_responses g8_responses response_rate_pct d1_count d2_count d3_count nonfatal_complaint_count diagnostic_any_count. '
  'sample_size = denominator (orders completed) for ALL keys; DPMO base is always orders completed (spec 061, 2026-07-07). '
  'nps_responses/g8_responses carry the survey responder COUNT as context.';

GRANT USAGE ON SCHEMA golden_flow TO voc_metrics_writer, voc_orchestrator;
GRANT SELECT, INSERT, UPDATE ON golden_flow.rollup TO voc_metrics_writer;
GRANT SELECT ON golden_flow.rollup TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('140_golden_flow')
ON CONFLICT DO NOTHING;

COMMIT;
