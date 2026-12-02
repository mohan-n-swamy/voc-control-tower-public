-- 189_golden_flow_collection_scope.down.sql — rollback collection scope on rollups.
-- Non-'_all_' rows are new-world data with no pre-189 equivalent; drop them so the
-- restored PK (without collection_scope) cannot collide.
BEGIN;
DELETE FROM golden_flow.rollup WHERE collection_scope <> '_all_';
ALTER TABLE golden_flow.rollup DROP CONSTRAINT rollup_pkey;
ALTER TABLE golden_flow.rollup DROP COLUMN collection_scope;
ALTER TABLE golden_flow.rollup
    ADD PRIMARY KEY (period_type, period_start, dimension, dimension_value, metric_key);
DELETE FROM migrations.applied WHERE name = '189_golden_flow_collection_scope';
COMMIT;
