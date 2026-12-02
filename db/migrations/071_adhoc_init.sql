-- 071_adhoc_init.sql
-- 2026-05-14  M15 — adhoc_voc (paste-and-extract manual VOC capture)
--
-- Purpose
-- -------
-- Establishes the `adhoc` schema for the workbench "Add Manual VOC" surface
-- per M15 Stage-1 spec (docs/plans/m15-adhoc-voc-stage1.md) and Stage-2
-- stress-test (.stress-test-temp/2026-05-14-1844-m15-adhoc-voc/).
--
-- Pattern: associate pastes raw email/WhatsApp/screenshot + request_id →
-- async multimodal Claude Sonnet 4.6 extractor → structured llm_* fields →
-- associate optionally overrides via override_* cols → complaint_effective
-- VIEW resolves COALESCE(override, llm) for M16 + workbench reads.
--
-- Mirrors:
--   - M11 W1 TelephonyProvider.call_summary (LLM-extracted descriptive-output pattern)
--   - M4 specialist_360.identity_history (append-only history pattern)
--   - M14 social.post (column-level UPDATE grant for orchestrator;
--     single-writer for ingest columns)
--
-- Spec:         docs/plans/m15-adhoc-voc-stage1.md
-- Probe:        docs/audits/2026-05-14-m15-adhoc-pattern-probe.md
-- Stress-test:  .stress-test-temp/2026-05-14-1844-m15-adhoc-voc/
-- Tenets:       probe-real-data + parallelize-by-default + llm-cost-engineering
--
-- Tables created
-- --------------
--   adhoc.complaint           — one row per manual VOC paste (raw + LLM +
--                               override + lifecycle); GENERATED cols use
--                               only IMMUTABLE expressions (F1 lesson).
--   adhoc.extractor_log       — one row per LLM extractor invocation;
--                               cost audit + circuit breaker support.
--   adhoc.complaint_history   — append-only edit audit (overrides +
--                               re-extracts); INSERT-only enforced via GRANT.
--   adhoc.complaint_effective — VIEW resolving override_* over llm_*;
--                               exposes is_classified + has_override flags.
--
-- Single-writer canon (invariant #1):
--   - voc_adhoc is the canonical writer of all 3 tables (column-level
--     INSERT/UPDATE on complaint; INSERT-only on history; INSERT/UPDATE
--     on extractor_log).
--   - voc_orchestrator gets SELECT on all 3 + the view, PLUS column-level
--     UPDATE on complaint.{override_category, override_subcategory,
--     override_sentiment, override_summary, status, resolution_date,
--     corrective_action, ticket_id, specialist_id, edited_by, edited_at}
--     to support PATCH /v1/adhoc/complaint/{id} mutation path.
--   - No other role gets any privilege on these tables.
--
-- Rollback: 071_adhoc_init.down.sql

BEGIN;

-- ===========================================================================
-- 1. Role
-- ===========================================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_adhoc') THEN
    CREATE ROLE voc_adhoc WITH LOGIN PASSWORD '${VOC_PG_ADHOC_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- 2. Schema
-- ===========================================================================
CREATE SCHEMA IF NOT EXISTS adhoc AUTHORIZATION voc_adhoc;

-- voc_adhoc needs REFERENCES on FK parents to create constraints.
GRANT REFERENCES ON customer_360.customer       TO voc_adhoc;
GRANT REFERENCES ON specialist_360.identity         TO voc_adhoc;
GRANT USAGE      ON SCHEMA customer_360         TO voc_adhoc;
GRANT USAGE      ON SCHEMA specialist_360           TO voc_adhoc;

-- ===========================================================================
-- 3. Tables
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- complaint — one row per "Add Manual VOC" submission. Raw + JOIN-derived +
-- LLM-extracted + override + lifecycle + audit columns.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS adhoc.complaint (
    complaint_id            BIGSERIAL PRIMARY KEY,

    -- ── Raw input (associate-provided) ──
    request_id              TEXT NOT NULL,                                  -- validated at API write-time
    raw_content             TEXT CHECK (raw_content IS NULL OR length(raw_content) <= 20000),
    raw_image_urls          TEXT[],
    raw_content_len         INT GENERATED ALWAYS AS (COALESCE(length(raw_content), 0)) STORED,
    raw_content_pii_flag    BOOLEAN,                                         -- R8 LLM-detected; reveal-gated downstream

    -- E1+E6+at-least-one input
    CONSTRAINT at_least_one_input CHECK (
        (raw_content IS NOT NULL AND length(trim(raw_content)) > 0)
        OR (
            raw_image_urls IS NOT NULL
            AND cardinality(raw_image_urls) > 0
            AND NOT ('' = ANY(raw_image_urls))
        )
    ),

    -- ── request_id JOIN fan-out (derived at write-time) ──
    customer_id             BIGINT NOT NULL
                                REFERENCES customer_360.customer(customer_id) ON DELETE RESTRICT,
    specialist_id               BIGINT
                                REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,
    hub_id                  BIGINT,                                          -- logical FK to hub_org.hub; no PG FK (read-path)
    order_date              DATE,
    test_count              INT,

    -- ── LLM-extracted (NULL until extractor runs; R1 async-by-default) ──
    -- Mirrors TelephonyProvider.call_summary shape (M11 W1).
    llm_summary             TEXT,
    llm_category            TEXT,
    llm_subcategory         TEXT,
    llm_sentiment           TEXT
                                CHECK (llm_sentiment IS NULL OR llm_sentiment IN (
                                    'positive','neutral','mixed','negative','distressed'
                                )),
    llm_fatal_flag          BOOLEAN,
    llm_error_flag          BOOLEAN,
    llm_source_inference    TEXT
                                CHECK (llm_source_inference IS NULL OR llm_source_inference IN (
                                    'email','whatsapp','chat','phone_off_record',
                                    'verbal_walkin','internal_observation','other'
                                )),
    llm_channel_inference   TEXT
                                CHECK (llm_channel_inference IS NULL OR llm_channel_inference IN (
                                    'D2C','B2C','Partner','ServiceHub','Amazon','Other'
                                )),
    llm_next_action_hint    TEXT
                                CHECK (llm_next_action_hint IS NULL OR llm_next_action_hint IN (
                                    'no_action','capa_trigger','callback','escalate','wrong_person','request_more_info'
                                )),
    llm_confidence          NUMERIC(3,2)
                                CHECK (llm_confidence IS NULL OR llm_confidence BETWEEN 0.0 AND 1.0),
    llm_provider            TEXT,
    llm_model               TEXT,
    llm_tokens_in           INT,
    llm_tokens_out          INT,
    llm_cached_tokens_in    INT,
    llm_cost_usd            NUMERIC(10,6),
    llm_extracted_at        TIMESTAMPTZ,                                     -- NULL = pending_extraction

    -- ── Associate overrides (PATCH endpoint sets these; supersede llm_*) ──
    override_category       TEXT,
    override_subcategory    TEXT,
    override_sentiment      TEXT
                                CHECK (override_sentiment IS NULL OR override_sentiment IN (
                                    'positive','neutral','mixed','negative','distressed'
                                )),
    override_summary        TEXT,

    -- ── Lifecycle ──
    status                  TEXT NOT NULL DEFAULT 'open'
                                CHECK (status IN ('open','in_progress','resolved','closed','duplicate')),
    resolution_date         DATE,
    corrective_action       TEXT,
    ticket_id               TEXT,                                            -- FD ticket if escalated

    -- ── Audit ──
    entered_by              TEXT NOT NULL,
    entered_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    edited_by               TEXT,
    edited_at               TIMESTAMPTZ,

    -- v1.1+ attachment metadata
    raw_payload             JSONB
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_request
    ON adhoc.complaint (request_id);

CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_customer
    ON adhoc.complaint (customer_id, entered_at DESC);

CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_specialist
    ON adhoc.complaint (specialist_id, entered_at DESC)
    WHERE specialist_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_status
    ON adhoc.complaint (status, entered_at DESC)
    WHERE status IN ('open','in_progress');

CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_entered
    ON adhoc.complaint (entered_at DESC);

-- Workbench: rows where extractor hasn't run yet OR failed
CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_needs_extract
    ON adhoc.complaint (entered_at DESC)
    WHERE llm_extracted_at IS NULL;

-- Workbench by-source: LLM-inferred kind of paste
CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_llm_source
    ON adhoc.complaint (llm_source_inference, entered_at DESC)
    WHERE llm_source_inference IS NOT NULL;

-- M16 aggregator: rows ready for central pickup
CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_m16_ready
    ON adhoc.complaint (entered_at DESC)
    WHERE llm_extracted_at IS NOT NULL AND customer_id IS NOT NULL;

-- R10 duplicate-1h heuristic lookup
CREATE INDEX IF NOT EXISTS idx_adhoc_complaint_req_recent
    ON adhoc.complaint (request_id, entered_at DESC);

COMMENT ON TABLE adhoc.complaint IS
    'Manual-VOC paste-and-extract rows. Raw content + request_id input by associate; '
    'JOIN-derived customer/FieldSpecialist/hub/order_date; LLM-extracted classification (async); '
    'associate overrides via override_* cols. See docs/plans/m15-adhoc-voc-stage1.md.';

COMMENT ON COLUMN adhoc.complaint.llm_extracted_at IS
    'NULL = status=pending_extraction (LLM call in flight / failed / over budget). '
    'Workbench surfaces this via /v1/adhoc/complaint/needs-extract.';

COMMENT ON COLUMN adhoc.complaint.raw_content_pii_flag IS
    'R8 LLM-detected: TRUE if raw_content contains customer phone/address/full-name. '
    'Reveal-gated visibility downstream (M18 audit hook).';

-- ---------------------------------------------------------------------------
-- extractor_log — one row per LLM extractor invocation (success or failure).
-- Supports R3 cost circuit breaker, G4 daily-budget G-guard, and weekly
-- override-rate audit. Mirrors social.fetch_log shape.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS adhoc.extractor_log (
    log_id              BIGSERIAL PRIMARY KEY,
    complaint_id        BIGINT NOT NULL
                            REFERENCES adhoc.complaint(complaint_id) ON DELETE CASCADE,
    mode                TEXT NOT NULL
                            CHECK (mode IN ('initial','re_extract')),
    status              TEXT NOT NULL
                            CHECK (status IN (
                                'ok',
                                'anthropic_5xx',
                                'anthropic_429',
                                'anthropic_auth',
                                'budget_exceeded',
                                'unparseable_response',
                                'image_url_unreachable',
                                'image_url_rejected'
                            )),
    llm_provider        TEXT NOT NULL,
    llm_model           TEXT NOT NULL,
    tokens_in           INT,
    tokens_out          INT,
    cached_tokens_in    INT,
    cost_usd            NUMERIC(10,6),
    took_ms             INT,
    error_detail        TEXT,
    invoked_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_adhoc_extractor_log_complaint
    ON adhoc.extractor_log (complaint_id, invoked_at DESC);

CREATE INDEX IF NOT EXISTS idx_adhoc_extractor_log_status_time
    ON adhoc.extractor_log (status, invoked_at DESC)
    WHERE status != 'ok';

CREATE INDEX IF NOT EXISTS idx_adhoc_extractor_log_invoked_at
    ON adhoc.extractor_log (invoked_at DESC);

COMMENT ON TABLE adhoc.extractor_log IS
    'Per-LLM-call audit. Required for G4 daily budget check + weekly extractor-'
    'quality audit. Cost cap via M15_LLM_MAX_BUDGET_USD_PER_DAY env.';

-- ---------------------------------------------------------------------------
-- complaint_history — append-only edit audit. Same pattern as
-- M4 specialist_360.identity_history.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS adhoc.complaint_history (
    history_id              BIGSERIAL PRIMARY KEY,
    complaint_id            BIGINT NOT NULL
                                REFERENCES adhoc.complaint(complaint_id) ON DELETE CASCADE,
    edited_by               TEXT NOT NULL,
    edited_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    old_values              JSONB NOT NULL,                                  -- only changed cols
    new_values              JSONB NOT NULL,                                  -- same shape, new vals
    edit_reason             TEXT
                                CHECK (edit_reason IS NULL OR edit_reason IN (
                                    'patch_override','re_extract','status_change','associate_correction'
                                ))
);

CREATE INDEX IF NOT EXISTS idx_adhoc_history_complaint
    ON adhoc.complaint_history (complaint_id, edited_at DESC);

COMMENT ON TABLE adhoc.complaint_history IS
    'Append-only edit audit. INSERT-only enforced via GRANT (no UPDATE/DELETE). '
    'Captures override edits + re-extract re-classifications.';

-- ---------------------------------------------------------------------------
-- complaint_effective VIEW — resolves override_* precedence over llm_*.
-- M16 aggregator + workbench reads use this view, not the base table.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE VIEW adhoc.complaint_effective AS
SELECT
    c.complaint_id,
    c.request_id,
    c.customer_id,
    c.specialist_id,
    c.hub_id,
    c.order_date,
    COALESCE(c.override_summary, c.llm_summary)         AS effective_summary,
    COALESCE(c.override_category, c.llm_category)       AS effective_category,
    COALESCE(c.override_subcategory, c.llm_subcategory) AS effective_subcategory,
    COALESCE(c.override_sentiment, c.llm_sentiment)     AS effective_sentiment,
    c.llm_source_inference,
    c.llm_channel_inference,
    c.llm_next_action_hint,
    c.llm_fatal_flag,
    c.llm_error_flag,
    c.raw_content_pii_flag,
    c.status,
    c.resolution_date,
    c.corrective_action,
    c.ticket_id,
    c.entered_by,
    c.entered_at,
    c.llm_extracted_at,
    -- override-rate signal (extractor-quality monitor)
    (c.override_category IS NOT NULL
        OR c.override_subcategory IS NOT NULL
        OR c.override_sentiment IS NOT NULL
        OR c.override_summary IS NOT NULL) AS has_override,
    -- R7 is_classified — M16 aggregator filters on this
    (COALESCE(c.override_category, c.llm_category) IS NOT NULL) AS is_classified
FROM adhoc.complaint c;

COMMENT ON VIEW adhoc.complaint_effective IS
    'Resolves COALESCE(override_*, llm_*). M16 voc_complaints aggregator filters '
    'WHERE is_classified=TRUE. Workbench triage surfaces is_classified=FALSE as '
    '"needs attention". has_override drives extractor-quality monitor.';

-- ===========================================================================
-- 4. Ownership
-- ===========================================================================
ALTER TABLE adhoc.complaint         OWNER TO voc_adhoc;
ALTER TABLE adhoc.extractor_log     OWNER TO voc_adhoc;
ALTER TABLE adhoc.complaint_history OWNER TO voc_adhoc;
ALTER SEQUENCE adhoc.complaint_complaint_id_seq   OWNER TO voc_adhoc;
ALTER SEQUENCE adhoc.extractor_log_log_id_seq     OWNER TO voc_adhoc;
ALTER SEQUENCE adhoc.complaint_history_history_id_seq OWNER TO voc_adhoc;
ALTER VIEW adhoc.complaint_effective OWNER TO voc_adhoc;

-- ===========================================================================
-- 5. GRANTs — single-writer canon
--    Writer: voc_adhoc (all 3 tables)
--    Reader: voc_orchestrator (workbench + case-page consumer) + column-level
--            UPDATE on complaint.{override_*, status, lifecycle} for PATCH path
-- ===========================================================================

-- Writer (own schema)
GRANT USAGE ON SCHEMA adhoc TO voc_adhoc;
GRANT SELECT, INSERT, UPDATE ON adhoc.complaint        TO voc_adhoc;
GRANT SELECT, INSERT, UPDATE ON adhoc.extractor_log    TO voc_adhoc;
GRANT SELECT, INSERT          ON adhoc.complaint_history TO voc_adhoc;
-- INSERT-only on history — no UPDATE/DELETE/TRUNCATE granted = append-only.
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA adhoc TO voc_adhoc;
ALTER DEFAULT PRIVILEGES IN SCHEMA adhoc
    GRANT SELECT, INSERT, UPDATE ON TABLES    TO voc_adhoc;
ALTER DEFAULT PRIVILEGES IN SCHEMA adhoc
    GRANT ALL ON SEQUENCES TO voc_adhoc;

-- Reader: voc_orchestrator
GRANT USAGE ON SCHEMA adhoc TO voc_orchestrator;
GRANT SELECT ON adhoc.complaint, adhoc.extractor_log, adhoc.complaint_history,
                adhoc.complaint_effective TO voc_orchestrator;
-- Column-level UPDATE for PATCH /v1/adhoc/complaint/{id} mutation path.
-- Single-writer canon for ingest cols (raw_*, llm_*, customer_id, request_id,
-- entered_*) preserved — orchestrator can only mutate associate-controlled
-- fields: override_*, status, lifecycle, specialist_id (correction), edited_*.
GRANT UPDATE (
    override_category,
    override_subcategory,
    override_sentiment,
    override_summary,
    status,
    resolution_date,
    corrective_action,
    ticket_id,
    specialist_id,
    edited_by,
    edited_at
) ON adhoc.complaint TO voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_adhoc IN SCHEMA adhoc
    GRANT SELECT ON TABLES TO voc_orchestrator;

-- ===========================================================================
-- 6. Lock down PUBLIC
-- ===========================================================================
REVOKE ALL ON SCHEMA adhoc               FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA adhoc FROM PUBLIC;

-- ===========================================================================
-- 7. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('071_adhoc_init')
    ON CONFLICT DO NOTHING;

COMMIT;
