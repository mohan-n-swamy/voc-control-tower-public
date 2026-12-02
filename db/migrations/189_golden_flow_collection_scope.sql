-- 189_golden_flow_collection_scope.sql — collection-type scope on Golden Flow rollups.
-- Mohan 2026-07-31: G3 arrival-late has meaning only for At-Home collection; ServiceHub /
-- In-Clinic / Camps dilute it. The Golden Flow page gets a page-wide collection-type
-- filter (default At-Home), so every rollup slice (overall/city/channel) is now ALSO
-- computed per collection scope. '_all_' = no filter (pre-189 semantics; existing rows
-- adopt it via the column DEFAULT). Scope values mirror the canonical collection_type
-- map (docs/channel-source-classification.md): At-Home | In-Clinic | Camps | ServiceHub.
-- Writer: golden_flow_sync (voc_metrics_writer). Reader: voc_orchestrator (unchanged).
BEGIN;

ALTER TABLE golden_flow.rollup
    ADD COLUMN IF NOT EXISTS collection_scope TEXT NOT NULL DEFAULT '_all_'
    CHECK (collection_scope IN ('_all_', 'At-Home', 'In-Clinic', 'Camps', 'ServiceHub'));

ALTER TABLE golden_flow.rollup DROP CONSTRAINT rollup_pkey;
ALTER TABLE golden_flow.rollup
    ADD PRIMARY KEY (period_type, period_start, collection_scope, dimension, dimension_value, metric_key);

COMMENT ON COLUMN golden_flow.rollup.collection_scope IS
  'Collection-type scope of the slice: _all_ (every order) or one of At-Home | In-Clinic | '
  'Camps | ServiceHub. Every dimension slice is computed once per scope. At-Home is the Golden Flow '
  'page default (G3 arrival-late is only meaningful for At-Home — Mohan 2026-07-31).';

INSERT INTO migrations.applied(name)
VALUES ('189_golden_flow_collection_scope')
ON CONFLICT DO NOTHING;

COMMIT;
