-- V2-LOG C1: course mode, trainer email, client_ref, state codes, grants.
DO $$
BEGIN
  IF to_regclass('training_offline.session') IS NULL THEN
    RAISE EXCEPTION 'C1 requires training_offline.session (V2-VISIT C1 / mig 202)';
  END IF;
  IF to_regclass('specialist_wbr.intervention') IS NULL THEN
    RAISE EXCEPTION 'C1 requires specialist_wbr.intervention (V2-WAVES C10 / mig 200)';
  END IF;
END $$;

ALTER TABLE TrainingAcademy.course_config
  ADD COLUMN IF NOT EXISTS delivery_mode TEXT NOT NULL DEFAULT 'online'
    CHECK (delivery_mode IN ('online', 'in_person')),
  ADD COLUMN IF NOT EXISTS max_score NUMERIC
    CHECK (max_score IS NULL OR max_score > 0),
  ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'certifying'
    CHECK (kind IN ('certifying', 'non_certifying'));

ALTER TABLE TrainingAcademy.trainer_registry
  ADD COLUMN IF NOT EXISTS email TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS trainer_registry_email_uq
  ON TrainingAcademy.trainer_registry (lower(email))
  WHERE email IS NOT NULL;

ALTER TABLE training_offline.session
  ADD COLUMN IF NOT EXISTS client_ref TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS session_client_ref_uq
  ON training_offline.session (client_ref)
  WHERE client_ref IS NOT NULL;

INSERT INTO TrainingAcademy.course_config (
  course_name, validity_months, completion_window_days, onboarding_window_days,
  role_mandatory, dept_mandatory, delivery_mode, kind, max_score,
  last_edited_by, last_edited_at
) VALUES
  ('counselling',  NULL, 1, NULL, ARRAY[true,false,false], '{}', 'in_person', 'non_certifying', NULL, 'seed', now()),
  ('shadowing',    NULL, 1, NULL, ARRAY[true,false,false], '{}', 'in_person', 'non_certifying', NULL, 'seed', now()),
  ('warning',      NULL, 1, NULL, ARRAY[true,false,false], '{}', 'in_person', 'non_certifying', NULL, 'seed', now()),
  ('intervention', NULL, 1, NULL, ARRAY[true,false,false], '{}', 'in_person', 'non_certifying', NULL, 'seed', now())
ON CONFLICT (course_name) DO UPDATE
  SET delivery_mode = EXCLUDED.delivery_mode,
      kind          = EXCLUDED.kind,
      max_score     = EXCLUDED.max_score;

INSERT INTO specialist_wbr.state_code
  (state_code, place_code, place_alias, state_alias, universal_yy, description, sort_order, active, effective_from)
VALUES
  (4110, 41, 'training_session', 'Provisional', 10, 'drafted on phone, unsynced', 1, true, DATE '2026-01-01'),
  (4120, 41, 'training_session', 'Active',      20, 'saved',                      2, true, DATE '2026-01-01'),
  (4130, 41, 'training_session', 'Inactive',    30, 'saved zero attendees',        3, true, DATE '2026-01-01'),
  (4140, 41, 'training_session', 'Suspended',   40, 'under dispute',               4, true, DATE '2026-01-01'),
  (4150, 41, 'training_session', 'Archived',    50, 'archived',                    5, true, DATE '2026-01-01'),
  (4160, 41, 'training_session', 'Superseded',  60, 'superseded',                  6, true, DATE '2026-01-01'),
  (4170, 41, 'training_session', 'Purged',      70, 'purged',                      7, true, DATE '2026-01-01'),
  (4210, 42, 'session_attendee', 'Provisional', 10, 'ticked, no result yet',       1, true, DATE '2026-01-01'),
  (4220, 42, 'session_attendee', 'Active',      20, 'result saved',                2, true, DATE '2026-01-01'),
  (4230, 42, 'session_attendee', 'Inactive',    30, 'marked absent',               3, true, DATE '2026-01-01'),
  (4240, 42, 'session_attendee', 'Suspended',   40, 'under dispute',               4, true, DATE '2026-01-01'),
  (4250, 42, 'session_attendee', 'Archived',    50, 'archived',                    5, true, DATE '2026-01-01'),
  (4260, 42, 'session_attendee', 'Superseded',  60, 'superseded',                  6, true, DATE '2026-01-01'),
  (4270, 42, 'session_attendee', 'Purged',      70, 'purged',                      7, true, DATE '2026-01-01')
ON CONFLICT (state_code) DO NOTHING;

GRANT SELECT, INSERT, UPDATE ON training_offline.session    TO voc_specialist_360;
GRANT SELECT, INSERT, UPDATE ON training_offline.attendance TO voc_specialist_360;
GRANT USAGE, SELECT ON SEQUENCE training_offline.session_session_id_seq       TO voc_specialist_360;
GRANT USAGE, SELECT ON SEQUENCE training_offline.attendance_attendance_id_seq TO voc_specialist_360;
GRANT SELECT, INSERT, UPDATE ON specialist_wbr.intervention TO voc_specialist_360;
GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.intervention_intervention_id_seq TO voc_specialist_360;
GRANT SELECT, UPDATE ON specialist_wbr.trainer_request TO voc_specialist_360;

INSERT INTO migrations.applied(name) VALUES ('206_v2_log_course_mode')
  ON CONFLICT DO NOTHING;
