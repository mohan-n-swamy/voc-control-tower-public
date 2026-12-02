-- 131_ozonetel_request_journey_read.down.sql
REVOKE SELECT ON request_journey.journey FROM voc_telephony;
REVOKE USAGE ON SCHEMA request_journey FROM voc_telephony;
