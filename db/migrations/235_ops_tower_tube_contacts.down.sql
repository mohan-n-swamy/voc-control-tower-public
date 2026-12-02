BEGIN;

ALTER TABLE ops_tower.vial_case_tube DROP COLUMN contacts;
DELETE FROM migrations.applied WHERE name = '235_ops_tower_tube_contacts';

COMMIT;
