-- 083_m6_freshdesk_voc.sql
-- 2026-05-15  M6 freshdesk_voc_tickets — central FD-ticket spine
--
-- Closes 19-of-19 Phase 1 module gate. Customer-raised FD tickets that today
-- only land in webhook.event (raw JSONB) get a structured spine; downstream
-- the M16 voc_complaints aggregator wires `freshdesk_webhook` source from
-- this table → voc_complaints.case rows → W2 case-summary bridge.
--
-- Substrate:
--   - New schema  voc.freshdesk_voc
--   - New role    voc_freshdesk_voc (sole writer)
--   - 3 tables    ticket (32 cols) · ticket_event (12 cols append-only) ·
--                 sync_state
--   - Idempotent: CREATE TABLE IF NOT EXISTS / GRANT no-ops on re-run
--
-- Spec: docs/plans/m6-freshdesk-voc-tickets-stage1.md
-- Real-data probe: webhook.event 2026-05-15 (6 historical rows;
--                  cf_request_id='NA' tolerated, cf_group_name observed)
--
-- Lessons codified here:
--   - M5 mig 074: USAGE on schema MUST precede table grants (else
--     "permission denied for schema" on first INSERT).
--   - M15-G2 / M16: REVOKE UPDATE/DELETE/TRUNCATE on append-only audit
--     table — mechanism, not honor-system.
--   - M16 mig 077: CREATE TABLE under current_user (voc_ct_admin) → reassign
--     ownership to single-writer role.
--
-- Rollback: 083_m6_freshdesk_voc.down.sql

BEGIN;

-- =============================================================================
-- 1. SCHEMA + ROLE
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS freshdesk_voc;

-- envsubst replaces ${VOC_PG_FRESHDESK_VOC_PASSWORD} before piping to psql
-- (ops/migrate.sh REQUIRED_PG_PWD_VARS allowlist).
DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_freshdesk_voc') THEN
        EXECUTE 'CREATE ROLE voc_freshdesk_voc LOGIN PASSWORD ' || quote_literal('${VOC_PG_FRESHDESK_VOC_PASSWORD}');
    END IF;
END$do$;

ALTER SCHEMA freshdesk_voc OWNER TO voc_freshdesk_voc;

-- =============================================================================
-- 2. freshdesk_voc.ticket — one row per FD ticket (UPSERT target)
-- =============================================================================

CREATE TABLE IF NOT EXISTS freshdesk_voc.ticket (
    freshdesk_ticket_id          BIGINT PRIMARY KEY,
    subject                      TEXT NOT NULL,
    description_text             TEXT,

    -- FD status + priority (numeric codes + label-translated GENERATED cols)
    status                       INT NOT NULL,
    status_label                 TEXT GENERATED ALWAYS AS (
        CASE status
            WHEN 2 THEN 'Open'
            WHEN 3 THEN 'Pending'
            WHEN 4 THEN 'Resolved'
            WHEN 5 THEN 'Closed'
            WHEN 6 THEN 'Waiting on Customer'
            WHEN 7 THEN 'Waiting on Third Party'
            ELSE 'Unknown'
        END
    ) STORED,
    priority                     INT,
    priority_label               TEXT GENERATED ALWAYS AS (
        CASE priority
            WHEN 1 THEN 'Low'
            WHEN 2 THEN 'Medium'
            WHEN 3 THEN 'High'
            WHEN 4 THEN 'Urgent'
            ELSE NULL
        END
    ) STORED,

    source_channel               INT,             -- FD source (1=email / 2=portal / 3=phone / 7=chat / 9=widget / 11=outbound)

    -- VOC-group routing
    group_id                     BIGINT,
    group_name                   TEXT,            -- payload.custom_fields.cf_group_name (richer than raw group_id)
    is_voc_group                 BOOLEAN NOT NULL DEFAULT TRUE,  -- worker-side flag (env-dependent — NOT a GENERATED column)

    -- Requester + agent
    requester_id                 BIGINT,
    requester_email              TEXT,
    requester_phone              TEXT,
    assigned_agent_id            BIGINT,
    assigned_agent_name          TEXT,

    -- Join-spine + enrichment (filled post-pass)
    request_id                   TEXT,            -- cf_request_id custom field; "NA"/""/NULL → NULL
    customer_id                  BIGINT,          -- resolved via customer_360 phone-hash
    specialist_id                    BIGINT,          -- resolved via request_journey.journey
    city                         TEXT,            -- from customer_360.order_patient via request_id
    channel                      TEXT,            -- from request_journey.journey (D2C/B2C/Partner)

    -- Pre-classification (from FD custom fields)
    voc_category_pre             TEXT,            -- cf_category
    voc_subcategory_pre          TEXT,            -- cf_subtype

    -- FD timestamps + SLA
    fd_created_at                TIMESTAMPTZ NOT NULL,
    fd_updated_at                TIMESTAMPTZ NOT NULL,
    fd_resolved_at               TIMESTAMPTZ,
    fd_closed_at                 TIMESTAMPTZ,
    fd_due_by                    TIMESTAMPTZ,

    is_escalated                 BOOLEAN,
    tags                         TEXT[],

    -- Webhook bookkeeping
    last_webhook_event_id        BIGINT,
    last_webhook_received_at     TIMESTAMPTZ,
    payload_summary              JSONB,           -- trimmed payload (custom_fields + stats only)

    -- Audit
    inserted_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    refreshed_at                 TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    version                      INT NOT NULL DEFAULT 1
);

