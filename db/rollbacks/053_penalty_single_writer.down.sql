-- 053_penalty_single_writer.down.sql
-- Rollback: restore voc_orchestrator write access; voc_penalty role kept but
-- writes from worker would need an env flip.

BEGIN;

GRANT INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA penalty TO voc_orchestrator;

REVOKE ALL ON ALL TABLES IN SCHEMA penalty FROM voc_penalty;
REVOKE USAGE ON SCHEMA penalty FROM voc_penalty;
-- DROP ROLE voc_penalty;  -- left commented; safer to keep the role across rollback

DELETE FROM migrations.applied WHERE name = '053_penalty_single_writer';

COMMIT;
