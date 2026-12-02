-- 193_history_check_employee_code.down.sql
-- Restores the pre-code-migration CHECK. Fails if employee_code history rows
-- exist; delete them first (they are derivable from sync logs).

BEGIN;

ALTER TABLE training.user_registry_history
  DROP CONSTRAINT user_registry_history_field_changed_check;

ALTER TABLE training.user_registry_history
  ADD CONSTRAINT user_registry_history_field_changed_check
  CHECK (field_changed = ANY (ARRAY[
    'role', 'designation', 'department', 'zone', 'head_qtr', 'region',
    'phone_number', 'email', 'name', 'mple_user_id', 'reporting_manager_id'
  ]));

COMMIT;
