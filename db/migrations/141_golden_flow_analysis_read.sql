-- 141_golden_flow_analysis_read.sql — grant golden_flow worker read on analysis.historical_complaints (spec 061)
-- The golden_flow_sync worker (role voc_metrics_writer) reads BOTH voc_complaints."case"
-- AND analysis.historical_complaints to build the G6 fatal-complaint request-id set (see
-- _fatal_ids_sql). Backfill 2026-07-07 failed "permission denied for schema analysis" —
-- the writer role had neither USAGE on the schema nor SELECT on the table. Read-only grant.
BEGIN;

GRANT USAGE ON SCHEMA analysis TO voc_metrics_writer;
GRANT SELECT ON analysis.historical_complaints TO voc_metrics_writer;

INSERT INTO migrations.applied(name)
VALUES ('141_golden_flow_analysis_read')
ON CONFLICT DO NOTHING;

COMMIT;
