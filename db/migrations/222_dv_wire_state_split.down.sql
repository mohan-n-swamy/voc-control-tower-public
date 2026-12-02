-- 222 down — removes the split column and restores the pre-222 view + grants.
-- The view recreate keeps the 211/212 columns (they belong to their own migrations);
-- only dv_resch_wire_state disappears with its column.
BEGIN;

DROP VIEW IF EXISTS specialist_wbr.enriched_order_fact;

ALTER TABLE specialist_wbr.order_fact DROP COLUMN IF EXISTS dv_resch_wire_state;

COMMENT ON COLUMN specialist_wbr.order_fact.dv_wire_state IS NULL;

CREATE VIEW specialist_wbr.enriched_order_fact AS
  SELECT f.*, f.created_at AS occurred_at
  FROM specialist_wbr.order_fact f;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
    GRANT SELECT ON specialist_wbr.enriched_order_fact TO voc_orchestrator;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    GRANT SELECT ON specialist_wbr.enriched_order_fact TO voc_specialist_360;
  END IF;
END $$;

DELETE FROM migrations.applied WHERE name = '222_dv_wire_state_split';

COMMIT;
