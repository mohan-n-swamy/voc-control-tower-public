-- Roll application readers back before this migration. Image bytes are retained.
BEGIN;

DROP TABLE IF EXISTS specialist_360.photo;
DELETE FROM migrations.applied WHERE name = '230_specialist_audit_photo';

COMMIT;
