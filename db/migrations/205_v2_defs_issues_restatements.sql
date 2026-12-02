-- Entity 28's issue attribute ONLY (SCREEN-LIST :445). The definition itself is code.
-- Event-sourced, append-only (E5): current state = the latest event per issue_id.
CREATE TABLE specialist_wbr.metric_issue (
  issue_id      BIGSERIAL PRIMARY KEY,
  metric_id     TEXT NOT NULL,            -- must resolve in the registry at write time (route check)
  kind          TEXT NOT NULL CHECK (kind IN ('open','close')),
  description   TEXT NOT NULL,            -- the issue text; carried on every event verbatim
  actor_email   TEXT NOT NULL,
  guard_state_at_event TEXT,              -- captured at close: 'green' required; NULL on open
  occurred_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  supersedes_id BIGINT REFERENCES specialist_wbr.metric_issue(issue_id)  -- close references its open
);
CREATE INDEX idx_metric_issue_metric ON specialist_wbr.metric_issue (metric_id, occurred_at DESC);

CREATE TABLE specialist_wbr.restatement (
  restatement_id BIGSERIAL PRIMARY KEY,
  restated_on    DATE NOT NULL,           -- >= 2026-01-01 (R5)
  rule_ref       TEXT NOT NULL,
  per_tab        JSONB NOT NULL,          -- {"S1 VPP/1000": {"before": 5.4, "after": 5.2}, ...}
  announced_by   TEXT NOT NULL,           -- the W2 publish run id / actor
  announced_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- No UPDATE grant on either table for the app role; the publish runner alone writes restatement.

CREATE VIEW specialist_wbr.metric_issue_current AS
SELECT DISTINCT ON (issue_id) issue_id, metric_id, kind, description, actor_email, occurred_at
  FROM specialist_wbr.metric_issue
 ORDER BY issue_id, occurred_at DESC;          -- latest event wins
-- "open" = latest kind = 'open'; used by GET /v1/definitions (issue_count_open) and the C4b list


-- [added by W1 assembly: source carries no self-registration; repo contract CLAUDE.md:370-375 requires it]

-- [W1 patch P1: ledger self-registration moved to end of file (repo contract CLAUDE.md:370-375)]
INSERT INTO migrations.applied(name) VALUES ('205_v2_defs_issues_restatements') ON CONFLICT DO NOTHING;
