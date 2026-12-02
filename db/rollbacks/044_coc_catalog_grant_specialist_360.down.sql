-- 044_coc_catalog_grant_specialist_360.down.sql

BEGIN;

REVOKE SELECT ON ALL TABLES IN SCHEMA coc_catalog FROM voc_specialist_360;
REVOKE USAGE ON SCHEMA coc_catalog FROM voc_specialist_360;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_coc_catalog IN SCHEMA coc_catalog
  REVOKE SELECT ON TABLES FROM voc_specialist_360;

COMMIT;
