BEGIN;
DROP INDEX IF EXISTS specialist_360.idx_identity_persona;
ALTER TABLE specialist_360.identity DROP COLUMN IF EXISTS persona_raw;
DELETE FROM migrations.applied WHERE name = '052_specialist_360_identity_add_persona_raw';
COMMIT;
