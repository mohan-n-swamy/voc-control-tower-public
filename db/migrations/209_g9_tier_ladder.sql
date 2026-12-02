-- 209_g9_tier_ladder.sql — widen rbac.user_role.tier for the G-9 ladder.
--
-- WHY THIS EXISTS. Component C2g originally said minting the tier is "one insertion,
-- no other file changes". That is wrong, and this file is the third surface.
--
-- The live CHECK (probed 2026-08-30) is:
--   tier IN ('voc_agent','stakeholder','rbac_admin','reviewer','adjudicator')
-- so trainer / hmo / logistic_manager / city_head / training_team are rejected BY THE
-- DATABASE. Adding them to TIER_ORDER alone grants nobody anything and the role cannot
-- even be seeded -- the INSERT fails this constraint.
--
-- Ranks are LOCKED in specs/217-specialist-360-v2/decisions-G9-R6-R49-LOCKED.md §G-9.
-- reviewer/adjudicator are Netra's (mig 138) and are preserved untouched; they are
-- deliberately absent from TIER_ORDER so the VOC resolver ignores them.
-- org_viewer stays IMPLICIT (no row) exactly as in 084.
--
-- The constraint is dropped BY DEFINITION, not by name, following mig 138:25-39. A
-- fixed-name `DROP CONSTRAINT IF EXISTS` silently no-ops if the constraint was ever
-- named differently, and the ADD below would then leave TWO checks -- the old
-- restrictive one still in force, G-9 tiers still rejected, and this migration
-- reporting success. Raising is the correct failure.

BEGIN;

DO $$
DECLARE
    constraint_name TEXT;
BEGIN
    SELECT conname INTO constraint_name
      FROM pg_constraint
     WHERE conrelid = 'rbac.user_role'::regclass
       AND contype = 'c'
       AND pg_get_constraintdef(oid) ILIKE '%tier%';

    IF constraint_name IS NULL THEN
        RAISE EXCEPTION 'Expected CHECK constraint on rbac.user_role.tier — none found';
    END IF;

    EXECUTE format('ALTER TABLE rbac.user_role DROP CONSTRAINT %I', constraint_name);
END $$;

ALTER TABLE rbac.user_role
  ADD CONSTRAINT user_role_tier_check CHECK (tier IN (
    -- v1 (mig 084, 120), unchanged
    'voc_agent', 'stakeholder', 'rbac_admin',
    -- Netra review tiers (mig 138), unchanged
    'reviewer', 'adjudicator',
    -- 217 G-9 (LOCKED)
    'trainer', 'hmo', 'logistic_manager', 'city_head', 'training_team'
  ));

-- Preserve the provenance comment mig 138 attached; DROP CONSTRAINT removes it.
COMMENT ON CONSTRAINT user_role_tier_check ON rbac.user_role IS
  'tier enum: voc_agent, stakeholder, rbac_admin (mig 120) + reviewer, adjudicator '
  '(mig 138, 2026-06-29, Netra review roles) + trainer, hmo, logistic_manager, '
  'city_head, training_team (mig 209, 2026-08-30, spec 217 G-9). '
  'org_viewer = implicit floor (no row).';

INSERT INTO migrations.applied(name) VALUES ('209_g9_tier_ladder') ON CONFLICT DO NOTHING;

COMMIT;
