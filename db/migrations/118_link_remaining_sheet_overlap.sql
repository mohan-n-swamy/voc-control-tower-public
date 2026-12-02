-- 118_link_remaining_sheet_overlap.sql
-- 2026-05-18 — Link the remaining 9 active cases that overlap with the
-- Customer VOC sheet (not closed there yet) so they too pick up the sheet
-- detail + get hidden from kanban.
--
-- Mohan 2026-05-18: '19 also mark legacy and autofill'. Mig 117 handled the
-- 10 sheet-closed. The other 9 are still active in the sheet — VOC team is
-- working them there, not in the workbench. Same legacy_complaint_id link +
-- investigation_notes backfill. Kanban filter (mig 119 paired with this)
-- excludes legacy_complaint_id-linked rows so they fall off the active board
-- but stay searchable + the full panel renders the sheet detail.
--
-- Idempotent.

BEGIN;

UPDATE voc_complaints.case c
SET legacy_complaint_id = COALESCE(c.legacy_complaint_id, vc.complaint_id),
    investigation_notes = COALESCE(NULLIF(c.investigation_notes, ''), CONCAT_WS(E'\n\n',
        CASE WHEN vc.complaint_details IS NOT NULL AND vc.complaint_details <> ''
             THEN E'**Details (from VOC sheet · ' || COALESCE(vc.sheet_source, 'unknown') || E')**\n' || vc.complaint_details
        END,
        CASE WHEN vc.issue_identified IS NOT NULL AND vc.issue_identified <> '' AND vc.issue_identified <> '#N/A'
             THEN E'**Issue identified**: ' || vc.issue_identified END,
        CASE WHEN vc.rca_categories IS NOT NULL AND vc.rca_categories <> '' AND vc.rca_categories <> '#N/A'
             THEN E'**RCA category**: ' || vc.rca_categories END,
        CASE WHEN vc.corrective_action IS NOT NULL AND vc.corrective_action <> '' AND vc.corrective_action <> '#N/A'
             THEN E'**Corrective action**: ' || vc.corrective_action END,
        CASE WHEN vc.status IS NOT NULL AND vc.status <> '' AND vc.status <> '#N/A'
             THEN E'**Sheet status**: ' || vc.status END,
        E'**Tracked in sheet · ' || COALESCE(vc.sheet_source, 'unknown') || E'** (auto-linked 2026-05-18 mig 118)'
    ))
FROM voc.complaint vc
WHERE vc.request_id = c.request_id
  AND c.source <> 'legacy_sheet'
  AND c.legacy_complaint_id IS NULL;

INSERT INTO migrations.applied (name, applied_at)
VALUES ('118_link_remaining_sheet_overlap', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
