-- 119_archive_stale_2d_open_cases.sql
-- 2026-05-18 — Auto-archive open kanban cases older than 2 days.
--
-- Mohan 2026-05-18: 'i would archive all that are > 2 days'. After mig 117
-- (sheet-closed) + mig 118 (sheet-linked hidden), 134 cases remained on the
-- kanban 'new' lane. Age breakdown:
--   > 90d:  44
--   30-90d: 14
--   7-30d:   8
--   2-7d:   48     ← these too per Mohan
--   < 2d:   20     ← keep
-- 114 cases get auto-archived; 20 fresh stay actionable.
--
-- Criteria: source NOT IN ('legacy_sheet'), legacy_complaint_id IS NULL,
-- pipeline_status IN ('new','triaged','investigating','reopened'),
-- received_at < NOW() - INTERVAL '2 days'. Investigation_notes gets an
-- auto-archive provenance line. closed_at + resolved_at = NOW().
--
-- Idempotent: only touches still-open cases that meet the cutoff.

BEGIN;

UPDATE voc_complaints.case
SET pipeline_status = 'closed',
    closed_at = COALESCE(closed_at, NOW()),
    resolved_at = COALESCE(resolved_at, NOW()),
    investigation_notes = COALESCE(NULLIF(investigation_notes, ''),
        '**Auto-archived 2026-05-18 (mig 119)**: case sat in ' || pipeline_status
        || ' state for > 2 days without agent action. Closed to keep kanban clean. '
        || 'Search by request_id or VOC-id to reopen if needed.')
WHERE source <> 'legacy_sheet'
  AND legacy_complaint_id IS NULL
  AND pipeline_status IN ('new','triaged','investigating','reopened')
  AND received_at < NOW() - INTERVAL '2 days';

INSERT INTO migrations.applied (name, applied_at)
VALUES ('119_archive_stale_2d_open_cases', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
