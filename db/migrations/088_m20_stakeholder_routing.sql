-- 088_m20_stakeholder_routing.sql
-- 2026-05-15  M20 stakeholder_routing v1 — declarative routing-rule engine +
--             append-only notification log + unmatched-event log.
--
-- Phase 2 module. Composes with M16 (voc_complaints.case + case_action) and
-- the live email_dispatch send-gateway (:8003). Decision tables only — actual
-- send stays in email_dispatch v1.
--
-- Substrate:
--   - New schema  stakeholder_routing
--   - New role    voc_routing (sole writer for stakeholder_routing.*)
--   - 3 tables    routing_rule · notification_log (append-only) · unmatched_event (append-only)
--
-- Iter-2 deltas applied (vs original spec):
--   1. NO action_confirmation table + NO /confirm endpoint + NO HMAC machinery.
--      Confirmation surface defers to v1.1 (M21 TAT-aware retry instead).
--   2. NEW unmatched_event log — catches silent routing-rule misses (no rule
--      matched a trigger event). Surfaces via API + Prom counter.
--   3. NO bootstrap-mirror seed from M16 stakeholder. M20 routing_rule is THE
--      SOT for routing decisions; M16 stakeholder stays SOT for the
--      dropdown UI ONLY. Admin INSERTs M20 rules explicitly via API or DB.
--
-- Spec: docs/plans/m20-stakeholder-routing-stage1.md (post-iter-2 lock)
-- Stress-test: .stress-test-temp/2026-05-15-1212-phase2-v1-fleet/m20-stress-test-iter1.md
-- Rollback: 088_m20_stakeholder_routing.down.sql
--
-- Lessons reused (M5/M15/M16/M24 mig lineage):
--   - USAGE on schema MUST precede table grants (M5 mig 074 lesson)
--   - REVOKE UPDATE/DELETE/TRUNCATE on append-only audit (M15-G2 / M16-G2b)
--   - CREATE TABLE under current_user → reassign owner (M16 mig 077 lesson)
--   - Column-level UPDATE allowlist for orchestrator (M16 mig 076 pattern)

BEGIN;

-- =============================================================================
-- 1. SCHEMA + ROLE
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS stakeholder_routing;

-- envsubst replaces ${VOC_PG_ROUTING_PASSWORD} before piping to psql
-- (ops/migrate.sh REQUIRED_PG_PWD_VARS allowlist; mig 088 added 2026-05-15).
DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_routing') THEN
        EXECUTE 'CREATE ROLE voc_routing LOGIN PASSWORD ' || quote_literal('${VOC_PG_ROUTING_PASSWORD}');
    END IF;
END$do$;

ALTER SCHEMA stakeholder_routing OWNER TO voc_routing;

-- =============================================================================
-- 2. stakeholder_routing.routing_rule — declarative tuple-rule SOT
-- =============================================================================

CREATE TABLE IF NOT EXISTS stakeholder_routing.routing_rule (
    rule_id              BIGSERIAL PRIMARY KEY,
    event_type           TEXT NOT NULL CHECK (event_type IN (
        'case_resolved', 'case_closed', 'capa_handoff_started', 'capa_completed',
        'escalated_to_supervisor', 'penalty_imposed', 'pip_issued', 'bip_issued',
        'specialist_terminated', 'training_assigned', 'status_changed', 'manual'
    )),
    voc_category         TEXT,                                                       -- NULL = wildcard
    voc_subcategory      TEXT,                                                       -- NULL = wildcard
    city                 TEXT,                                                       -- NULL = all-city
    channel              TEXT,                                                       -- NULL = all-channel (D2C/B2C/Partner)
    recipient_emails     TEXT[] NOT NULL,                                            -- array; primary recipients (TO)
    cc_emails            TEXT[],                                                     -- optional CC
    priority             INT NOT NULL DEFAULT 100 CHECK (priority >= 0),             -- lower wins on tie
    active               BOOLEAN NOT NULL DEFAULT TRUE,                              -- soft-delete
    created_by           TEXT NOT NULL,                                              -- email of admin who created
    inserted_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notes                TEXT
);

-- Most-specific-first lookup index (mirrors M16 §2.3a stakeholder pattern).
CREATE INDEX IF NOT EXISTS idx_routing_rule_lookup
    ON stakeholder_routing.routing_rule
        (event_type, voc_category, voc_subcategory, city, channel, priority)
    WHERE active;

