-- 102_pending_capa_sheet_handoff.sql
-- 2026-05-16 — M22 pilot MVP CAPA handoff row
--
-- Decision: M22 (full auto-CAPA module) deferred 3-4 weeks. Pilot ships a
-- minimal handoff — investigator finalises verdict on the case page →
-- enqueue row to "Pending CAPA" Google Sheet tab. Reuses M16 Phase 1c
-- flush-sheet-queue substrate (advisory lock 818, gws CLI subprocess
-- pattern, dry-run gate).
--
-- Source: memory/project_m22_pilot_handoff_row.md (Mohan 2026-05-16)
--
-- Probe-real-data findings that drove the schema design:
--   - voc_complaints.sheet_write_queue (mig 076 §5) has NO event_type column —
--     it's a single-target outbox. We extend it with `target_tab` rather than
--     fork a new queue table.
--   - Existing partial-unique index UNIQUE(voc_case_id) WHERE appended_at IS NULL
--     is replaced by UNIQUE(voc_case_id, target_tab) WHERE appended_at IS NULL.
--     Both customer_voc and pending_capa can have one pending row each.
--   - voc_orchestrator only has INSERT (voc_case_id, enqueued_at) — needs the
--     new target_tab column added to the grant.
--
-- Rollback: 102_pending_capa_sheet_handoff.down.sql
--
-- V-gate: after apply, the row count of distinct target_tab values is exactly 1
-- ('customer_voc') because all existing rows default. After verdict-finalize
-- fires once, count = 2.

BEGIN;

-- =============================================================================
-- 1. Add target_tab column with CHECK enum + default
-- =============================================================================

ALTER TABLE voc_complaints.sheet_write_queue
    ADD COLUMN IF NOT EXISTS target_tab TEXT NOT NULL DEFAULT 'customer_voc'
        CHECK (target_tab IN ('customer_voc', 'pending_capa'));

-- =============================================================================
-- 2. Rewrite partial-unique index to be per-tab
-- =============================================================================

DROP INDEX IF EXISTS voc_complaints.idx_sheet_queue_unique;

CREATE UNIQUE INDEX idx_sheet_queue_unique
    ON voc_complaints.sheet_write_queue (voc_case_id, target_tab)
    WHERE appended_at IS NULL;

-- =============================================================================
-- 3. Grant voc_orchestrator INSERT on the new column
-- =============================================================================
-- Mig 076 grants INSERT (voc_case_id, enqueued_at). Extend to include target_tab
-- so the verdict-finalize endpoint can specify pending_capa.

GRANT INSERT (voc_case_id, enqueued_at, target_tab)
    ON voc_complaints.sheet_write_queue TO voc_orchestrator;

-- =============================================================================
-- 4. Index to speed pending_capa queue depth queries (G-guard + dashboard)
-- =============================================================================

CREATE INDEX IF NOT EXISTS idx_sheet_queue_pending_capa
    ON voc_complaints.sheet_write_queue (enqueued_at)
    WHERE appended_at IS NULL AND target_tab = 'pending_capa';

-- =============================================================================
-- 5. Migration tracking
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('102_pending_capa_sheet_handoff')
    ON CONFLICT DO NOTHING;

COMMIT;
