-- 015_orchestrator_sync_grants.sql
--
-- Phase 5 follow-on (2026-05-09):
-- The freshdesk_poller worker (replaces webhook ingest after Mohan discovered
-- Freshdesk admin doesn't expose webhook config on his plan tier) reads + writes
-- sync.state under the voc_orchestrator role (since it runs inside the
-- voc-orchestrator container). Migration 008 didn't grant USAGE on the sync
-- schema to voc_orchestrator — only voc_specialist_sync had it.
--
-- Caught by first VPS run of the poller (poller_start → InsufficientPrivilege).
--
-- Pattern matches commit 489c1c3 (014_webhook_update_grant.sql):
-- live deploy surfaces a privilege gap that local mocks can't catch.

GRANT USAGE ON SCHEMA sync TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE ON sync.state TO voc_orchestrator;

INSERT INTO migrations.applied(name) VALUES ('015_orchestrator_sync_grants') ON CONFLICT DO NOTHING;