-- UNIQUE constraint: one active rule per dimensional tuple. Partial-unique on
-- WHERE active=TRUE so soft-deleted (active=FALSE) rows can re-use tuples.
CREATE UNIQUE INDEX IF NOT EXISTS uq_routing_rule_active_tuple
    ON stakeholder_routing.routing_rule
        (event_type,
         COALESCE(voc_category,    '__NULL__'),
         COALESCE(voc_subcategory, '__NULL__'),
         COALESCE(city,            '__NULL__'),
         COALESCE(channel,         '__NULL__'))
    WHERE active = TRUE;

-- =============================================================================
-- 3. stakeholder_routing.notification_log — append-only dispatch audit
-- =============================================================================
-- Phase 2 v1: no confirmation_token / confirmed_at / confirmed_by columns.
-- Those columns ship in v1.1 once M21 action_tracking lands the TAT lifecycle.

CREATE TABLE IF NOT EXISTS stakeholder_routing.notification_log (
    notif_id                BIGSERIAL PRIMARY KEY,
    voc_case_id             BIGINT NOT NULL REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    event_type              TEXT NOT NULL,
    event_source_action_id  BIGINT NOT NULL,                                         -- references voc_complaints.case_action.action_id (no FK — cross-write-scope decoupling)
    rule_id                 BIGINT REFERENCES stakeholder_routing.routing_rule(rule_id),
    recipient_emails        TEXT[] NOT NULL,                                         -- resolved at dispatch time
    dispatched_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status                  TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
        ('pending', 'dispatched', 'failed', 'expired')),
    last_error              TEXT,
    inserted_at             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_notification_log_case
    ON stakeholder_routing.notification_log (voc_case_id, dispatched_at DESC);
CREATE INDEX IF NOT EXISTS idx_notification_log_rule
    ON stakeholder_routing.notification_log (rule_id)
    WHERE rule_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_notification_log_status_pending
    ON stakeholder_routing.notification_log (status, dispatched_at DESC)
    WHERE status = 'pending';

-- Idempotency guard: one notification_log row per (event_source_action_id).
-- The dispatcher's NOT EXISTS check joins on this; the UNIQUE prevents a
-- double-write race winning anyway.
CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_log_source_action
    ON stakeholder_routing.notification_log (event_source_action_id);

-- =============================================================================
-- 4. stakeholder_routing.unmatched_event — append-only silent-drop catcher
-- =============================================================================
-- Iter-2 delta #2: a trigger event with NO matching routing_rule was a silent
-- drop in the original spec. This table makes "rule miss" visible to ops.

CREATE TABLE IF NOT EXISTS stakeholder_routing.unmatched_event (
    unmatched_id            BIGSERIAL PRIMARY KEY,
    voc_case_id             BIGINT NOT NULL REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    event_type              TEXT NOT NULL,
    event_source_action_id  BIGINT NOT NULL,                                         -- references voc_complaints.case_action.action_id
    dimensional_tuple       JSONB NOT NULL,                                          -- {voc_category, voc_subcategory, city, channel} snapshot
    attempted_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reason                  TEXT NOT NULL CHECK (reason IN
        ('no_rule_match', 'all_rules_inactive', 'empty_recipient_list'))
);

CREATE INDEX IF NOT EXISTS idx_unmatched_event_at
    ON stakeholder_routing.unmatched_event (attempted_at DESC);
CREATE INDEX IF NOT EXISTS idx_unmatched_event_type
    ON stakeholder_routing.unmatched_event (event_type, attempted_at DESC);

-- UNIQUE on (event_source_action_id) — re-attempts to route the same action
-- that has no matching rule no-op (mirrors notification_log idempotency).
CREATE UNIQUE INDEX IF NOT EXISTS uq_unmatched_event_source_action
    ON stakeholder_routing.unmatched_event (event_source_action_id);

-- =============================================================================
-- 5. Re-assert ownership on tables (M16 mig 077 lesson)
-- =============================================================================
-- CREATE TABLE under current_user inherits owner = caller. Reassign to the
-- single-writer role so owner-implicit privileges match the canon.

ALTER TABLE stakeholder_routing.routing_rule       OWNER TO voc_routing;
ALTER TABLE stakeholder_routing.notification_log   OWNER TO voc_routing;
ALTER TABLE stakeholder_routing.unmatched_event    OWNER TO voc_routing;
ALTER SEQUENCE stakeholder_routing.routing_rule_rule_id_seq         OWNER TO voc_routing;
ALTER SEQUENCE stakeholder_routing.notification_log_notif_id_seq    OWNER TO voc_routing;
ALTER SEQUENCE stakeholder_routing.unmatched_event_unmatched_id_seq OWNER TO voc_routing;