-- Indexes per spec §Indexes
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_created       ON freshdesk_voc.ticket (fd_created_at DESC);
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_group         ON freshdesk_voc.ticket (group_name);
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_request       ON freshdesk_voc.ticket (request_id) WHERE request_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_specialist        ON freshdesk_voc.ticket (specialist_id, fd_created_at DESC) WHERE specialist_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_customer      ON freshdesk_voc.ticket (customer_id, fd_created_at DESC) WHERE customer_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_status        ON freshdesk_voc.ticket (status, fd_updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_requester_em  ON freshdesk_voc.ticket (requester_email);
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_voc_grp       ON freshdesk_voc.ticket (is_voc_group, fd_created_at DESC) WHERE is_voc_group = TRUE;

-- =============================================================================
-- 3. freshdesk_voc.ticket_event — append-only audit (REVOKE-enforced)
-- =============================================================================

CREATE TABLE IF NOT EXISTS freshdesk_voc.ticket_event (
    event_audit_id        BIGSERIAL PRIMARY KEY,
    freshdesk_ticket_id   BIGINT NOT NULL REFERENCES freshdesk_voc.ticket(freshdesk_ticket_id) ON DELETE CASCADE,
    webhook_event_id      BIGINT NOT NULL,                          -- ref webhook.event(event_id); no FK (cross-schema decoupling)
    received_at           TIMESTAMPTZ NOT NULL,
    event_type            TEXT NOT NULL CHECK (event_type IN ('ticket_created', 'ticket_updated')),
    from_status           INT,
    to_status             INT,
    from_group_id         BIGINT,
    to_group_id           BIGINT,
    from_agent_id         BIGINT,
    to_agent_id           BIGINT,
    delta_summary         TEXT,
    inserted_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fd_voc_ticket_event_webhook UNIQUE (webhook_event_id)
);

CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_event_ticket
    ON freshdesk_voc.ticket_event (freshdesk_ticket_id, received_at DESC);
CREATE INDEX IF NOT EXISTS idx_fd_voc_ticket_event_at
    ON freshdesk_voc.ticket_event (received_at DESC);

-- =============================================================================
-- 4. freshdesk_voc.sync_state — per-worker watermark
-- =============================================================================

CREATE TABLE IF NOT EXISTS freshdesk_voc.sync_state (
    source                    TEXT PRIMARY KEY CHECK (source IN ('freshdesk_voc_ingestor')),
    last_event_id_processed   BIGINT,
    last_run_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_run_rows_seen        INT NOT NULL DEFAULT 0,
    last_run_rows_inserted    INT NOT NULL DEFAULT 0,
    last_run_rows_updated     INT NOT NULL DEFAULT 0,
    last_run_status           TEXT NOT NULL DEFAULT 'ok' CHECK (last_run_status IN ('ok', 'error', 'running', 'partial')),
    last_error                TEXT
);

INSERT INTO freshdesk_voc.sync_state (source, last_run_at, last_run_rows_seen)
VALUES ('freshdesk_voc_ingestor', NOW(), 0)
ON CONFLICT (source) DO NOTHING;

-- =============================================================================
-- 5. Re-assert ownership on tables (M16 mig 077 lesson)
-- =============================================================================
-- CREATE TABLE under current_user inherits owner = caller. Reassign to the
-- single-writer role so owner-implicit privileges match the canon.

ALTER TABLE freshdesk_voc.ticket          OWNER TO voc_freshdesk_voc;
ALTER TABLE freshdesk_voc.ticket_event    OWNER TO voc_freshdesk_voc;
ALTER TABLE freshdesk_voc.sync_state      OWNER TO voc_freshdesk_voc;
ALTER SEQUENCE freshdesk_voc.ticket_event_event_audit_id_seq OWNER TO voc_freshdesk_voc;

-- =============================================================================
-- 6. GRANTS — single-writer canon
-- =============================================================================
-- USAGE on schema MUST precede table grants (M5 mig 074 lesson — without
-- USAGE, INSERT fails with "permission denied for schema").

-- voc_freshdesk_voc (sole writer on freshdesk_voc.*)
GRANT USAGE ON SCHEMA freshdesk_voc TO voc_freshdesk_voc;
GRANT SELECT, INSERT, UPDATE ON freshdesk_voc.ticket       TO voc_freshdesk_voc;
GRANT SELECT, INSERT         ON freshdesk_voc.ticket_event TO voc_freshdesk_voc;
GRANT SELECT, INSERT, UPDATE ON freshdesk_voc.sync_state   TO voc_freshdesk_voc;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA freshdesk_voc TO voc_freshdesk_voc;

-- Source-table grants for the ingestor:
--   - webhook.event: SELECT + UPDATE (mark processing_status='processed').
--     Column-level UPDATE allowlist (processing_status, processed_at) only.
GRANT USAGE ON SCHEMA webhook TO voc_freshdesk_voc;
GRANT SELECT ON webhook.event TO voc_freshdesk_voc;
GRANT UPDATE (processing_status, processed_at) ON webhook.event TO voc_freshdesk_voc;

-- Post-pass enrichment surfaces — read-only.
-- USAGE precedes SELECT (M5 mig 074 lesson). All best-effort; ingestor
-- catches permission_denied + skips enrichment.
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'customer_360') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA customer_360 TO voc_freshdesk_voc';
        -- customer_safe / order_patient_safe are masked views in customer_360
        IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='customer_360' AND table_name='customer_safe') THEN
            EXECUTE 'GRANT SELECT ON customer_360.customer_safe TO voc_freshdesk_voc';
        END IF;
        IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='customer_360' AND table_name='order_patient_safe') THEN
            EXECUTE 'GRANT SELECT ON customer_360.order_patient_safe TO voc_freshdesk_voc';
        END IF;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'request_journey') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA request_journey TO voc_freshdesk_voc';
        IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='request_journey' AND table_name='journey') THEN
            EXECUTE 'GRANT SELECT ON request_journey.journey TO voc_freshdesk_voc';
        END IF;
    END IF;
