-- 084_m24_rbac.sql
-- 2026-05-15  M24 RBAC v1 — per-user tier layer on top of binary auth_gate allowlist
--
-- First Phase 2 module. Substrate for tier-aware enforcement across every API
-- service in M16+. Composes with existing auth_gate (Google SSO + email
-- allowlist + X-Auth-Email header) — that service stays UNCHANGED. M24 adds
-- the per-user tier read path consumed by the shared lib src/shared/auth_gate.py.
--
-- Substrate:
--   - New schema  rbac
--   - New role    voc_rbac (sole writer for rbac.*)
--   - 3 tables    user_role · access_log · action_scope
--   - Append-only access_log via REVOKE UPDATE/DELETE/TRUNCATE
--
-- Tier model (v1):
--   - org_viewer  — implicit; ANY email passing auth_gate's VOC_CT_ALLOWED_EMAILS
--                       with NO active rbac.user_role row. Read-only + masked PII.
--   - voc_agent      — explicit; INSERT into rbac.user_role(tier='voc_agent').
--                       Full PII + mutations on voc-complaints-api.
--   - stakeholder    — schema-only in v1; enforcement deferred to v1.1 after M21.
--
-- Unblocks 7 downstream Phase 2 modules (M20/M21/M22/M23/M25/M27/M28).
--
-- Spec: docs/plans/m24-rbac-stage1.md
-- Rollback: 084_m24_rbac.down.sql
--
-- Lessons reused:
--   - M5 mig 074: USAGE on schema MUST precede table grants
--   - M15-G2 / M16-G2b: REVOKE UPDATE/DELETE/TRUNCATE on append-only audit
--   - M16 mig 077: re-assert ownership on tables created under current_user

BEGIN;

-- =============================================================================
-- 1. SCHEMA + ROLE
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS rbac;

-- envsubst replaces ${VOC_PG_RBAC_PASSWORD} before piping to psql
-- (ops/migrate.sh REQUIRED_PG_PWD_VARS allowlist; mig 084 added 2026-05-15).
DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_rbac') THEN
        EXECUTE 'CREATE ROLE voc_rbac LOGIN PASSWORD ' || quote_literal('${VOC_PG_RBAC_PASSWORD}');
    END IF;
END$do$;

ALTER SCHEMA rbac OWNER TO voc_rbac;

-- =============================================================================
-- 2. rbac.user_role — per-email tier grants (one active row per email,tier)
-- =============================================================================

