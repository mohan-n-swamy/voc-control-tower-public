-- 063_audit_log_reveal_grant_TelephonyProvider.sql
-- 2026-05-14  M11 post-fix — grant EXECUTE on audit.log_reveal to voc_telephony.
--
-- Context: telephony-provider-api's GET /v1/transcript/{id}?include_pii=1 now writes an
-- audit row via audit.log_reveal() before returning raw_text. The service
-- connects as voc_telephony; without EXECUTE grant, the call fails with
-- "permission denied for function log_reveal" and the route returns 500
-- (correctly suppressing raw text per defense-in-depth — but then no useful
-- reveal at all).
--
-- audit.log_reveal is SECURITY DEFINER owned by voc_audit (mig 062). EXECUTE
-- grant lets voc_telephony call it; the function still runs with voc_audit's
-- privileges, preserving the single-writer canon on audit.pii_access.
--
-- Related: closes Security audit finding C2.

BEGIN;

GRANT EXECUTE ON FUNCTION audit.log_reveal(
    text, text, text, bigint, bigint, bigint, text, text, text
) TO voc_telephony;

INSERT INTO migrations.applied(name) VALUES ('063_audit_log_reveal_grant_ozonetel') ON CONFLICT DO NOTHING;

COMMIT;
