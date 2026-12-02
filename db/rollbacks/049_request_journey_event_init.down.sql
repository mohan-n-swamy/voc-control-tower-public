-- 049_request_journey_event_init.down.sql
-- Rollback for M3 Phase 1B event log.

BEGIN;

DROP TABLE IF EXISTS request_journey.event_dead_letter;

-- Cascading drop of parent + all partitions
DROP TABLE IF EXISTS request_journey.event CASCADE;

DELETE FROM migrations.applied WHERE name = '049_request_journey_event_init';

COMMIT;
