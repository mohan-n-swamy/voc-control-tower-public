-- 150_specialist_360_training_refactor_call_academy.sql
--
-- TrainingAcademy PW3 compatibility marker. LLD §7 Mig 150 requires these two
-- idempotent reader grants. The FieldSpecialist 360 route refactor itself is C15 and
-- calls academy_api over the internal API; this migration contains no Python
-- or service-authentication change.
--
-- Prerequisites: C1 (TrainingAcademy schema) and migration 060 (training schema).
-- USAGE and future-table default privileges are deliberately not declared
-- here: C1 owns them for TrainingAcademy and 060 owns them for training.

BEGIN;

GRANT SELECT ON ALL TABLES IN SCHEMA TrainingAcademy TO voc_specialist_360;
GRANT SELECT ON ALL TABLES IN SCHEMA training TO voc_specialist_360;

INSERT INTO migrations.applied(name)
    VALUES ('150_specialist_360_training_refactor_call_academy')
    ON CONFLICT DO NOTHING;

COMMIT;
