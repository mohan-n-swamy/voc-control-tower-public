-- 113_oms_logs_raw.sql
-- 2026-05-18 — OMS LOGS raw audit-trail mirror for §7 Order timeline.
--
-- Source of truth: STAGING.PROD_ORDER_DB.LOGS (Snowflake) — 33 columns, 1:1 mirror.
-- Filled by tools/data-backfills/2026-05-18-oms-logs-full-pull.py (one-shot)
-- for the 22K request_ids in nps.callback_queue (NPS-flagged complaints).
--
-- Each row = one OMS audit-log event. Narrative LOG_TEXT entries (e.g.
-- "Anshul Bawa reports sent to Customer(Email)") + structured KEY_NAME
-- FROM/TO diffs (e.g. "Task status 4 → 3") both live here.
--
-- ⚠ PII: LOG_TEXT contains customer names and signed report URLs. The §7
-- renderer MUST mask names + scrub URLs before display. The raw table is
-- INTERNAL-only — grant SELECT to voc_orchestrator (case-page API) which
-- runs auth_gate.mask_pii_for_tier before returning to clients.

BEGIN;

CREATE SCHEMA IF NOT EXISTS oms_logs_raw;
GRANT USAGE ON SCHEMA oms_logs_raw TO voc_orchestrator;
GRANT USAGE ON SCHEMA oms_logs_raw TO voc_aggregator;

CREATE TABLE IF NOT EXISTS oms_logs_raw.log (
  id                          BIGINT PRIMARY KEY,                -- SF LOGS.ID
  city                        TEXT,
  created_on                  TIMESTAMPTZ NOT NULL,
  created_by                  BIGINT,                            -- internal user_id
  type                        SMALLINT,
  change_type                 TEXT,                              -- 'update','insert',...
  key_name                    TEXT,                              -- 'Task status','Customer Address',...
  from_value                  TEXT,                              -- SF "FROM"
  to_value                    TEXT,                              -- SF "TO"
  log_text                    TEXT,                              -- the narrative — primary content for many rows
  request_id                  BIGINT,                            -- ⚠ numeric, no city prefix
  customer_id                 BIGINT,
  address_id                  BIGINT,
  order_id                    BIGINT,
  deleted_by                  BIGINT,
  deleted_on                  TIMESTAMPTZ,
  local_partner_id            BIGINT,
  master_test_id              BIGINT,
  master_package_id           BIGINT,
  master_test_price_id        BIGINT,
  bulk_order_detail_id        BIGINT,
  camp_id                     BIGINT,
  accession_id                BIGINT,
  partner_id                  BIGINT,
  direct_charge_id            BIGINT,
  old_id                      BIGINT,
  old_request_id              BIGINT,
  old_order_id                BIGINT,
  old_bulk_order_detail_id    BIGINT,
  old_camp_id                 BIGINT,
  old_accession_id            BIGINT,
  old_direct_charge_id        BIGINT,
  insert_timestamp            TIMESTAMPTZ,
  -- Provenance:
  ingested_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Hot lookup for §7 panel: render audit log for one request_id chronologically.
CREATE INDEX IF NOT EXISTS idx_oms_logs_raw_log_request_id_created_on
  ON oms_logs_raw.log (request_id, created_on DESC);

-- For cross-request lookups by actor / change_type / key_name.
CREATE INDEX IF NOT EXISTS idx_oms_logs_raw_log_created_by
  ON oms_logs_raw.log (created_by) WHERE created_by IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_oms_logs_raw_log_key_name
  ON oms_logs_raw.log (key_name) WHERE key_name IS NOT NULL;

-- For UCID joins (transcript_backlink worker): UCIDs sit in LOG_TEXT after
-- "CallAgent UCID:". Partial index on call-attempt rows.
CREATE INDEX IF NOT EXISTS idx_oms_logs_raw_log_log_text_ucid
  ON oms_logs_raw.log (log_text text_pattern_ops)
  WHERE log_text ILIKE '%UCID%';

-- Read access for the case-page API. voc_orchestrator is the read role for
-- voc-complaints-api /full panel composer. voc_aggregator gets it too so
-- backfill / sync workers can JOIN.
GRANT SELECT ON oms_logs_raw.log TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE ON oms_logs_raw.log TO voc_aggregator;

-- Stats so the planner sees realistic cardinality after the one-shot pull.
ALTER TABLE oms_logs_raw.log SET (autovacuum_analyze_scale_factor = 0.01);

INSERT INTO migrations.applied (name, applied_at)
VALUES ('113_oms_logs_raw', NOW())
ON CONFLICT (name) DO NOTHING;

COMMIT;
