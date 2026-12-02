-- 170_voc_complaints_ozonetel_agent.sql
-- 2026-07-22  specs/203 — DB-backed VOC user email → TelephonyProvider agentID map
--
-- Click-to-call (voc_complaints_api /case/{id}/click-to-call) resolves the
-- caller's SSO email to the TelephonyProvider agentID that AgentManualDial receives.
-- Until now that mapping was a bounded static env var (TelephonyProvider_AGENT_ID_MAP)
-- plus an email local-part fallback. AgentID churn (new hires, CloudAgent
-- reassignments) requires admin maintenance without a redeploy, so the map
-- becomes a table (Mohan 2026-07-22 — reverses the earlier "not a DB table"
-- lock recorded in src/lib/ozonetel_agent_id.py).
--
-- Table: voc_complaints.TelephonyProvider_agent
--   email             TEXT PK, lowercase (SSO identity from X-Auth-Email)
--   TelephonyProvider_agent_id TEXT NOT NULL — CloudAgent agentID, case-sensitive
--   display_name      TEXT — agent's name as shown in CloudAgent admin
--   active            BOOLEAN — soft-delete; resolver only matches active rows
--   created_at / updated_at / created_by — admin audit trail
--
-- Resolution order (src/lib/TelephonyProvider_agent_id.resolve_agent_id_db):
--   1. active row in this table (source 'db')
--   2. TelephonyProvider_AGENT_ID_MAP env override (source 'env') — kept as an
--      emergency escape hatch
--   3. email local-part (source 'prefix') — today's default behaviour
--
-- Seed: the 5 current CloudAgent agents (from CloudAgent admin, 2026-07-22).
-- agentIDs are case-sensitive exactly as given; emails lowercase.
--
-- Writer/reader roles (single-writer canon):
--   voc_rbac         — admin CRUD via auth_gate /admin/rbac/TelephonyProvider-agents/*
--                      (SELECT, INSERT, UPDATE; no DELETE — deactivate only)
--   voc_orchestrator — voc_complaints_api dial route reads it (SELECT)
--
-- Rollback: 170_voc_complaints_ozonetel_agent.down.sql
-- ----------------------------------------------------------------------------

BEGIN;

CREATE TABLE IF NOT EXISTS voc_complaints.TelephonyProvider_agent (
    email              TEXT PRIMARY KEY CHECK (email = lower(email)),
    TelephonyProvider_agent_id  TEXT NOT NULL,
    display_name       TEXT,
    active             BOOLEAN NOT NULL DEFAULT TRUE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by         TEXT
);

COMMENT ON TABLE voc_complaints.TelephonyProvider_agent IS
    'VOC user email → TelephonyProvider agentID map for click-to-call (specs/203). '
    'Admin-maintained via auth_gate /admin/rbac/TelephonyProvider-agents/*. Resolver '
    'order: active row → TelephonyProvider_AGENT_ID_MAP env → email local-part.';

-- Seed — current CloudAgent roster (CloudAgent admin, 2026-07-22).
INSERT INTO voc_complaints.TelephonyProvider_agent
    (email, TelephonyProvider_agent_id, display_name, active, created_by)
VALUES
    ('staff2@ops.example.org',        'Agent-2903',  'SupportAgentA', TRUE, 'migration-170'),
    ('staff4@ops.example.org',           'Agent-2571',  'SupportAgentB',     TRUE, 'migration-170'),
    ('staff5@ops.example.org',          'Agent-2572',  'SupportAgentC',    TRUE, 'migration-170'),
    ('staff3@ops.example.org',       'Agent-2573',  'SupportLead', TRUE, 'migration-170'),
    ('staff6@ops.example.org',  'Agent-2574',  'SupportAgentD',     TRUE, 'migration-170')
ON CONFLICT (email) DO NOTHING;

-- ===========================================================================
-- GRANTs — writer = voc_rbac (auth_gate admin CRUD); reader = voc_orchestrator
-- (voc_complaints_api dial resolution; already has USAGE from mig 076).
-- ===========================================================================

GRANT USAGE ON SCHEMA voc_complaints TO voc_rbac;
GRANT SELECT, INSERT, UPDATE ON voc_complaints.TelephonyProvider_agent TO voc_rbac;
GRANT SELECT ON voc_complaints.TelephonyProvider_agent TO voc_orchestrator;

-- ===========================================================================
-- Self-record
-- ===========================================================================

INSERT INTO migrations.applied(name)
VALUES ('170_voc_complaints_ozonetel_agent')
    ON CONFLICT DO NOTHING;

COMMIT;
