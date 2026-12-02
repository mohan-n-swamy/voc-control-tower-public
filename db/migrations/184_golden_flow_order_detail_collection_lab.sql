-- 184_golden_flow_order_detail_collection_lab.sql
--
-- Adds collection-mode + lab-type columns to the Golden Flow per-order drilldown, so the
-- failed-cases export (JSON + CSV, keyed by request_id) can answer "which collection mode was
-- this, and did it touch an external lab?" (Mohan 2026-07-28).
--
-- collection_type — canonical map from docs/channel-source-classification.md (LOCKED, do not
--   re-derive): REQUESTS.collection_type int → 0=At-Home · 1,2=In-Clinic · 3=Camps · 4=ServiceHub.
--   Probe 2026-07-20 week: 0→17,821 (77.5%) · 4→2,265 (9.8%) · 2→2,219 (9.6%) · 3→697 (3.0%).
--   Zero NULLs, value 1 unused in practice but mapped per canon. TEXT (not int) because the
--   export is human-facing and the label is the useful unit.
--
-- has_inhouse / has_national_referral / has_outsourced — THREE BOOLEAN FLAGS, not one label.
--   An order spans multiple labs: probe 2026-07-20 found 4,327 of 24,034 orders (18.0%) touch
--   >1 distinct lab and 1,744 (7.3%) touch >1 lab TYPE. A single precedence-collapsed column
--   ('Outsourced' wins) would silently misrepresent those 1,744 orders — an order that is 90%
--   in-house with one outsourced test would read as simply "Outsourced". Flags keep the mix
--   visible and are the shape Mohan chose ("some will have all three or one type").
--   Lab-type definition per docs/channel-source-classification.sql:14-18:
--     Inhouse           = lab_masters.inhouse = 1
--     National Referral = lab_name = 'Central Reference Lab' AND inhouse <> 1
--     Outsourced        = any other matched lab
--   All three FALSE = no transaction_logs row for that order in the period (236 orders / 1.0%
--   in the probe week) — i.e. no lab data, NOT "in-house by default". Distinguishable because
--   all-false is a real state, not a NULL.
--
-- NULLABLE + no DEFAULT: rows written before the spec-063 collection/lab backfill carry NULL,
-- which reads honestly as "not computed for this period" rather than a fabricated 'At-Home' or
-- FALSE. The API omits the field when NULL rather than claiming a value.

BEGIN;

ALTER TABLE golden_flow.order_detail
    ADD COLUMN IF NOT EXISTS collection_type        TEXT,
    ADD COLUMN IF NOT EXISTS has_inhouse            BOOLEAN,
    ADD COLUMN IF NOT EXISTS has_national_referral  BOOLEAN,
    ADD COLUMN IF NOT EXISTS has_outsourced         BOOLEAN;

-- Guard the canonical vocabulary: a typo'd or re-derived label fails loudly on INSERT rather
-- than silently splitting the export into 'ServiceHub' vs 'occ' vs 'Occ'. NULL allowed (pre-backfill).
ALTER TABLE golden_flow.order_detail
    DROP CONSTRAINT IF EXISTS ck_gf_order_detail_collection_type;
ALTER TABLE golden_flow.order_detail
    ADD CONSTRAINT ck_gf_order_detail_collection_type
    CHECK (collection_type IS NULL
           OR collection_type IN ('At-Home', 'In-Clinic', 'Camps', 'ServiceHub'));

-- Column-level grants per feedback_column_level_grant_default: the writer role already holds
-- table-level INSERT/UPDATE from mig 144, and voc_orchestrator holds table-level SELECT, so
-- new columns inherit both. No additional GRANT needed -- documented here so a future reader
-- does not assume an omission.

INSERT INTO migrations.applied(name)
VALUES ('184_golden_flow_order_detail_collection_lab')
    ON CONFLICT DO NOTHING;

COMMIT;
