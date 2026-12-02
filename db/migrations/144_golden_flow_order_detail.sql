BEGIN;

CREATE TABLE IF NOT EXISTS golden_flow.order_detail (
    request_id       TEXT        NOT NULL,
    alnum_request_id TEXT,
    period_type      TEXT        NOT NULL CHECK (period_type IN ('week','month')),
    period_start     DATE        NOT NULL,
    completed_ist    DATE        NOT NULL,
    city             TEXT        NOT NULL,
    channel          TEXT        NOT NULL,
    all_milestones   BOOLEAN     NOT NULL,
    g1               BOOLEAN     NOT NULL DEFAULT FALSE,
    g2               BOOLEAN     NOT NULL DEFAULT FALSE,
    g3               BOOLEAN     NOT NULL DEFAULT FALSE,
    g4               BOOLEAN     NOT NULL DEFAULT FALSE,
    g5               BOOLEAN     NOT NULL DEFAULT FALSE,
    g6               BOOLEAN     NOT NULL DEFAULT FALSE,
    g7               BOOLEAN     NOT NULL DEFAULT FALSE,
    g8               BOOLEAN     NOT NULL DEFAULT FALSE,
    fail_reasons     TEXT        NOT NULL,
    computed_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (period_type, period_start, request_id)
);

CREATE INDEX IF NOT EXISTS idx_gf_order_detail_lookup
  ON golden_flow.order_detail (period_type, period_start);

GRANT SELECT, INSERT, UPDATE, DELETE ON golden_flow.order_detail TO voc_metrics_writer;
GRANT SELECT ON golden_flow.order_detail TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('144_golden_flow_order_detail')
ON CONFLICT DO NOTHING;

COMMIT;
