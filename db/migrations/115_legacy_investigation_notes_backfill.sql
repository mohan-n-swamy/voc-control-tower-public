-- 115_legacy_investigation_notes_backfill.sql
-- 2026-05-18 — Backfill voc_complaints.case.investigation_notes from voc.complaint
-- for source='legacy_sheet' rows. Mohan: "can we backfill the case summary and
-- details from voc sheet column M-X in the investigation notes · for legacy ·
-- we have older sheet also".
--
-- Source: voc.complaint (legacy voc-dashboard ingest, 14,174 rows across 3
-- sheet_sources: 'current' 7011 · 'historical' 5650 · 'm16_phase1c_gap_backfill' 1515).
-- All 14,174 voc_complaints.case rows with source='legacy_sheet' carry
-- legacy_complaint_id linking 1:1 to voc.complaint.complaint_id.
--
-- Target field: voc_complaints.case.investigation_notes (currently NULL for
-- 100% of legacy rows). complaint_details = the rich "M-X" content from the
-- VOC Google Sheet. We also fold in issue_identified, corrective_action,
-- rca_categories, status as labelled sections so the investigator sees the
-- whole legacy record at-a-glance on §13 of the case page.
--
-- Idempotent: only updates rows where investigation_notes IS NULL or empty.
-- Re-running is a no-op after the first pass.

BEGIN;

UPDATE voc_complaints.case c
SET investigation_notes = COALESCE(NULLIF(c.investigation_notes, ''), CONCAT_WS(E'\n\n',
    CASE WHEN vc.complaint_details IS NOT NULL AND vc.complaint_details <> ''
         THEN E'**Details (legacy ' || COALESCE(vc.sheet_source, 'sheet') || E')**\n' || vc.complaint_details
    END,
    CASE WHEN vc.issue_identified IS NOT NULL AND vc.issue_identified <> '' AND vc.issue_identified <> '#N/A'
         THEN E'**Issue identified**: ' || vc.issue_identified
    END,
    CASE WHEN vc.rca_categories IS NOT NULL AND vc.rca_categories <> '' AND vc.rca_categories <> '#N/A'
         THEN E'**RCA category**: ' || vc.rca_categories
    END,
    CASE WHEN vc.corrective_action IS NOT NULL AND vc.corrective_action <> '' AND vc.corrective_action <> '#N/A'
         THEN E'**Corrective action (legacy)**: ' || vc.corrective_action
    END,
    CASE WHEN vc.status IS NOT NULL AND vc.status <> '' AND vc.status <> '#N/A'
         THEN E'**Legacy status**: ' || vc.status
    END,
    CASE WHEN vc.ticket_closure_date IS NOT NULL
         THEN E'**Closed (legacy)**: ' || TO_CHAR(vc.ticket_closure_date, 'DD Mon YYYY')
    END
))
FROM voc.complaint vc
WHERE vc.complaint_id = c.legacy_complaint_id
  AND c.source = 'legacy_sheet'
  AND (c.investigation_notes IS NULL OR c.investigation_notes = '');

-- Mirror corrective_action 1:1 when sparse-but-present (only 24 rows nonempty).
UPDATE voc_complaints.case c
SET corrective_action = vc.corrective_action
FROM voc.complaint vc
WHERE vc.complaint_id = c.legacy_complaint_id
  AND c.source = 'legacy_sheet'
  AND (c.corrective_action IS NULL OR c.corrective_action = '')
  AND vc.corrective_action IS NOT NULL
  AND vc.corrective_action <> ''
  AND vc.corrective_action <> '#N/A';

INSERT INTO migrations.applied (name, applied_at)
VALUES ('115_legacy_investigation_notes_backfill', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
