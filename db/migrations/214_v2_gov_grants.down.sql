-- Reverse 213 — revoke only what 213 granted. Leaves 084/091/201/208 grants intact.

BEGIN;

DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
        EXECUTE 'REVOKE SELECT ON rbac.action_scope FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT ON specialist_wbr.build_run, specialist_wbr.order_fact_part FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT ON specialist_wbr.cohort, specialist_wbr.cohort_wave, specialist_wbr.cohort_member, '
             || 'specialist_wbr.intervention FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT, INSERT ON specialist_wbr.export_log, specialist_wbr.access_review, '
             || 'specialist_wbr.rebuild_request FROM voc_specialist_360';
        EXECUTE 'REVOKE USAGE, SELECT ON SEQUENCE specialist_wbr.export_log_export_id_seq, '
             || 'specialist_wbr.access_review_review_id_seq, specialist_wbr.rebuild_request_request_id_seq '
             || 'FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT ON sync.state FROM voc_specialist_360';
        EXECUTE 'REVOKE USAGE ON SCHEMA sync FROM voc_specialist_360';
        EXECUTE 'REVOKE SELECT ON penalty.ingest_run FROM voc_specialist_360';
        EXECUTE 'REVOKE USAGE ON SCHEMA penalty FROM voc_specialist_360';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_rbac') THEN
        EXECUTE 'REVOKE SELECT ON hub_org.hub, hub_org.city FROM voc_rbac';
        EXECUTE 'REVOKE USAGE ON SCHEMA hub_org FROM voc_rbac';
        EXECUTE 'REVOKE SELECT ON people.hierarchy_v FROM voc_rbac';
        EXECUTE 'REVOKE USAGE ON SCHEMA people FROM voc_rbac';
    END IF;
END
$do$;

DELETE FROM migrations.applied WHERE name = '214_v2_gov_grants';

COMMIT;
