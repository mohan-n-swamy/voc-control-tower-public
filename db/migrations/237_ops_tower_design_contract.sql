BEGIN;

-- Replaceable nightly snapshot; percentiles pool actual task durations.
CREATE TABLE ops_tower.hub_network_stats (
    hub_id              BIGINT PRIMARY KEY,
    period_from         DATE NOT NULL,
    period_to           DATE NOT NULL,
    transit_median_min  NUMERIC CHECK (transit_median_min >= 0),
    transit_p90_min     NUMERIC CHECK (transit_p90_min >= transit_median_min),
    samples_per_day     NUMERIC CHECK (samples_per_day >= 0),
    samples_week        BIGINT CHECK (samples_week >= 0),
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (period_to = period_from + 13),
    CHECK ((transit_median_min IS NULL) = (transit_p90_min IS NULL)),
    CHECK ((samples_per_day IS NULL) = (samples_week IS NULL))
);
GRANT SELECT, INSERT, UPDATE, DELETE ON ops_tower.hub_network_stats TO voc_metrics_writer;
GRANT SELECT ON ops_tower.hub_network_stats TO voc_orchestrator;

ALTER TABLE ops_tower.change_note DROP CONSTRAINT change_note_scope_check;
ALTER TABLE ops_tower.change_note ADD CONSTRAINT change_note_scope_check
    CHECK (scope IN ('lab', 'hub', 'line', 'department'));
CREATE INDEX ix_change_note_scope_ref_effective
    ON ops_tower.change_note (scope, ref, effective_at);

INSERT INTO migrations.applied(name)
VALUES ('237_ops_tower_design_contract') ON CONFLICT DO NOTHING;
COMMIT;
