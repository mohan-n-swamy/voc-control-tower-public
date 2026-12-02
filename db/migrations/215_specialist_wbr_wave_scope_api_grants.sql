-- 215 — V2-WAVES: wave scope + planned training date + course link, and the
-- grants the specialist-360-api role needs to run the cohort screen.
--
-- Why (spec 217, pack/V2-WAVES/lld.md §3 vs db/migrations/200):
--   * lld §3 returns `scope` on every wave and POST /v1/waves takes `scope`,
--     but 200 minted no scope column on cohort_wave. Stored here, never derived.
--   * lld §3 takes `trained_on_planned` at create; 200's `trained_on` is the
--     pivot date set at close (R-6 reads non-null trained_on as "trained").
--     A planned date must not sit in the pivot column — own column.
--   * MPLE completion is read per course (RF-16 latest_course_wave keyed on
--     training_name). 200 links a wave to no course; `course_name` names the
--     TrainingAcademy.course_config row the wave trains. NULL ⇒ completion columns
--     render as honest absence, never a name-pattern guess.
--   * 201 granted voc_specialist_360 SELECT on order_fact/state_code only. The
--     API cannot read, let alone write, the cohort family without these.
--     Intervention stays read-only for the API (W1/R65: only V2-LOG's
--     endpoint and the one-time backfill script insert interventions).
--
-- No hold-out column exists or is added (R36 / R-20).

ALTER TABLE specialist_wbr.cohort_wave
  ADD COLUMN IF NOT EXISTS scope              TEXT NOT NULL DEFAULT 'national',
  ADD COLUMN IF NOT EXISTS trained_on_planned DATE,
  ADD COLUMN IF NOT EXISTS course_name        TEXT,
  ADD COLUMN IF NOT EXISTS closed_by          TEXT;   -- who closed it (archive panel 'Closed by')

ALTER TABLE specialist_wbr.cohort_wave
  DROP CONSTRAINT IF EXISTS wave_delivery_mode_chk;
ALTER TABLE specialist_wbr.cohort_wave
  ADD CONSTRAINT wave_delivery_mode_chk CHECK (delivery_mode IN ('online', 'in_person'));

CREATE INDEX IF NOT EXISTS wave_scope_state ON specialist_wbr.cohort_wave (scope, state_code);
CREATE INDEX IF NOT EXISTS member_wave_state ON specialist_wbr.cohort_member (wave_id, state_code);

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    GRANT USAGE ON SCHEMA specialist_wbr TO voc_specialist_360;
    GRANT SELECT, INSERT, UPDATE ON specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member
      TO voc_specialist_360;
    GRANT USAGE, SELECT ON SEQUENCE
      specialist_wbr.cohort_cohort_id_seq,
      specialist_wbr.cohort_wave_wave_id_seq,
      specialist_wbr.cohort_member_member_id_seq
      TO voc_specialist_360;
    GRANT SELECT ON specialist_wbr.intervention, specialist_wbr.latest_course_wave TO voc_specialist_360;
    IF to_regclass('specialist_wbr.build_run') IS NOT NULL THEN
      GRANT SELECT ON specialist_wbr.build_run TO voc_specialist_360;
    END IF;
    IF to_regclass('training_offline.attendance') IS NOT NULL THEN
      GRANT USAGE ON SCHEMA training_offline TO voc_specialist_360;
      GRANT SELECT ON training_offline.session, training_offline.attendance TO voc_specialist_360;
    END IF;
    IF to_regclass('TrainingAcademy.learner_course_snapshot') IS NOT NULL THEN
      GRANT USAGE ON SCHEMA TrainingAcademy TO voc_specialist_360;
      GRANT SELECT ON TrainingAcademy.learner_course_snapshot, TrainingAcademy.course_config TO voc_specialist_360;
    END IF;
  END IF;
END $$;

INSERT INTO migrations.applied(name) VALUES ('215_specialist_wbr_wave_scope_api_grants') ON CONFLICT DO NOTHING;
