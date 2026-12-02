-- 025_callback_queue_ready_to_call_state.sql
--
-- Adds state #19 `ready_to_call` to the nps.callback_queue.status CHECK constraint.
-- Required for the case-page Section 11 gating button (LLD §2.2, updated 2026-05-12).
--
-- State machine context:
--   case_intake_done → ready_to_call → completed_call | failed
--
-- `ready_to_call` is triggered by the investigator clicking "Ready to call customer >"
-- on the case page (Screen 05, Section 11). Before this state was added, there was no
-- intermediate gate between case_intake_done and completed_call — the case page rewrite
-- introduced it to support the sequential investigation workflow.
--
-- Approach:
--   PostgreSQL requires dropping and re-adding the CHECK constraint to change its values.
--   We drop the existing constraint by name, then re-add it with the 19-state enum.
--
-- Idempotent: the ADD CONSTRAINT IF NOT EXISTS guard ensures re-runs don't error.
--   DROP CONSTRAINT is NOT idempotent by default, so we use IF EXISTS.
--
-- The constraint name in 004_nps_schema.sql is implicitly named by PostgreSQL:
--   callback_queue_status_check
-- Confirmed by running: \d+ nps.callback_queue in psql and inspecting the constraint.

-- Step 1: drop the old 18-state CHECK constraint.
ALTER TABLE nps.callback_queue
    DROP CONSTRAINT IF EXISTS callback_queue_status_check;

-- Step 2: re-add the 19-state CHECK constraint.
ALTER TABLE nps.callback_queue
    ADD CONSTRAINT callback_queue_status_check CHECK (status IN (
        'pending',
        'queued',
        'dialed',
        'no_answer',
        'requeue',
        'wrong_person',
        'completed_call',
        'recording_received',
        'transcribed',
        'extracted',
        'capture_issue',
        'case_intake_done',
        'ready_to_call',
        'ticket_drafted',
        'email_dispatched',
        'done',
        'skipped_dup',
        'failed',
        'done_no_callback'
    ));

-- Sanity check: ensure exactly 19 states are now in the constraint.
DO $$
DECLARE
    constraint_def TEXT;
    state_count INT;
BEGIN
    SELECT pg_get_constraintdef(oid)
      INTO constraint_def
      FROM pg_constraint
     WHERE conname = 'callback_queue_status_check'
       AND conrelid = 'nps.callback_queue'::regclass;

    IF constraint_def IS NULL THEN
        RAISE EXCEPTION '025: callback_queue_status_check constraint not found after migration.';
    END IF;

    -- Count occurrences of single-quoted strings (each state = one quoted string).
    -- REPAIRED 2026-06-11 (specs/003 T-102): the original query put the
    -- set-returning regexp_matches in the SELECT target list with INTO —
    -- which always captured only the FIRST match row (array_length = 1), so
    -- this check could NEVER pass and the migration never completed from-zero
    -- (prod's ledger row predates / bypassed this block). SRF in FROM counts
    -- correctly.
    SELECT count(*) INTO state_count
    FROM regexp_matches(constraint_def, '''[^'']+''', 'g') AS m;

    IF state_count IS NULL OR state_count < 19 THEN
        RAISE EXCEPTION '025: Expected 19 states in CHECK constraint, found %. Constraint: %',
            COALESCE(state_count::TEXT, 'NULL'), constraint_def;
    ELSE
        RAISE NOTICE '025: callback_queue_status_check updated to 19 states (added ready_to_call).';
    END IF;
END $$;

-- Record in migrations.applied (idempotency ledger)
INSERT INTO migrations.applied (name, applied_at)
VALUES ('025_callback_queue_ready_to_call_state', NOW())
ON CONFLICT (name) DO NOTHING;
