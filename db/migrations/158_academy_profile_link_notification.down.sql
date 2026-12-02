-- Rollback 158: refuse to discard queued or delivered profile-link evidence.

BEGIN;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied
         WHERE name = '158_academy_profile_link_notification'
    ) THEN
        RAISE EXCEPTION 'migration 158 rollback refused: ownership marker is missing';
    END IF;
    IF EXISTS (SELECT 1 FROM TrainingAcademy.profile_link_notification LIMIT 1) THEN
        RAISE EXCEPTION 'migration 158 rollback refused: profile-link notifications exist';
    END IF;
END
$do$;

REVOKE UPDATE (
    status, attempts, request_count, next_attempt_at, last_error,
    last_seen_at, locked_at, locked_by, delivered_at, updated_at
) ON TrainingAcademy.profile_link_notification FROM voc_orchestrator;
REVOKE SELECT, INSERT ON TrainingAcademy.profile_link_notification FROM voc_orchestrator;
REVOKE USAGE, SELECT
    ON SEQUENCE TrainingAcademy.profile_link_notification_notification_id_seq
    FROM voc_orchestrator;

DROP TABLE TrainingAcademy.profile_link_notification;
DELETE FROM migrations.applied
 WHERE name = '158_academy_profile_link_notification';

COMMIT;
