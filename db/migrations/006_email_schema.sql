-- 006_email_schema.sql
-- email schema: log table, allowlist table, Stage-1 shadow recipient seeds.
-- Sole writer: voc_email_dispatch (grants in 008_roles_and_grants.sql).

CREATE SCHEMA IF NOT EXISTS email;

-- ============================================================
-- email.log — every dispatch attempt (sent + dry-run)
-- ============================================================
CREATE TABLE IF NOT EXISTS email.log (
    log_id                  BIGSERIAL PRIMARY KEY,
    case_seed_id            TEXT,                       -- Stage-1: feedback_uuid (case-api is Stage 3)
    rule_id                 TEXT,                       -- email_routing.yaml entry id
    to_addrs                TEXT[] NOT NULL,
    cc_addrs                TEXT[] DEFAULT '{}',
    bcc_addrs               TEXT[] DEFAULT '{}',
    subject                 TEXT NOT NULL,
    body_html               TEXT,
    body_text               TEXT,
    dedupe_key              TEXT NOT NULL UNIQUE,       -- prevents replay
    sent                    BOOLEAN DEFAULT FALSE,
    sent_at                 TIMESTAMPTZ,
    gmail_message_id        TEXT,
    error                   TEXT,
    dry_run                 BOOLEAN NOT NULL DEFAULT TRUE,
    stage_at_send           INT NOT NULL,               -- 1/2/3/4 — for audit
    capture_issue_flag      BOOLEAN DEFAULT FALSE,      -- copy from extraction
    capture_issue_reasons   TEXT[] DEFAULT '{}',
    inserted_at             TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_email_log_seed ON email.log(case_seed_id, inserted_at DESC);

-- ============================================================
-- email.allowlist — stage-gated recipient allow list
-- Stage-1 kill-switch: only the 2 shadow recipients may receive email
-- (runtime enforcement is in Python guard.py, DB is the audit trail)
-- ============================================================
CREATE TABLE IF NOT EXISTS email.allowlist (
    addr        TEXT PRIMARY KEY,
    purpose     TEXT NOT NULL,                          -- 'shadow_review' / 'production'
    stage_min   INT NOT NULL DEFAULT 1,
    stage_max   INT NOT NULL DEFAULT 4,
    notes       TEXT,
    added_at    TIMESTAMPTZ DEFAULT NOW(),
    added_by    TEXT
);

-- ============================================================
-- Seed: Stage-1 shadow recipients
-- ============================================================
INSERT INTO email.allowlist (addr, purpose, stage_min, stage_max, notes, added_by) VALUES
    ('operator@ops.example.org',    'shadow_review', 1, 4, 'PRD reviewer', 'system'),
    ('staff1@ops.example.org', 'shadow_review', 1, 4, 'PRD reviewer', 'system')
ON CONFLICT (addr) DO NOTHING;

INSERT INTO migrations.applied(name) VALUES ('006_email_schema') ON CONFLICT DO NOTHING;
