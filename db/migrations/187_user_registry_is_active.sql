-- 187_user_registry_is_active.sql
-- 2026-07-30  spec 206 — learner spine = all active MPLE users (not just FieldSpecialist)
--
-- WHY: the TrainingAcademy learner population is gated by an inner JOIN to
-- specialist_360.identity, dropping 282 non-FieldSpecialist MPLE users (CRM Agent, B2C,
-- ops, trainers). The platform's own active signal is MPLE `isActive`, which
-- the /organization-users roster carries but training.user_registry never
-- captured. This column holds it so the spine can be defined from the platform
-- truth, with specialist_360.identity demoted to enrichment-only.
--
-- Probe (2026-07-30): /organization-users is active-only — 912 active codes vs
-- 1018 registry rows → 111 off-boarded rows must be markable inactive. Hence
-- the column is nullable-free BOOLEAN, defaulted TRUE for existing rows (they
-- were all pulled while active), and the registry sync flips absent rows FALSE.
--
-- Rollback: 187_user_registry_is_active.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

ALTER TABLE training.user_registry
    ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE;

COMMENT ON COLUMN training.user_registry.is_active IS
    'MPLE platform active flag (from /organization-users isActive). TRUE = active '
    'on the learning platform; the learner-spine predicate. Set FALSE by '
    'mple_user_registry_sync for rows absent from the latest active roster. '
    'Independent of specialist_360.identity active status (spec 206).';

-- Partial index: the spine predicate is WHERE is_active AND mple_user_id<>''.
CREATE INDEX IF NOT EXISTS idx_user_registry_active_spine
    ON training.user_registry (mple_user_id)
    WHERE is_active = TRUE AND mple_user_id <> '';

INSERT INTO migrations.applied(name) VALUES ('187_user_registry_is_active') ON CONFLICT DO NOTHING;

COMMIT;
