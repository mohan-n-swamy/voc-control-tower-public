-- 218_v2_fleet_reader_grants.sql
-- 2026-08-30  spec 217 — V2-FLEET (W9): reader grants for the service role that serves
--             src/services/specialist_360_api/routes/fleet.py (voc_specialist_360).
--
-- WHY. 201 grants voc_specialist_360 SELECT on order_fact / enriched_order_fact / state_code
-- only. V2-FLEET also reads, and nothing grants the role today:
--   specialist_wbr.build_run          as-of stamp + reconciliation_result->'test_excluded' (lld §3 envelope)
--   specialist_wbr.latest_course_wave MPLE stream, the only sanctioned latest-wave read (RF-16)
--   specialist_wbr.cohort / cohort_wave / cohort_member   cohort-type coverage lines (17-22)
--   specialist_wbr.certification_due_v                    R60 validity, derived live, both streams
--   training_offline.session / attendance             offline stream (R52/R61) — READ ONLY; V2-LOG writes
--   rbac.access_log INSERT                            the joiner-list export audit row (R11/R50, PUB-7)
--
-- DELIBERATELY NOT GRANTED: people.joiners_v (C14h:27 FORBIDDEN; 208 withholds it too),
-- any write on TrainingAcademy.* or training_offline.* (R62/R66), UPDATE/DELETE on rbac.access_log
-- (append-only, REVOKE at 084:96-99 stands).
--
-- Additive and idempotent. Reversible: 218_v2_fleet_reader_grants.down.sql.

BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA specialist_wbr TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON specialist_wbr.build_run, specialist_wbr.latest_course_wave,
                                 specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member,
                                 specialist_wbr.certification_due_v
                 TO voc_specialist_360';
        EXECUTE 'GRANT USAGE ON SCHEMA training_offline TO voc_specialist_360';
        EXECUTE 'GRANT SELECT ON training_offline.session, training_offline.attendance TO voc_specialist_360';
        EXECUTE 'GRANT USAGE ON SCHEMA rbac TO voc_specialist_360';
        EXECUTE 'GRANT SELECT, INSERT ON rbac.access_log TO voc_specialist_360';
        EXECUTE 'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA rbac TO voc_specialist_360';
    END IF;
END $$;

INSERT INTO migrations.applied (name) VALUES ('218_v2_fleet_reader_grants')
ON CONFLICT DO NOTHING;

COMMIT;
