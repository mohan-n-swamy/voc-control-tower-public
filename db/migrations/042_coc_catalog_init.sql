-- 042_coc_catalog_init.sql
-- 2026-05-13  M1 (Module Rebuild Canon) — coc_catalog initial schema
--
-- Purpose
-- -------
-- Canonical CoC (Code of Conduct) violation catalog + penalty rules as
-- single-source-of-truth API. Replaces ad-hoc YAML reads scattered across
-- voc_orchestrator + voc_llm_extract + case_summary_api with no version
-- pinning or audit trail.
--
-- Two contexts supported (Mohan 2026-05-13):
--   - at_home_specialist — Google Sheet 16qid2-… (95 rules across 4 domains:
--     grooming, collection_sop, behavioural, inventory_missing)
--   - occ_specialist — Google Doc 1fU5llnf… (62 rules across 4 domains:
--     grooming, collection_sop, behavioural, store_handling) + 19 inherited
--     inventory_missing rules from at_home (Q5 lock) = 81 total
--
-- Locked decisions (see docs/plans/coc_catalog-spec.md §10):
--   Q1: hybrid bootstrap — Sheet/Doc → DB v1 ingest one-shot, then DB
--       becomes authoritative; future changes via admin API approval workflow
--   Q2: schema allows context divergence + committee reconciliation
--       (vial-to-vial reclassified to Attitude in BOTH contexts as first
--       reconciliation)
--   Q3: version bump = committee-approved date; old penalty events anchor to
--       scheme-active-at-issuance (no retroactive re-evaluation)
--   Q4: specialist_type column added to M4 specialist_360.specialist (NOT in this migration)
--   Q5: ServiceHub inherits at-home inventory_missing 19 rules verbatim at v1 ingest
--
-- Stress-test artefact: .stress-test-temp/2026-05-13-0601-specialist-360/final.md
-- Spec: docs/plans/coc_catalog-spec.md
-- Canon: docs/plans/module-rebuild-canon-2026-05-13.md
--
-- Tables (8): violation_rule, tier, threshold, version_ledger,
-- unmatched_violation_queue, consumer_registry, publish_event_log,
-- contradiction_log
--
-- Role: voc_coc_catalog (writer); SELECT granted to existing service roles.
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Role
-- ===========================================================================

-- Pattern: ${VAR} placeholders rendered by envsubst in ops/migrate.sh
-- (cf. 008_roles_and_grants.sql).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_coc_catalog') THEN
    CREATE ROLE voc_coc_catalog WITH LOGIN PASSWORD '${VOC_PG_COC_CATALOG_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- Schema
-- ===========================================================================

CREATE SCHEMA IF NOT EXISTS coc_catalog AUTHORIZATION voc_coc_catalog;

-- ===========================================================================
-- 1. violation_rule — the core catalog
-- ===========================================================================

CREATE TABLE coc_catalog.violation_rule (
  rule_id                  TEXT PRIMARY KEY,
  context                  TEXT NOT NULL CHECK (context IN ('at_home_specialist','occ_specialist')),
  version                  TEXT NOT NULL,
  version_effective_from   TIMESTAMPTZ NOT NULL,
  version_effective_to     TIMESTAMPTZ,
  source_url               TEXT,
  source_type              TEXT CHECK (source_type IN ('google_sheet','google_doc','yaml','db_admin','inherited')),
  domain                   TEXT NOT NULL CHECK (domain IN ('grooming','collection_sop','behavioural','inventory_missing','store_handling')),
  sn                       INT,
  label                    TEXT NOT NULL,
  label_normalized         TEXT NOT NULL,
  type_of_issue            TEXT NOT NULL CHECK (type_of_issue IN ('Integrity','Attitude','Fatal','Non-Fatal')),
  penalty_rs               INT,
  penalty_points           INT,
  default_action           TEXT CHECK (default_action IS NULL OR default_action IN ('BIP','PIP','Termination')),
  iap_tag                  TEXT CHECK (iap_tag IS NULL OR iap_tag IN ('Integrity','Attitude','Performance')),
  observation_period_days  INT,
  evidence_required        TEXT[],
  escalation_path          TEXT,
  superseded_by            TEXT REFERENCES coc_catalog.violation_rule(rule_id),
  notes                    TEXT,
  created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT uq_violation_context_version_label UNIQUE (context, version, label_normalized),
  CONSTRAINT uq_violation_context_version_sn UNIQUE (context, version, domain, sn),
  CONSTRAINT chk_integrity_no_penalty CHECK (
    type_of_issue <> 'Integrity' OR (penalty_rs IS NULL AND penalty_points IS NULL)
  )
);

