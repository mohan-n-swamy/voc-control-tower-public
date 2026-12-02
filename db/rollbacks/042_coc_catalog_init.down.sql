-- 042_coc_catalog_init.down.sql
-- Reverts 042_coc_catalog_init.sql
--
-- DESTRUCTIVE: drops the entire coc_catalog schema (8 tables) + the
-- voc_coc_catalog role. Only run if rollback is required AND there is a
-- fresh pg_dump snapshot of coc_catalog.* available.
-- ----------------------------------------------------------------------------

BEGIN;

DROP SCHEMA IF EXISTS coc_catalog CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_coc_catalog') THEN
    -- Reassign ownership of any leftover objects, then drop the role.
    REASSIGN OWNED BY voc_coc_catalog TO postgres;
    DROP OWNED BY voc_coc_catalog;
    DROP ROLE voc_coc_catalog;
  END IF;
END
$$;

COMMIT;
