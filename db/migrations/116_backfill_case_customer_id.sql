-- 116_backfill_case_customer_id.sql
-- 2026-05-18 — Backfill voc_complaints.case.customer_id from customer_360.order_patient.
--
-- Mohan flagged VOC-10001 (BLR1000102): header shows [CUSTOMER] mask post-Reveal
-- because case.customer_id is NULL. order_patient has request_id=1000102 →
-- customer_id=900100 (Customer Alpha). The nps_flagged case-ingest path never
-- backfilled the linkage. Same pattern for all nps_flagged + freshdesk_webhook
-- cases whose request_id resolves through order_patient.
--
-- Strategy: strip city-prefix (BLR/MUM/HYD/NOA/DEL/...) → numeric request_id →
-- LEFT JOIN order_patient (numeric request_id key). Only fill where the case
-- row currently has customer_id IS NULL. Multi-patient orders pick the first
-- matched customer_id deterministically (MIN).
--
-- Idempotent. Re-running is a no-op.

BEGIN;

WITH match AS (
    SELECT c.voc_case_id, MIN(op.customer_id) AS customer_id
    FROM voc_complaints.case c
    JOIN customer_360.order_patient op
      ON op.request_id::text = REGEXP_REPLACE(c.request_id, '^[A-Z]+', '')
    WHERE c.customer_id IS NULL
      AND c.request_id IS NOT NULL
      AND c.request_id <> ''
      AND op.customer_id IS NOT NULL
    GROUP BY c.voc_case_id
)
UPDATE voc_complaints.case c
SET customer_id = m.customer_id
FROM match m
WHERE c.voc_case_id = m.voc_case_id
  AND c.customer_id IS NULL;

INSERT INTO migrations.applied (name, applied_at)
VALUES ('116_backfill_case_customer_id', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
