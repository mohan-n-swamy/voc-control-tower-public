-- 197 — Permanently mark synthetic/test records so they stop polluting every
-- population count, screen, export and identity-resolution pass.
--
-- Context (spec 215, Mohan 2026-08-14): while probing why ~25% of learners fail
-- to resolve to an specialist_id, 56 of the 97 "active FieldSpecialist missing from
-- Darwinbox" turned out to be test accounts — Test specialist Bulbasaur, Test Runner
-- Hyd, Testing Delete, and 20 distinct test hubs including SandboxHub(Test Hub).
-- They inflate every denominator and send real investigations down blind alleys.
--
-- DECISION: mark, do NOT delete. Rejected hard DELETE because
--   * 704 training events reference these specialist_ids via ON DELETE SET NULL —
--     deleting silently orphans them, which is the exact unattributable-history
--     defect spec 215 exists to fix;
--   * specialist.person_link cascades — 405 identity rows would vanish;
--   * two rows are named "Test Medic Do Not Delete" and
--     "Test Sandbox ServiceHub (DO NOT SELECT)", so something live depends on them.
-- Marking is reversible and achieves the operational goal: excluded everywhere.
--
-- STICKY BY DESIGN: the trigger ORs the pattern with the previous value, so a
-- sync UPSERT can never silently un-mark a row. That is what makes the mark
-- "permanent". To genuinely un-mark a false positive, see the note at the end.
--
-- NOT a GENERATED column, deliberately. training.user_registry.is_specialist is
-- GENERATED and over-broad, and CLAUDE.md records that as a standing trap: a
-- generated flag cannot be corrected by a human when the heuristic is wrong.

BEGIN;

-- ---------------------------------------------------------------- the pattern
-- IMMUTABLE so it is safe in index predicates and CHECKs later if needed.
CREATE OR REPLACE FUNCTION public.looks_like_test_record(VARIADIC parts TEXT[])
RETURNS BOOLEAN
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT EXISTS (
        SELECT 1 FROM unnest(parts) AS p(v)
        WHERE v IS NOT NULL
          AND (v ILIKE '%test%' OR v ILIKE '%sandbox_hub%')
    );
$$;

COMMENT ON FUNCTION public.looks_like_test_record(TEXT[]) IS
    'TRUE when any supplied field looks synthetic. "sandbox_hub" is included because '
    'SandboxHub(Test Hub) and Test Hub - North - SandboxHub are the two largest test '
    'hubs and do not always carry the word "test". Verified 2026-08-14 against '
    'all 423 matching specialist.master rows: zero false positives — every match was '
    'an obviously synthetic account, no real human name contains "test".';

-- ------------------------------------------------------------ specialist.master
ALTER TABLE specialist.master
    ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN specialist.master.is_test IS
    'Synthetic/test account. Excluded by default from every population count, '
    'screen, export and identity-resolution pass. Sticky: set by trigger and '
    'never cleared by a sync. Backfilled 2026-08-14 (spec 215) — 423 rows.';

UPDATE specialist.master
   SET is_test = TRUE
 WHERE NOT is_test
   AND public.looks_like_test_record(hub_name, hmo_name, name_canonical, manager_email);

CREATE OR REPLACE FUNCTION specialist.mark_test_master()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.is_test := COALESCE(
        CASE WHEN TG_OP = 'UPDATE' THEN OLD.is_test ELSE FALSE END, FALSE)
        OR public.looks_like_test_record(
               NEW.hub_name, NEW.hmo_name, NEW.name_canonical, NEW.manager_email);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_mark_test_master ON specialist.master;
CREATE TRIGGER trg_mark_test_master
    BEFORE INSERT OR UPDATE ON specialist.master
    FOR EACH ROW EXECUTE FUNCTION specialist.mark_test_master();

CREATE INDEX IF NOT EXISTS idx_master_real_active
    ON specialist.master (specialist_id) WHERE NOT is_test AND NOT is_deleted;

-- --------------------------------------------------------- people.employee
ALTER TABLE people.employee
    ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN people.employee.is_test IS
    'Synthetic/test person. Same contract as specialist.master.is_test. Backfilled '
    '2026-08-14 (spec 215) — 2 rows.';

UPDATE people.employee
   SET is_test = TRUE
 WHERE NOT is_test
   AND public.looks_like_test_record(
           first_name || ' ' || COALESCE(last_name, ''), company_email);

CREATE INDEX IF NOT EXISTS idx_people_employee_real
    ON people.employee (person_id) WHERE NOT is_test;

-- ---------------------------------------------------- training.user_registry
ALTER TABLE training.user_registry
    ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN training.user_registry.is_test IS
    'Synthetic/test learner. Same contract as specialist.master.is_test. Backfilled '
    '2026-08-14 (spec 215) — 1 row. Note TTBS vendor accounts are a SEPARATE '
    'exclusion (employee_code LIKE ''TTBS%'') and are not marked here.';

UPDATE training.user_registry
   SET is_test = TRUE
 WHERE NOT is_test
   AND public.looks_like_test_record(name, email);

CREATE INDEX IF NOT EXISTS idx_user_registry_real
    ON training.user_registry (employee_code) WHERE NOT is_test;


-- Self-register. ops/migrate.sh READS migrations.applied as its idempotency
-- gate but never writes it; each migration records itself or it re-runs on
-- every deploy.
INSERT INTO migrations.applied(name) VALUES ('197_test_record_marking') ON CONFLICT DO NOTHING;

COMMIT;

-- ---------------------------------------------------------------------- notes
-- Un-marking a false positive (should be rare — the 2026-08-14 backfill had
-- none). The trigger is sticky, so a plain UPDATE will be re-set. Use:
--     ALTER TABLE specialist.master DISABLE TRIGGER trg_mark_test_master;
--     UPDATE specialist.master SET is_test = FALSE WHERE specialist_id = <id>;
--     ALTER TABLE specialist.master ENABLE TRIGGER trg_mark_test_master;
-- and fix looks_like_test_record() in a follow-up migration, or the next sync
-- of that row will mark it again.
