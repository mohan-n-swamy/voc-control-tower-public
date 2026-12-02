-- 076_voc_complaints_init.down.sql
-- Rolls back 076: drops voc_complaints schema (cascades all 5 tables) + role
-- WARNING: destroys all case rows. Snapshot pg_dump before applying.

BEGIN;

DROP SCHEMA IF EXISTS voc_complaints CASCADE;

REVOKE SELECT ON nps.response                FROM voc_aggregator;
REVOKE SELECT ON social.post                 FROM voc_aggregator;
REVOKE SELECT ON adhoc.complaint             FROM voc_aggregator;
REVOKE SELECT ON TelephonyProvider.call_summary       FROM voc_aggregator;
REVOKE SELECT ON TelephonyProvider.transcript         FROM voc_aggregator;
REVOKE SELECT ON voc.complaint               FROM voc_aggregator;
REVOKE SELECT ON customer_360.order_patient  FROM voc_aggregator;
REVOKE SELECT ON specialist_360.identity         FROM voc_aggregator;

DROP ROLE IF EXISTS voc_aggregator;

DELETE FROM migrations.applied WHERE name = '076_voc_complaints_init';

COMMIT;
