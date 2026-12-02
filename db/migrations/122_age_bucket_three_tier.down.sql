-- Rollback for 122_age_bucket_three_tier.sql — restore 7-bucket pass-through.

BEGIN;

CREATE OR REPLACE VIEW customer_360.order_patient_safe AS
SELECT
    request_id,
    customer_id,
    patient_name,
    age_bucket,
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

DELETE FROM migrations.applied WHERE name = '122_age_bucket_three_tier';

COMMIT;
