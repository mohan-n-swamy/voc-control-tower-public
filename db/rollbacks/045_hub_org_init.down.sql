-- 045_hub_org_init.down.sql
-- DESTRUCTIVE: drops hub_org schema (2 tables + view) and voc_hub_org role.

BEGIN;

DROP SCHEMA IF EXISTS hub_org CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_hub_org') THEN
    REASSIGN OWNED BY voc_hub_org TO postgres;
    DROP OWNED BY voc_hub_org;
    DROP ROLE voc_hub_org;
  END IF;
END
$$;

COMMIT;
