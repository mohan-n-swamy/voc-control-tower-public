-- 070_social_init.down.sql
-- Rollback for 070_social_init.sql (M14 social_media_ingest)
--
-- Reverses: schema, tables, role. Idempotent.
-- WARNING: DROPs the social schema CASCADE — loses all ingested posts.
--          Use only if M14 ingest has not yet collected production data.

BEGIN;

-- Drop dependent objects via CASCADE
DROP SCHEMA IF EXISTS social CASCADE;

-- Drop role (only if no objects remain owned by it — safe via REASSIGN/DROP OWNED first if needed)
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_social_ingest') THEN
    -- Revoke residual grants on parent schemas
    REVOKE ALL ON SCHEMA customer_360             FROM voc_social_ingest;
    REVOKE REFERENCES ON customer_360.customer    FROM voc_social_ingest;
    DROP OWNED BY voc_social_ingest CASCADE;
    DROP ROLE voc_social_ingest;
  END IF;
END
$$;

-- Remove self-record
DELETE FROM migrations.applied WHERE name = '070_social_init';

COMMIT;
