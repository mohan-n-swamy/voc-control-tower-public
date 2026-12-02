-- Contacts belong to a tube; existing case contacts cannot be safely attributed.
BEGIN;

ALTER TABLE ops_tower.vial_case_tube ADD COLUMN contacts JSONB
    CHECK (contacts IS NULL OR jsonb_typeof(contacts) = 'object');
UPDATE ops_tower.vial_case SET call_order = '[]'::jsonb;


INSERT INTO migrations.applied(name) VALUES ('235_ops_tower_tube_contacts') ON CONFLICT DO NOTHING;

COMMIT;