CREATE INDEX idx_violation_rule_active
  ON coc_catalog.violation_rule (context, version_effective_to)
  WHERE version_effective_to IS NULL;

CREATE INDEX idx_violation_rule_lookup
  ON coc_catalog.violation_rule (context, domain, label_normalized);

CREATE INDEX idx_violation_rule_label_trgm
  ON coc_catalog.violation_rule USING gin (label_normalized gin_trgm_ops);

-- ===========================================================================
-- 2. tier — penalty tier catalog per context+version
-- ===========================================================================

CREATE TABLE coc_catalog.tier (
  context                  TEXT NOT NULL CHECK (context IN ('at_home_specialist','occ_specialist')),
  version                  TEXT NOT NULL,
  tier                     TEXT NOT NULL CHECK (tier IN ('Integrity','Attitude','Fatal','Non-Fatal')),
  default_penalty_rs       INT,
  default_penalty_points   INT,
  default_action           TEXT,
  PRIMARY KEY (context, version, tier)
);

-- ===========================================================================
-- 3. threshold — cumulative thresholds (PIP, termination triggers)
-- ===========================================================================

CREATE TABLE coc_catalog.threshold (
  context                  TEXT NOT NULL CHECK (context IN ('at_home_specialist','occ_specialist')),
  version                  TEXT NOT NULL,
  threshold_type           TEXT NOT NULL CHECK (threshold_type IN ('pip_issuance_points','termination_points','termination_rs')),
  value                    INT NOT NULL,
  PRIMARY KEY (context, version, threshold_type)
);

-- ===========================================================================
-- 4. version_ledger — version history with approval workflow (iter 2)
-- ===========================================================================

CREATE TABLE coc_catalog.version_ledger (
  context                  TEXT NOT NULL CHECK (context IN ('at_home_specialist','occ_specialist')),
  version                  TEXT NOT NULL,
  effective_from           TIMESTAMPTZ NOT NULL,
  effective_to             TIMESTAMPTZ,
  source_url               TEXT,
  draft_state              TEXT NOT NULL CHECK (draft_state IN ('draft','approved','published','superseded','retired')),
  approved_by              TEXT,
  approved_at              TIMESTAMPTZ,
  published_by             TEXT,
  published_at             TIMESTAMPTZ,
  committee_minutes_url    TEXT,
  loaded_by                TEXT,
  rule_count               INT,
  notes                    TEXT,
  PRIMARY KEY (context, version),
  CONSTRAINT chk_approved_requires_by CHECK (
    draft_state IN ('draft') OR approved_by IS NOT NULL
  ),
  CONSTRAINT chk_published_requires_by CHECK (
    draft_state NOT IN ('published','superseded','retired') OR (published_by IS NOT NULL AND published_at IS NOT NULL)
  )
);

CREATE INDEX idx_version_active
  ON coc_catalog.version_ledger (context, effective_to)
  WHERE effective_to IS NULL AND draft_state = 'published';

-- ===========================================================================
-- 5. unmatched_violation_queue — extractions that didn't match (iter 2 Q2)
-- ===========================================================================

CREATE TABLE coc_catalog.unmatched_violation_queue (
  queue_id                 BIGSERIAL PRIMARY KEY,
  context                  TEXT NOT NULL CHECK (context IN ('at_home_specialist','occ_specialist')),
  raw_label                TEXT NOT NULL,
  raw_label_normalized     TEXT NOT NULL,
  source_module            TEXT NOT NULL,
  source_ref               TEXT,
  occurrence_count         INT NOT NULL DEFAULT 1,
  first_seen_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_seen_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  status                   TEXT NOT NULL DEFAULT 'pending'
                                CHECK (status IN ('pending','add_to_catalog','not_a_violation','duplicate','escalated')),
  resolved_at              TIMESTAMPTZ,
  resolved_by              TEXT,
  proposed_rule_id         TEXT REFERENCES coc_catalog.violation_rule(rule_id),
  notes                    TEXT,
  UNIQUE (context, raw_label_normalized)
);

CREATE INDEX idx_unmatched_pending
  ON coc_catalog.unmatched_violation_queue (status, last_seen_at)
  WHERE status = 'pending';

-- ===========================================================================
-- 6. consumer_registry — publish-webhook fan-out targets (iter 2 Q1 drift)
-- ===========================================================================

CREATE TABLE coc_catalog.consumer_registry (
  consumer_name            TEXT PRIMARY KEY,
  webhook_url              TEXT,
  last_acknowledged_version TEXT,
  last_acknowledged_at     TIMESTAMPTZ,
  active                   BOOLEAN NOT NULL DEFAULT TRUE,
  notes                    TEXT
);

-- ===========================================================================
-- 7. publish_event_log — webhook delivery audit + replay (iter 2)
-- ===========================================================================

