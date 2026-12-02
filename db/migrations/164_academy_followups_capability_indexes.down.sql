BEGIN;
DROP INDEX IF EXISTS training.idx_mme_current_assignment_lookup;
DROP INDEX IF EXISTS training.idx_registry_history_attribution_lookup;
DELETE FROM migrations.applied WHERE name = '164_academy_followups_capability_indexes';
COMMIT;
