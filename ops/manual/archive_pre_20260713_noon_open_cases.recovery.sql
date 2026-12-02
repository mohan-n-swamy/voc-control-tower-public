-- CR25 / GP-1 manual recovery.
--
-- NEVER run automatically. Running this file requires a separate human
-- decision after inspecting the affected marker-scoped count below.
--
-- This mirrors the established migration-119 recovery semantics: every case
-- still closed with the exact GP-1 provenance marker is reopened into `new`,
-- and terminal timestamps are cleared. It does not reconstruct each case's
-- pre-archive lane. The provenance marker remains in investigation_notes so
-- the archive and recovery stay auditable.

\set ON_ERROR_STOP on

BEGIN;

SELECT COUNT(*) AS rows_to_recover
  FROM voc_complaints.case
 WHERE pipeline_status = 'closed'
   AND investigation_notes LIKE
       '%**Auto-archived 2026-07-13 (GP-1)**%';

UPDATE voc_complaints.case
   SET pipeline_status = 'new',
       closed_at = NULL,
       resolved_at = NULL
 WHERE pipeline_status = 'closed'
   AND investigation_notes LIKE
       '%**Auto-archived 2026-07-13 (GP-1)**%';

COMMIT;
