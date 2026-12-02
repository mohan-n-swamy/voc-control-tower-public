-- 162_academy_daily_digest.sql
-- Give daily and weekly Slack reports independent immutable snapshot and
-- delivery keys. Existing weekly/monthly rows remain valid.

BEGIN;

ALTER TABLE TrainingAcademy.published_report_snapshot
    DROP CONSTRAINT IF EXISTS published_report_snapshot_report_type_check;
ALTER TABLE TrainingAcademy.published_report_snapshot
    ADD CONSTRAINT published_report_snapshot_report_type_check
    CHECK (report_type IN ('daily_digest', 'weekly_digest', 'monthly_bucket'));

ALTER TABLE TrainingAcademy.report_delivery
    DROP CONSTRAINT IF EXISTS report_delivery_report_type_check;
ALTER TABLE TrainingAcademy.report_delivery
    ADD CONSTRAINT report_delivery_report_type_check
    CHECK (report_type IN ('daily_digest', 'weekly_digest', 'monthly_bucket'));

COMMENT ON TABLE TrainingAcademy.report_delivery IS
    'Durable daily/weekly/monthly Slack delivery state; posting/ambiguous require operator reconciliation.';

INSERT INTO migrations.applied(name)
VALUES ('162_academy_daily_digest')
ON CONFLICT DO NOTHING;

COMMIT;
