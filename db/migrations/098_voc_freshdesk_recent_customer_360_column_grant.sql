-- 098_voc_freshdesk_recent_customer_360_column_grant.sql
-- 2026-05-16  freshdesk_recent_api worker JOINs customer_360.customer to resolve
--             callback_queue.customer_phone → customer_id (routes.py:175-179).
--
-- Problem: mig 094 REVOKE'd SELECT ON customer_360.customer FROM voc_freshdesk_recent
--          to enforce PII safe-view boundary. But customer_safe omits
--          customer_mobile_e164, so the safe-view path does NOT cover this lookup.
--          Without this grant, on any fresh deploy the route returns 500 permanently.
--
-- Fix: column-level GRANT (Postgres ≥ 9.0, we are on PG16) — grants only the two
--      columns the worker actually reads:
--        customer_id          — returned to caller (non-PII foreign key)
--        customer_mobile_e164 — used in the JOIN predicate (E.164 normalised mobile)
--      All other PII columns (customer_name, dob, etc.) remain inaccessible to this role.
--
-- DQ-check: G5 in ops/data-quality-check.sh is updated to allow voc_freshdesk_recent
--           in the table_privileges grantee list (column-level grants appear there too).
--
-- Idempotent: GRANT is a no-op if already granted.

BEGIN;

GRANT SELECT (customer_id, customer_mobile_e164)
    ON customer_360.customer
    TO voc_freshdesk_recent;

INSERT INTO migrations.applied(name)
    VALUES ('098_voc_freshdesk_recent_customer_360_column_grant')
    ON CONFLICT DO NOTHING;

COMMIT;
