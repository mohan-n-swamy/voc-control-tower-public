-- 080_voc_complaints_reflector_grants.sql
-- 2026-05-15  M16 Phase 1c — cross-schema GRANTs the reflector worker
--             needs to mirror external events into voc_complaints.case_action.
--             Plus orchestrator SELECT on TelephonyProvider.* so /full panel returns
--             real data instead of NULL (Phase 1b graceful-degradation gap).
--             Plus voc.complaint INSERT/UPDATE for backfill-sheet-gap one-shot.
--
-- Why: Phase 1c reflector subroutines query 6 source schemas across modules.
--      Per Agent A grant-probe report (2026-05-15), voc_aggregator currently
--      has SELECT on only voc.complaint, TelephonyProvider.call_summary, TelephonyProvider.transcript
--      (mig 076 §7). All other reflector surfaces fail with "permission denied"
--      and the reflector gracefully skips them — but the result is 11 of 12
--      event types do nothing. This grant fills the gap so the reflector
--      actually mirrors events.
--
--      Orchestrator SELECT on TelephonyProvider.* is independent — closes the gap from
--      M11 transitional exception (where orchestrator got INSERT/UPDATE but
--      not SELECT). /full.TelephonyProvider currently returns NULL; this mig flips it
--      to populated.
--
-- Spec: docs/plans/m16-voc-complaints-stage1.md §7.1b.
-- Verified live table names via probe 2026-05-15 09:55 IST.
-- Idempotent (GRANT is no-op if already granted).

BEGIN;

-- =============================================================================
-- voc_aggregator — SELECT on reflector source schemas
-- =============================================================================

-- penalty schema (M6) — penalty events + ingest tracking
GRANT USAGE ON SCHEMA penalty TO voc_aggregator;
GRANT SELECT ON penalty.event              TO voc_aggregator;
GRANT SELECT ON penalty.enrich_unmatched   TO voc_aggregator;
GRANT SELECT ON penalty.ingest_run         TO voc_aggregator;

-- training schema (M5) — training events + snapshots + complaint linkage
GRANT USAGE ON SCHEMA training TO voc_aggregator;
GRANT SELECT ON training.event              TO voc_aggregator;
GRANT SELECT ON training.complaint_link     TO voc_aggregator;
GRANT SELECT ON training.snapshot           TO voc_aggregator;
GRANT SELECT ON training.vpp_mp_event       TO voc_aggregator;

-- freshdesk_recent schema (M12 W3) — per-customer interaction cache
GRANT USAGE ON SCHEMA freshdesk_recent TO voc_aggregator;
GRANT SELECT ON freshdesk_recent.interaction TO voc_aggregator;
GRANT SELECT ON freshdesk_recent.fetch_log   TO voc_aggregator;

-- email schema — outbound email log
GRANT USAGE ON SCHEMA email TO voc_aggregator;
GRANT SELECT ON email.log       TO voc_aggregator;
GRANT SELECT ON email.allowlist TO voc_aggregator;

-- TelephonyProvider — was missing call_recording (had only call_summary + transcript)
GRANT SELECT ON TelephonyProvider.call_recording TO voc_aggregator;

-- =============================================================================
-- voc_aggregator — INSERT/UPDATE on voc.complaint (for backfill-sheet-gap)
-- =============================================================================
-- Spec §3.1 promised this in mig 076 but it shipped SELECT-only. Adding now
-- so backfill-sheet-gap can UPSERT 2026-04-01 → 2026-05-13 sheet-only rows
-- into voc.complaint (then chain into backfill-legacy → voc_complaints.case).

GRANT INSERT, UPDATE ON voc.complaint TO voc_aggregator;

-- =============================================================================
-- voc_orchestrator — SELECT on TelephonyProvider.* (Phase 1b /full panel fix)
-- =============================================================================
-- M11 transitional exception granted INSERT/UPDATE on call_recording + transcript
-- (for live S3-paste hot path) but NOT SELECT. Phase 1b /full endpoint runs as
-- voc_orchestrator and graceful-degrades TelephonyProvider panel to NULL. This flips
-- the panel to populated for cases that have a matching call_recording row.

GRANT USAGE ON SCHEMA TelephonyProvider TO voc_orchestrator;
GRANT SELECT ON TelephonyProvider.call_recording TO voc_orchestrator;
GRANT SELECT ON TelephonyProvider.transcript     TO voc_orchestrator;
GRANT SELECT ON TelephonyProvider.call_summary   TO voc_orchestrator;

-- =============================================================================
-- Migration tracking
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('080_voc_complaints_reflector_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
