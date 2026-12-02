-- 141_golden_flow_analysis_read.down.sql — revoke golden_flow worker read on analysis
BEGIN;

REVOKE SELECT ON analysis.historical_complaints FROM voc_metrics_writer;
REVOKE USAGE ON SCHEMA analysis FROM voc_metrics_writer;

COMMIT;
