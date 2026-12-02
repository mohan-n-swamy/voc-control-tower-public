-- 178_add_course_config_tier_provenance.up.sql
-- 2026-07-26  TrainingAcademy LMS v3 — add tier and edit-provenance tracking to course_config
--
-- Extends TrainingAcademy.course_config with:
-- - tier TEXT: Mandatory | Specialised | Mastery (default: 'Specialised')
-- - last_edited_by TEXT: who last changed this course config (seeded to 'seed' for existing rows)
-- - last_edited_at TIMESTAMPTZ: when it was last changed (seeded to created_at for existing rows)
--
-- These columns enable audit logging of config mutations (v1.1+ compliance features).
-- Rollback: 178_add_course_config_tier_provenance.down.sql

BEGIN;

ALTER TABLE TrainingAcademy.course_config
  ADD COLUMN tier TEXT NOT NULL DEFAULT 'Specialised'
    CHECK (tier IN ('Mandatory', 'Specialised', 'Mastery')),
  ADD COLUMN last_edited_by TEXT,
  ADD COLUMN last_edited_at TIMESTAMP WITH TIME ZONE;

UPDATE TrainingAcademy.course_config
  SET last_edited_by = 'seed', last_edited_at = created_at
  WHERE last_edited_by IS NULL;

ALTER TABLE TrainingAcademy.course_config
  ALTER COLUMN last_edited_by SET NOT NULL,
  ALTER COLUMN last_edited_at SET NOT NULL;

INSERT INTO migrations.applied(name)
VALUES ('178_add_course_config_tier_provenance')
    ON CONFLICT DO NOTHING;

COMMIT;
