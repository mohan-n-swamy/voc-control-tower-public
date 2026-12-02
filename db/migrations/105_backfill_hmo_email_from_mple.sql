-- 105_backfill_hmo_email_from_mple.sql
--
-- 2026-05-17 B38 — backfill specialist.master.hmo_email from training.user_registry.
--
-- Why:
--   System-wide gap: 0 of 1095 active FieldSpecialist had hmo_email populated, despite
--   hmo_name + hmo_emp_id being filled for 513 rows. No worker writes
--   hmo_email; capa_sla_breach.py reads it and falls back to test_recipients.
--
--   MPle directory (training.user_registry, 756 rows, 100% email coverage) is
--   keyed on employee_code → matches specialist.master.hmo_emp_id. Per-HMO email
--   derivation is therefore trivial: lookup by hmo_emp_id.
--
-- What:
--   UPDATE specialist.master.hmo_email = training.user_registry.email
--   for every row where hmo_emp_id matches a user_registry employee_code AND
--   current hmo_email is NULL or empty.
--
-- Surgical guarantees:
--   - WHERE clause skips rows that already have a non-empty hmo_email
--     (do not stomp an explicit value if one ever lands).
--   - LEFT JOIN behaviour preserved by FROM-subquery: only HMO records that
--     exist in user_registry get touched.
--
-- Idempotent: re-running the UPDATE on already-populated rows is a no-op due
-- to the IS NULL OR = '' guard.
--
-- V-gate: SELECT COUNT(*) FILTER (WHERE hmo_email IS NOT NULL AND hmo_email <> '')
--         FROM specialist.master WHERE status='active' AND is_deleted=FALSE;
--         pre-mig = 0; post-mig should approach the count of (active AND
--         hmo_emp_id ∈ user_registry).
--
-- G-guard candidate (TBD): nightly check that hmo_email coverage stays > 0
-- for active FieldSpecialist with hmo_emp_id set. If it drifts back to 0, alert.
--
-- Down: clear hmo_email rows we set in this migration. We can't perfectly
-- distinguish "set by this mig" from "set later by another writer", so the
-- down clears all rows where hmo_email matches a user_registry email — best
-- effort.

BEGIN;

UPDATE specialist.master m
   SET hmo_email = ur.email,
       updated_at = NOW()
  FROM training.user_registry ur
 WHERE ur.employee_code = m.hmo_emp_id
   AND m.hmo_emp_id IS NOT NULL
   AND m.hmo_emp_id <> ''
   AND (m.hmo_email IS NULL OR m.hmo_email = '')
   AND ur.email IS NOT NULL
   AND ur.email <> '';

INSERT INTO migrations.applied(name)
VALUES ('105_backfill_hmo_email_from_mple')
ON CONFLICT DO NOTHING;

COMMIT;
