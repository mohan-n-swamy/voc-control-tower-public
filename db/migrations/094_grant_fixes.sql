-- Migration 094: grant fixes — NEUTRALISED 2026-05-16
--
-- Original intent (2026-05-16 morning, DQ-check sweep): REVOKE direct SELECT
-- on customer_360.customer from voc_orchestrator + voc_freshdesk_recent, and
-- GRANT voc_penalty write access to penalty.event / penalty.ingest_run /
-- both sequences.
--
-- Both halves of that intent are now obsolete or wrong-as-written:
--
-- 1. The REVOKEs on customer_360.customer were applied ad-hoc on prod
--    (no migration ran; ledger never recorded 094). Subsequent migrations
--    098 + 099 introduced the canonical replacement: column-level
--    `GRANT SELECT (customer_id, customer_mobile_e164)` to both roles, which
--    preserves the JOIN path while keeping every other PII column locked.
--    Re-running 094 as written would table-level REVOKE again — that wipes
--    the column-level grants because Postgres treats a whole-table REVOKE
--    as superset of any column-level state still attached. Keeping that
--    REVOKE in 094 = guaranteed regression of 098 + 099 on every fresh
--    deploy. Removed.
--
-- 2. The penalty GRANTs duplicated mig 053 (`penalty_single_writer.sql`)
--    which already does:
--        GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN
--            SCHEMA penalty TO voc_penalty;
--        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA penalty TO voc_penalty;
--    Probe 2026-05-16 confirms voc_penalty already has INSERT/UPDATE/SELECT
--    on penalty.event + penalty.ingest_run + USAGE/SELECT on both sequences
--    on the live VPS. Re-asserting them in 094 is harmless but adds noise.
--    Removed.
--
-- 3. Worst-of-three: the original 094 referenced the sequence name
--    `penalty.ingest_run_ingest_run_id_seq`. The actual sequence is named
--    `penalty.ingest_run_run_id_seq` (run_id column → run_id_seq, not
--    ingest_run_id_seq). With ON_ERROR_STOP=1 in ops/migrate.sh, attempting
--    to GRANT on a non-existent sequence fails the migration and blocks
--    every subsequent migration in the same run. This is why 094 was never
--    in the ledger — it always errored out.
--
-- Decision (Mohan, 2026-05-16, deploy-substrate sweep): neutralise 094
-- to a ledger-only no-op so:
--   - Future migrate.sh runs see 094 as applied (after first no-op run) and
--     skip it; no more "permission denied for sequence …" deploy blocks.
--   - The git-log still surfaces the file (audit trail of what _was_
--     intended) without inflicting the broken statements on prod.
--   - The matching down-mig is also a no-op (see 094_grant_fixes.down.sql).
--
-- Related (provenance):
--   - mig 098 — voc_freshdesk_recent column-level grant on customer_360.customer
--   - mig 099 — voc_orchestrator   column-level grant on customer_360.customer
--   - mig 053 — penalty_single_writer (canonical voc_penalty grants)
--   - mig 101 — ledger catch-up for 092 + 094 (so the ledger is clean
--     across fresh clones / restore-from-backup).
--   - memory/feedback_adhoc_sql_must_be_migration.md — the doctrine this
--     incident closed: every ad-hoc SQL on prod must be re-wrapped as a
--     numbered migration. The ad-hoc REVOKEs that landed in May are the
--     reason 098 + 099 had to ship as retro-wrappers.
--
-- Idempotent: ledger INSERT uses ON CONFLICT DO NOTHING.

BEGIN;

-- No DDL/DCL. The grants this file _used_ to attempt are now provided by
-- migs 053 (penalty) and 098 + 099 (customer_360 column-level). Recording
-- the migration name keeps ops/migrate.sh's idempotency contract intact.

INSERT INTO migrations.applied(name)
    VALUES ('094_grant_fixes')
    ON CONFLICT DO NOTHING;

COMMIT;
