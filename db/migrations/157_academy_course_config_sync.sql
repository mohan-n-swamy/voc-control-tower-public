-- 157_academy_course_config_sync.sql
-- Mirror the exact 2026-07-19 live course set from versioned course_config.yaml.
-- Idempotent upsert closes config-as-file drift without inventing metadata.

BEGIN;

WITH config(
    course_name, validity_months, completion_window_days,
    onboarding_window_days, role_mandatory, dept_mandatory
) AS (
    VALUES
      ('Diagnostic Test', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Empathy Building', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Fertility Health Checkup', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Mastering Paediatric Phlebotomy', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('NANOSHOT - cx draw protocol', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Needle Stick Injury - Definition, Precaution and Prevention', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Northstar Operations - Know your Company, Founders, Business Model More', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Painless Single Prick (PSP): Vein Selection, Palpation Stabilization', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Prescription Reading Mastery', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Professional Grooming Module', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Safe Sharps Disposal Needle Stick Injury Prevention', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Special Scenario Handling', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Thyroid Health Checkup Overview', 12, 30, 30, ARRAY[TRUE,TRUE,TRUE], ARRAY['CCS','Control Tower','IS','Logistics','ServiceHub','OMT']),
      ('Painless Prick', 6, 30, NULL, ARRAY[TRUE,FALSE,TRUE], ARRAY['OP','Lab']),
      ('Bloodborne Basics', 12, 60, 7, ARRAY[TRUE,TRUE,TRUE], ARRAY[]::TEXT[]),
      ('Soft Skills for Ops', NULL, 90, NULL, ARRAY[FALSE,FALSE,FALSE], ARRAY[]::TEXT[])
)
INSERT INTO TrainingAcademy.course_config (
    course_name, validity_months, completion_window_days,
    onboarding_window_days, role_mandatory, dept_mandatory
)
SELECT * FROM config
ON CONFLICT (course_name) DO UPDATE SET
    validity_months = EXCLUDED.validity_months,
    completion_window_days = EXCLUDED.completion_window_days,
    onboarding_window_days = EXCLUDED.onboarding_window_days,
    role_mandatory = EXCLUDED.role_mandatory,
    dept_mandatory = EXCLUDED.dept_mandatory;

INSERT INTO migrations.applied(name)
VALUES ('157_academy_course_config_sync')
ON CONFLICT DO NOTHING;

COMMIT;
