-- 142_golden_flow_prune_stale_channels.sql — one-time cleanup of pre-062 channel buckets (spec 062)
-- Spec 062 switched golden_flow.rollup channel taxonomy from the raw `source` scheme
-- (D2C/B2C/B2C Not tagged/Partner/Consultant/B2B Partner/UNKNOWN) to the WBR 5-bucket scheme
-- (Camp/ServiceHub/Partner/D2C/eClinic). The backfill UPSERTs the 5 new buckets but cannot delete
-- rows keyed on now-obsolete dimension_values — so 3,080 stale channel rows (B2B Partner, B2C,
-- B2C Not tagged, Consultant, UNKNOWN across all periods/metric_keys) lingered after backfill.
-- This prunes them. Idempotent (re-run deletes 0). Only dimension='channel' rows outside the
-- canonical 5 are touched; overall + city dimensions untouched.
BEGIN;

DELETE FROM golden_flow.rollup
WHERE dimension = 'channel'
  AND dimension_value NOT IN ('Camp', 'ServiceHub', 'Partner', 'D2C', 'eClinic');

INSERT INTO migrations.applied(name)
VALUES ('142_golden_flow_prune_stale_channels')
    ON CONFLICT DO NOTHING;

COMMIT;
