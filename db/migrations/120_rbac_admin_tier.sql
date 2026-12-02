-- 120_rbac_admin_tier.sql
-- RBAC v1.1 — extend rbac.user_role.tier CHECK enum to include 'rbac_admin'.
--
-- Original M24 v1 (mig 084) defined two explicit tiers — 'voc_agent' and
-- 'stakeholder' — with 'org_viewer' as the implicit floor (no row).
-- RBAC v1.1 (2026-05-19) adds a third explicit tier 'rbac_admin' for
-- users authorized to manage rbac.user_role grants via the new
-- /admin/rbac/* routes in auth_gate + the "Users & Roles" UI screen.
--
-- Bootstrap: one hand-rolled INSERT seeds Mohan as the first rbac_admin
-- (see db/migrations/121_rbac_bootstrap_admin.sql).
--
-- Reversible: 120_rbac_admin_tier.down.sql drops the new tier value (any
-- rows with tier='rbac_admin' must be deleted or demoted first; the down
-- mig fails-fast if they exist rather than silently demoting).

BEGIN;

-- Drop the old CHECK and replace. Postgres has no IF EXISTS clause on
-- ALTER TABLE ... DROP CONSTRAINT, so we resolve the constraint name
-- via pg_constraint to stay idempotent if the name has rotated.
DO $$
DECLARE
    constraint_name TEXT;
BEGIN
    SELECT conname
      INTO constraint_name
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
  ADD CONSTRAINT user_role_tier_check
  CHECK (tier IN ('voc_agent', 'stakeholder', 'rbac_admin'));

COMMENT ON CONSTRAINT user_role_tier_check ON rbac.user_role IS
  'RBAC v1.1 (mig 120, 2026-05-19): tier enum extended to include rbac_admin. '
  'org_viewer remains the implicit floor (no row needed).';

-- Record in mig table (single-writer pattern used across this project).
INSERT INTO migrations.applied (name, applied_at)
VALUES ('120_rbac_admin_tier', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
