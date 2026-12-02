-- (1) Entity 35: the two NEW columns (S1 migration, declared here)
ALTER TABLE rbac.access_log
  ADD COLUMN purpose          TEXT CHECK (purpose IN ('capacity review','grievance','audit')),
  ADD COLUMN subject_specialist_id BIGINT;
CREATE INDEX idx_access_log_purpose_at    ON rbac.access_log (purpose, accessed_at DESC) WHERE purpose IS NOT NULL;
CREATE INDEX idx_access_log_subject_at    ON rbac.access_log (subject_specialist_id, accessed_at DESC) WHERE subject_specialist_id IS NOT NULL;
-- NEVER a filter or count on notes (ENTITY-MODEL:967-969).

-- (2) Entity 33 export_log — system-written on every download; a denial is logged, not silent
CREATE TABLE specialist_wbr.export_log (
  export_id     BIGSERIAL PRIMARY KEY,
  report_id     TEXT NOT NULL,           -- entity 32 id or route name (e.g. 'exit-evidence', 'joiner-list')
  actor_email   TEXT NOT NULL,
  resolved_tier TEXT NOT NULL,
  format        TEXT NOT NULL CHECK (format IN ('csv','png')),
  filters       JSONB NOT NULL DEFAULT '{}'::jsonb,
  period        TEXT,
  row_count     INT,
  pii_included  BOOLEAN NOT NULL DEFAULT FALSE,
  purpose       TEXT,                    -- nullable until purpose is captured at download (R37); the SUMMARY counts "all with a purpose" as purpose IS NOT NULL
  requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_at  TIMESTAMPTZ,
  state_code    INT NOT NULL DEFAULT 3310,
  CONSTRAINT export_state_chk CHECK (state_code BETWEEN 3310 AND 3370)
);

-- (3) Entity 31 build_run — reuses the penalty.ingest_run / customer_360.sync_run pattern
CREATE TABLE specialist_wbr.build_run (
  run_id                BIGSERIAL PRIMARY KEY,
  started_at            TIMESTAMPTZ NOT NULL,
  ended_at              TIMESTAMPTZ,
  mode                  TEXT NOT NULL CHECK (mode IN ('nightly','backfill','repair')),
  window_start          DATE NOT NULL,
  window_end            DATE NOT NULL,
  partition_month       DATE,            -- NULL = multi-partition run
  rows_read             INT, rows_upserted INT, rows_skipped INT, rows_unresolved INT,
  status                TEXT NOT NULL,   -- 'running' | 'succeeded' | 'partial' | 'failed' | 'unrun'   ← a timeout is UNRUN, never a pass
  error                 TEXT,
  exit_code             INT,
  reconciliation_result JSONB,           -- fixed known week, live vs bucketed; divergence FAILS the nightly DQ run
  state_code            INT NOT NULL DEFAULT 3110,
  CONSTRAINT buildrun_state_chk CHECK (state_code BETWEEN 3110 AND 3170)
);

-- (4) Access-review mark (GOV-4 / J12 §2) — append-only E5; a re-mark supersedes, never overwrites
CREATE TABLE specialist_wbr.access_review (
  review_id    BIGSERIAL PRIMARY KEY,
  access_id    BIGINT NOT NULL REFERENCES rbac.access_log(access_id),
  mark         TEXT NOT NULL CHECK (mark IN ('legitimate','needs a conversation','breach')),
  note         TEXT,
  reviewer     TEXT NOT NULL,            -- email; the D.4 reviewer or Mohan
  reviewed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  supersedes_id BIGINT REFERENCES specialist_wbr.access_review(review_id)
);

-- (5) Rebuild request (GAP-8, RCN-5 in-product half)
CREATE TABLE specialist_wbr.rebuild_request (
  request_id     BIGSERIAL PRIMARY KEY,
  partition_month DATE NOT NULL,
  affected_periods TEXT[] NOT NULL DEFAULT '{}',   -- periods a known correction touches but the nightly build has not recomputed
  reason         TEXT NOT NULL,
  requested_by   TEXT NOT NULL,           -- data-quality owner only (route-enforced)
  requested_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  completed_run_id BIGINT REFERENCES specialist_wbr.build_run(run_id)
);

-- (6) Entity 15 scope grants: extend action_scope's v1 CHECK to the J12 vocabulary
ALTER TABLE rbac.action_scope
  DROP CONSTRAINT action_scope_scope_type_check,
  ADD CONSTRAINT action_scope_scope_type_check CHECK (scope_type IN
    ('capa_owner','hub_manager','category_owner','channel_owner',   -- v1, unchanged
     'national','city','hubs'));                                    -- J12: National · city · hubs
-- scope_value: 'national' | city code from people.hierarchy_v / hub_org.city | hub id list (JSON array text for 'hubs')

CREATE OR REPLACE VIEW specialist_wbr.order_fact_part AS
SELECT date_trunc('month', e_date)::date AS partition_month, state_code, request_id
  FROM specialist_wbr.order_fact;   -- created here; order_fact itself belongs to the fact-build slice (R7)


-- [added by W1 assembly: source carries no self-registration; repo contract CLAUDE.md:370-375 requires it]

-- [W1 patch P1: ledger self-registration moved to end of file (repo contract CLAUDE.md:370-375)]
INSERT INTO migrations.applied(name) VALUES ('202_v2_gov_governance') ON CONFLICT DO NOTHING;
