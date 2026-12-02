-- 137_training_event_natural_key_dedup.sql
-- Fix accumulating training.event duplicates + re-key to real-world identity.
--
-- BUG (found 2026-06-23): training_sheet_sync UPSERTs ON CONFLICT (specialist_id,
-- course_id) where course_id = "sheet:<tab>:r<row_num>" — the SHEET ROW NUMBER.
-- The source sheet grows/shifts every pull, so the same real training lands at a
-- different row number each sync → new course_id → INSERT not UPDATE → dupes
-- accumulate. FieldSpecialist 3005 showed the Hematoma refresher 3× (r3270/r3271/r3272
-- from 3 different sync runs). Network: 1856 of 5624 rows (33%) are dup excess.
--
-- FIX:
--   1. Dedup: keep the newest row (MAX training_event_id) per natural key
--      (specialist_id, course_name, completed_at). Delete the rest.
--   2. Swap the unique index from (specialist_id, course_id) — volatile — to a
--      PARTIAL unique on (specialist_id, course_name, completed_at) WHERE
--      completed_at IS NOT NULL (the real-world identity of a completed
--      training). Rows with NULL completed_at (assigned/overdue, 41 rows) keep
--      relying on (specialist_id, course_id) uniqueness — they are lifecycle rows,
--      not completion dupes.
--   3. The worker UPSERT target changes to the natural key (code change in
--      training_sheet_sync.py, same PR).
--
-- IRREVERSIBLE: this DELETEs 1856 duplicate rows. Reviewed w/ Mohan 2026-06-23
-- ("build + deploy full fix"). The kept row is the newest sync's copy (most
-- current status/score). down.sql cannot resurrect deleted dupes — it only
-- restores the old index.

BEGIN;

-- 1. Dedup completed-training rows: keep newest per natural key.
DELETE FROM training.event t
USING (
    SELECT specialist_id, course_name, completed_at,
           MAX(training_event_id) AS keep_id
    FROM training.event
    WHERE completed_at IS NOT NULL
    GROUP BY specialist_id, course_name, completed_at
    HAVING COUNT(*) > 1
) d
WHERE t.specialist_id = d.specialist_id
  AND t.course_name = d.course_name
  AND t.completed_at = d.completed_at
  AND t.training_event_id <> d.keep_id;

-- 2. Swap the unique index. Old volatile natural key → real-world key.
DROP INDEX IF EXISTS training.idx_training_event_natural;
CREATE UNIQUE INDEX idx_training_event_natural
    ON training.event (specialist_id, course_name, completed_at)
    WHERE completed_at IS NOT NULL;
-- Keep course_id uniqueness for the NULL-completed lifecycle rows so the worker
-- can still UPSERT those by course_id.
CREATE UNIQUE INDEX IF NOT EXISTS idx_training_event_course_id_incomplete
    ON training.event (specialist_id, course_id)
    WHERE completed_at IS NULL;

INSERT INTO migrations.applied(name)
VALUES ('137_training_event_natural_key_dedup') ON CONFLICT DO NOTHING;

COMMIT;

-- V-gate: SELECT COUNT(*) - COUNT(DISTINCT (specialist_id,course_name,completed_at))
--   FROM training.event WHERE completed_at IS NOT NULL  → 0 (no completed dupes).
-- V-gate: specialist 3005 Hematoma refresher 15-Jun appears exactly ONCE.
