CREATE SCHEMA IF NOT EXISTS specialist_wbr;

CREATE TABLE IF NOT EXISTS specialist_wbr.outcome_event (
  outcome_id          BIGSERIAL PRIMARY KEY,
  specialist_id           BIGINT NOT NULL,
  outcome             TEXT NOT NULL
                        CHECK (outcome IN ('retained','reassigned','review_closed')),
  review_date         DATE,                         -- REQUIRED when outcome='retained'
  reassign_segments   TEXT[] NOT NULL DEFAULT '{}',  -- subset of {pediatric,geriatric,difficult_vein}; required non-empty when outcome='reassigned'
  reason              TEXT NOT NULL,                 -- blank → INSERT rejected (SCENARIO-MATRIX:546)
  decided_by          TEXT NOT NULL,                -- actor email
  decided_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
  access_id           BIGINT NOT NULL,               -- rbac.access_log.access_id of the open that produced this write
  supersedes_id       BIGINT REFERENCES specialist_wbr.outcome_event(outcome_id),
  superseded_by_id    BIGINT REFERENCES specialist_wbr.outcome_event(outcome_id),
  void_reason         TEXT,                         -- set only on the superseding row
  state_code          INT NOT NULL DEFAULT 3920
                        CHECK (state_code BETWEEN 3910 AND 3970),
  CONSTRAINT outcome_retained_needs_date
    CHECK (outcome <> 'retained' OR review_date IS NOT NULL),
  CONSTRAINT outcome_reassigned_needs_segments
    CHECK (outcome <> 'reassigned' OR cardinality(reassign_segments) > 0)
);

CREATE INDEX IF NOT EXISTS idx_outcome_event_specialist_at
  ON specialist_wbr.outcome_event (specialist_id, decided_at DESC);
CREATE INDEX IF NOT EXISTS idx_outcome_event_state
  ON specialist_wbr.outcome_event (state_code) WHERE state_code IN (3920, 3930, 3960);

-- Self-register (ops/migrate.sh reads migrations.applied; every mig must INSERT)

-- [W1 patch P1: ledger self-registration moved to end of file (repo contract CLAUDE.md:370-375)]
INSERT INTO migrations.applied(name) VALUES ('204_v2_exit_outcome_event')
  ON CONFLICT DO NOTHING;
