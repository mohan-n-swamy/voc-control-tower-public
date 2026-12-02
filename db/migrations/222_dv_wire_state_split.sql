-- 222_dv_wire_state_split.sql
--
-- WHY. Migration 201 gave is_dv_flagged (MEA-5) and is_dv_reschedule (MEA-6) ONE shared
-- dv_wire_state. MEA-5's feed is now live (specialist_wbr_difficult_vein_sync, full_resync
-- 2026-08-31: 1,922 events) while MEA-6's only reason-bearing source
-- (STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED) stopped updating 2026-08-11. With one
-- column, marking the flag side 'live' turns V2-RAW's saved_filter=dv_reschedules 503
-- guard into empty 200s — the exact lie pack/V2-RAW/risks.md names. Split decided by the
-- coordinator 2026-08-31 under Mohan's standing "wire it" + the never-fake rule.
--
-- After this migration:
--   dv_wire_state        speaks ONLY for is_dv_flagged    (MEA-5; specialist_wbr_dv_flag_wire)
--   dv_resch_wire_state  speaks ONLY for is_dv_reschedule (MEA-6; needs_live_wire until a
--                        reschedule-reason feed exists again)
--
-- The enriched_order_fact view is dropped and recreated: a view freezes `f.*` at creation
-- time, so the 201 view never picked up 211/212's patient_age_min/max and
-- is_paediatric/is_geriatric columns either — this recreate heals that drift and carries
-- dv_resch_wire_state.

BEGIN;

ALTER TABLE specialist_wbr.order_fact
  ADD COLUMN IF NOT EXISTS dv_resch_wire_state TEXT NOT NULL DEFAULT 'needs_live_wire'
    CHECK (dv_resch_wire_state IN ('needs_live_wire', 'live'));

COMMENT ON COLUMN specialist_wbr.order_fact.dv_wire_state IS
  'MEA-5 flag side only (is_dv_flagged) since migration 222; the reschedule side is dv_resch_wire_state';
COMMENT ON COLUMN specialist_wbr.order_fact.dv_resch_wire_state IS
  'MEA-6 reschedule side (is_dv_reschedule); needs_live_wire until a reschedule-reason feed lands';

DROP VIEW IF EXISTS specialist_wbr.enriched_order_fact;
-- FLOWS.md calls entity 30 specialist_wbr.enriched_order_fact; ENTITY-MODEL.md wins on the
-- name (201's original comment). occurred_at = created_at, unchanged.
CREATE VIEW specialist_wbr.enriched_order_fact AS
  SELECT f.*, f.created_at AS occurred_at
  FROM specialist_wbr.order_fact f;

-- Re-grants: DROP VIEW destroyed 201's grants on the view. Guarded so a fresh dev DB
-- without the roles does not fail the migration (207/210 precedent).
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
    GRANT SELECT ON specialist_wbr.enriched_order_fact TO voc_orchestrator;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    GRANT SELECT ON specialist_wbr.enriched_order_fact TO voc_specialist_360;
  END IF;
END $$;

INSERT INTO migrations.applied(name) VALUES ('222_dv_wire_state_split') ON CONFLICT DO NOTHING;

COMMIT;
