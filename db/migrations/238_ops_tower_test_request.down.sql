-- Refuses an unsafe downgrade: the narrowed CHECK and the code delete both fail while any tube
-- still holds outcome 1895. Those closed cases and their events are history; keep them.
BEGIN;

ALTER TABLE ops_tower.vial_case_tube
    DROP CONSTRAINT vial_case_tube_outcome_code_check;
ALTER TABLE ops_tower.vial_case_tube
    ADD CONSTRAINT vial_case_tube_outcome_code_check
    CHECK (outcome_code IS NULL OR outcome_code BETWEEN 1810 AND 1890);
DELETE FROM ops_tower.code WHERE code = 1895;

DROP TABLE ops_tower.test_order;
DROP TABLE ops_tower.test_request;

DELETE FROM migrations.applied WHERE name = '238_ops_tower_test_request';

COMMIT;
