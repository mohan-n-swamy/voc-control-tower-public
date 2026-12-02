-- 138_netra_review_tiers.down.sql
-- Rollback for the Netra review-role tier extension. Fails-fast if any
-- reviewer/adjudicator rows exist — demote or delete them first (silent
-- demotion would lose the audit trail + break Netra role resolution).

BEGIN;

DO $$
DECLARE
    netra_count INT;
BEGIN
    SELECT COUNT(*) INTO netra_count
      FROM rbac.user_role
     WHERE tier IN ('reviewer', 'adjudicator');

    IF netra_count > 0 THEN
        RAISE EXCEPTION
          'Cannot drop reviewer/adjudicator tiers — % active row(s) exist. '
          'Delete or demote them first (e.g. UPDATE rbac.user_role SET active=false '
          'WHERE tier IN (''reviewer'',''adjudicator''); ).',
          netra_count;
    END IF;
END $$;

ALTER TABLE rbac.user_role
  DROP CONSTRAINT IF EXISTS user_role_tier_check;

-- Restore the post-mig-120 enum (before Netra).
ALTER TABLE rbac.user_role
  ADD CONSTRAINT user_role_tier_check
  CHECK (tier IN ('voc_agent', 'stakeholder', 'rbac_admin'));

DELETE FROM migrations.applied WHERE name = '138_netra_review_tiers';

COMMIT;
