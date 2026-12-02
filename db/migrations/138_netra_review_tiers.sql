-- 138_netra_review_tiers.sql
-- Extend rbac.user_role.tier CHECK enum to include the Netra review roles
-- 'reviewer' and 'adjudicator'.
--
-- Context: the Netra grooming-audit review webapp (served at app.example.org/netra,
-- inside this VoC Control Tower stack) resolves its roles from THIS table — read over a
-- dedicated read-only DSN (role netra_rbac_ro). It needs two tiers beyond the M24 set:
--   reviewer    — may blind-score the sampled review worklist (REVIEW only)
--   adjudicator — may resolve Netra-vs-human disagreements into truth labels (ADJUDICATE only)
-- org_viewer remains the implicit floor (no row). rbac_admin keeps both capabilities.
-- A user may hold BOTH reviewer AND adjudicator (two active rows) — Netra unions them.
--
-- History: these two values were first added by an ad-hoc ALTER on prod voc-ct-db on
-- 2026-06-29 to unblock the Netra role rollout; THIS migration records that change in
-- migrations.applied so a future re-run of the enum-defining migrations cannot silently
-- drop them. Idempotent (drop + re-add the constraint), mirrors mig 120.
--
-- Reversible: 138_netra_review_tiers.down.sql restores the pre-Netra enum
-- (fails-fast if any reviewer/adjudicator rows exist).

BEGIN;

-- Drop whatever the current tier CHECK is named (ad-hoc ALTERs may have renamed it).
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
  ADD CONSTRAINT user_role_tier_check
  CHECK (tier IN ('voc_agent', 'stakeholder', 'rbac_admin', 'reviewer', 'adjudicator'));

COMMENT ON CONSTRAINT user_role_tier_check ON rbac.user_role IS
  'tier enum: voc_agent, stakeholder, rbac_admin (mig 120) + reviewer, adjudicator '
  '(mig 138, 2026-06-29, Netra review roles). org_viewer = implicit floor (no row).';

INSERT INTO migrations.applied (name, applied_at)
VALUES ('138_netra_review_tiers', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
