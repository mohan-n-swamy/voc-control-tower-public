-- 046_request_journey_init.down.sql
-- DESTRUCTIVE: drops request_journey schema + voc_request_journey role.

BEGIN;

DROP SCHEMA IF EXISTS request_journey CASCADE;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_request_journey') THEN
    REASSIGN OWNED BY voc_request_journey TO postgres;
    DROP OWNED BY voc_request_journey;
    DROP ROLE voc_request_journey;
  END IF;
END
$$;

COMMIT;
