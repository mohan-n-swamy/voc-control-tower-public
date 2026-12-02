-- 179_migrate_role_mandatory_text_array.down.sql
-- Rollback for migration 179.
--
-- WARNING: This DOWN migration removes the text array but does NOT restore the
-- original boolean array, because the conversion is not easily reversible at scale.
-- If rollback is needed, the schema will need manual DDL to restore role_mandatory
-- as BOOLEAN[] with seed values.
--
-- For emergency rollback, preserve the converted values first:
--   CREATE TABLE TrainingAcademy.course_config_backup AS SELECT * FROM TrainingAcademy.course_config;
-- Then apply this down migration, then restore:
--   ALTER TABLE TrainingAcademy.course_config ADD COLUMN role_mandatory BOOLEAN[] DEFAULT '{false,false,false}';
--   ... and manually re-populate from the backup where needed.

BEGIN;

ALTER TABLE TrainingAcademy.course_config
  DROP COLUMN role_mandatory;

INSERT INTO migrations.applied(name)
VALUES ('179_migrate_role_mandatory_text_array.down')
ON CONFLICT DO NOTHING;

COMMIT;
