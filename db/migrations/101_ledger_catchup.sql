-- 101_ledger_catchup.sql — backfill migrations.applied for migs that landed
--                          ad-hoc on prod but never went through ops/migrate.sh.
--
-- Why this exists
-- ---------------
-- Probe 2026-05-16 on the VPS (`SELECT name FROM migrations.applied`) showed
-- two gaps:
--   - 092_rbac_grants_request_journey_adhoc — file exists, grants are LIVE
--     on prod (voc_request_journey + voc_adhoc both have INSERT on
--     rbac.access_log per `has_table_privilege`), but the ledger row is
--     missing. The mig itself uses guarded `DO $do$ … EXECUTE format(GRANT)`
--     blocks that are idempotent, so the grants were applied by an ad-hoc
--     run that bypassed the ledger INSERT step (or by an earlier mig 084
--     pattern that already covered the same surface — see 084 §6).
--   - 094_grant_fixes — see 094_grant_fixes.sql header. The forward mig was
--     never recorded because its sequence GRANT errored out under
--     ON_ERROR_STOP=1. Neutralised in this same commit. We backfill the
--     row so the first re-run of migrate.sh against a prod-cloned env
--     does not attempt to re-apply 094.
--
-- Without this catch-up:
--   - Fresh clones / disaster-recovery rebuilds would re-attempt 092 +
--     094 from scratch (idempotent for 092 so safe; idempotent no-op for
--     094 after this commit so safe too) — but the ledger would still
--     show a divergence vs prod which breaks the
--     `feedback_adhoc_sql_must_be_migration` G-guard pattern (audit
--     diff: pg_dump --schema-only vs cat db/migrations/*.sql must be
--     small + explainable).
--
-- Catch-up only — no DDL / DCL changes here. Pure ledger maintenance.
--
-- Idempotent: ON CONFLICT DO NOTHING. Safe to re-run.

BEGIN;

INSERT INTO migrations.applied(name) VALUES
    ('092_rbac_grants_request_journey_adhoc'),
    ('094_grant_fixes'),
    ('101_ledger_catchup')
ON CONFLICT DO NOTHING;

COMMIT;
