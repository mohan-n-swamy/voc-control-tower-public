-- Rollback 155: remove digest append authority; retain existing SELECT grant.

BEGIN;

REVOKE INSERT
    ON TrainingAcademy.published_report_snapshot
    FROM voc_orchestrator;

REVOKE USAGE, SELECT
    ON SEQUENCE TrainingAcademy.published_report_snapshot_snapshot_id_seq
    FROM voc_orchestrator;

DELETE FROM migrations.applied
WHERE name = '155_academy_digest_writer_grant';

COMMIT;
