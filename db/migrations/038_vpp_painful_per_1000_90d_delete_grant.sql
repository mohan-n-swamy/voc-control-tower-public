-- 038_vpp_painful_per_1000_90d_delete_grant.sql
-- Backfill the DELETE grant on specialist.vpp_painful_per_1000_90d for the
-- voc_orchestrator role. The original 036 migration granted only
-- SELECT/INSERT/UPDATE, but the worker now performs idempotent test-row
-- purges (DELETE FROM ... WHERE specialist_id = ANY(test_ids)) as part of
-- --exclude-tests. Without this grant the purge silently warns and
-- proceeds with rows_deleted_stale_tests=0.
--
-- Why a separate migration: 036 is already in migrations.applied on the
-- VPS; re-running it would be a no-op (it's wrapped in DROP TABLE IF EXISTS
-- but we don't want to truncate the table just to refresh a grant).
-- The lifetime table (migration 037) already includes DELETE.
--
-- Applied manually on VPS 2026-05-12 14:05 UTC after the worker hit
-- InsufficientPrivilege. This migration codifies the same fix so a fresh
-- environment lands in the correct state.

GRANT DELETE ON TABLE specialist.vpp_painful_per_1000_90d
    TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('038_vpp_painful_per_1000_90d_delete_grant') ON CONFLICT DO NOTHING;
