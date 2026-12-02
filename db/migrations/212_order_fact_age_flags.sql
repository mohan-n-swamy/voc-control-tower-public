-- 212_order_fact_age_flags.sql — independent paediatric / geriatric flags.
--
-- THE RULE IS ALREADY LOCKED. METRIC-REGISTRY.md:141, locked by Mohan 2026-08-18:
--
--   "A REQUEST is pediatric when ANY of its completed orders has patient age < 12;
--    geriatric when ANY has age >= 60 (a family booking can be both). NOT the
--    FieldSpecialist-360 UI's <18 tier. Age is the PATIENT's, not the booker's. Requests with
--    no recorded patient age (~0.2 per cent) are excluded."
--
-- "a family booking can be both" is the operative clause. 211 stored the range but
-- age_segment still had to collapse it to ONE of three values (R-8), which reported a
-- child-and-elder order as paediatric only and silently lost the geriatric draw. That
-- contradicted the locked rule.
--
-- These two flags are the authoritative answer and they are INDEPENDENT: both true on
-- a mixed order. GENERATED ALWAYS ... STORED, derived by Postgres from the min/max
-- columns 211 added, so they can never drift from the ages they describe and no worker
-- code can set them wrongly. NULL when the order resolved no patient age at all --
-- that is the registry's "excluded", not a false.
--
-- age_segment is NOT changed. It keeps R-8's three-value vocabulary and remains a lossy
-- summary for the surfaces that already read it; these flags are what the pediatric and
-- geriatric metrics must use.

BEGIN;

ALTER TABLE specialist_wbr.order_fact
  ADD COLUMN IF NOT EXISTS is_paediatric BOOLEAN
    GENERATED ALWAYS AS (patient_age_min < 12) STORED,
  ADD COLUMN IF NOT EXISTS is_geriatric BOOLEAN
    GENERATED ALWAYS AS (patient_age_max >= 60) STORED;

COMMENT ON COLUMN specialist_wbr.order_fact.is_paediatric IS
  'ANY patient on the order is under 12 (METRIC-REGISTRY:141, locked 2026-08-18). '
  'Independent of is_geriatric: a family booking can be both. NULL = no age resolved.';
COMMENT ON COLUMN specialist_wbr.order_fact.is_geriatric IS
  'ANY patient on the order is 60 or over (METRIC-REGISTRY:141, locked 2026-08-18). '
  'Independent of is_paediatric: a family booking can be both. NULL = no age resolved.';

-- The metrics filter on these, and both arms are read independently.
CREATE INDEX IF NOT EXISTS idx_order_fact_paediatric
  ON specialist_wbr.order_fact (e_date) WHERE is_paediatric;
CREATE INDEX IF NOT EXISTS idx_order_fact_geriatric
  ON specialist_wbr.order_fact (e_date) WHERE is_geriatric;

INSERT INTO migrations.applied(name) VALUES ('212_order_fact_age_flags') ON CONFLICT DO NOTHING;

COMMIT;
