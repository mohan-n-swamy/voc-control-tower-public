-- 193_history_check_employee_code.up.sql
-- 2026-08-05  Allow field_changed='employee_code' in user_registry_history
--
-- BACKGROUND:
-- The employee-code migration (mig 191/192 + mple_user_registry_sync) writes
-- an SCD2 history row when MPLE changes a user's employeeCode. The history
-- CHECK constraint predates code migrations and rejected the row.
--
-- Rollback: 193_history_check_employee_code.down.sql

BEGIN;

ALTER TABLE training.user_registry_history
  DROP CONSTRAINT user_registry_history_field_changed_check;

ALTER TABLE training.user_registry_history
  ADD CONSTRAINT user_registry_history_field_changed_check
  CHECK (field_changed = ANY (ARRAY[
    'role', 'designation', 'department', 'zone', 'head_qtr', 'region',
    'phone_number', 'email', 'name', 'mple_user_id', 'reporting_manager_id',
    'employee_code'
  ]));

INSERT INTO migrations.applied(name) VALUES ('193_history_check_employee_code') ON CONFLICT DO NOTHING;

COMMIT;
