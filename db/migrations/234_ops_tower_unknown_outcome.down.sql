-- Preserve unknown outcomes and their history; refuse an unsafe downgrade.
BEGIN;

ALTER TABLE ops_tower.vial_case_tube
    DROP CONSTRAINT vial_case_tube_outcome_code_check;
ALTER TABLE ops_tower.vial_case_tube
    ADD CONSTRAINT vial_case_tube_outcome_code_check
    CHECK (outcome_code IS NULL OR outcome_code BETWEEN 1810 AND 1880);

DELETE FROM ops_tower.code WHERE code = 1890;
UPDATE ops_tower.code SET description = 'Older than two pull cycles' WHERE code = 1720;
DELETE FROM migrations.applied WHERE name = '234_ops_tower_unknown_outcome';

COMMIT;
