-- 220_mea5_dv_sync_grants.sql
--
-- WHY THIS EXISTS. Migration 207 created specialist_wbr.difficult_vein_event and granted
-- voc_specialist_360 SELECT, UPDATE (the C9b classify path). The MEA-5 feed worker
-- (src/workers/specialist_wbr_difficult_vein_sync.py) connects as voc_orchestrator — the
-- W1/W2 worker role (migration 210 precedent) — and INSERTs event rows. Verified on
-- prod 2026-08-31 via information_schema.role_table_grants: voc_orchestrator holds NO
-- grant on the table and the event_id sequence ACL is owner-only, so the worker's
-- first INSERT would fail with InsufficientPrivilege (the exact 210 lesson).
--
-- Grants are the minimum the worker's code touches:
--   specialist_wbr.difficult_vein_event  read (anti-join idempotency) + insert (the feed)
--   its event_id sequence            usage + select (BIGSERIAL default)
-- No UPDATE: the feed is append-only; classification (2430) belongs to the API role.
-- No DELETE: events are superseded (2460) or purged by policy, never erased by a sync.

BEGIN;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_orchestrator') THEN
    RAISE EXCEPTION 'role voc_orchestrator does not exist — nothing to grant';
  END IF;

  GRANT USAGE ON SCHEMA specialist_wbr TO voc_orchestrator;   -- idempotent; 201/210 also grant it

  GRANT SELECT, INSERT ON specialist_wbr.difficult_vein_event TO voc_orchestrator;
  GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.difficult_vein_event_event_id_seq TO voc_orchestrator;
END $$;

INSERT INTO migrations.applied(name) VALUES ('220_mea5_dv_sync_grants') ON CONFLICT DO NOTHING;

COMMIT;
