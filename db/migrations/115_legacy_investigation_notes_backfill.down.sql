-- 115_legacy_investigation_notes_backfill.down.sql
-- Reverses the backfill. Only clears investigation_notes that were SET by mig
-- 115 (i.e. start with the labelled-section marker "**Details (legacy ").
-- Notes added manually post-mig stay intact.

BEGIN;

UPDATE voc_complaints.case
SET investigation_notes = NULL
WHERE source = 'legacy_sheet'
  AND investigation_notes LIKE '**Details (legacy %';

UPDATE voc_complaints.case c
SET corrective_action = NULL
FROM voc.complaint vc
WHERE vc.complaint_id = c.legacy_complaint_id
  AND c.source = 'legacy_sheet'
  AND c.corrective_action = vc.corrective_action;

DELETE FROM migrations.applied WHERE name = '115_legacy_investigation_notes_backfill';
COMMIT;
