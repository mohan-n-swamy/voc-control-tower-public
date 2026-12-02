-- 130_request_journey_event_owner_to_writer.down.sql
-- Revert ownership of request_journey.event back to voc_ct_admin.
ALTER TABLE request_journey.event OWNER TO voc_ct_admin;
