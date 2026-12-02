-- 159_academy_report_delivery.sql
-- Durable delivery state for weekly/monthly Slack reports.
--
-- Slack incoming webhooks expose no idempotency key. This table therefore
-- records the exact frozen payload and commits `posting` before HTTP. A
-- confirmed POST moves to `posted`; snapshot persistence can then be retried
-- without re-posting. `posting`/`ambiguous` are operator-reconciliation states
-- and are never automatically re-sent.

BEGIN;

CREATE TABLE TrainingAcademy.report_delivery (
    report_type TEXT NOT NULL
        CHECK (report_type IN ('weekly_digest', 'monthly_bucket')),
    period_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'posting', 'posted', 'ambiguous', 'complete')),
    payload JSONB NOT NULL,
    payload_sha256 TEXT NOT NULL
        CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error TEXT,
    snapshot_id BIGINT
        REFERENCES TrainingAcademy.published_report_snapshot(snapshot_id)
        ON DELETE RESTRICT,
    reserved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    posting_at TIMESTAMPTZ,
    posted_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (report_type, period_date),
    CONSTRAINT report_delivery_posting_time_check
        CHECK ((status = 'reserved') = (posting_at IS NULL)),
    CONSTRAINT report_delivery_posted_time_check
        CHECK ((status IN ('posted', 'complete')) = (posted_at IS NOT NULL)),
    CONSTRAINT report_delivery_completion_check
        CHECK ((status = 'complete') = (completed_at IS NOT NULL AND snapshot_id IS NOT NULL))
);

CREATE INDEX idx_report_delivery_attention
    ON TrainingAcademy.report_delivery (status, updated_at)
    WHERE status IN ('posting', 'ambiguous', 'posted');

COMMENT ON TABLE TrainingAcademy.report_delivery IS
    'Durable weekly/monthly Slack delivery state; posting/ambiguous require operator reconciliation.';
COMMENT ON COLUMN TrainingAcademy.report_delivery.payload IS
    'Exact frozen report envelope including the Slack payload; immutable after reservation.';

ALTER TABLE TrainingAcademy.report_delivery OWNER TO voc_academy;

GRANT SELECT, INSERT ON TrainingAcademy.report_delivery TO voc_orchestrator;
GRANT UPDATE (
    status, attempts, last_error, snapshot_id, posting_at,
    posted_at, completed_at, updated_at
) ON TrainingAcademy.report_delivery TO voc_orchestrator;
REVOKE DELETE, TRUNCATE ON TrainingAcademy.report_delivery FROM voc_orchestrator;
REVOKE ALL ON TrainingAcademy.report_delivery FROM PUBLIC;

INSERT INTO migrations.applied(name)
VALUES ('159_academy_report_delivery')
ON CONFLICT DO NOTHING;

COMMIT;
