-- CR25 / GP-1: one-time archive of open cases received before
-- 2026-07-13 12:00:00 Asia/Kolkata.
--
-- AUTHORING ONLY. This file is intentionally outside db/migrations/ and MUST
-- NOT be run by ops/migrate.sh or any deploy automation.
--
-- HUMAN GATE. Run only after all four conditions hold:
--   1. V9 proves served == built.
--   2. V5 RCA close flow has been demonstrated.
--   3. A fresh read-only count is recorded immediately before execution.
--   4. Mohan gives explicit GP-1 go in chat for that recorded count.
-- HALT if the apply-time count differs from the fresh probe by more than 5%.
-- Expected first-run size from the 2026-07-13 live probe: about 3,586 rows.
--
-- Idempotent: after the first successful commit, no row remains both open and
-- before the fixed cutoff, so a re-run reports UPDATE 0.

\set ON_ERROR_STOP on

BEGIN;

-- Apply-time audit count. The human gate uses the immediately preceding
-- read-only probe; this output records what the transaction observed.
SELECT pipeline_status, COUNT(*) AS rows_to_archive
  FROM voc_complaints.case
 WHERE pipeline_status IN ('new', 'triaged', 'investigating', 'reopened')
   AND received_at <
       ('2026-07-13 12:00'::timestamp AT TIME ZONE 'Asia/Kolkata')
 GROUP BY pipeline_status
 ORDER BY pipeline_status;

UPDATE voc_complaints.case
   SET pipeline_status = 'closed',
       closed_at = COALESCE(closed_at, NOW()),
       resolved_at = COALESCE(resolved_at, NOW()),
       investigation_notes = CASE
         WHEN NULLIF(investigation_notes, '') IS NULL THEN
           '**Auto-archived 2026-07-13 (GP-1)**: bulk archive of all open cases received '
           || 'before 2026-07-13 12:00 IST per VoC reset. Search by request_id / VOC-id and '
           || 'reopen if needed.'
         ELSE
           investigation_notes || E'\n\n'
           || '**Auto-archived 2026-07-13 (GP-1)**: bulk archive of all open cases received '
           || 'before 2026-07-13 12:00 IST per VoC reset. Search by request_id / VOC-id and '
           || 'reopen if needed.'
       END
 WHERE pipeline_status IN ('new', 'triaged', 'investigating', 'reopened')
   AND received_at <
       ('2026-07-13 12:00'::timestamp AT TIME ZONE 'Asia/Kolkata');

COMMIT;
