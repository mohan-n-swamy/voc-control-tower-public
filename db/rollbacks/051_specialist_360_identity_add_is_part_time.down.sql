BEGIN;
DROP INDEX IF EXISTS specialist_360.idx_identity_part_time;
ALTER TABLE specialist_360.identity DROP COLUMN IF EXISTS is_part_time;
DELETE FROM migrations.applied WHERE name = '051_specialist_360_identity_add_is_part_time';
COMMIT;
