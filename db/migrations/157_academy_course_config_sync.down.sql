-- 157_academy_course_config_sync.down.sql
-- Deliberately non-destructive: these rows predated this migration in production.
-- Removing them would turn due-window and validity metrics into false empty states.
-- This data reconciliation is non-reversible. Preserve both last-known-good
-- configuration and its applied-ledger marker; roll back application code only.

BEGIN;
COMMIT;
