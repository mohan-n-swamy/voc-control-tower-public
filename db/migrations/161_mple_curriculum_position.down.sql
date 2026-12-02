-- Reverses 161_mple_curriculum_position.sql.
-- Refuses rollback when positional identity has proven that the old
-- name-based natural key would collapse two distinct curriculum slots.

BEGIN;

DROP VIEW IF EXISTS training.current_curriculum_module_v;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM training.mple_module_event
         GROUP BY mple_user_id, training_name, module_name, assigned_at
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION
            'cannot rollback 161: positional modules collide under the legacy name-based key';
    END IF;
END
$$;

DROP INDEX IF EXISTS training.idx_mme_current_curriculum;

ALTER TABLE training.mple_module_event
    DROP CONSTRAINT IF EXISTS uq_mple_module_event_curriculum_identity,
    DROP CONSTRAINT IF EXISTS mple_module_event_module_position_check,
    DROP COLUMN IF EXISTS module_identity,
    DROP COLUMN IF EXISTS is_current_curriculum,
    DROP COLUMN IF EXISTS module_position;

ALTER TABLE training.mple_module_event
    ADD CONSTRAINT mple_module_event_legacy_natural_key
    UNIQUE (mple_user_id, training_name, module_name, assigned_at);

DELETE FROM migrations.applied WHERE name = '161_mple_curriculum_position';

COMMIT;
