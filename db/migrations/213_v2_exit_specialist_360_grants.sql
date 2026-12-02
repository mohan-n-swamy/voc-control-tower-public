-- 213_v2_exit_specialist_360_grants.sql — spec 217 V2-EXIT (W11), ledger row 213.
--
-- WHY THIS EXISTS. The exit-evidence routes run inside specialist-360-api as the
-- voc_specialist_360 role. Migrations 200/202/204 created the relations the screen
-- reads and writes but granted voc_specialist_360 nothing on them, and 084 gave it no
-- INSERT on rbac.access_log. Without these grants the first live request dies with
-- InsufficientPrivilege on the access-log write — the one write that must land
-- BEFORE any content returns (prd R33/R37; reveal_pii.py:10 pattern).
--
-- Relations the route module touches as voc_specialist_360 (grep of routes/exit_evidence.py):
--   rbac.access_log            INSERT + SELECT   (open / CSV purpose rows; access_id check)
--   rbac.user_role             SELECT            (tier resolution; already granted by 084)
--   specialist_wbr.outcome_event   SELECT + INSERT + UPDATE (append + supersession state flip ONLY;
--                                                 no DELETE — E5 append-only)
--   specialist_wbr.export_log      INSERT            (hardened CSV)
--   specialist_wbr.intervention    SELECT            (read-only here; writers are other screens)
--   specialist_wbr.build_run       SELECT            (as-of stamp)
--   specialist_wbr.order_fact      already granted by 201
--   people.employee            SELECT (status) — 208 granted the other resolver columns
--
-- No DELETE anywhere. No UPDATE on access_log (084's REVOKE stands). Additive,
-- idempotent, reversible via 213_*.down.sql.

BEGIN;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    RAISE NOTICE 'role voc_specialist_360 does not exist — nothing to grant';
    RETURN;
  END IF;

  GRANT USAGE ON SCHEMA rbac TO voc_specialist_360;
  GRANT SELECT, INSERT ON rbac.access_log TO voc_specialist_360;
  GRANT USAGE, SELECT ON SEQUENCE rbac.access_log_access_id_seq TO voc_specialist_360;
  GRANT SELECT ON rbac.user_role TO voc_specialist_360;

  GRANT USAGE ON SCHEMA specialist_wbr TO voc_specialist_360;
  GRANT SELECT, INSERT, UPDATE ON specialist_wbr.outcome_event TO voc_specialist_360;
  GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.outcome_event_outcome_id_seq TO voc_specialist_360;
  GRANT INSERT ON specialist_wbr.export_log TO voc_specialist_360;
  GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.export_log_export_id_seq TO voc_specialist_360;
  GRANT SELECT ON specialist_wbr.intervention, specialist_wbr.build_run TO voc_specialist_360;

  GRANT USAGE ON SCHEMA people TO voc_specialist_360;
  GRANT SELECT (status) ON people.employee TO voc_specialist_360;
END $$;

INSERT INTO migrations.applied(name) VALUES ('213_v2_exit_specialist_360_grants') ON CONFLICT DO NOTHING;

COMMIT;
