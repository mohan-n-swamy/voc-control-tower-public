-- 021_capa_ticket.sql
--
-- CAPA ticket store + audit log for the FieldSpecialist-facing acknowledge / dispute flow
-- (Screen 06 family). Independent of nps.callback_queue.status pipeline — the
-- callback-queue state machine ends at 'done'; CAPA lifecycle starts from there.
--
-- Per design discussion 2026-05-11 (Path A: internal capa_ticket store, no
-- osTicket integration for v0).
--
-- Two tables:
--   workbench.capa_ticket     — one row per issued CAPA (UNIQUE on queue_id)
--   workbench.capa_event_log  — append-only audit (issued/ack/disp/rule/breach)
--
-- Lifecycle (status column):
--   issued ─► acknowledged ─► closed
--          ─► disputed ─► upheld ─► closed
--                     └─► overturned ─► closed
-- breached_at is a timestamp flag, NOT a status — SLA worker sets it when
-- NOW() > sla_due_at AND status='issued'.
--
-- Sole writer: voc_orchestrator (the /v1/capa/* routes).
-- Readers: voc_orchestrator (for dashboard reads), voc_email_dispatch (for
-- breach notification composition once that wires in).

-- ============================================================
-- 1. workbench.capa_ticket
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.capa_ticket (
    capa_id          BIGSERIAL PRIMARY KEY,
    queue_id         BIGINT NOT NULL UNIQUE
                            REFERENCES nps.callback_queue(queue_id) ON DELETE CASCADE,
    specialist_id        BIGINT REFERENCES specialist.master(specialist_id),

    -- Severity + category snapshot at issue time (frozen — taxonomy may evolve)
    capa_severity    INT NOT NULL CHECK (capa_severity BETWEEN 1 AND 5),
    capa_category    TEXT,
    capa_subcategory TEXT,
    is_fatal         BOOLEAN NOT NULL DEFAULT FALSE,

    -- State machine
    status           TEXT NOT NULL DEFAULT 'issued'
                            CHECK (status IN (
                                'issued',
                                'acknowledged',
                                'disputed',
                                'upheld',
                                'overturned',
                                'closed'
                            )),

    -- Timeline (UTC throughout)
    issued_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sla_due_at       TIMESTAMPTZ NOT NULL,    -- = issued_at + sla_window_hours
    sla_window_hours INT NOT NULL DEFAULT 24, -- snapshot for audit / config drift
    acknowledged_at  TIMESTAMPTZ,
    disputed_at      TIMESTAMPTZ,
    ruled_at         TIMESTAMPTZ,
    closed_at        TIMESTAMPTZ,

    -- Breach tracking (separate from status — clock-driven flag)
    breached_at          TIMESTAMPTZ,
    breach_alert_sent_at TIMESTAMPTZ,

    -- Free-form payloads
    issued_by_actor  TEXT NOT NULL DEFAULT 'system',
    ack_note         TEXT,
    dispute_reason   TEXT,                   -- canonical: not-me|misclassified|provocation|outside-control|other
    dispute_note     TEXT,
    ruling           TEXT,                   -- 'upheld' | 'overturned'
    ruling_note      TEXT,
    ruled_by_actor   TEXT,

    -- Audit
    inserted_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at       TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_capa_status_due
    ON workbench.capa_ticket(status, sla_due_at)
    WHERE status = 'issued';   -- partial — breach worker only scans 'issued'

CREATE INDEX IF NOT EXISTS idx_capa_specialist_issued
    ON workbench.capa_ticket(specialist_id, issued_at DESC);

CREATE INDEX IF NOT EXISTS idx_capa_breached
    ON workbench.capa_ticket(breached_at)
    WHERE breached_at IS NOT NULL;

-- ============================================================
-- 2. workbench.capa_event_log — append-only audit
-- ============================================================
CREATE TABLE IF NOT EXISTS workbench.capa_event_log (
    id          BIGSERIAL PRIMARY KEY,
    capa_id     BIGINT NOT NULL REFERENCES workbench.capa_ticket(capa_id) ON DELETE CASCADE,
    event_type  TEXT NOT NULL CHECK (event_type IN (
                    'issued',
                    'acknowledged',
                    'disputed',
                    'ruled',
                    'breached',
                    'reminder_sent',
                    'closed'
                )),
    at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    by_actor    TEXT NOT NULL,
    payload     JSONB
);

CREATE INDEX IF NOT EXISTS idx_capa_log_capa_at
    ON workbench.capa_event_log(capa_id, at DESC);

-- ============================================================
-- 3. Grants — voc_orchestrator writes both tables
-- ============================================================
GRANT SELECT, INSERT, UPDATE ON workbench.capa_ticket TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE workbench.capa_ticket_capa_id_seq TO voc_orchestrator;

GRANT SELECT, INSERT ON workbench.capa_event_log TO voc_orchestrator;
GRANT USAGE, SELECT ON SEQUENCE workbench.capa_event_log_id_seq TO voc_orchestrator;

-- case-summary-api gets SELECT so it can decorate case-summary responses
-- with capa state (later — not wired yet)
GRANT SELECT ON workbench.capa_ticket TO voc_case_summary;

INSERT INTO migrations.applied(name) VALUES ('021_capa_ticket') ON CONFLICT DO NOTHING;
