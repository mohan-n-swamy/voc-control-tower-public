-- 057_customer_360_init.sql
-- 2026-05-13  M10 — customer_360 COMPOSITE (canon position #10)
--
-- Purpose
-- -------
-- Per-customer (account-holder) + per-order-patient store. Owns PII for
-- VOC workbench display + audit-gated reveal. Unblocks M9 pediatric /
-- geriatric NPS+VPP segments.
--
-- Customer ≠ patient (Mohan 2026-05-13):
--   1 mom on 1 mobile = 1 customer; her 3 orders for self/kid/parent
--   = 3 order_patient rows. age_bucket pediatric/geriatric is the
--   PATIENT's age on the request, never the customer's.
--
-- Two tables (post-stress-test iteration 2):
--   customer        — mobile-hash dedup spine
--   order_patient   — per-request_id; merged identity + order facts
--
-- Deferred from M10 (kept here for traceability):
--   customer_event  → owned by M16 voc_complaints (central signal ledger)
--   order_snapshot  → merged INTO order_patient (single per-request row)
--
-- Single-writer canon: voc_customer_360 owns customer_360.* writes.
-- Safe views expose names + age_bucket + mobile_last4 + safe order fields.
-- Full PII (exact age, full mobile, full address, full tests JSON) reachable
-- ONLY via SECURITY DEFINER reveal functions that write audit.pii_access first.
--
-- Spec: docs/plans/customer_360-spec.md
-- Stress-test: .stress-test-temp/2026-05-13-customer-360/{iter-1,iter-2,final}.md
-- ----------------------------------------------------------------------------

BEGIN;

-- ===========================================================================
-- Extensions
-- ===========================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;          -- customer_name fuzzy search
CREATE EXTENSION IF NOT EXISTS pgcrypto;          -- digest() for mobile_hash (worker computes Python-side; fn available as backup)

-- ===========================================================================
-- Role
-- ===========================================================================

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_customer_360') THEN
    CREATE ROLE voc_customer_360 WITH LOGIN PASSWORD '${VOC_PG_CUSTOMER_360_PASSWORD}';
  END IF;
END
$$;

-- ===========================================================================
-- Schema
-- ===========================================================================

CREATE SCHEMA IF NOT EXISTS customer_360 AUTHORIZATION voc_customer_360;

-- ===========================================================================
-- customer — account holder (mobile-hash dedup spine)
-- ===========================================================================

CREATE TABLE customer_360.customer (
    customer_id             BIGSERIAL PRIMARY KEY,
    mobile_hash             TEXT NOT NULL UNIQUE,           -- SHA-256 of canonical E.164(customer_number)
    -- Identity (Tier 1 + Tier 2 cols both stored; safe-view filters Tier 2)
    customer_name           TEXT,
    customer_mobile_e164    TEXT,                            -- Tier 2 (full); safe-view exposes only mobile_last4
    mobile_last4            TEXT GENERATED ALWAYS AS (RIGHT(customer_mobile_e164, 4)) STORED,
    -- Shared-mobile detection (F4 stress-test mitigation)
    is_shared_mobile_flag   BOOLEAN NOT NULL DEFAULT FALSE,
    distinct_name_count     INT NOT NULL DEFAULT 1,
    -- Counters
    total_orders_seen       INT NOT NULL DEFAULT 0,
    first_seen_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Hygiene
    snowflake_synced_at     TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_customer_name_trgm ON customer_360.customer USING GIN (customer_name gin_trgm_ops);
CREATE INDEX idx_customer_shared    ON customer_360.customer (mobile_hash) WHERE is_shared_mobile_flag = TRUE;
CREATE INDEX idx_customer_last_seen ON customer_360.customer (last_seen_at DESC);

-- ===========================================================================
-- order_patient — per-request_id: patient identity + order facts merged
-- ===========================================================================

CREATE TABLE customer_360.order_patient (
    request_id              BIGINT PRIMARY KEY,
    customer_id             BIGINT NOT NULL REFERENCES customer_360.customer(customer_id),
    -- Patient identity (Tier 1 + Tier 2 cols both stored; safe-view filters Tier 2)
    patient_name            TEXT,                           -- Tier 1
    patient_age             INT,                            -- Tier 2 (exact) — stored for age_bucket compute
    patient_age_months      INT,                            -- Tier 2
    patient_age_days        INT,                            -- Tier 2
    patient_gender          TEXT CHECK (patient_gender IN ('M','F','O','U') OR patient_gender IS NULL),  -- Tier 2
    age_bucket              TEXT GENERATED ALWAYS AS (
        CASE
            WHEN patient_age IS NOT NULL AND patient_age >= 1 THEN
                CASE
                    WHEN patient_age BETWEEN 1  AND 2   THEN 'toddler'
                    WHEN patient_age BETWEEN 3  AND 11  THEN 'child'
                    WHEN patient_age BETWEEN 12 AND 17  THEN 'teen'
                    WHEN patient_age BETWEEN 18 AND 39  THEN 'adult'
                    WHEN patient_age BETWEEN 40 AND 59  THEN 'middle'
                    WHEN patient_age >= 60               THEN 'senior'
                END
            WHEN patient_age = 0
              OR patient_age_months IS NOT NULL
              OR patient_age_days IS NOT NULL          THEN 'infant'
            ELSE 'unknown'
        END
    ) STORED,
    patient_mobile_e164     TEXT,                           -- Tier 2
    patient_mobile_last4    TEXT GENERATED ALWAYS AS (RIGHT(patient_mobile_e164, 4)) STORED,
    -- Order facts (merged from old order_snapshot design)
    specialist_id_at_completion BIGINT,                          -- logical FK to specialist_360.identity.specialist_id (not enforced)
    order_amount_inr        NUMERIC(10,2),
    city_code               TEXT,
    pincode                 TEXT,                            -- Tier 2 (full); safe-view exposes only pincode_prefix
    pincode_prefix          TEXT GENERATED ALWAYS AS (SUBSTRING(pincode FROM 1 FOR 3)) STORED,
    payment_mode            TEXT,
    tests_ordered           JSONB,                           -- Tier 2 (DPDPA special-category)
    test_count              INT GENERATED ALWAYS AS (
        CASE WHEN tests_ordered IS NULL                       THEN 0
             WHEN jsonb_typeof(tests_ordered) = 'array'        THEN jsonb_array_length(tests_ordered)
             ELSE 0
        END
    ) STORED,
    test_category_summary   TEXT,                            -- Tier 1 — coarse safe summary; derivation locked in Stage 5
    address_line            TEXT,                            -- Tier 2 (full street)
    order_created_at        TIMESTAMPTZ,
    order_completed_at      TIMESTAMPTZ,
    -- Hygiene
    snowflake_synced_at     TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_order_patient_customer       ON customer_360.order_patient (customer_id);
CREATE INDEX idx_order_patient_age_bucket     ON customer_360.order_patient (age_bucket)
    WHERE age_bucket NOT IN ('unknown','adult','middle');
CREATE INDEX idx_order_patient_specialist         ON customer_360.order_patient (specialist_id_at_completion);
CREATE INDEX idx_order_patient_compl          ON customer_360.order_patient (order_completed_at DESC)
    WHERE order_completed_at IS NOT NULL;
CREATE INDEX idx_order_patient_pincode_prefix ON customer_360.order_patient (pincode_prefix);
-- GIN on tests_ordered intentionally omitted (Tier-2; reveal fn reads by PK only).

-- ===========================================================================
-- sync_run — checkpoint ledger for worker resumability (F7/E15 mitigation)
-- ===========================================================================

CREATE TABLE customer_360.sync_run (
    run_id              BIGSERIAL PRIMARY KEY,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at            TIMESTAMPTZ,
    mode                TEXT NOT NULL CHECK (mode IN ('incremental','full_resync','backfill','verify')),
    window_days         INT,
    rows_processed      INT NOT NULL DEFAULT 0,
    rows_succeeded      INT NOT NULL DEFAULT 0,
    rows_dead_lettered  INT NOT NULL DEFAULT 0,
    last_request_id     BIGINT,
    error_message       TEXT,
    exit_code           INT
);

CREATE INDEX idx_sync_run_started ON customer_360.sync_run (started_at DESC);
CREATE INDEX idx_sync_run_open    ON customer_360.sync_run (started_at DESC) WHERE ended_at IS NULL;

-- ===========================================================================
-- sync_dead_letter — rows that failed ORDERS lookup (source-lag)
-- ===========================================================================

CREATE TABLE customer_360.sync_dead_letter (
    request_id          BIGINT PRIMARY KEY,
    first_seen_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_attempt_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    next_retry_at       TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '1 hour',
    attempts            INT NOT NULL DEFAULT 1,
    last_error          TEXT,
    resolved_at         TIMESTAMPTZ                        -- set when row finally lands in order_patient
);

CREATE INDEX idx_dead_letter_due     ON customer_360.sync_dead_letter (next_retry_at) WHERE resolved_at IS NULL;
CREATE INDEX idx_dead_letter_pending ON customer_360.sync_dead_letter (attempts) WHERE resolved_at IS NULL;

-- ===========================================================================
-- Safe views (the ONLY thing non-writer roles can read)
-- ===========================================================================

CREATE VIEW customer_360.customer_safe AS
SELECT customer_id, mobile_hash, customer_name, mobile_last4,
       is_shared_mobile_flag, total_orders_seen,
       first_seen_at, last_seen_at, snowflake_synced_at
FROM customer_360.customer;
-- Omits: customer_mobile_e164, distinct_name_count

CREATE VIEW customer_360.order_patient_safe AS
SELECT request_id, customer_id,
       patient_name, age_bucket, patient_mobile_last4,
       specialist_id_at_completion, order_amount_inr,
       city_code, pincode_prefix, payment_mode,
       test_count, test_category_summary,
       order_created_at, order_completed_at, snowflake_synced_at
FROM customer_360.order_patient;
-- Omits: patient_age (exact), _months, _days, patient_gender, patient_mobile_e164,
--        pincode (full), address_line, tests_ordered (full JSON)

-- ===========================================================================
-- audit.pii_access — extend existing table (mig 029) with customer + batch cols
-- ===========================================================================

-- Add columns idempotently so mig is re-runnable in scratch DBs
ALTER TABLE audit.pii_access
    ADD COLUMN IF NOT EXISTS customer_id        BIGINT,
    ADD COLUMN IF NOT EXISTS request_id         BIGINT,
    ADD COLUMN IF NOT EXISTS batch_request_id   TEXT,
    ADD COLUMN IF NOT EXISTS reason             TEXT;

-- Make specialist_id nullable (M10 reveal rows don't have specialist context unless caller passes it)
ALTER TABLE audit.pii_access ALTER COLUMN specialist_id DROP NOT NULL;

CREATE INDEX IF NOT EXISTS idx_pii_access_customer ON audit.pii_access (customer_id, accessed_at DESC)
    WHERE customer_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_pii_access_request  ON audit.pii_access (request_id,  accessed_at DESC)
    WHERE request_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_pii_access_batch    ON audit.pii_access (batch_request_id, accessed_at DESC)
    WHERE batch_request_id IS NOT NULL;

-- ===========================================================================
-- SECURITY DEFINER reveal functions — write audit row FIRST, then return PII
-- ===========================================================================

-- Reveal customer Tier-2 PII (full mobile)
CREATE OR REPLACE FUNCTION customer_360.reveal_customer_pii(
    p_customer_id       BIGINT,
    p_user_email        TEXT,
    p_reason            TEXT,
    p_batch_request_id  TEXT DEFAULT NULL
) RETURNS TABLE (
    customer_id          BIGINT,
    customer_name        TEXT,
    customer_mobile_e164 TEXT,
    mobile_last4         TEXT,
    total_orders_seen    INT
) LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    -- Bundle within 60s window: bump attempts on existing batch row, else insert
    IF p_batch_request_id IS NOT NULL THEN
        UPDATE audit.pii_access
           SET accessed_at = NOW()
         WHERE batch_request_id = p_batch_request_id
           AND accessor         = p_user_email
           AND accessed_at      >= NOW() - INTERVAL '60 seconds';
        IF NOT FOUND THEN
            INSERT INTO audit.pii_access
                (customer_id, field, accessor, accessor_role, request_id_context, accessed_at,
                 batch_request_id, reason)
            VALUES
                (p_customer_id, 'customer_pii', p_user_email, 'customer_360_reveal', NULL, NOW(),
                 p_batch_request_id, p_reason);
        END IF;
    ELSE
        INSERT INTO audit.pii_access
            (customer_id, field, accessor, accessor_role, accessed_at, reason)
        VALUES
            (p_customer_id, 'customer_pii', p_user_email, 'customer_360_reveal', NOW(), p_reason);
    END IF;

    RETURN QUERY
        SELECT c.customer_id, c.customer_name, c.customer_mobile_e164,
               c.mobile_last4, c.total_orders_seen
          FROM customer_360.customer c
         WHERE c.customer_id = p_customer_id;
END;
$$;

-- Reveal order-patient Tier-2 PII (exact age, gender, full mobile, address, tests JSON)
CREATE OR REPLACE FUNCTION customer_360.reveal_order_patient_pii(
    p_request_id        BIGINT,
    p_user_email        TEXT,
    p_reason            TEXT,
    p_batch_request_id  TEXT DEFAULT NULL
) RETURNS TABLE (
    request_id           BIGINT,
    customer_id          BIGINT,
    patient_name         TEXT,
    patient_age          INT,
    patient_age_months   INT,
    patient_age_days     INT,
    patient_gender       TEXT,
    age_bucket           TEXT,
    patient_mobile_e164  TEXT,
    address_line         TEXT,
    pincode              TEXT,
    tests_ordered        JSONB
) LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF p_batch_request_id IS NOT NULL THEN
        UPDATE audit.pii_access
           SET accessed_at = NOW()
         WHERE batch_request_id = p_batch_request_id
           AND accessor         = p_user_email
           AND accessed_at      >= NOW() - INTERVAL '60 seconds';
        IF NOT FOUND THEN
            INSERT INTO audit.pii_access
                (request_id, field, accessor, accessor_role, accessed_at,
                 batch_request_id, reason)
            VALUES
                (p_request_id, 'order_patient_pii', p_user_email, 'customer_360_reveal', NOW(),
                 p_batch_request_id, p_reason);
        END IF;
    ELSE
        INSERT INTO audit.pii_access
            (request_id, field, accessor, accessor_role, accessed_at, reason)
        VALUES
            (p_request_id, 'order_patient_pii', p_user_email, 'customer_360_reveal', NOW(), p_reason);
    END IF;

    RETURN QUERY
        SELECT op.request_id, op.customer_id, op.patient_name,
               op.patient_age, op.patient_age_months, op.patient_age_days,
               op.patient_gender, op.age_bucket,
               op.patient_mobile_e164, op.address_line, op.pincode, op.tests_ordered
          FROM customer_360.order_patient op
         WHERE op.request_id = p_request_id;
END;
$$;

-- Ensure functions are owned by voc_customer_360 so SECURITY DEFINER runs as writer (only role with SELECT on master tables)
ALTER FUNCTION customer_360.reveal_customer_pii(BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_customer_360;
ALTER FUNCTION customer_360.reveal_order_patient_pii(BIGINT, TEXT, TEXT, TEXT)
    OWNER TO voc_customer_360;

-- ===========================================================================
-- request_journey.journey rename: patient_id → customer_id
-- ===========================================================================
-- Mig 046 reserved journey.patient_id as "customer_360 PK (post-M10)".
-- M10 owns TWO PKs: customer_id (account holder) + per-request_id natural join.
-- Since journey.request_id already serves as the per-order link to order_patient,
-- this column is best named customer_id (account holder, mobile-dedup).
-- Column is currently 100% NULL (pre-M10), so rename is loss-free.

ALTER TABLE request_journey.journey
    RENAME COLUMN patient_id TO customer_id;

ALTER INDEX request_journey.idx_journey_patient
    RENAME TO idx_journey_customer;

COMMENT ON COLUMN request_journey.journey.customer_id IS
    'customer_360.customer PK; populated by M10 customer_360_sync worker.';

-- ===========================================================================
-- GRANTs — single-writer canon
-- ===========================================================================

GRANT USAGE ON SCHEMA customer_360 TO voc_customer_360;
GRANT ALL ON customer_360.customer        TO voc_customer_360;
GRANT ALL ON customer_360.order_patient   TO voc_customer_360;
GRANT ALL ON customer_360.sync_run        TO voc_customer_360;
GRANT ALL ON customer_360.sync_dead_letter TO voc_customer_360;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA customer_360 TO voc_customer_360;

-- Writer needs to INSERT into audit.pii_access via the reveal functions
GRANT USAGE ON SCHEMA audit TO voc_customer_360;
GRANT INSERT, UPDATE, SELECT ON audit.pii_access TO voc_customer_360;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit TO voc_customer_360;

-- Writer needs read on dependency atomics for backfill + age verification
GRANT SELECT ON nps.response                          TO voc_customer_360;
GRANT SELECT ON request_journey.journey               TO voc_customer_360;
GRANT SELECT ON specialist_360.identity                   TO voc_customer_360;
GRANT SELECT ON orders.b2c_demographics               TO voc_customer_360;  -- legacy mirror cross-check

-- Reader fan-out: every other voc_* role gets SELECT on SAFE VIEWS only.
-- Direct SELECT on master tables (customer, order_patient) is NOT granted to readers.
GRANT USAGE ON SCHEMA customer_360 TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360;

GRANT SELECT ON customer_360.customer_safe TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360;

GRANT SELECT ON customer_360.order_patient_safe TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360;

-- EXECUTE on reveal functions (audit-gated PII access path)
GRANT EXECUTE ON FUNCTION customer_360.reveal_customer_pii(BIGINT, TEXT, TEXT, TEXT) TO
    voc_orchestrator, voc_case_summary, voc_specialist_360;
GRANT EXECUTE ON FUNCTION customer_360.reveal_order_patient_pii(BIGINT, TEXT, TEXT, TEXT) TO
    voc_orchestrator, voc_case_summary, voc_specialist_360;

-- voc_request_journey gets a one-column UPDATE GRANT? NO — the worker
-- writes journey.customer_id back via PATCH endpoint on request-journey-api
-- (preserves single-writer canon). Documented in spec §5.

REVOKE ALL ON SCHEMA customer_360       FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA customer_360 FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA customer_360 FROM PUBLIC;

-- ===========================================================================
-- Migrations ledger
-- ===========================================================================

INSERT INTO migrations.applied(name) VALUES ('057_customer_360_init') ON CONFLICT DO NOTHING;

COMMIT;
