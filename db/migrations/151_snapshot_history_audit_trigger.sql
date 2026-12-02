-- 151_snapshot_history_audit_trigger.sql — PW1 fix: make training.snapshot_history durable
--
-- PW1 phantom-gap: training.snapshot_history was EMPTY (0 rows, probed 2026-07-17).
-- The only writer (src/workers/training_snapshot_sync.py) UPSERTs training.snapshot via
--   INSERT ... ON CONFLICT (employee_code) DO UPDATE
-- and never wrote history. Retroactive funnel history is computed at read time from
-- training.mple_module_event timestamps (LLD §1.3/§7); this trigger only provides
-- FORWARD-GOING audit durability — one snapshot_history row per upsert per employee.
--
-- Why AFTER INSERT OR UPDATE (not AFTER INSERT): the UPSERT's ON CONFLICT DO UPDATE
-- branch does not fire AFTER INSERT. INSERT-only would capture one row per employee
-- (the first sync) then go silent, reproducing the phantom gap. INSERT OR UPDATE
-- captures the daily update path too.
--
-- No ${VAR} placeholders (no passwords) — survives ops/migrate.sh envsubst allowlist
-- untouched. Idempotent via migrations.applied ledger (ops/migrate.sh:156).
-- Depends only on mig 060 (training.snapshot + training.snapshot_history). voc_training
-- already has SELECT, INSERT on training.snapshot_history (mig 060 line 177); the
-- trigger function executes with the invoking role's privileges (voc_training, the
-- snapshot writer), so the INSERT is authorized.

BEGIN;

-- ===========================================================================
-- 1. Audit function — copy the upserted snapshot row into history verbatim.
--    Columns mirror training.snapshot_history exactly (mig 060 lines 136-145);
--    snapshot_id is an IDENTITY PK (auto-assigned), captured_at defaults to NOW(),
--    so we omit them from the column list. We copy only the six real payload
--    columns. NEW.* binds the just-upserted training.snapshot row.
-- ===========================================================================
CREATE OR REPLACE FUNCTION training.record_snapshot_history()
RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO training.snapshot_history (
        employee_code,
        mple_user_id,
        total_assigned_trainings,
        total_modules,
        completed_modules,
        completion_percentage
    ) VALUES (
        NEW.employee_code,
        NEW.mple_user_id,
        NEW.total_assigned_trainings,
        NEW.total_modules,
        NEW.completed_modules,
        NEW.completion_percentage
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ===========================================================================
-- 2. Trigger — fire on every INSERT and every UPDATE of training.snapshot.
--    DROP IF EXISTS first so re-applying the migration is a no-op (not an error)
--    even though the migrations.applied ledger already gates re-application.
-- ===========================================================================
DROP TRIGGER IF EXISTS tr_snapshot_audit_history ON training.snapshot;

CREATE TRIGGER tr_snapshot_audit_history
    AFTER INSERT OR UPDATE ON training.snapshot
    FOR EACH ROW
    EXECUTE FUNCTION training.record_snapshot_history();

-- ===========================================================================
-- 3. Security — function SECURITY DEFINER is NOT needed: the trigger runs with
--    the privileges of the user issuing the UPSERT (voc_training), which mig 060
--    already grants INSERT on snapshot_history. Pin the owner to voc_training so
--    the function is not accidentally owned by the migrator (voc_ct_admin).
-- ===========================================================================
ALTER FUNCTION training.record_snapshot_history() OWNER TO voc_training;

-- ===========================================================================
-- 4. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('151_snapshot_history_audit_trigger')
    ON CONFLICT DO NOTHING;

COMMIT;
