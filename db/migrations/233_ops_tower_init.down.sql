-- 233_ops_tower_init.down.sql — drops the Operations Control Tower substrate.
-- Destroys the acceptance marks and operator records. Take a pg_dump of ops_tower first.
BEGIN;
REVOKE SELECT ON hub_org.hub, hub_org.city, specialist_wbr.order_fact FROM voc_metrics_writer;
DROP SCHEMA IF EXISTS ops_tower CASCADE;
DELETE FROM migrations.applied WHERE name = '233_ops_tower_init';
COMMIT;
