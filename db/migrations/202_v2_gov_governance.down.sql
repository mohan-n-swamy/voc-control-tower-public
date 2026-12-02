-- 202 down — DERIVED from C15a CODE: "drops the view, the four new tables, the two
-- new indexes, the two columns, and restores the v1 action_scope_scope_type_check."
BEGIN;
DROP VIEW  IF EXISTS specialist_wbr.order_fact_part;
DROP TABLE IF EXISTS specialist_wbr.rebuild_request;   -- FK -> build_run, drop first
DROP TABLE IF EXISTS specialist_wbr.access_review;
DROP TABLE IF EXISTS specialist_wbr.build_run;
DROP TABLE IF EXISTS specialist_wbr.export_log;
DROP INDEX IF EXISTS rbac.idx_access_log_purpose_at;
DROP INDEX IF EXISTS rbac.idx_access_log_subject_at;
ALTER TABLE rbac.access_log
  DROP COLUMN IF EXISTS purpose,
  DROP COLUMN IF EXISTS subject_specialist_id;
-- Restoring the v1 CHECK fails if any row was written with a v2-only scope_type while 202
-- was live. Refuse loudly with the offending count rather than aborting on a check violation
-- or silently deleting somebody's grants -- the operator decides what to do with those rows.
DO $$
DECLARE n INT;
BEGIN
  SELECT count(*) INTO n FROM rbac.action_scope
   WHERE scope_type IN ('national','city','hubs');
  IF n > 0 THEN
    RAISE EXCEPTION
      '202 down blocked: % rbac.action_scope row(s) use a v2-only scope_type (national/city/hubs). '
      'Re-scope or delete them first, then re-run this down migration.', n;
  END IF;
END $$;

ALTER TABLE rbac.action_scope
  DROP CONSTRAINT action_scope_scope_type_check,
  ADD CONSTRAINT action_scope_scope_type_check CHECK (scope_type IN
    ('capa_owner','hub_manager','category_owner','channel_owner'));   -- v1, restored
DELETE FROM migrations.applied WHERE name = '202_v2_gov_governance';
COMMIT;
