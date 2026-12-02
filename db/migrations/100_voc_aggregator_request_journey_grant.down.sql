-- 100_voc_aggregator_request_journey_grant.down.sql
-- Reverses mig 100: revokes the column-level SELECT grant added above.
-- After rollback, voc_aggregator has no access to request_journey.journey
-- and the INSERT-time customer_id resolver will fall through to NULL on
-- every nps_flagged + legacy_sheet row (current pre-fix behaviour).

BEGIN;

REVOKE SELECT (request_id, customer_id)
    ON request_journey.journey
    FROM voc_aggregator;

DELETE FROM migrations.applied
    WHERE name = '100_voc_aggregator_request_journey_grant';

COMMIT;
