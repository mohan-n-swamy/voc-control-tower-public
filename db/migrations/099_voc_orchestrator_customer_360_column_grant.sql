-- 099_voc_orchestrator_customer_360_column_grant.sql
-- 2026-05-16  freshdesk-recent-api connects as voc_orchestrator (docker-compose.yml:625)
--             and JOINs customer_360.customer to resolve callback_queue.customer_phone
--             → customer_id (routes.py:177-179).
--
-- Problem: mig 094 REVOKE'd SELECT ON customer_360.customer FROM BOTH
--          voc_freshdesk_recent AND voc_orchestrator (094_grant_fixes.sql:16-17).
--          Mig 098 restored only voc_freshdesk_recent (the WORKER role).
--          voc_orchestrator (the API role) was never restored, so any request
--          that hits freshdesk-recent-api's resolve_customer_phone() returns 500
--          on permission denied.
--
-- Fix: column-level GRANT (Postgres >= 9.0, we are on PG16) — grants only the two
--      columns the API actually reads:
--        customer_id          — returned to caller (non-PII foreign key)
--        customer_mobile_e164 — used in the JOIN predicate (E.164 normalised mobile)
--      All other PII columns (customer_name, dob, etc.) remain inaccessible to
--      voc_orchestrator on this table.
--
-- DQ-check: G5 in ops/data-quality-check.sh updated to add voc_orchestrator to the
--           grantee allowlist (column-level grants appear in table_privileges too).
--           See comment referencing mig 099 in that file.
--
-- Idempotent: GRANT is a no-op if already granted.

BEGIN;

GRANT SELECT (customer_id, customer_mobile_e164)
    ON customer_360.customer
    TO voc_orchestrator;

INSERT INTO migrations.applied(name)
    VALUES ('099_voc_orchestrator_customer_360_column_grant')
    ON CONFLICT DO NOTHING;

COMMIT;
