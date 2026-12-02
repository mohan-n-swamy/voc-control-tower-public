-- 117_archive_sheet_closed_cases.down.sql
-- Reopens any case that mig 117 closed AND whose notes still carry the
-- auto-archive marker. Safer than a blanket revert.
BEGIN;

UPDATE voc_complaints.case
SET pipeline_status = 'new',
    closed_at = NULL,
    resolved_at = NULL
WHERE pipeline_status = 'closed'
  AND investigation_notes LIKE '%**Auto-archived 2026-05-18**%';

DELETE FROM migrations.applied WHERE name = '117_archive_sheet_closed_cases';
COMMIT;
