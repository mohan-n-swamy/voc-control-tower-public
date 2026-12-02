-- 133_customer_360_journey_update_grant.down.sql
REVOKE UPDATE ON request_journey.journey FROM voc_customer_360;
REVOKE USAGE ON SCHEMA request_journey FROM voc_customer_360;
