-- 044_coc_catalog_grant_specialist_360.sql
-- 2026-05-13  M1 Stage 9 V-gate finding: voc_specialist_360 role (created in
-- 029 before my 042) was missing from the reader list. Cross-module read
-- path tested in V-gate 9.3 failed with "permission denied for schema
-- coc_catalog".
--
-- Forward-fix: add voc_specialist_360 to the reader fan-out + future-proof by
-- documenting that any NEW service role added later must be added here.
-- ----------------------------------------------------------------------------

BEGIN;

GRANT USAGE ON SCHEMA coc_catalog TO voc_specialist_360;
GRANT SELECT ON ALL TABLES IN SCHEMA coc_catalog TO voc_specialist_360;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_coc_catalog IN SCHEMA coc_catalog
  GRANT SELECT ON TABLES TO voc_specialist_360;

INSERT INTO migrations.applied(name) VALUES ('044_coc_catalog_grant_specialist_360') ON CONFLICT DO NOTHING;

COMMIT;
