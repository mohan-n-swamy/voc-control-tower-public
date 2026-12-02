-- 211_order_fact_patient_age_range.sql — capture BOTH ends of the patient age range.
--
-- WHY. customer_360.order_patient is one row per PATIENT. 9 per cent of orders carry
-- more than one patient and 205,712 of those have DIFFERENT ages (measured on prod
-- 2026-08-30). A single patient_age column therefore forces a silent choice on roughly
-- 7 per cent of all orders, and whichever end you pick, the other is lost: pick the
-- youngest and every geriatric draw on a mixed order disappears; pick the oldest and
-- every paediatric one does.
--
-- Mohan, 2026-08-30: "we have to have both min and max". So store both.
--
-- age_segment keeps its LOCKED three-value vocabulary (R-8: paediatric · geriatric ·
-- neither) and is unchanged. It is derived as paediatric when the YOUNGEST patient is
-- under 12, geriatric when the OLDEST is 60 or over, paediatric winning when an order
-- is genuinely both. That precedence is a lossy summary BY DESIGN -- the unabridged
-- truth is these two columns, and any screen that needs "was there a child AND an
-- elder on this order" reads them rather than age_segment.

BEGIN;

ALTER TABLE specialist_wbr.order_fact
  ADD COLUMN IF NOT EXISTS patient_age_min INT,
  ADD COLUMN IF NOT EXISTS patient_age_max INT;

COMMENT ON COLUMN specialist_wbr.order_fact.patient_age_min IS
  'Youngest patient on the order (customer_360.order_patient is one row per patient). '
  'Drives the paediatric arm of age_segment. NULL when no age resolved.';
COMMENT ON COLUMN specialist_wbr.order_fact.patient_age_max IS
  'Oldest patient on the order. Drives the geriatric arm of age_segment. '
  'Equal to patient_age_min on a single-patient order (91 per cent of orders).';

-- Sanity: min can never exceed max.
ALTER TABLE specialist_wbr.order_fact
  ADD CONSTRAINT order_fact_age_range_chk
  CHECK (patient_age_min IS NULL OR patient_age_max IS NULL OR patient_age_min <= patient_age_max);

INSERT INTO migrations.applied(name) VALUES ('211_order_fact_patient_age_range') ON CONFLICT DO NOTHING;

COMMIT;
