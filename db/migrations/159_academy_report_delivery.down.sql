-- Rollback 159: delivery evidence is immutable operational state. Refuse to
-- discard any reservation, confirmed delivery, or ambiguous webhook outcome.

BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied
         WHERE name = '159_academy_report_delivery'
    ) THEN
        RAISE EXCEPTION 'migration 159 rollback refused: ownership marker is missing';
    END IF;
    IF EXISTS (SELECT 1 FROM TrainingAcademy.report_delivery LIMIT 1) THEN
        RAISE EXCEPTION 'migration 159 rollback refused: report delivery evidence exists';
    END IF;
END
$do$;

REVOKE UPDATE (
    status, attempts, last_error, snapshot_id, posting_at,
    posted_at, completed_at, updated_at
) ON TrainingAcademy.report_delivery FROM voc_orchestrator;
REVOKE SELECT, INSERT ON TrainingAcademy.report_delivery FROM voc_orchestrator;

DROP TABLE TrainingAcademy.report_delivery;
DELETE FROM migrations.applied
 WHERE name = '159_academy_report_delivery';

COMMIT;
