-- 117_archive_sheet_closed_cases.sql
-- 2026-05-18 — Auto-archive nps_flagged + freshdesk_webhook cases that the
-- human VOC team has already closed in the Customer VOC Google Sheet.
--
-- Mohan 2026-05-18: 'auto-archive the 10 sheet-closed ones'. Probe showed
-- 19 active cases (status IN new/triaged/investigating/reopened) overlap
-- with voc.complaint by request_id; 10 of those have vc.status ILIKE
-- '%closed%' OR '%satisfied%'. They're stale on kanban because the VOC team
-- worked them in the sheet (not the workbench) and never closed the case row.
--
-- This mig moves those cases to pipeline_status='closed' + sets closed_at,
-- folds the sheet's complaint_details into investigation_notes (so the
-- workbench keeps the context), and stamps legacy_complaint_id so future
-- /full panels show the legacy substrate.
--
-- Idempotent: only touches cases still in active states with matching
-- voc.complaint row marked closed. Re-running is a no-op after first pass.

BEGIN;

WITH match AS (
    SELECT
        c.voc_case_id,
        vc.complaint_id  AS legacy_id,
        vc.complaint_details,
        vc.issue_identified,
        vc.rca_categories,
        vc.corrective_action,
        vc.status        AS sheet_status,
        vc.ticket_closure_date,
        vc.sheet_source
    FROM voc_complaints.case c
    JOIN voc.complaint vc ON vc.request_id = c.request_id
    WHERE c.source <> 'legacy_sheet'
      AND c.pipeline_status IN ('new','triaged','investigating','reopened')
      AND (vc.status ILIKE '%closed%' OR vc.status ILIKE '%satisfied%')
)
UPDATE voc_complaints.case c
SET pipeline_status = 'closed',
    closed_at = COALESCE(c.closed_at, NOW()),
    resolved_at = COALESCE(c.resolved_at, NOW()),
    legacy_complaint_id = COALESCE(c.legacy_complaint_id, m.legacy_id),
    investigation_notes = COALESCE(NULLIF(c.investigation_notes, ''), CONCAT_WS(E'\n\n',
        CASE WHEN m.complaint_details IS NOT NULL AND m.complaint_details <> ''
             THEN E'**Details (from VOC sheet · ' || COALESCE(m.sheet_source, 'unknown') || E')**\n' || m.complaint_details
        END,
        CASE WHEN m.issue_identified IS NOT NULL AND m.issue_identified <> '' AND m.issue_identified <> '#N/A'
             THEN E'**Issue identified**: ' || m.issue_identified END,
        CASE WHEN m.rca_categories IS NOT NULL AND m.rca_categories <> '' AND m.rca_categories <> '#N/A'
             THEN E'**RCA category**: ' || m.rca_categories END,
        CASE WHEN m.corrective_action IS NOT NULL AND m.corrective_action <> '' AND m.corrective_action <> '#N/A'
             THEN E'**Corrective action**: ' || m.corrective_action END,
        E'**Closed in sheet**: ' || m.sheet_status,
        E'**Auto-archived 2026-05-18**: closed via Customer VOC sheet · workbench backfill (mig 117)'
    ))
FROM match m
WHERE c.voc_case_id = m.voc_case_id
  AND c.pipeline_status IN ('new','triaged','investigating','reopened');

INSERT INTO migrations.applied (name, applied_at)
VALUES ('117_archive_sheet_closed_cases', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