CREATE TABLE coc_catalog.publish_event_log (
  event_id                 BIGSERIAL PRIMARY KEY,
  context                  TEXT NOT NULL,
  version                  TEXT NOT NULL,
  consumer_name            TEXT NOT NULL,
  attempted_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  status                   TEXT NOT NULL CHECK (status IN ('queued','delivered','failed','retrying','dead')),
  http_status              INT,
  error_text               TEXT,
  attempt_number           INT NOT NULL DEFAULT 1,
  next_retry_at            TIMESTAMPTZ
);

CREATE INDEX idx_publish_event_pending
  ON coc_catalog.publish_event_log (status, next_retry_at)
  WHERE status IN ('queued','retrying');

-- ===========================================================================
-- 8. contradiction_log — cross-context same-violation different-treatment
-- ===========================================================================

CREATE TABLE coc_catalog.contradiction_log (
  contradiction_id         BIGSERIAL PRIMARY KEY,
  label_normalized         TEXT NOT NULL,
  rule_id_a                TEXT NOT NULL REFERENCES coc_catalog.violation_rule(rule_id),
  rule_id_b                TEXT NOT NULL REFERENCES coc_catalog.violation_rule(rule_id),
  diff_field               TEXT NOT NULL CHECK (diff_field IN ('type_of_issue','penalty_rs','penalty_points','default_action')),
  diff_a                   TEXT,
  diff_b                   TEXT,
  detected_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolution               TEXT CHECK (resolution IS NULL OR resolution IN ('expected','reconciled_a','reconciled_b','reconciled_new','pending')),
  resolution_at            TIMESTAMPTZ,
  resolution_by            TEXT,
  resolution_notes         TEXT,
  CONSTRAINT chk_distinct_rules CHECK (rule_id_a <> rule_id_b)
);

CREATE INDEX idx_contradiction_unresolved
  ON coc_catalog.contradiction_log (detected_at)
  WHERE resolution IS NULL OR resolution = 'pending';

-- ===========================================================================
-- GRANTs — single-writer rule (voc_coc_catalog) + reader fan-out
-- ===========================================================================

-- Writer: full control on all tables
GRANT USAGE ON SCHEMA coc_catalog TO voc_coc_catalog;
GRANT ALL ON ALL TABLES IN SCHEMA coc_catalog TO voc_coc_catalog;
GRANT ALL ON ALL SEQUENCES IN SCHEMA coc_catalog TO voc_coc_catalog;
ALTER DEFAULT PRIVILEGES IN SCHEMA coc_catalog GRANT ALL ON TABLES TO voc_coc_catalog;
ALTER DEFAULT PRIVILEGES IN SCHEMA coc_catalog GRANT ALL ON SEQUENCES TO voc_coc_catalog;

-- Readers: SELECT only — every other service role gets read access
-- (cross-module HTTP API is primary path, but read-only SELECT also allowed
--  per Hybrid read pattern locked in canon §3 invariant 7)
GRANT USAGE ON SCHEMA coc_catalog TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch;

GRANT SELECT ON ALL TABLES IN SCHEMA coc_catalog TO
  voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
  voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
  voc_cdr_import, voc_email_dispatch;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_coc_catalog IN SCHEMA coc_catalog
  GRANT SELECT ON TABLES TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch;

-- Lock out PUBLIC explicitly
REVOKE ALL ON SCHEMA coc_catalog FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA coc_catalog FROM PUBLIC;

-- ===========================================================================
-- pg_trgm extension for fuzzy label matching (idempotent)
-- ===========================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ===========================================================================
-- Seed: register known consumers (iter 2 Q1)
-- Webhook URLs left NULL — filled by admin API later.
-- ===========================================================================

INSERT INTO coc_catalog.consumer_registry (consumer_name, active, notes) VALUES
  ('voc_orchestrator',     TRUE, 'Workbench case-violation matcher + UI enums'),
  ('voc_llm_extract',      TRUE, 'LLM tool-schema enums (cache_control busts on publish)'),
  ('voc_case_summary',     TRUE, 'Case-synthesis LLM tool-schema enums'),
  ('voc_freshdesk_webhook',TRUE, 'Trigger-ticket violation pre-classifier'),
  ('voc_pattern_detect',   TRUE, 'Cohort pattern matcher referencing CoC categories')
ON CONFLICT (consumer_name) DO NOTHING;

-- ===========================================================================
-- Ledger record (per project convention — see 011/012/013 etc.)
-- ===========================================================================
INSERT INTO migrations.applied(name) VALUES ('042_coc_catalog_init') ON CONFLICT DO NOTHING;

COMMIT;
