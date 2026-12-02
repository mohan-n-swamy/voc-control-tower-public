-- 065_audit_log_reveal_revoke_public.sql
-- 2026-05-14  M18 post-pass-2-audit — close PUBLIC EXECUTE leak on audit.log_reveal.
--
-- Background
-- ----------
-- mig 062 created `audit.log_reveal(...)` as SECURITY DEFINER owned by voc_audit
-- and GRANTed EXECUTE explicitly to voc_customer_360, voc_orchestrator, and
-- voc_specialist_360. mig 063 added voc_telephony.
--
-- But Postgres' default for CREATE FUNCTION is `GRANT EXECUTE ... TO PUBLIC`.
-- Neither mig 062 nor 063 REVOKEd this default. Result (pass-2 audit verified):
-- `information_schema.routine_privileges` shows PUBLIC|EXECUTE on the function,
-- meaning any DB role with connect rights can call the helper and write an
-- audit row asserting any accessor/reason. That defeats the M18 audit
-- integrity claim ("only the canonical writer can write audit rows").
--
-- Fix
-- ---
-- REVOKE EXECUTE ON FUNCTION audit.log_reveal(...) FROM PUBLIC;
-- Re-assert explicit grants to the intended 4 callers (idempotent).
--
-- After this, the EXECUTE grant set on audit.log_reveal is:
--   { voc_audit (owner-implicit), voc_customer_360, voc_orchestrator,
--     voc_specialist_360, voc_telephony }
-- — and ONLY these 5 roles. PUBLIC has no EXECUTE.
--
-- G-guard recommendation (next mig): add to ops/data-quality-check.sh a guard
-- "audit.log_reveal EXECUTE grantees == expected 4 voc_* roles" so future
-- CREATE OR REPLACE of the function doesn't silently re-add PUBLIC default.

BEGIN;

REVOKE EXECUTE ON FUNCTION audit.log_reveal(
    text, text, text, bigint, bigint, bigint, text, text, text
) FROM PUBLIC;

-- Re-assert explicit grants (idempotent — these were granted in 062/063).
GRANT EXECUTE ON FUNCTION audit.log_reveal(
    text, text, text, bigint, bigint, bigint, text, text, text
) TO voc_customer_360, voc_orchestrator, voc_specialist_360, voc_telephony;

INSERT INTO migrations.applied(name) VALUES ('065_audit_log_reveal_revoke_public') ON CONFLICT DO NOTHING;

COMMIT;
