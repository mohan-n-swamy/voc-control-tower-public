-- 122_age_bucket_three_tier.sql
-- Mohan 2026-05-19 on the case-page §9 Customer record panel:
--   "what is this adult middle etc — we had a clear one pediatric/geriatric/adult"
--
-- The base GENERATED column on customer_360.order_patient carries 7 buckets
-- (infant/toddler/child/teen/adult/middle/senior/unknown). Mohan wants the
-- UI surface uniform across the project's other places (FieldSpecialist 360 age-mix
-- chips, orchestrator pediatric/geriatric segment compares, etc.) which all
-- use the 3-tier scheme: pediatric / adult / geriatric.
--
-- Surgical fix: remap at the READ-side view. Base column stays as-is (no
-- 2.8M-row rewrite, no DDL lock). The case-page §9 panel reads from
-- order_patient_safe so this view-only change resurfaces 3-tier values
-- immediately on next query.
--
-- Bucket mapping (clinical convention used elsewhere in this codebase):
--   patient_age < 18          → pediatric  (covers infant/toddler/child/teen)
--   patient_age 18-59         → adult      (covers adult/middle)
--   patient_age >= 60         → geriatric  (covers senior)
--   otherwise (NULL / unknown) → unknown
--
-- Cost: zero — CREATE OR REPLACE VIEW is metadata-only. No lock.

BEGIN;

CREATE OR REPLACE VIEW customer_360.order_patient_safe AS
SELECT
    request_id,
    customer_id,
    patient_name,
    CASE
        WHEN age_bucket IN ('infant', 'toddler', 'child', 'teen') THEN 'pediatric'
        WHEN age_bucket IN ('adult', 'middle')                    THEN 'adult'
        WHEN age_bucket = 'senior'                                THEN 'geriatric'
        ELSE 'unknown'
    END AS age_bucket,
    patient_mobile_last4,
    specialist_id_at_completion,
    order_amount_inr,
    city_code,
    pincode_prefix,
    payment_mode,
    test_count,
    test_category_summary,
    order_created_at,
    order_completed_at,
    snowflake_synced_at
FROM customer_360.order_patient;

INSERT INTO migrations.applied (name, applied_at)
VALUES ('122_age_bucket_three_tier', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
