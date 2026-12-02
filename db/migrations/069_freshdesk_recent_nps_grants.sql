-- 069_freshdesk_recent_nps_grants.sql
-- 2026-05-14  M12 W3 follow-up — nps.callback_queue read grant for the worker
--
-- Why
-- ---
-- The W3 worker (voc_freshdesk_recent) lists candidates from
-- nps.callback_queue in trigger / refresh / backfill modes. Mig 067 did
-- not include this grant; deploy-time dry-run surfaced
-- "permission denied for table callback_queue".
--
-- Grants are idempotent — same statements re-applied = no-op.
--
-- Also: a corrective ALTER ROLE password reset was applied manually on
-- 2026-05-14 during the post-deploy iteration (the role was created via
-- envsubst on a partial first-run mig 067 with empty password value).
-- That reset is environmental, not schema state, so not encoded here —
-- but documented in commit log.

BEGIN;

GRANT USAGE  ON SCHEMA nps                 TO voc_freshdesk_recent;
GRANT SELECT ON nps.callback_queue         TO voc_freshdesk_recent;

INSERT INTO migrations.applied(name)
    VALUES ('069_freshdesk_recent_nps_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
