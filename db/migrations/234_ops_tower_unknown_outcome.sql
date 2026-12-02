-- G09: disappearance without receipt is unresolved, never a valid clearance.
BEGIN;

INSERT INTO ops_tower.code (code, place, place_name, alias, description, sort_order)
VALUES (1890, 18, 'tube outcome', 'Reason unknown',
        'Left the detector, reason not known; still awaiting receipt or investigation', 90);

ALTER TABLE ops_tower.vial_case_tube
    DROP CONSTRAINT vial_case_tube_outcome_code_check;
ALTER TABLE ops_tower.vial_case_tube
    ADD CONSTRAINT vial_case_tube_outcome_code_check
    CHECK (outcome_code IS NULL OR outcome_code BETWEEN 1810 AND 1890);

UPDATE ops_tower.code SET description = 'More than 15 minutes behind expected cadence' WHERE code = 1720;

INSERT INTO migrations.applied(name) VALUES ('234_ops_tower_unknown_outcome') ON CONFLICT DO NOTHING;

COMMIT;
