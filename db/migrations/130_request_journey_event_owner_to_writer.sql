-- 130_request_journey_event_owner_to_writer.sql
--
-- Transfers ownership of request_journey.event from voc_ct_admin to the
-- writer role voc_request_journey.
--
-- Caught 2026-06-19 in the sync-outage triage: the partition maintainer
-- (voc-ct-request-journey-partition-maintainer.service, runs as
-- voc_request_journey) failed every run with:
--     "ERROR creating event_y2026m12: must be owner of table event"
-- Postgres requires the table OWNER to run CREATE TABLE ... PARTITION OF.
-- The initial 13 partitions were created by voc_ct_admin at migration-049
-- deploy time, so they exist — but the maintainer cannot extend the partition
-- set forward, leaving < 6 forward partitions (a data-quality invariant).
--
-- Fix (least-privilege correct): make the writer role the owner. The maintainer
-- is the only process that issues partition DDL; it should own the table.
-- Future partitions inherit owner from the parent automatically. Existing
-- partitions stay owned by voc_ct_admin (harmless — maintainer only CREATEs).
--
-- Idempotent: ALTER ... OWNER TO is a no-op if already owned by the target.

ALTER TABLE request_journey.event OWNER TO voc_request_journey;

INSERT INTO migrations.applied(name)
VALUES ('130_request_journey_event_owner_to_writer')
    ON CONFLICT DO NOTHING;