CREATE TABLE IF NOT EXISTS rbac.user_role (
    user_role_id    BIGSERIAL PRIMARY KEY,
    email           TEXT NOT NULL,                                                                  -- lower-cased at INSERT time by caller
    tier            TEXT NOT NULL CHECK (tier IN ('voc_agent','stakeholder')),                      -- org_viewer is IMPLICIT (no row)
    scope           JSONB NOT NULL DEFAULT '{}'::jsonb,                                             -- v1.1 stakeholder per-action scope; unused for voc_agent in v1
    granted_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    granted_by      TEXT NOT NULL,                                                                  -- email of admin who granted
    expires_at      TIMESTAMPTZ,                                                                    -- NULL = perpetual
    active          BOOLEAN NOT NULL DEFAULT TRUE,                                                  -- soft-delete
    notes           TEXT,
    inserted_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- UNIQUE on (email, tier) WHERE active — one active row per (email, tier).
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_role_email_tier_active
    ON rbac.user_role (email, tier)
    WHERE active = TRUE;

-- Tier-resolution lookup — covers the get_access_context() hot path.
CREATE INDEX IF NOT EXISTS idx_user_role_email_active
    ON rbac.user_role (email, granted_at DESC)
    WHERE active = TRUE;

-- =============================================================================
-- 3. rbac.access_log — append-only audit (REVOKE-enforced)
-- =============================================================================

CREATE TABLE IF NOT EXISTS rbac.access_log (
    access_id       BIGSERIAL PRIMARY KEY,
    accessed_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    email           TEXT NOT NULL,
    resolved_tier   TEXT NOT NULL,                                                                  -- 'org_viewer' | 'voc_agent' | 'stakeholder'
    service         TEXT NOT NULL,                                                                  -- e.g. 'voc-complaints-api'
    endpoint        TEXT NOT NULL,                                                                  -- request.url.path
    method          TEXT NOT NULL,                                                                  -- 'GET' | 'POST' | 'PATCH' | ...
    status_code     INT,
    pii_revealed    BOOLEAN NOT NULL DEFAULT FALSE,                                                 -- TRUE when voc_agent saw raw PII
    notes           TEXT
);

CREATE INDEX IF NOT EXISTS idx_access_log_email_at
    ON rbac.access_log (email, accessed_at DESC);
CREATE INDEX IF NOT EXISTS idx_access_log_tier_at
    ON rbac.access_log (resolved_tier, accessed_at DESC);
CREATE INDEX IF NOT EXISTS idx_access_log_at
    ON rbac.access_log (accessed_at DESC);

-- =============================================================================
-- 4. rbac.action_scope — schema-only for v1.1 stakeholder tier (NOT READ in v1)
-- =============================================================================

CREATE TABLE IF NOT EXISTS rbac.action_scope (
    scope_id        BIGSERIAL PRIMARY KEY,
    user_role_id    BIGINT NOT NULL REFERENCES rbac.user_role(user_role_id) ON DELETE CASCADE,
    scope_type      TEXT NOT NULL CHECK (scope_type IN
        ('capa_owner','hub_manager','category_owner','channel_owner')),
    scope_value     TEXT NOT NULL,
    active          BOOLEAN NOT NULL DEFAULT TRUE,
    granted_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_action_scope_user_role
    ON rbac.action_scope (user_role_id)
    WHERE active = TRUE;

-- =============================================================================
-- 5. Re-assert ownership on tables (M16 mig 077 lesson)
-- =============================================================================
-- CREATE TABLE under current_user inherits owner = caller. Reassign to the
-- single-writer role so owner-implicit privileges match the canon.

ALTER TABLE rbac.user_role     OWNER TO voc_rbac;
ALTER TABLE rbac.access_log    OWNER TO voc_rbac;
ALTER TABLE rbac.action_scope  OWNER TO voc_rbac;
ALTER SEQUENCE rbac.user_role_user_role_id_seq      OWNER TO voc_rbac;
ALTER SEQUENCE rbac.access_log_access_id_seq        OWNER TO voc_rbac;
ALTER SEQUENCE rbac.action_scope_scope_id_seq       OWNER TO voc_rbac;

-- =============================================================================
-- 6. GRANTS — single-writer canon
-- =============================================================================
-- USAGE on schema MUST precede table grants (M5 mig 074 lesson — without
-- USAGE, INSERT/SELECT fails with "permission denied for schema").

-- voc_rbac (sole writer on rbac.*)
GRANT USAGE ON SCHEMA rbac TO voc_rbac;
GRANT SELECT, INSERT, UPDATE         ON rbac.user_role     TO voc_rbac;
GRANT SELECT, INSERT                 ON rbac.access_log    TO voc_rbac;
GRANT SELECT, INSERT, UPDATE         ON rbac.action_scope  TO voc_rbac;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA rbac TO voc_rbac;

-- voc_orchestrator — tier resolution + audit-log write path (INSERT only).
-- This is the role that voc-complaints-api connects as.
GRANT USAGE ON SCHEMA rbac TO voc_orchestrator;
GRANT SELECT                  ON rbac.user_role     TO voc_orchestrator;
GRANT SELECT, INSERT          ON rbac.access_log    TO voc_orchestrator;
GRANT SELECT                  ON rbac.action_scope  TO voc_orchestrator;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA rbac TO voc_orchestrator;

-- Future Phase 2 service roles — SELECT on user_role only (resolve their caller's
-- tier). Each role is granted defensively only if it already exists in pg_roles.
DO $do$
DECLARE
    consumer TEXT;
BEGIN
    FOREACH consumer IN ARRAY ARRAY[
        'voc_specialist_360','voc_customer_360','voc_case_summary',
        'voc_aggregator','voc_freshdesk_voc','voc_telephony',
        'voc_social_ingest','voc_adhoc'
    ] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = consumer) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA rbac TO %I', consumer);
            EXECUTE format('GRANT SELECT ON rbac.user_role TO %I', consumer);
        END IF;
    END LOOP;
END$do$;

-- =============================================================================
-- 7. APPEND-ONLY ENFORCEMENT on access_log (mechanism, not honor-system)
-- =============================================================================
-- M15-G2 / M16-G2b lesson: even the schema owner cannot UPDATE/DELETE/TRUNCATE
-- the audit table. REVOKE drops the owner-implicit privileges; the surviving
-- SELECT + INSERT grants above are enough for the writer.

REVOKE UPDATE, DELETE, TRUNCATE ON rbac.access_log FROM voc_rbac;

-- Default privileges: future tables added to rbac by voc_rbac auto-grant
-- SELECT to voc_orchestrator (sticky discipline).
ALTER DEFAULT PRIVILEGES FOR ROLE voc_rbac IN SCHEMA rbac
    GRANT SELECT ON TABLES TO voc_orchestrator;

-- =============================================================================
-- 8. BOOTSTRAP SEED — Stage-1 pilot voc_agent
-- =============================================================================
-- operator@ops.example.org is the primary VOC admin during the Stage-1 pilot.
-- INSERT is idempotent via the UNIQUE(email, tier) partial index above.

INSERT INTO rbac.user_role (email, tier, granted_by, notes)
    VALUES (
        'operator@ops.example.org',
        'voc_agent',
        'mig_084_bootstrap',
        'Stage-1 pilot — primary VOC admin'
    )
    ON CONFLICT DO NOTHING;

-- =============================================================================
-- 9. MIGRATION TRACKING
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('084_m24_rbac')
    ON CONFLICT DO NOTHING;

COMMIT;
