-- 103_voc_orchestrator_order_patient_grant.sql
-- 2026-05-17  S9 MBR tab /v1/metrics/mbr/kpi-row returns 500:
--             "permission denied for table order_patient".
--
-- Cause:   voc-complaints-api connects as role `voc_orchestrator` (via the
--          'voc_complaints_reader' logical key in src/lib/fastapi_db.py:145-149,
--          which maps pg_user_default → voc_orchestrator). The MBR routes
--          (src/services/voc_complaints_api/routes_mbr.py:642) SELECT from
--          customer_360.order_patient to compute total_orders for the DPMO
--          denominator. voc_orchestrator was never granted SELECT on
--          customer_360.order_patient — direct probe 2026-05-17:
--              \c voc_control_tower voc_orchestrator
--              SELECT COUNT(*) FROM customer_360.order_patient;
--              → ERROR: permission denied for table order_patient
--          USAGE on schema customer_360 was already granted by mig 099 (via
--          column-level GRANT on customer_360.customer); we only need to add
--          the table-level SELECT on order_patient here.
--
-- Fix:     Whole-table SELECT — order_patient columns the MBR query reads are
--          order_completed_at + request_id (BIGINT FK). Both are non-PII
--          operational columns; no column-level narrowing required for the
--          MBR aggregations. (Compare mig 099 which used column-level GRANT
--          because customer_360.customer carries PII — order_patient does not.)
--
-- DQ-check: G5 in ops/data-quality-check.sh (column_privileges grantee allowlist)
--           already covers voc_orchestrator on customer_360 schema-wide. This
--           extends to a second table in the same schema for the same role —
--           no allowlist change needed.
--
-- Idempotent: GRANT is a no-op if already granted. Ledger INSERT uses
--             ON CONFLICT DO NOTHING.
--
-- Related:
--   - mig 099 — voc_orchestrator column-level grant on customer_360.customer
--   - mig 068 — original voc_orchestrator GRANT on customer_360.customer
--   - src/services/voc_complaints_api/routes_mbr.py — MBR endpoints calling order_patient
--   - src/lib/fastapi_db.py:145 — voc_complaints_reader → voc_orchestrator mapping

BEGIN;

-- USAGE on schema is already in place (mig 099); GRANT is idempotent so
-- re-asserting it is safe + makes this migration self-contained for
-- fresh-clone deploys that apply 103 before 099 (lexicographic order
-- still applies, but defence-in-depth).
GRANT USAGE ON SCHEMA customer_360 TO voc_orchestrator;

GRANT SELECT ON customer_360.order_patient TO voc_orchestrator;

INSERT INTO migrations.applied(name)
    VALUES ('103_voc_orchestrator_order_patient_grant')
    ON CONFLICT DO NOTHING;

COMMIT;
