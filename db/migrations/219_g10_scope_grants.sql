-- 219_g10_scope_grants.sql — G-10: first scope grants (spec 217, lld §6.1).
-- Mohan 2026-08-31: wire scoped reads for the team's performance-management tool.
--
-- All 18 active rbac.user_role rows were internal staff with scope '{}' (deny-all).
-- Grant shape per lld §6.1: {"type":"national"} | {"type":"city","value":"BLR"} |
-- {"type":"hubs","value":["12","37"]}.
--
-- This migration grants NATIONAL to existing active internal rows only (they are
-- Mohan's team: rbac_admin / voc_agent / adjudicator / reviewer — ops.example.org).
-- HMO hubs-grants are DERIVED from the hub register and drift with it, so they are
-- NOT a one-shot migration: see ops/sync-hmo-scope-grants.sh (idempotent, re-runnable).

UPDATE rbac.user_role
   SET scope = '{"type": "national"}'::jsonb,
       updated_at = now(),
       notes = COALESCE(notes || ' · ', '') || 'G-10 national grant (mig 219, 2026-08-31)'
 WHERE active
   AND scope = '{}'::jsonb
   AND email LIKE '%@ops.example.org';

INSERT INTO migrations.applied(name) VALUES ('219_g10_scope_grants')
  ON CONFLICT DO NOTHING;
