-- 078_voc_complaints_case_tat_v.sql
-- 2026-05-15  M16 Phase 1b — per-stage TAT view (spec §2.2a)
--
-- Why: workbench-plus-plus /tat endpoint + /full payload need
--      per-stage turnaround spans in hours. View computes from
--      the case-row terminal timestamps (received_at → closed_at)
--      so no extra storage; cheap re-eval per call.
--
-- Spec: docs/plans/m16-voc-complaints-stage1.md §2.2a
-- View consumers: voc_orchestrator (API), voc_case_summary (M17
--                 future), voc_specialist_360, voc_customer_360.
--
-- Idempotent via CREATE OR REPLACE VIEW.

BEGIN;

CREATE OR REPLACE VIEW voc_complaints.case_tat_v AS
SELECT
    c.voc_case_id,
    c.source,
    c.received_at,
    c.assigned_at,
    c.pre_call_enrichment_at,
    c.call_attempted_at,
    c.call_completed_at,
    c.resolved_at,
    c.closed_at,
    c.capa_handoff_at,
    c.capa_completed_at,
    -- TAT spans (HOURS, NULL while not yet reached)
    EXTRACT(EPOCH FROM (c.assigned_at - c.received_at))/3600.0          AS tat_new_to_assigned_h,
    EXTRACT(EPOCH FROM (c.pre_call_enrichment_at - c.assigned_at))/3600.0 AS tat_assigned_to_prep_h,
    EXTRACT(EPOCH FROM (c.call_attempted_at - c.pre_call_enrichment_at))/3600.0 AS tat_prep_to_call_h,
    EXTRACT(EPOCH FROM (c.call_completed_at - c.call_attempted_at))/3600.0      AS tat_call_duration_h,
    EXTRACT(EPOCH FROM (c.resolved_at - c.call_completed_at))/3600.0           AS tat_call_to_resolved_h,
    EXTRACT(EPOCH FROM (c.closed_at - c.resolved_at))/3600.0                   AS tat_resolved_to_closed_h,
    EXTRACT(EPOCH FROM (c.capa_completed_at - c.capa_handoff_at))/3600.0       AS tat_capa_handoff_to_complete_h,
    EXTRACT(EPOCH FROM (COALESCE(c.closed_at, NOW()) - c.received_at))/3600.0  AS tat_total_lifecycle_h
FROM voc_complaints.case c;

ALTER VIEW voc_complaints.case_tat_v OWNER TO voc_aggregator;

GRANT SELECT ON voc_complaints.case_tat_v TO voc_orchestrator;
GRANT SELECT ON voc_complaints.case_tat_v TO voc_specialist_360;
GRANT SELECT ON voc_complaints.case_tat_v TO voc_customer_360;
GRANT SELECT ON voc_complaints.case_tat_v TO voc_case_summary;

INSERT INTO migrations.applied(name)
    VALUES ('078_voc_complaints_case_tat_v')
    ON CONFLICT DO NOTHING;

COMMIT;
