-- 070_social_init.sql
-- 2026-05-14  M14 — social_media_ingest (Konnect Insights)
--
-- Purpose
-- -------
-- Establishes the `social` schema as the atomic ingest store for Konnect
-- Insights posts across ORG-monitored profiles (Play Store, App Store,
-- LinkedIn, Twitter, GMB-when-available). Per M14 Stage-1 spec
-- (docs/plans/m14-social-media-ingest-stage1.md) and Stage-2 stress-test
-- (.stress-test-temp/2026-05-14-1622-m14-social-media-ingest/).
--
-- v1 MATCH-TO-CUSTOMER LOCK (Mohan 2026-05-14):
--   Manual associate input via workbench UI is the v1 design. No
--   regex/LLM auto-extractor in v1. matched_request_id is set by
--   POST /v1/social/posts/{id}/link (X-Internal-Key authed).
--   Pattern proven by 2025+ VOC Google Sheet — associates already
--   enter Request ID for social-source rows today.
--
-- Spec:         docs/plans/m14-social-media-ingest-stage1.md
-- Probe:        docs/audits/2026-05-14-m14-konnect-api-probe.md
-- Stress-test:  .stress-test-temp/2026-05-14-1622-m14-social-media-ingest/
-- Tenets:       feedback_probe_real_data + feedback_parallelize_by_default
--
-- Tables created
-- --------------
--   social.post       — one row per Konnect MessageId; full payload
--                       preserved in JSONB; flag + own-LLM sentiment +
--                       manual-match columns.
--   social.fetch_log  — one row per fetch attempt per profile;
--                       distinguishes "fetched 0" from "never fetched".
--                       90-day retention via nightly cron.
--
-- Single-writer canon (invariant #1):
--   - voc_social_ingest is the canonical writer of both tables.
--   - voc_orchestrator gets SELECT only (workbench triage UI + case-page
--     social panel + POST /link endpoint).
--   - No other role gets any privilege on these tables.
--
-- Rollback: 070_social_init.down.sql

BEGIN;

-- ===========================================================================
-- 1. Role
-- ===========================================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_social_ingest') THEN
    CREATE ROLE voc_social_ingest WITH LOGIN PASSWORD '${VOC_PG_SOCIAL_INGEST_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- 2. Schema
-- ===========================================================================
CREATE SCHEMA IF NOT EXISTS social AUTHORIZATION voc_social_ingest;

-- voc_social_ingest needs REFERENCES on FK parents to create constraints.
GRANT REFERENCES ON customer_360.customer TO voc_social_ingest;
GRANT USAGE      ON SCHEMA customer_360   TO voc_social_ingest;

-- ===========================================================================
-- 3. Tables
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- post — one row per Konnect MessageId across all profiles. Atomic; full
-- payload preserved in raw_payload JSONB; is_voc_flag is a GENERATED STORED
-- column that gates workbench triage queue entry.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS social.post (
    -- Konnect identifiers
    message_id            TEXT PRIMARY KEY,                   -- Konnect MessageId (UUID for store, int-string for social)
    unique_message_id     BIGINT NOT NULL,                    -- Konnect internal ticket PK
    profile_id            TEXT NOT NULL,                      -- Konnect profile being monitored
    profile_name          TEXT NOT NULL,                      -- response SOR (not config label)
    media_type            TEXT NOT NULL,                      -- "Mobile App Reviews" | "iOS App Reviews" | "LinkedIn Mentions" | "Twitter Mentions" | "Twitter DMs" | future
    post_url              TEXT,                               -- Link to original post on platform
    post_title            TEXT,                               -- reviewer name (app reviews) | post title (store) | empty (Twitter)
    post_body             TEXT,                               -- COALESCE(Message, Description); NULL for Twitter listing rows
    publish_date          TIMESTAMPTZ NOT NULL,               -- PublishDate (UTC)
    ticket_date           TIMESTAMPTZ,                        -- Konnect TicketDate (may = publish_date)

    -- Author (public platform identifiers, NOT ORG-customer-PII per P6 v2.1)
    user_name             TEXT,                               -- public display name
    user_profile_url      TEXT,
    user_id               TEXT,                               -- platform user ID
    user_unique_name      TEXT,                               -- platform handle
    gender                TEXT,                               -- Konnect-derived demographic
    country               TEXT,
    language              TEXT,

    -- Konnect-derived signals (T2 trust — 3rd-party classifier)
    star_rating           NUMERIC(2,1),                       -- 0..5; 0 = not applicable
    sentiment             TEXT,                               -- Positive/Negative/Neutral; NULL during ~1h Konnect classifier window
    classification1       TEXT,
    classification2       TEXT,
    classification3       TEXT,
    classification1_sentiment TEXT,
    ticket_status         TEXT,                               -- Open / Closed (Konnect-side)
    last_reply_message    TEXT,
    last_reply_date       TIMESTAMPTZ,
    classified_by         TEXT,
    case_type             TEXT,

    -- Raw payload + parser version
    raw_payload           JSONB NOT NULL,
    payload_version       INT NOT NULL DEFAULT 1,             -- R8 — bump when parse-fn changes; extractor rescans

    -- Own-LLM sentiment cross-validation (R2 — mitigates Konnect T2 false-negatives)
    own_llm_sentiment     TEXT,                               -- 'Positive' | 'Neutral' | 'Negative' | NULL until eval
    own_llm_confidence    NUMERIC(3,2),                       -- 0..1; NULL until eval
    own_llm_evaluated_at  TIMESTAMPTZ,

    -- Match-to-customer (v1 LOCK: associate-entered, NOT auto-extracted)
    matched_request_id    TEXT,                               -- canonical join key; entered by associate via POST /link
    matched_customer_id   BIGINT
                              REFERENCES customer_360.customer(customer_id) ON DELETE SET NULL,
    match_method          TEXT
                              CHECK (match_method IS NULL OR match_method IN (
                                  'manual_associate_input',   -- v1 only
                                  'regex_assisted',           -- v1.1 (pre-fill helper, associate-confirmed)
                                  'regex_phone',              -- v1.1+ auto-extractor (not in v1)
                                  'regex_request_id',         -- v1.1+
                                  'llm_name',                 -- v1.1+
                                  'manual_dismissed'          -- POST /dismiss path
                              )),
    matched_by            TEXT,                               -- associate email/username (audit)
    matched_at            TIMESTAMPTZ,                        -- when link/dismiss entered

    -- v1.1 placeholders (NULL in v1 — kept to avoid future schema change)
    matched_phone         TEXT,                               -- v1.1: regex-extracted phone candidate
    match_confidence      NUMERIC(3,2),                       -- v1.1: auto-extract confidence

    -- Lifecycle timestamps
    ingested_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    refreshed_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(), -- only updated when a column actually changed (F15)

    -- Workbench-flag — GENERATED STORED column. Expression uses only
    -- IMMUTABLE-safe ops (COALESCE, IN, comparison, AND/OR). No NOW()
    -- per F1 lesson from M12 W3.
    is_voc_flag           BOOLEAN GENERATED ALWAYS AS (
        -- 1/2/3-star store reviews (per Mohan 2026-05-14 prompt #3 lock)
        (media_type IN ('Mobile App Reviews','iOS App Reviews')
            AND star_rating IS NOT NULL
            AND star_rating < 4)
        -- Negative sentiment on non-rated media; own_llm overrides Konnect when present (R2)
        OR (COALESCE(own_llm_sentiment, sentiment) = 'Negative')
        -- Edge case: Twitter/GMB Neutral non-rated (excludes LinkedIn industry-noise)
        OR (star_rating = 0
            AND COALESCE(own_llm_sentiment, sentiment) = 'Neutral'
            AND media_type NOT IN ('LinkedIn Mentions'))
    ) STORED
);

-- ---------------------------------------------------------------------------
-- Indexes on social.post
-- ---------------------------------------------------------------------------

-- Primary chronological scan
CREATE INDEX IF NOT EXISTS idx_social_post_publish_date
    ON social.post (publish_date DESC);

-- Media-type rollups (analytics)
CREATE INDEX IF NOT EXISTS idx_social_post_media_type
    ON social.post (media_type);

-- Flag-driven workbench scan (partial — only flagged rows)
CREATE INDEX IF NOT EXISTS idx_social_post_voc_flag
    ON social.post (publish_date DESC)
    WHERE is_voc_flag = TRUE;

-- v1 PRIMARY workbench-driving index — flagged + not yet linked = triage queue
CREATE INDEX IF NOT EXISTS idx_social_post_triage
    ON social.post (publish_date DESC)
    WHERE is_voc_flag = TRUE AND matched_request_id IS NULL;

-- Case-page social-mentions panel lookup
CREATE INDEX IF NOT EXISTS idx_social_post_matched_req
    ON social.post (matched_request_id)
    WHERE matched_request_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_social_post_matched_cust
    ON social.post (matched_customer_id, publish_date DESC)
    WHERE matched_customer_id IS NOT NULL;

-- Sentiment-only scan (analytics — M19 voc_dpmo brand-health)
CREATE INDEX IF NOT EXISTS idx_social_post_sentiment
    ON social.post (sentiment, publish_date DESC)
    WHERE sentiment IN ('Negative','Neutral');

-- Own-LLM evaluator scan: find unprocessed Konnect-Neutral/Positive non-rated candidates
CREATE INDEX IF NOT EXISTS idx_social_post_own_llm_pending
    ON social.post (publish_date DESC)
    WHERE own_llm_evaluated_at IS NULL
      AND star_rating IS NULL
      AND sentiment IN ('Neutral','Positive');

COMMENT ON TABLE social.post IS
    'Konnect Insights posts — atomic store. is_voc_flag drives workbench triage. '
    'matched_request_id is associate-entered via POST /link in v1 (NOT auto-extracted). '
    'See docs/plans/m14-social-media-ingest-stage1.md.';

COMMENT ON COLUMN social.post.is_voc_flag IS
    'GENERATED STORED. TRUE if (1/2/3-star store review) OR (Negative sentiment) OR '
    '(Neutral non-rated, non-LinkedIn). Uses COALESCE(own_llm_sentiment, sentiment) '
    'so own-LLM cross-validation can override Konnect T2 classifier.';

COMMENT ON COLUMN social.post.matched_request_id IS
    'v1 LOCK: entered manually by VOC associate via POST /v1/social/posts/{id}/link. '
    'NOT auto-extracted in v1. Validated against customer_360.order_patient at link time.';

-- ---------------------------------------------------------------------------
-- fetch_log — one row per fetch attempt per profile per cycle.
-- Distinguishes "fetched 0 found" from "never fetched". Required to detect
-- token rotation (G1) and silent under-coverage. 90-day retention.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS social.fetch_log (
    log_id          BIGSERIAL PRIMARY KEY,
    profile_id      TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('refresh','backfill','evaluate_sentiment')),

    -- Window
    since_ts        TIMESTAMPTZ NOT NULL,
    until_ts        TIMESTAMPTZ NOT NULL,
    pages_fetched   INT NOT NULL DEFAULT 0,
    rows_upserted   INT NOT NULL DEFAULT 0,

    -- Status — distinguishes failure modes for G1 alerting
    status          TEXT NOT NULL CHECK (status IN (
        'ok',
        'token_invalid',         -- StatusId:0 Token Invalid (HTTP 200 body) — G1 alerts on this
        'http_error',            -- 5xx / network failure
        'parse_error',           -- unexpected payload shape
        'budget_exceeded',       -- G2 LLM cost circuit breaker tripped
        'lock_not_acquired'      -- G5 advisory lock — concurrent run skipped
    )),
    error_detail    TEXT,

    -- Timing
    took_ms         INT,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_social_fetch_log_profile_time
    ON social.fetch_log (profile_id, fetched_at DESC);

-- G1 alert query support: fetch_log.status='token_invalid' in last 2h
CREATE INDEX IF NOT EXISTS idx_social_fetch_log_status
    ON social.fetch_log (status, fetched_at DESC)
    WHERE status IN ('token_invalid','http_error','budget_exceeded','parse_error');

COMMENT ON TABLE social.fetch_log IS
    'One row per M14 fetch attempt per profile. 90-day retention via nightly cron. '
    'Required for G1 token-invalid alert (StatusId:0 returned as HTTP 200 — only '
    'parsed-body inspection can detect rotation).';

-- ===========================================================================
-- 4. Ownership
-- ===========================================================================
ALTER TABLE social.post      OWNER TO voc_social_ingest;
ALTER TABLE social.fetch_log OWNER TO voc_social_ingest;
ALTER SEQUENCE social.fetch_log_log_id_seq OWNER TO voc_social_ingest;

-- ===========================================================================
-- 5. GRANTs — single-writer canon
--    Writer: voc_social_ingest (both tables)
--    Reader: voc_orchestrator (workbench triage UI + case-page social panel
--                              + POST /link mutation path)
--    NO grants to other roles.
-- ===========================================================================

-- Writer (own schema)
GRANT USAGE ON SCHEMA social TO voc_social_ingest;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE
    ON ALL TABLES IN SCHEMA social
    TO voc_social_ingest;
GRANT USAGE, SELECT
    ON ALL SEQUENCES IN SCHEMA social
    TO voc_social_ingest;
ALTER DEFAULT PRIVILEGES IN SCHEMA social
    GRANT ALL ON TABLES    TO voc_social_ingest;
ALTER DEFAULT PRIVILEGES IN SCHEMA social
    GRANT ALL ON SEQUENCES TO voc_social_ingest;

-- Reader: voc_orchestrator (also performs the POST /link UPDATE since the API
-- service runs as voc_orchestrator — needs UPDATE on the match_* columns only.
-- Implemented as a column-level grant to keep single-writer invariant for
-- ingest fields).
GRANT USAGE ON SCHEMA social TO voc_orchestrator;
GRANT SELECT ON social.post                 TO voc_orchestrator;
GRANT SELECT ON social.fetch_log            TO voc_orchestrator;
-- Column-level UPDATE for manual-link path (POST /v1/social/posts/{id}/link)
GRANT UPDATE (matched_request_id, matched_customer_id, match_method, matched_by, matched_at)
    ON social.post TO voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_social_ingest IN SCHEMA social
    GRANT SELECT ON TABLES TO voc_orchestrator;

-- ===========================================================================
-- 6. Lock down PUBLIC
-- ===========================================================================
REVOKE ALL ON SCHEMA social               FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA social FROM PUBLIC;

-- ===========================================================================
-- 7. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('070_social_init')
    ON CONFLICT DO NOTHING;

COMMIT;
