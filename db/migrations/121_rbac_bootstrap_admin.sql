-- 121_rbac_bootstrap_admin.sql
-- RBAC v1.1 bootstrap — seed Mohan as the first rbac_admin so the
-- /admin/rbac/* UI has at least one user who can grant tiers to others.
--
-- Idempotent: ON CONFLICT DO NOTHING via the UNIQUE(email, tier) WHERE
-- active=TRUE partial index from mig 084. If a non-active row exists
-- (revoked rbac_admin grant), this mig re-activates it via update on
-- conflict path — see the explicit UPDATE below.
--
-- Must run AFTER 120_rbac_admin_tier.sql (which extends the CHECK enum).
-- Validated by the ordered migrations.applied lookup.

BEGIN;

-- Precondition: mig 120 must be applied (CHECK includes 'rbac_admin').
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM migrations.applied
         WHERE name = '120_rbac_admin_tier'
    ) THEN
        RAISE EXCEPTION
          '121_rbac_bootstrap_admin.sql requires 120_rbac_admin_tier.sql to be applied first';
    END IF;
END $$;

-- Insert (or re-activate) Mohan as rbac_admin.
INSERT INTO rbac.user_role (email, tier, scope, granted_by, notes, active)
VALUES (
    'operator@ops.example.org',
    'rbac_admin',
    '{}'::jsonb,
    'bootstrap',
    'Initial RBAC v1.1 admin per rollout 2026-05-19; can grant/revoke other rbac_admin + voc_agent grants via /admin/rbac/* UI.',
    TRUE
)
ON CONFLICT (email, tier) WHERE active = TRUE DO NOTHING;

-- Belt-and-braces: if a previously revoked row exists for this email+tier,
-- the ON CONFLICT predicate doesn't fire (it only matches active=TRUE),
-- so the INSERT above succeeds and a duplicate inactive row stays around.
-- Clean up any duplicates so the email has exactly one active rbac_admin row.
UPDATE rbac.user_role
   SET active = FALSE
 WHERE email = 'operator@ops.example.org'
   AND tier = 'rbac_admin'
   AND user_role_id NOT IN (
        SELECT MAX(user_role_id)
          FROM rbac.user_role
         WHERE email = 'operator@ops.example.org'
           AND tier = 'rbac_admin'
           AND active = TRUE
   );

INSERT INTO migrations.applied (name, applied_at)
VALUES ('121_rbac_bootstrap_admin', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
