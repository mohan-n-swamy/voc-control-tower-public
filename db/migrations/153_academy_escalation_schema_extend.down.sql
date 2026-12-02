-- 153_academy_escalation_schema_extend.down.sql
-- Rollback: remove escalation_level and recipient_email columns

BEGIN;

ALTER TABLE TrainingAcademy.nudge_send_log
DROP COLUMN IF EXISTS escalation_level,
DROP COLUMN IF EXISTS recipient_email;

DELETE FROM migrations.applied
WHERE name = '153_academy_escalation_schema_extend';

COMMIT;
