-- 178_add_course_config_tier_provenance.down.sql

BEGIN;

ALTER TABLE TrainingAcademy.course_config
  DROP COLUMN last_edited_at,
  DROP COLUMN last_edited_by,
  DROP COLUMN tier;

INSERT INTO migrations.applied(name)
VALUES ('178_add_course_config_tier_provenance.down')
ON CONFLICT DO NOTHING;

COMMIT;
