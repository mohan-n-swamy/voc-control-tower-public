-- 064_audit_append_only.sql
-- 2026-05-14  M18 post-PII-audit — make audit.pii_access strictly append-only.
--
-- Background
-- ----------
-- mig 062 made voc_audit the sole writer of audit.pii_access, but granted
-- INSERT/UPDATE/DELETE/TRUNCATE (full write privileges). The single-writer
-- canon doesn't say much about WHICH writes are allowed; we just shrank the
-- writer-set to one role.
--
-- PII guard audit (2026-05-14) flagged: a compromised voc_audit credential
-- could erase forensic history (UPDATE the accessor / DELETE rows /
-- TRUNCATE the whole table). Audit logs that can be retroactively edited
-- are not credible forensic evidence.
--
-- Fix
-- ---
-- REVOKE table-level UPDATE, DELETE, TRUNCATE from voc_audit;
-- GRANT column-level UPDATE on `accessed_at` only — preserves the 60s
-- batch-dedup pattern in audit.log_reveal() + customer_360.reveal_*_pii()
-- (both UPDATE accessed_at=NOW() when collapsing N reveals within 60s into 1
-- audit row) WITHOUT allowing substantive field tamper.
--
-- Net allowed UPDATEs: `SET accessed_at = ...` only.
-- Net blocked UPDATEs: accessor, reason, customer_id, request_id,
-- batch_request_id, specialist_id, field, accessor_role, request_id_context — ANY
-- substantive field change.
--
-- Net blocked: DELETE row, TRUNCATE table.
--
-- audit.log_reveal() runs as SECURITY DEFINER with voc_audit's privileges;
-- it inherits the column-level UPDATE grant, so the dedup INSERT/UPDATE path
-- still works. Same for the customer_360.reveal_*_pii() functions (also
-- SECURITY DEFINER, owned by voc_audit post-mig-062).
--
-- Future ops that legitimately need to DELETE (DPDPA right-to-erasure) or
-- substantive UPDATE (e.g. correcting a typo'd reason) must run as
-- voc_ct_admin (superuser) on a documented audit-trail.
--
-- Spec: docs/plans/audit-spec.md §Q3 (DPDPA retention — Phase 2).
-- Audit: PII guard findings 2026-05-14 §3.

BEGIN;

-- Drop table-level write privileges.
REVOKE UPDATE, DELETE, TRUNCATE ON audit.pii_access FROM voc_audit;

-- INSERT explicitly retained (the canonical write).
GRANT INSERT ON audit.pii_access TO voc_audit;
-- SELECT retained for audit-api read path.
GRANT SELECT ON audit.pii_access TO voc_audit;
-- Column-level UPDATE: timestamp bump for batch-dedup only.
GRANT UPDATE (accessed_at) ON audit.pii_access TO voc_audit;

INSERT INTO migrations.applied(name) VALUES ('064_audit_append_only') ON CONFLICT DO NOTHING;

COMMIT;
