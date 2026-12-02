-- 125_voc_freshdesk_recent_customer_grant.sql
-- 2026-05-20 — Grant voc_freshdesk_recent SELECT on customer_id +
-- customer_mobile_e164 cols of customer_360.customer.
--
-- Probe (per probe-real-data tenet 2026-05-14):
--   1. Schema: \d customer_360.customer → customer_id BIGINT, customer_mobile_e164 TEXT
--   2. Grants today: voc_freshdesk_recent has REFERENCES (13 cols) but NO SELECT
--      on customer table (per audit Ax4 P0-2 2026-05-20).
--   3. Worker code: src/workers/freshdesk_recent_sync.py:820,847,871,899 SELECTs
--      cq.request_id, cq.customer_phone, c.customer_id and JOINs on
--      c.customer_mobile_e164.
--   4. Net effect: worker fails every hour with "permission denied for table
--      customer" → freshdesk_recent.interaction stale ~4 days as of audit.
--   5. Column-level grant (mig 098/099 pattern) keeps least-privilege:
--      voc_freshdesk_recent reads only what it needs (customer_id + mobile_e164),
--      not the PII columns (name, address, dob).

BEGIN;

GRANT SELECT (customer_id, customer_mobile_e164)
  ON customer_360.customer
  TO voc_freshdesk_recent;

COMMIT;

-- V-gate: worker no longer logs "permission denied for table customer"
--         within next ~5 min after grant + systemctl start.
