BEGIN;
-- Refuse rollback if new-scope notes exist; never delete append-only notes.
ALTER TABLE ops_tower.change_note DROP CONSTRAINT change_note_scope_check;
ALTER TABLE ops_tower.change_note ADD CONSTRAINT change_note_scope_check
    CHECK (scope IN ('lab', 'hub'));
DROP INDEX ops_tower.ix_change_note_scope_ref_effective;
DROP TABLE ops_tower.hub_network_stats;
DELETE FROM migrations.applied WHERE name = '237_ops_tower_design_contract';
COMMIT;