-- =============================================================================
-- 6. GRANTS — single-writer canon
-- =============================================================================
-- USAGE on schema MUST precede table grants (M5 mig 074 lesson — without
-- USAGE, INSERT/SELECT fails with "permission denied for schema").

-- voc_routing (sole writer on stakeholder_routing.*).
GRANT USAGE ON SCHEMA stakeholder_routing TO voc_routing;
GRANT SELECT, INSERT, UPDATE, DELETE ON stakeholder_routing.routing_rule         TO voc_routing;
GRANT SELECT, INSERT                 ON stakeholder_routing.notification_log     TO voc_routing;
GRANT SELECT, INSERT                 ON stakeholder_routing.unmatched_event      TO voc_routing;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA stakeholder_routing TO voc_routing;

-- voc_routing needs SELECT on the M16 trigger surfaces (worker scans case_action
-- for trigger events and case for dimensional-tuple context).
GRANT USAGE ON SCHEMA voc_complaints TO voc_routing;
GRANT SELECT ON voc_complaints.case          TO voc_routing;
GRANT SELECT ON voc_complaints.case_action   TO voc_routing;
GRANT SELECT ON voc_complaints.stakeholder   TO voc_routing;                         -- read-only reference for dropdown UI cross-check (NO bootstrap-mirror — iter-2 #3)

-- voc_orchestrator — read all + column-allowlist UPDATE on notification_log
-- (worker flips status='pending' → 'dispatched' / 'failed'). The column-level
-- GRANT enforces the append-only intent for everything else.
GRANT USAGE ON SCHEMA stakeholder_routing TO voc_orchestrator;
GRANT SELECT ON ALL TABLES IN SCHEMA stakeholder_routing TO voc_orchestrator;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA stakeholder_routing TO voc_orchestrator;

-- routing_rule mutation surface for voc_orchestrator (POST /v1/routing/rules
-- creates new rules; admins later may PATCH active=FALSE). Column-level UPDATE
-- allowlist keeps the mutation surface explicit (M16 mig 076 pattern).
GRANT INSERT (
    event_type, voc_category, voc_subcategory, city, channel,
    recipient_emails, cc_emails, priority, active, created_by, notes
)
    ON stakeholder_routing.routing_rule TO voc_orchestrator;
GRANT UPDATE (
    active, priority, recipient_emails, cc_emails, notes
)
    ON stakeholder_routing.routing_rule TO voc_orchestrator;

-- notification_log: voc_orchestrator can UPDATE (status, last_error) ONLY.
-- This is the worker's status-flip surface from 'pending' → 'dispatched'/'failed'.
-- column-level GRANT enforces append-only on every other column (M15-G2 pattern).
GRANT UPDATE (status, last_error) ON stakeholder_routing.notification_log TO voc_orchestrator;

-- =============================================================================
-- 7. APPEND-ONLY ENFORCEMENT on audit tables (mechanism, not honor-system)
-- =============================================================================
-- M15-G2 / M16-G2b lesson: even the schema owner cannot UPDATE/DELETE/TRUNCATE
-- the audit tables. REVOKE drops the owner-implicit privileges; the surviving
-- SELECT + INSERT grants above are enough for the writer + reader paths.
--
-- voc_orchestrator keeps its narrow column-allowlist UPDATE on notification_log
-- (status, last_error) — granted above. UPDATE on any other column is denied at
-- the column level. unmatched_event has NO UPDATE grants anywhere — pure
-- INSERT-only.

REVOKE UPDATE, DELETE, TRUNCATE ON stakeholder_routing.notification_log FROM voc_routing;
REVOKE UPDATE, DELETE, TRUNCATE ON stakeholder_routing.unmatched_event  FROM voc_routing;

-- Default privileges: future tables added to stakeholder_routing by voc_routing
-- auto-grant SELECT to voc_orchestrator (sticky discipline).
ALTER DEFAULT PRIVILEGES FOR ROLE voc_routing IN SCHEMA stakeholder_routing
    GRANT SELECT ON TABLES TO voc_orchestrator;

-- =============================================================================
-- 8. NO BOOTSTRAP SEED (iter-2 delta #3)
-- =============================================================================
-- M20 routing_rule is the SOT for routing decisions. M16 voc_complaints.stakeholder
-- stays the SOT for the CAPA-owner dropdown UI. Clean separation — admin
-- INSERTs M20 rules explicitly via POST /v1/routing/rules or direct DB.
--
-- No INSERTs into stakeholder_routing.routing_rule in this mig.

-- =============================================================================
-- 9. MIGRATION TRACKING
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('088_m20_stakeholder_routing')
    ON CONFLICT DO NOTHING;

COMMIT;
