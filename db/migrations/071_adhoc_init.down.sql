-- 071_adhoc_init.down.sql
-- Rollback for 071_adhoc_init.sql (M15 adhoc_voc)
--
-- WARNING: DROPs the adhoc schema CASCADE — loses all paste-and-extract
-- rows + LLM-derived classifications + extractor_log audit + history.
-- Use only if M15 has not yet collected production data worth preserving.

BEGIN;

DROP SCHEMA IF EXISTS adhoc CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_adhoc') THEN
    -- Revoke residual grants on parent schemas
    REVOKE ALL ON SCHEMA customer_360             FROM voc_adhoc;
    REVOKE ALL ON SCHEMA specialist_360               FROM voc_adhoc;
    REVOKE REFERENCES ON customer_360.customer    FROM voc_adhoc;
    REVOKE REFERENCES ON specialist_360.identity      FROM voc_adhoc;
    DROP OWNED BY voc_adhoc CASCADE;
    DROP ROLE voc_adhoc;
  END IF;
END
$$;

DELETE FROM migrations.applied WHERE name = '071_adhoc_init';

COMMIT;
