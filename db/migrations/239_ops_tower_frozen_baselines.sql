-- 239_ops_tower_frozen_baselines.sql — SPC conformance for the tower charts (spec 219, 2026-09-27).
--
-- Decision 1 (orchestrator, after reviews/spc-action-gates-audit-2026-09-27.md): limits come from a
-- fixed, named baseline window, not a rolling one that absorbs the shift it should detect.
-- ops_tower.chart_baseline holds those windows. It is append-only (E5): re-baselining is a new row,
-- written by `python -m src.workers.ops_tower_baseline` with a reason and a name; nothing updates or
-- deletes a row. The window in force for a series on a day is the row with the greatest
-- effective_from on or before that day, a series row beating the family row on a tie, then the latest
-- set_at (src/lib/ops_tower/baseline.py). Seeds: one family row for hub charts, one for lab lines.
--
-- Decision 2: per-hub VPP is a g-chart (completed orders between painful pricks, PRD 7.4.2). The
-- nightly hub worker writes the gaps into ops_tower.hub_vpp_gap (replaced each run, like hub_lab);
-- the API has no grant on specialist_wbr.order_fact, so it cannot count them itself.
--
-- Decision 4: chart status 1670 Provisional marks a point in a period that is not complete yet. It is
-- shown and never judged. Decision 2: 1660 Too rare to chart marks a hub whose VPP window holds fewer
-- painful pricks than the g-chart needs: counts, no limits, no verdict. Place 16 is shared with the
-- design lane's oracles, which already claim 1625 (early warning) and 1650 (a thin lab hour, not judged);
-- this migration inserts neither (verifier round 1: one code, one meaning, E1/E1a).
BEGIN;

CREATE TABLE ops_tower.chart_baseline (
    baseline_id    BIGSERIAL   PRIMARY KEY,
    family         TEXT        NOT NULL CHECK (family IN ('hub', 'lab')),
    series_key     TEXT        CHECK (series_key IS NULL OR length(series_key) BETWEEN 3 AND 200),
    day_from       DATE        NOT NULL,   -- IST dates, both inclusive
    day_to         DATE        NOT NULL,
    effective_from DATE        NOT NULL,   -- first day judged against this window
    reason         TEXT        NOT NULL CHECK (length(reason) BETWEEN 3 AND 500),
    set_by         TEXT        NOT NULL CHECK (length(set_by) BETWEEN 1 AND 200),
    set_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (day_to >= day_from + 19)        -- PRD 7.4.3: at least 20 days
);
CREATE INDEX ix_chart_baseline_family ON ops_tower.chart_baseline (family, series_key, effective_from);
COMMENT ON TABLE ops_tower.chart_baseline IS
  'Frozen, named baseline windows for the tower control charts (spec 219, decision 1). Append-only: re-baselining inserts a row.';

INSERT INTO ops_tower.chart_baseline (family, series_key, day_from, day_to, effective_from, reason, set_by, set_at) VALUES
 ('hub', NULL, DATE '2026-06-01', DATE '2026-09-08', DATE '2026-01-01',
  'Phase I baseline for every hub chart: the 100 days before the tower pilot (SPC audit 2026-09-27, decision 1)',
  'spec 219 orchestrator', TIMESTAMPTZ '2026-09-27 12:00:00+00'),
 ('lab', NULL, DATE '2026-08-24', DATE '2026-09-20', DATE '2026-01-01',
  'Phase I baseline for every lab line: four whole weeks, Monday 24 Aug to Sunday 20 Sep, before the first line event (decision 1)',
  'spec 219 orchestrator', TIMESTAMPTZ '2026-09-27 12:00:00+00');

GRANT SELECT, INSERT ON ops_tower.chart_baseline TO voc_metrics_writer;
GRANT USAGE ON SEQUENCE ops_tower.chart_baseline_baseline_id_seq TO voc_metrics_writer;
GRANT SELECT ON ops_tower.chart_baseline TO voc_orchestrator;

CREATE TABLE ops_tower.hub_vpp_gap (
    hub_id      BIGINT      NOT NULL,
    event_no    INT         NOT NULL CHECK (event_no >= 1),  -- per hub, in order; the open gap takes the next number
    event_day   DATE,                                        -- IST day of the painful order; NULL = the open gap after the last one
    gap_orders  INT         NOT NULL CHECK (gap_orders >= 0), -- completed orders between the previous painful prick and this one, both excluded
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (hub_id, event_no)
);
COMMENT ON TABLE ops_tower.hub_vpp_gap IS
  'Per-hub VPP g-chart input (spec 219, decision 2): completed orders between painful pricks. Replaced nightly by ops_tower_hub_sync.';
GRANT SELECT, INSERT, DELETE ON ops_tower.hub_vpp_gap TO voc_metrics_writer;
GRANT SELECT ON ops_tower.hub_vpp_gap TO voc_orchestrator;

INSERT INTO ops_tower.code (code, place, place_name, alias, description, sort_order) VALUES
 (1660, 16, 'chart status', 'Too rare to chart',
  'Fewer painful pricks in the baseline window than a g-chart needs: counts only, no verdict (decision 2)', 60),
 (1670, 16, 'chart status', 'Provisional',
  'A period that is not complete yet: shown, never judged (decision 4)', 70);

INSERT INTO migrations.applied(name) VALUES ('239_ops_tower_frozen_baselines') ON CONFLICT DO NOTHING;

COMMIT;
