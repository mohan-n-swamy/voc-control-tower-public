-- 175_mple_module_event_add_time_spent_max_attempts.sql
-- 2026-07-22  TrainingAcademy (spec 074) — training.mple_module_event add time_spent_seconds + max_attempts
--
-- Adds two columns to training.mple_module_event for per-module learner activity tracking:
--   time_spent_seconds (INT NULL)  — cumulative seconds spent on the module (from Mple API)
--   max_attempts (INT NULL)        — maximum re-attempts allowed before escalation (from Mple config)
--
-- Both columns nullable: Mple API payload may not include these fields for legacy courses
-- (pre-2026-07-01 Mple versions), and max_attempts is a learner-assignment property that may
-- not exist for on-demand/self-paced modules. Nullable = safe backfill behavior: old rows
-- remain readable, new rows get values on ingest, and SQL queries can filter with WHERE
-- time_spent_seconds IS NOT NULL to narrow to courses that track time.
--
-- No indexes added — reads are primarily via specialist_id/assigned_at (existing idx_mme_specialist),
-- not by time_spent_seconds or max_attempts alone. Analytics roll-ups will use CTEs, not
-- direct column scans (per TrainingAcademy LLD §8 analytics pattern).
--
-- Single-writer canon: voc_training (unchanged from mig 093). No GRANT changes required.
-- Readers already have SELECT on the table; they automatically see new columns.
--
-- Idempotent: uses IF NOT EXISTS pattern so re-running the migration is safe.
--
-- Rollback: 175_mple_module_event_add_time_spent_max_attempts.down.sql

BEGIN;

-- ===========================================================================
-- Add time_spent_seconds column (cumulative seconds spent on module)
-- ===========================================================================

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'training'
          AND table_name = 'mple_module_event'
          AND column_name = 'time_spent_seconds'
    ) THEN
        ALTER TABLE training.mple_module_event
            ADD COLUMN time_spent_seconds INT NULL;

        COMMENT ON COLUMN training.mple_module_event.time_spent_seconds IS
            'Cumulative seconds spent on this module by the learner, extracted from Mple '
            '/users/user-training-detail/{userId} API payload. NULL if Mple API did not '
            'provide the value (e.g. legacy courses, on-demand modules).';
    END IF;
END
$$;

-- ===========================================================================
-- Add max_attempts column (maximum re-attempts allowed before escalation)
-- ===========================================================================

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'training'
          AND table_name = 'mple_module_event'
          AND column_name = 'max_attempts'
    ) THEN
        ALTER TABLE training.mple_module_event
            ADD COLUMN max_attempts INT NULL;

        COMMENT ON COLUMN training.mple_module_event.max_attempts IS
            'Maximum re-attempts allowed for this module before escalation to trainer. '
            'Extracted from Mple course config for the assigned learner. NULL if module '
            'does not use attempt-limiting (e.g. self-paced, unlimited-attempt courses).';
    END IF;
END
$$;

-- ===========================================================================
-- Self-record
-- ===========================================================================

INSERT INTO migrations.applied(name)
    VALUES ('175_mple_module_event_add_time_spent_max_attempts')
    ON CONFLICT DO NOTHING;

COMMIT;
