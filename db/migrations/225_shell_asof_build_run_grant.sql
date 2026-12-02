-- 225_shell_asof_build_run_grant.sql — V2-SHELL: let voc_people read build_run.
--
-- Found 2026-08-31 in the same live-API pass that produced 224:
--   GET /v1/people/shell/as-of → 503
--   {"message": "build run not wired", "error": "permission denied for table build_run"}
-- while specialist_wbr.build_run held three succeeded runs (run 8 ended 01:43 UTC).
--
-- The route's 503 envelope is correct and honest — it never invents a stamp —
-- but it made a missing GRANT look like a missing feature: every screen's
-- "Data as of …" chip read "build run not wired" with fresh data sitting in the
-- table. 224 fixed the hub_org half of the same omission; this is the other half.
--
-- Read-only, additive; no DDL, no data.

GRANT USAGE ON SCHEMA specialist_wbr TO voc_people;
GRANT SELECT ON specialist_wbr.build_run TO voc_people;

INSERT INTO migrations.applied(name) VALUES ('225_shell_asof_build_run_grant')
  ON CONFLICT DO NOTHING;
