-- 075_training_cleanup.sql
-- 2026-05-14  M5 — three live-caught fixes:
--   (1) Dedupe training.event rows from the NULL-collision UPSERT bug
--   (2) REVOKE write privs from voc_orchestrator (left over from mig 060)
--   (3) Fix UNIQUE INDEX to enforce per-(specialist_id, course_id) uniqueness
--       (was (specialist_id, course_id, COALESCE(started_at, assigned_at)) but
--       both started_at + assigned_at are NULL for sheet-sourced events →
--       Postgres treats NULL as distinct → UPSERT replicates on re-run)
--
-- Caught live during M5 Stage 10 verification:
--   - M5-G1/G2/G3 writer-set drift = 1 each (voc_orchestrator had IUD)
--   - training.event count 4,612 (2×2,306) after second backfill run
--
-- Rollback: 075_training_cleanup.down.sql

BEGIN;

-- ───────────────────────────────────────────────────────────────────────
-- 1. Dedupe training.event — keep MIN(training_event_id) per (specialist, course)
-- ───────────────────────────────────────────────────────────────────────
DELETE FROM training.event a
USING training.event b
WHERE a.specialist_id = b.specialist_id
  AND a.course_id = b.course_id
  AND a.training_event_id > b.training_event_id;

-- ───────────────────────────────────────────────────────────────────────
-- 2. Replace UNIQUE index — drop NULL-collision-vulnerable composite,
--    add per-(specialist, course) UNIQUE
-- ───────────────────────────────────────────────────────────────────────
DROP INDEX IF EXISTS training.idx_training_event_natural;
CREATE UNIQUE INDEX idx_training_event_natural
    ON training.event (specialist_id, course_id);

-- ───────────────────────────────────────────────────────────────────────
-- 3. REVOKE write privs from voc_orchestrator on training schema
--    (single-writer canon: only voc_training writes). voc_orchestrator
--    keeps SELECT only (case-page + specialist-360 reads).
-- ───────────────────────────────────────────────────────────────────────
REVOKE INSERT, UPDATE, DELETE, TRUNCATE
    ON ALL TABLES IN SCHEMA training
    FROM voc_orchestrator;

-- Cancel any future-default privileges that re-grant writes to orchestrator.
ALTER DEFAULT PRIVILEGES IN SCHEMA training
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLES FROM voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_ct_admin IN SCHEMA training
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLES FROM voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_training IN SCHEMA training
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLES FROM voc_orchestrator;

INSERT INTO migrations.applied(name)
    VALUES ('075_training_cleanup')
    ON CONFLICT DO NOTHING;

COMMIT;
