DO $$
BEGIN
  IF to_regclass('training_offline.attendance') IS NOT NULL
     AND EXISTS (
       SELECT 1
         FROM training_offline.attendance a
         JOIN training_offline.session s ON s.session_id = a.session_id
        WHERE s.course_name IN ('counselling', 'shadowing', 'warning', 'intervention')
     ) THEN
    RAISE EXCEPTION '203 down refused: non-certifying seed courses have attendance references';
  END IF;

  IF EXISTS (
    SELECT 1
      FROM TrainingAcademy.course_config
     WHERE delivery_mode = 'in_person'
       AND course_name NOT IN ('counselling', 'shadowing', 'warning', 'intervention')
  ) THEN
    RAISE EXCEPTION '203 down refused: in_person course_config rows depend on delivery_mode/kind/max_score';
  END IF;
END $$;

DELETE FROM TrainingAcademy.course_config
 WHERE course_name IN ('counselling', 'shadowing', 'warning', 'intervention');

DROP INDEX IF EXISTS training_offline.session_client_ref_uq;
ALTER TABLE training_offline.session DROP COLUMN IF EXISTS client_ref;

DROP INDEX IF EXISTS TrainingAcademy.trainer_registry_email_uq;
ALTER TABLE TrainingAcademy.trainer_registry DROP COLUMN IF EXISTS email;

ALTER TABLE TrainingAcademy.course_config
  DROP COLUMN IF EXISTS delivery_mode,
  DROP COLUMN IF EXISTS max_score,
  DROP COLUMN IF EXISTS kind;

REVOKE SELECT, INSERT, UPDATE ON training_offline.session    FROM voc_specialist_360;
REVOKE SELECT, INSERT, UPDATE ON training_offline.attendance FROM voc_specialist_360;
REVOKE USAGE, SELECT ON SEQUENCE training_offline.session_session_id_seq       FROM voc_specialist_360;
REVOKE USAGE, SELECT ON SEQUENCE training_offline.attendance_attendance_id_seq FROM voc_specialist_360;
REVOKE SELECT, INSERT, UPDATE ON specialist_wbr.intervention FROM voc_specialist_360;
REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.intervention_intervention_id_seq FROM voc_specialist_360;
REVOKE SELECT, UPDATE ON specialist_wbr.trainer_request FROM voc_specialist_360;

DELETE FROM specialist_wbr.state_code WHERE state_code BETWEEN 4110 AND 4170 OR state_code BETWEEN 4210 AND 4270;
DELETE FROM migrations.applied WHERE name = '206_v2_log_course_mode';
