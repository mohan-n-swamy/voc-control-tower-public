-- 209 down — restore the pre-G-9 tier CHECK (the mig 138 state).
-- Refuses rather than aborting or deleting somebody's grants if any G-9 role was
-- seeded while 209 was live; the operator decides what happens to those rows.
BEGIN;

DO $$
DECLARE n INT;
BEGIN
  SELECT count(*) INTO n FROM rbac.user_role
   WHERE tier IN ('trainer','hmo','logistic_manager','city_head','training_team');
  IF n > 0 THEN
    RAISE EXCEPTION
      '209 down blocked: % rbac.user_role row(s) hold a G-9 tier. '
      'Re-tier or deactivate them first, then re-run this down migration.', n;
  END IF;
END $$;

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
    'voc_agent', 'stakeholder', 'rbac_admin', 'reviewer', 'adjudicator'
  ));

COMMENT ON CONSTRAINT user_role_tier_check ON rbac.user_role IS
  'tier enum: voc_agent, stakeholder, rbac_admin (mig 120) + reviewer, adjudicator '
  '(mig 138, 2026-06-29, Netra review roles). org_viewer = implicit floor (no row).';

DELETE FROM migrations.applied WHERE name = '209_g9_tier_ladder';

COMMIT;
