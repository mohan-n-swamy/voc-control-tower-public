-- 067_freshdesk_recent_init.sql
-- 2026-05-14  M12 W3 — freshdesk_recent_interaction
-- Note: 067 was previously aspirationally reserved for the customer-PII
-- REVOKE migration in DESIGN-PRINCIPLES §P6. Since the REVOKE has not been
-- authored yet and M12 W3 ships first, it takes 067. The REVOKE migration
-- will take the next available number when written.
--
-- Purpose
-- -------
-- Establishes the `freshdesk_recent` schema as the cache surface for a
-- VOC-pipelined customer's last-10-day Freshdesk activity (tickets + chats
-- across all groups). Per the trigger-fetch substrate pattern (Mohan
-- 2026-05-14): only customers landing in the VOC complaint pipeline are
-- ever fetched; full-population scan is OUT-OF-SCOPE.
--
-- Spec:         docs/plans/freshdesk-recent-spec.md
-- Stress-test:  .stress-test-temp/2026-05-14-m12-w3-freshdesk-recent/
-- Doctrine:     memory/feedback_enrichment_surfaces_voc_complaint.md
--
-- Tables created
-- --------------
--   freshdesk_recent.interaction — one row per (customer_id, ticket_id).
--                                  List-shape only; no raw conversation body.
--   freshdesk_recent.fetch_log   — one row per fetch attempt (success or
--                                  skip). Distinguishes "fetched 0" from
--                                  "never fetched". 90-day retention.
--
-- Single-writer canon (invariant #1):
--   - voc_freshdesk_recent is the canonical writer of both tables.
--   - voc_orchestrator gets SELECT only (case-page Section 6 consumer).
--   - No other role gets any privilege on these tables.
--
-- Rollback: 067_freshdesk_recent_init.down.sql

BEGIN;

-- ===========================================================================
-- 1. Role
-- ===========================================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_freshdesk_recent') THEN
    CREATE ROLE voc_freshdesk_recent WITH LOGIN PASSWORD '${VOC_PG_FRESHDESK_RECENT_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- 2. Schema
-- ===========================================================================
CREATE SCHEMA IF NOT EXISTS freshdesk_recent AUTHORIZATION voc_freshdesk_recent;

-- voc_freshdesk_recent needs REFERENCES on FK parents to create the constraints.
-- These grants are idempotent / no-op if already present.
GRANT REFERENCES ON customer_360.customer  TO voc_freshdesk_recent;
GRANT REFERENCES ON nps.callback_queue     TO voc_freshdesk_recent;
GRANT USAGE      ON SCHEMA customer_360    TO voc_freshdesk_recent;
GRANT USAGE      ON SCHEMA nps             TO voc_freshdesk_recent;

-- ===========================================================================
-- 3. Tables
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- interaction — one row per (customer_id, ticket_id). Snapshot of FD ticket
-- metadata as of the most recent fetch. List-shape only; conversation body
-- fetched on-demand via freshdesk_journey.py extractor.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS freshdesk_recent.interaction (
    customer_id           BIGINT NOT NULL
                              REFERENCES customer_360.customer(customer_id),
    ticket_id             BIGINT NOT NULL,                              -- FD ticket ID

    triggered_by_queue_id BIGINT
                              REFERENCES nps.callback_queue(queue_id) ON DELETE SET NULL,
    -- Phase B (post-M16): triggered_by_complaint_id BIGINT

    -- FD metadata (snapshot at fetch time)
    fd_group_name         TEXT,
    fd_status             TEXT,
    fd_priority           TEXT,
    fd_source             TEXT,
    fd_subject            TEXT,                                          -- raw; scrubbed at consumer
    fd_type               TEXT,
    fd_intent             TEXT,                                          -- cf_ticket_intent custom field

    -- FD lifecycle timestamps
    fd_created_at         TIMESTAMPTZ NOT NULL,
    fd_updated_at         TIMESTAMPTZ NOT NULL,
    fd_first_response_at  TIMESTAMPTZ,
    fd_resolved_at        TIMESTAMPTZ,
    fd_closed_at          TIMESTAMPTZ,

    -- voc-ct audit
    fetched_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    snapshot_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (customer_id, ticket_id)
);

CREATE INDEX IF NOT EXISTS idx_fdr_customer_updated
    ON freshdesk_recent.interaction (customer_id, fd_updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_fdr_queue
    ON freshdesk_recent.interaction (triggered_by_queue_id)
    WHERE triggered_by_queue_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_fdr_fetched
    ON freshdesk_recent.interaction (fetched_at DESC);

-- Note: a partial index `WHERE fetched_at < NOW() - INTERVAL '1 hour'` would
-- be rejected by Postgres (index predicates require IMMUTABLE functions;
-- NOW() is STABLE). The refresh-mode worker query
-- `WHERE fetched_at < NOW() - INTERVAL '1 hour'` is served well by the
-- plain `idx_fdr_fetched` DESC index above — partial index would have
-- been a marginal optimisation, not a correctness requirement.

-- ---------------------------------------------------------------------------
-- fetch_log — every fetch attempt, regardless of outcome. Required to detect
-- silent under-coverage (Q5 residual per Stage-2 stress-test):
-- cross-check rejections that misfire on 3rd-format FD requester.phone.
-- 90-day retention via nightly cron.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS freshdesk_recent.fetch_log (
    log_id                BIGSERIAL PRIMARY KEY,
    customer_id           BIGINT
                              REFERENCES customer_360.customer(customer_id) ON DELETE SET NULL,
    triggered_by_queue_id BIGINT
                              REFERENCES nps.callback_queue(queue_id) ON DELETE SET NULL,
    mode                  TEXT NOT NULL CHECK (mode IN ('trigger','refresh','backfill')),

    -- Pass results
    pass1_count           INT NOT NULL DEFAULT 0,
    pass2_count           INT NOT NULL DEFAULT 0,
    pass2_rejected_count  INT NOT NULL DEFAULT 0,
    final_count           INT NOT NULL DEFAULT 0,                        -- written to interaction

    -- Skip / error
    skipped_reason        TEXT CHECK (
        skipped_reason IS NULL OR skipped_reason IN (
            'last4_low_entropy', 'nri_phone', 'null_phone',
            'orphan_request_id', 'fd_5xx', 'fd_429', 'fd_4xx_auth',
            'unknown_error'
        )
    ),
    error_detail          TEXT,                                          -- short error string

    -- Timing
    took_ms               INT,
    fetched_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_fdr_log_customer
    ON freshdesk_recent.fetch_log (customer_id, fetched_at DESC)
    WHERE customer_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_fdr_log_fetched
    ON freshdesk_recent.fetch_log (fetched_at DESC);

CREATE INDEX IF NOT EXISTS idx_fdr_log_skipped
    ON freshdesk_recent.fetch_log (skipped_reason, fetched_at DESC)
    WHERE skipped_reason IS NOT NULL;

-- Retention helper: 90-day window. Nightly cron purges older.
COMMENT ON TABLE freshdesk_recent.fetch_log IS
    'One row per W3 fetch attempt; 90-day retention via nightly cron. '
    'Distinguishes "fetched 0 found" from "never fetched". '
    'Required for Q5 residual detection (Stage-2 stress-test 2026-05-14).';

-- ===========================================================================
-- 4. Ownership
-- ===========================================================================
ALTER TABLE freshdesk_recent.interaction OWNER TO voc_freshdesk_recent;
ALTER TABLE freshdesk_recent.fetch_log   OWNER TO voc_freshdesk_recent;
ALTER SEQUENCE freshdesk_recent.fetch_log_log_id_seq OWNER TO voc_freshdesk_recent;

-- ===========================================================================
-- 5. GRANTs — single-writer canon
--    Writer: voc_freshdesk_recent (both tables)
--    Reader: voc_orchestrator (case-page Section 6 consumer)
--    NO grants to voc_specialist_360, voc_customer_360, voc_audit, etc.
-- ===========================================================================

GRANT USAGE ON SCHEMA freshdesk_recent TO voc_freshdesk_recent;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE
    ON ALL TABLES IN SCHEMA freshdesk_recent
    TO voc_freshdesk_recent;
GRANT USAGE, SELECT
    ON ALL SEQUENCES IN SCHEMA freshdesk_recent
    TO voc_freshdesk_recent;
ALTER DEFAULT PRIVILEGES IN SCHEMA freshdesk_recent
    GRANT ALL ON TABLES    TO voc_freshdesk_recent;
ALTER DEFAULT PRIVILEGES IN SCHEMA freshdesk_recent
    GRANT ALL ON SEQUENCES TO voc_freshdesk_recent;

-- Reader: voc_orchestrator (case-page Section 6 endpoint consumer)
GRANT USAGE  ON SCHEMA freshdesk_recent              TO voc_orchestrator;
GRANT SELECT ON freshdesk_recent.interaction          TO voc_orchestrator;
GRANT SELECT ON freshdesk_recent.fetch_log            TO voc_orchestrator;
ALTER DEFAULT PRIVILEGES FOR ROLE voc_freshdesk_recent IN SCHEMA freshdesk_recent
    GRANT SELECT ON TABLES TO voc_orchestrator;

-- ===========================================================================
-- 6. Lock down PUBLIC
-- ===========================================================================
REVOKE ALL ON SCHEMA freshdesk_recent              FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA freshdesk_recent FROM PUBLIC;

-- ===========================================================================
-- 7. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('067_freshdesk_recent_init')
    ON CONFLICT DO NOTHING;

COMMIT;
