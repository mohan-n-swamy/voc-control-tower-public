-- 119_archive_stale_2d_open_cases.down.sql
-- Reopens cases this mig auto-archived (those carrying the mig-119 marker).
BEGIN;
UPDATE voc_complaints.case
SET pipeline_status = 'new',
    closed_at = NULL,
    resolved_at = NULL
WHERE pipeline_status = 'closed'
  AND investigation_notes LIKE '%**Auto-archived 2026-05-18 (mig 119)**%';
DELETE FROM migrations.applied WHERE name = '119_archive_stale_2d_open_cases';
COMMIT;
