-- 120_rbac_admin_tier.down.sql
-- Rollback for RBAC v1.1 tier extension. Fails-fast if any rbac_admin
-- rows exist — promote-then-demote them manually before running the
-- rollback (silent demotion would lose the audit trail).

BEGIN;

DO $$
DECLARE
    admin_count INT;
BEGIN
    SELECT COUNT(*) INTO admin_count
      FROM rbac.user_role
     WHERE tier = 'rbac_admin';

    IF admin_count > 0 THEN
        RAISE EXCEPTION
          'Cannot drop rbac_admin tier — % active rbac_admin row(s) exist. '
          'Demote them with UPDATE rbac.user_role SET tier=''voc_agent'' WHERE tier=''rbac_admin''; first.',
          admin_count;
    END IF;
END $$;

ALTER TABLE rbac.user_role
  DROP CONSTRAINT IF EXISTS user_role_tier_check;

ALTER TABLE rbac.user_role
  ADD CONSTRAINT user_role_tier_check
  CHECK (tier IN ('voc_agent', 'stakeholder'));

DELETE FROM migrations.applied WHERE name = '120_rbac_admin_tier';

COMMIT;
