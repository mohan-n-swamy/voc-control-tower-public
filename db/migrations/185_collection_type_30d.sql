-- 185_collection_type_30d.sql
--
-- 2026-07-29 — per-FieldSpecialist collection-type split (At-Home / In-Clinic / Camps / ServiceHub),
-- rolling 30d, written nightly by src/workers/collection_type_sync.py.
--
-- Why:
--   TrainingAcademy (and 360) need "is this FieldSpecialist at-home / ServiceHub / eClinic" for training
--   assignment. Hub carries an ServiceHub pointer (specialist.hubs.occ_id) but NO eClinic
--   marker (0 active hubs match '%clinic%' — probe 2026-07-29). The behavioral
--   truth lives in the FieldSpecialist's actual draws: request → prod_order_db.requests.collection_type
--   (0=At-Home · 1,2=In-Clinic · 3=Camps · 4=ServiceHub — LOCKED map,
--   docs/channel-source-classification.md). Probe run 2026-07-29 over 30d:
--   623 At-Home / 215 ServiceHub / 19 In-Clinic / 17 Camps dominant, 874 FieldSpecialist active.
--
-- Grain: one row per FieldSpecialist with ≥1 completed draw in the window. Counts are
-- DISTINCT request_ids. collection_type is DERIVED from the counts by the worker
-- (max count; ties broken At-Home > ServiceHub > In-Clinic > Camps). Counts stay the
-- source of truth — consumers needing different tie-breaks read the counts.
--
-- CHECK enum below MUST stay in sync with collection_type_sync.COLLECTION_TYPES
-- (G-guard: tests/workers/test_collection_type_sync.py enum-parity test, per
-- feedback_check_constraint_enum_vs_code_writes).

BEGIN;

CREATE TABLE IF NOT EXISTS specialist.collection_type_30d (
    specialist_id     BIGINT PRIMARY KEY REFERENCES specialist.master(specialist_id),
    at_home       INTEGER NOT NULL DEFAULT 0,
    in_clinic     INTEGER NOT NULL DEFAULT 0,
    camps         INTEGER NOT NULL DEFAULT 0,
    occ           INTEGER NOT NULL DEFAULT 0,
    total         INTEGER NOT NULL DEFAULT 0,
    collection_type TEXT    NOT NULL
        CHECK (collection_type IN ('At-Home', 'In-Clinic', 'Camps', 'ServiceHub')),
    refreshed_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Worker writes as voc_orchestrator (same path as vpp_painful_per_1000_sync);
-- academy_api + specialist_360_api read via voc_orchestrator login (fastapi_db
-- registry: voc_academy is NOLOGIN, mig 148).
GRANT SELECT, INSERT, UPDATE, DELETE ON specialist.collection_type_30d TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('185_collection_type_30d')
ON CONFLICT DO NOTHING;

COMMIT;
