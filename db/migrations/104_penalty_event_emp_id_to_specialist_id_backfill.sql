-- 104_penalty_event_emp_id_to_specialist_id_backfill.sql
-- 2026-05-17  scheduler-source rows in penalty.event have specialist_id columns
--             holding what is actually an emp_id (the scheduler's external
--             identifier). /v1/specialist/{id}/violations queries WHERE
--             specialist_id = N and returned 0 for everyone whose emp_id ≠
--             their specialist_id — e.g. SampleSpecialist (specialist_id=592, emp_id=2365)
--             had 4 grooming violations attributed to Abhilash Hiremath
--             (specialist_id=2365, a different person).
--
-- Probe results (2026-05-17):
--   scheduler:SPECIALIST_PENALTY total rows ........... 9,227
--   value matches specialist.master.emp_id ............ 5,061
--   value matches specialist.master.specialist_id ......... 9,227   ← coincidence:
--     every emp_id value (numeric) also matches *some* specialist_id, but for
--     a different person.  The data-truth source for this ingest is
--     STAGING.PROD_DISPATCH_API.SPECIALIST_PENALTY.SPECIALIST_ID, which despite
--     the name is the scheduler-side emp_id.  See worker
--     src/workers/penalty_sync_scheduler.py:_PENALTY_SQL_BASE.
--
-- Fix:
--   For every row source='scheduler:SPECIALIST_PENALTY' where the current
--   specialist_id is a valid emp_id in master AND differs from the master's
--   specialist_id, rewrite to the correct specialist_id.  Rows where the current
--   value is NOT a valid emp_id stay untouched (rare; investigate
--   manually if any exist post-backfill).
--
-- Scope: 5,061 rows · 297 distinct (wrong) ids · 369 distinct (correct) ids
--        · span 2024-11-02 → 2026-05-16.
--
-- Idempotent: UPDATE only fires where pe.specialist_id != em.specialist_id; ledger
-- INSERT uses ON CONFLICT DO NOTHING.
--
-- Companion code fix queued: worker should resolve emp_id→specialist_id BEFORE
-- INSERT so this never regresses (see TODO in penalty_sync_scheduler.py).

BEGIN;

-- Snapshot the to-be-rewritten count for the ledger.
DO $$
DECLARE
  affected INTEGER;
BEGIN
  WITH to_fix AS (
    SELECT pe.penalty_event_id
    FROM penalty.event pe
    JOIN specialist.master em ON em.emp_id = pe.specialist_id::text
    WHERE pe.source = 'scheduler:SPECIALIST_PENALTY'
      AND pe.specialist_id != em.specialist_id
  )
  SELECT COUNT(*) INTO affected FROM to_fix;
  RAISE NOTICE 'penalty.event mig 104 — will update % rows', affected;
END $$;

UPDATE penalty.event pe
SET specialist_id = em.specialist_id,
    updated_at = NOW()
FROM specialist.master em
WHERE pe.source = 'scheduler:SPECIALIST_PENALTY'
  AND em.emp_id = pe.specialist_id::text
  AND pe.specialist_id != em.specialist_id;

INSERT INTO migrations.applied(name)
    VALUES ('104_penalty_event_emp_id_to_specialist_id_backfill')
    ON CONFLICT DO NOTHING;

COMMIT;
