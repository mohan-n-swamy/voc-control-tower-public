-- down for 215 — removes only what 213 added.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    REVOKE INSERT, UPDATE ON specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member
      FROM voc_specialist_360;
    REVOKE SELECT ON specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member,
      specialist_wbr.intervention, specialist_wbr.latest_course_wave FROM voc_specialist_360;
    REVOKE USAGE, SELECT ON SEQUENCE
      specialist_wbr.cohort_cohort_id_seq,
      specialist_wbr.cohort_wave_wave_id_seq,
      specialist_wbr.cohort_member_member_id_seq
      FROM voc_specialist_360;
    IF to_regclass('specialist_wbr.build_run') IS NOT NULL THEN
      REVOKE SELECT ON specialist_wbr.build_run FROM voc_specialist_360;
    END IF;
    IF to_regclass('training_offline.attendance') IS NOT NULL THEN
      REVOKE SELECT ON training_offline.session, training_offline.attendance FROM voc_specialist_360;
    END IF;
    IF to_regclass('TrainingAcademy.learner_course_snapshot') IS NOT NULL THEN
      REVOKE SELECT ON TrainingAcademy.learner_course_snapshot, TrainingAcademy.course_config FROM voc_specialist_360;
    END IF;
  END IF;
END $$;

DROP INDEX IF EXISTS specialist_wbr.member_wave_state;
DROP INDEX IF EXISTS specialist_wbr.wave_scope_state;
ALTER TABLE specialist_wbr.cohort_wave DROP CONSTRAINT IF EXISTS wave_delivery_mode_chk;
ALTER TABLE specialist_wbr.cohort_wave
  DROP COLUMN IF EXISTS closed_by,
  DROP COLUMN IF EXISTS course_name,
  DROP COLUMN IF EXISTS trained_on_planned,
  DROP COLUMN IF EXISTS scope;

DELETE FROM migrations.applied WHERE name = '215_specialist_wbr_wave_scope_api_grants';