END$do$;

-- Read-only consumers (M16 aggregator reads from here)
GRANT USAGE ON SCHEMA freshdesk_voc TO voc_orchestrator;
GRANT SELECT ON ALL TABLES IN SCHEMA freshdesk_voc TO voc_orchestrator;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA freshdesk_voc TO voc_orchestrator;

-- voc_aggregator is the M16 single-writer for voc_complaints; it reads
-- freshdesk_voc to populate the `freshdesk_webhook` source mapper.
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_aggregator') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA freshdesk_voc TO voc_aggregator';
        EXECUTE 'GRANT SELECT ON freshdesk_voc.ticket TO voc_aggregator';
        EXECUTE 'GRANT SELECT ON freshdesk_voc.ticket_event TO voc_aggregator';
    END IF;
END$do$;

-- Default privileges — future tables added to freshdesk_voc by voc_freshdesk_voc
-- auto-grant SELECT to readers; auto-REVOKE destructive privileges (sticky).
ALTER DEFAULT PRIVILEGES FOR ROLE voc_freshdesk_voc IN SCHEMA freshdesk_voc
    GRANT SELECT ON TABLES TO voc_orchestrator;
DO $do$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_aggregator') THEN
        EXECUTE 'ALTER DEFAULT PRIVILEGES FOR ROLE voc_freshdesk_voc IN SCHEMA freshdesk_voc GRANT SELECT ON TABLES TO voc_aggregator';
    END IF;
END$do$;

-- =============================================================================
-- 7. APPEND-ONLY ENFORCEMENT on ticket_event (mechanism, not honor-system)
-- =============================================================================
-- M15-G2 / M16-G2b lesson: even the schema owner cannot UPDATE/DELETE/TRUNCATE
-- the audit table. REVOKE drops the owner-implicit privileges; the surviving
-- SELECT + INSERT grants above are enough for the worker.

REVOKE UPDATE, DELETE, TRUNCATE ON freshdesk_voc.ticket_event FROM voc_freshdesk_voc;

-- =============================================================================
-- 8. MIGRATION TRACKING
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('083_m6_freshdesk_voc')
    ON CONFLICT DO NOTHING;

COMMIT;
