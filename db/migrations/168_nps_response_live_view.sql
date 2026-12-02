-- 168_nps_response_live_view.sql
-- 2026-07-21  Soft-delete hygiene substrate: nps.response_live view.
--
--   Adversarial-verify 2026-07-21 found 0 of ~30 nps.response read sites ever
--   filtered source_deleted_at — soft-deleted surveys counted in every painful/
--   NPS metric, while the Snowflake canonical (wbr_queries) filters
--   DELETED_AT IS NULL. Per restructure-over-patch: ONE view instead of 30
--   ad-hoc WHERE patches. All service/worker READS go through response_live;
--   the sync worker keeps writing to the base table (deletion markers must
--   land so the view can exclude them).
--
-- Rollback: 168_nps_response_live_view.down.sql
-- ----------------------------------------------------------------------------
BEGIN;

CREATE OR REPLACE VIEW nps.response_live AS
SELECT * FROM nps.response
WHERE source_deleted_at IS NULL;

-- Mirror the base table's SELECT grants (probed live 2026-07-21 via
-- information_schema.table_privileges as voc_ct_admin).
GRANT SELECT ON nps.response_live TO
    voc_aggregator, voc_case_summary, voc_cdr_import, voc_coc_catalog,
    voc_customer_360, voc_email_dispatch, voc_specialist_360, voc_specialist_sync,
    voc_freshdesk_webhook, voc_hub_org, voc_llm_extract, voc_metrics_writer,
    voc_nps, voc_orchestrator, voc_pattern_detect, voc_penalty,
    voc_request_journey, voc_roster, voc_sheet_sync, voc_stt_worker;

INSERT INTO migrations.applied(name)
VALUES ('168_nps_response_live_view')
ON CONFLICT DO NOTHING;
COMMIT;
