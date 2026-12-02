-- 074_training_event_grants.sql
-- 2026-05-14  M5 — fill GRANT gap on training.event (and sibling pre-existing tables)
--
-- Issue
-- -----
-- Mig 060 created training.event + sibling tables under voc_ct_admin
-- ownership but never granted write privileges to voc_training (the
-- documented sole-writer per the M5 design). When M5 was revived 2026-05-14
-- and training_sheet_sync attempted INSERT, every row hit
-- "permission denied for table event".
--
-- Caught live during M5 backfill via SA path. Hot-patched immediately;
-- this mig codifies the fix.
--
-- Tables affected (all owned by voc_ct_admin from mig 060):
--   training.event             — primary target of training_sheet_sync worker
--   training.ingest_run        — sync-run audit
--   training.sync_run          — sister audit table
--   training.snapshot          — periodic snapshot rows
--   training.snapshot_history  — append-only history
--   training.user_registry     — FieldSpecialist registry
--   training.user_registry_history — append-only history
--
-- NOT affected (already owned by voc_training from mig 073):
--   training.vpp_mp_event
--   training.complaint_link
--
-- Rollback: 074_training_event_grants.down.sql

BEGIN;

-- Writer (full mutate) on pre-existing training tables
GRANT INSERT, UPDATE, DELETE, SELECT, REFERENCES, TRIGGER
    ON training.event,
       training.ingest_run,
       training.sync_run,
       training.snapshot,
       training.snapshot_history,
       training.user_registry,
       training.user_registry_history
    TO voc_training;

-- Sequences (BIGSERIAL backing columns)
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA training TO voc_training;

-- Default privileges for future tables added to training schema by voc_ct_admin.
ALTER DEFAULT PRIVILEGES FOR ROLE voc_ct_admin IN SCHEMA training
    GRANT INSERT, UPDATE, DELETE, SELECT, REFERENCES, TRIGGER ON TABLES TO voc_training;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_ct_admin IN SCHEMA training
    GRANT USAGE, SELECT ON SEQUENCES TO voc_training;

-- Reader: voc_orchestrator (for case-page training surface — specialist-360 v2 endpoint).
GRANT SELECT ON ALL TABLES IN SCHEMA training TO voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_ct_admin IN SCHEMA training
    GRANT SELECT ON TABLES TO voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_training IN SCHEMA training
    GRANT SELECT ON TABLES TO voc_orchestrator;

INSERT INTO migrations.applied(name)
    VALUES ('074_training_event_grants')
    ON CONFLICT DO NOTHING;

COMMIT;
