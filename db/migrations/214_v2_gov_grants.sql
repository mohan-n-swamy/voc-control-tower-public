-- 214_v2_gov_grants.sql — service-role grants for V2-GOV (spec 217, C15).
--
-- Migration 202 created the governance substrate (export_log, build_run,
-- access_review, rebuild_request, order_fact_part, the access_log columns and
-- the action_scope CHECK) but granted nothing. Two services read/write it:
--
--   voc_specialist_360  (specialist_360_api, /v1/governance/*) — reads rbac.access_log,
--                   rbac.user_role, rbac.action_scope, hub_org, people.hierarchy_v,
--                   the specialist_wbr governance + cohort family; INSERTs
--                   access_review, rebuild_request, export_log and (CSV self-log,
--                   GOV-1) rbac.access_log. Never UPDATE/DELETE anywhere (E5).
--   voc_rbac        (auth_gate, /admin/rbac/grant-scope, /revoke-scope) — already
--                   owns rbac.*; needs SELECT on hub_org + people.hierarchy_v to
--                   validate a city / hubs scope value (R38).
--
-- Every grant is guarded on role existence (mirrors 084 §6) so a dev DB without
-- the role still applies clean.

BEGIN;

DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA rbac TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON rbac.user_role, rbac.action_scope TO voc_specialist_360';
        EXECUTE 'GRANT SELECT, INSERT ON rbac.access_log TO voc_specialist_360';
        EXECUTE 'GRANT USAGE, SELECT ON SEQUENCE rbac.access_log_access_id_seq TO voc_specialist_360';

        EXECUTE 'GRANT USAGE ON SCHEMA specialist_wbr TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON specialist_wbr.build_run, specialist_wbr.order_fact_part TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member, '
             || 'specialist_wbr.intervention, specialist_wbr.state_code TO voc_specialist_360';
        EXECUTE 'GRANT SELECT, INSERT ON specialist_wbr.export_log, specialist_wbr.access_review, '
             || 'specialist_wbr.rebuild_request TO voc_specialist_360';
        EXECUTE 'GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.export_log_export_id_seq, '
             || 'specialist_wbr.access_review_review_id_seq, specialist_wbr.rebuild_request_request_id_seq '
             || 'TO voc_specialist_360';

        EXECUTE 'GRANT USAGE ON SCHEMA hub_org TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON hub_org.hub, hub_org.city TO voc_specialist_360';
        EXECUTE 'GRANT USAGE ON SCHEMA sync TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON sync.state TO voc_specialist_360';
        EXECUTE 'GRANT USAGE ON SCHEMA penalty TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON penalty.ingest_run TO voc_specialist_360';
        -- people.hierarchy_v + column-scoped people.employee: mig 208 (applied 2026-08-29).
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_rbac') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA hub_org TO voc_rbac';
        EXECUTE 'GRANT SELECT ON hub_org.hub, hub_org.city TO voc_rbac';
        EXECUTE 'GRANT USAGE ON SCHEMA people TO voc_rbac';
        EXECUTE 'GRANT SELECT ON people.hierarchy_v TO voc_rbac';
    END IF;
END
$do$;

-- E5 mechanism, not honour system: the governance service can never mutate
-- its own append-only tables (mirrors 084 §7 on access_log).
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON specialist_wbr.access_review, '
             || 'specialist_wbr.rebuild_request, specialist_wbr.export_log, rbac.access_log FROM voc_specialist_360';
    END IF;
END
$do$;

INSERT INTO migrations.applied(name) VALUES ('214_v2_gov_grants') ON CONFLICT DO NOTHING;

COMMIT;
