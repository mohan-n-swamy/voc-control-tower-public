-- Reverses 162_academy_daily_digest.sql only when no daily delivery evidence
-- or immutable daily report snapshot would be invalidated.

BEGIN;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM TrainingAcademy.published_report_snapshot
         WHERE report_type = 'daily_digest'
    ) OR EXISTS (
        SELECT 1
          FROM TrainingAcademy.report_delivery
         WHERE report_type = 'daily_digest'
    ) THEN
        RAISE EXCEPTION
            'cannot rollback 162: daily digest evidence exists';
    END IF;
END
$$;

ALTER TABLE TrainingAcademy.published_report_snapshot
    DROP CONSTRAINT IF EXISTS published_report_snapshot_report_type_check;
ALTER TABLE TrainingAcademy.published_report_snapshot
    ADD CONSTRAINT published_report_snapshot_report_type_check
    CHECK (report_type IN ('weekly_digest', 'monthly_bucket'));

ALTER TABLE TrainingAcademy.report_delivery
    DROP CONSTRAINT IF EXISTS report_delivery_report_type_check;
ALTER TABLE TrainingAcademy.report_delivery
    ADD CONSTRAINT report_delivery_report_type_check
    CHECK (report_type IN ('weekly_digest', 'monthly_bucket'));

COMMENT ON TABLE TrainingAcademy.report_delivery IS
    'Durable weekly/monthly Slack delivery state; posting/ambiguous require operator reconciliation.';

DELETE FROM migrations.applied
 WHERE name = '162_academy_daily_digest';

COMMIT;
