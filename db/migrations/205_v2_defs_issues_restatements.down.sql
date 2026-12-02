-- 205 down — DERIVED from C12d CODE: "drops the view, both tables, and the ledger row.
-- Do NOT DROP SCHEMA specialist_wbr."
BEGIN;
DROP VIEW  IF EXISTS specialist_wbr.metric_issue_current;
DROP INDEX IF EXISTS specialist_wbr.idx_metric_issue_metric;
DROP TABLE IF EXISTS specialist_wbr.restatement;
DROP TABLE IF EXISTS specialist_wbr.metric_issue;
DELETE FROM migrations.applied WHERE name = '205_v2_defs_issues_restatements';
COMMIT;
