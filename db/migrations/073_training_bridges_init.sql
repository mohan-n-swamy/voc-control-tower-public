-- 073_training_bridges_init.sql
-- 2026-05-14  M5 cross-link bridge tables (VPP & MP tracker + WOW Complaints Tracker)
--
-- Purpose
-- -------
-- The "FieldSpecialist Training Tracker" workbook holds the bridge between customer
-- complaints (request_id + Freshdesk ticket_id) and the FieldSpecialist who did the
-- painful pricks. Mohan 2026-05-14 lock: "you have details of ticket"
-- + "look at vpp mpp tracker also, it cross links". This migration adds
-- two atomic ingest tables in the existing `training` schema so the bridge
-- value is preserved end-to-end:
--
--   VPP & MP tracker tab        --> training.vpp_mp_event
--     raw customer events w/ request_id + ticket_id + specialist emp_id + prick_type
--
--   WOW Complaints Tracker tab  --> training.complaint_link
--     curated complaint -> training_intervention assignment + status
--
-- Both feed the downstream Deroster Tracker tab -> training.event
-- (handled by sister worker training_sheet_sync.py).
--
-- Substrate: `training` schema + `voc_training` writer role are pre-existing
-- (mig 060). This migration only ADDS tables, indexes, grants. No role
-- creation. No schema creation.
--
-- Single-writer canon (invariant #1):
--   - voc_training owns INSERT/UPDATE/DELETE on both new tables.
--   - voc_orchestrator gets SELECT only (workbench case-page bridge reads).
--   - Other readers fan-out mirrors mig 060.
--
-- Probe (per probe-real-data tenet, 2026-05-14):
--   1. Schema    -- specialist_360.identity verified PK on specialist_id (mig 050)
--   2. Format    -- DD/MM/YYYY date strings; ragged rows (cells may be blank)
--   3. Grants    -- voc_training already exists (mig 060)
--   4. Cardinal. -- VPP tab 246 rows / WOW tab 260 rows live (2026-05-14)
--   5. Volatil.  -- no IMMUTABLE concerns (no GENERATED cols / no NOW() in indexes)
--
-- Rollback: 073_training_bridges_init.down.sql

BEGIN;

-- ===========================================================================
-- 1. training.vpp_mp_event -- raw VPP/MP customer events; cross-link substrate.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS training.vpp_mp_event (
    vpp_event_id          BIGSERIAL PRIMARY KEY,
    prick_type            TEXT NOT NULL
                              CHECK (prick_type IN ('Multiple pricks','Very Painful prick','Other')),
    type_of_issue         TEXT
                              CHECK (type_of_issue IS NULL OR type_of_issue IN ('MP','VPP')),
    trainer_name_raw      TEXT,
    specialist_emp_id_raw     TEXT,
    specialist_id             BIGINT REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,
    specialist_name_raw       TEXT,
    hub_occ               TEXT,                                 -- 'At home' / 'ServiceHub' / 'HUB'
    city                  TEXT,
    hub_clinic_name       TEXT,
    incident_date         DATE,
    feedback_source       TEXT,                                 -- 'VOC' / 'voc' preserve-case
    feedback_date         DATE,
    request_id            TEXT,                                 -- bridge -> customer_360.order_patient
    freshdesk_ticket_id   TEXT,                                 -- bridge -> FD ticket
    feedback_closure_date DATE,
    status                TEXT,                                 -- 'Close' / 'Open' / etc.
    remarks               TEXT,
    sheet_source          TEXT NOT NULL,                        -- workbook_id + tab label
    sheet_row_num         INT  NOT NULL,
    raw_payload           JSONB NOT NULL,
    source_pull_id        TEXT NOT NULL,
    ingested_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    refreshed_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (sheet_source, sheet_row_num)
);

-- partial idx -- specialist timeline scan (skip unresolved rows)
CREATE INDEX IF NOT EXISTS idx_vme_specialist
    ON training.vpp_mp_event (specialist_id, incident_date DESC)
    WHERE specialist_id IS NOT NULL;

-- partial idx -- request_id bridge lookup (case-page read path)
CREATE INDEX IF NOT EXISTS idx_vme_request_id
    ON training.vpp_mp_event (request_id)
    WHERE request_id IS NOT NULL AND request_id != '';

-- partial idx -- freshdesk_ticket_id bridge lookup
CREATE INDEX IF NOT EXISTS idx_vme_ticket_id
    ON training.vpp_mp_event (freshdesk_ticket_id)
    WHERE freshdesk_ticket_id IS NOT NULL AND freshdesk_ticket_id != '';

-- analytics -- prick_type rollup
CREATE INDEX IF NOT EXISTS idx_vme_prick_type
    ON training.vpp_mp_event (prick_type, incident_date DESC);

-- analytics -- status rollup
CREATE INDEX IF NOT EXISTS idx_vme_status
    ON training.vpp_mp_event (status, incident_date DESC);

-- chronological scan
CREATE INDEX IF NOT EXISTS idx_vme_incident_date
    ON training.vpp_mp_event (incident_date DESC);

COMMENT ON TABLE training.vpp_mp_event IS
    'Raw VPP / Multiple Pricks customer events from FieldSpecialist Training Tracker '
    'workbook (tab "VPP & MP tracker"). One row per sheet row; UPSERT key '
    '(sheet_source, sheet_row_num). specialist_id is SET NULL on unresolved; '
    'request_id + freshdesk_ticket_id preserved verbatim for downstream JOIN.';

COMMENT ON COLUMN training.vpp_mp_event.request_id IS
    'Bridge to customer_360.order_patient. Preserved as-is; may be blank. '
    'Never overwritten -- workbench JOIN happens at read time.';

COMMENT ON COLUMN training.vpp_mp_event.freshdesk_ticket_id IS
    'Bridge to Freshdesk ticket. Preserved as-is; may be blank. '
    'Never overwritten -- workbench JOIN happens at read time.';

-- ===========================================================================
-- 2. training.complaint_link -- curated complaint -> training intervention.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS training.complaint_link (
    link_id                BIGSERIAL PRIMARY KEY,
    complaint_date         DATE,
    nature_of_complaint    TEXT,                                -- 'Hematoma' / 'VPP' / 'Multiple Pricks' / etc.
    request_id             TEXT,
    ticket_id              TEXT,                                -- Freshdesk ticket number
    city                   TEXT,
    trainer_name_raw       TEXT,
    specialist_emp_id_raw      TEXT,
    specialist_id              BIGINT REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,
    specialist_name_raw        TEXT,
    training_intervention  TEXT,                                -- 'Deroster' / 'Retraining' / 'Pre-evaluation' / 'Refresher' / blank
    status                 TEXT,
    sheet_source           TEXT NOT NULL,
    sheet_row_num          INT  NOT NULL,
    raw_payload            JSONB NOT NULL,
    source_pull_id         TEXT NOT NULL,
    ingested_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    refreshed_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (sheet_source, sheet_row_num)
);

-- partial idx -- specialist timeline scan
CREATE INDEX IF NOT EXISTS idx_tcl_specialist
    ON training.complaint_link (specialist_id, complaint_date DESC)
    WHERE specialist_id IS NOT NULL;

-- partial idx -- request_id bridge lookup
CREATE INDEX IF NOT EXISTS idx_tcl_request_id
    ON training.complaint_link (request_id)
    WHERE request_id IS NOT NULL AND request_id != '';

-- partial idx -- ticket bridge lookup
CREATE INDEX IF NOT EXISTS idx_tcl_ticket_id
    ON training.complaint_link (ticket_id)
    WHERE ticket_id IS NOT NULL AND ticket_id != '';

-- analytics -- intervention rollup
CREATE INDEX IF NOT EXISTS idx_tcl_intervention
    ON training.complaint_link (training_intervention, complaint_date DESC);

-- analytics -- nature rollup
CREATE INDEX IF NOT EXISTS idx_tcl_nature
    ON training.complaint_link (nature_of_complaint, complaint_date DESC);

-- chronological scan
CREATE INDEX IF NOT EXISTS idx_tcl_complaint_date
    ON training.complaint_link (complaint_date DESC);

COMMENT ON TABLE training.complaint_link IS
    'Curated complaint -> training_intervention assignments from FieldSpecialist Training '
    'Tracker workbook (tab "WOW Complaints Tracker"). One row per sheet row; '
    'UPSERT key (sheet_source, sheet_row_num). specialist_id SET NULL on unresolved.';

COMMENT ON COLUMN training.complaint_link.training_intervention IS
    'Deroster / Retraining / Pre-evaluation / Refresher / blank. Triggers '
    'downstream training.event row when intervention != blank.';

-- ===========================================================================
-- 3. Ownership
-- ===========================================================================
ALTER TABLE training.vpp_mp_event   OWNER TO voc_training;
ALTER TABLE training.complaint_link OWNER TO voc_training;
ALTER SEQUENCE training.vpp_mp_event_vpp_event_id_seq   OWNER TO voc_training;
ALTER SEQUENCE training.complaint_link_link_id_seq      OWNER TO voc_training;

-- ===========================================================================
-- 4. GRANTs -- single-writer canon
--    Writer: voc_training (both tables)
--    Readers: voc_orchestrator + fan-out (mirror mig 060)
-- ===========================================================================

-- Writer (full table privileges)
GRANT SELECT, INSERT, UPDATE, DELETE ON training.vpp_mp_event   TO voc_training;
GRANT SELECT, INSERT, UPDATE, DELETE ON training.complaint_link TO voc_training;
GRANT USAGE, SELECT ON SEQUENCE training.vpp_mp_event_vpp_event_id_seq TO voc_training;
GRANT USAGE, SELECT ON SEQUENCE training.complaint_link_link_id_seq    TO voc_training;

-- Reader fan-out (mirror mig 060) -- every voc_* role gets SELECT
GRANT SELECT ON training.vpp_mp_event, training.complaint_link TO
    voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
    voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
    voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
    voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
    voc_customer_360;

ALTER DEFAULT PRIVILEGES FOR ROLE voc_training IN SCHEMA training
    GRANT SELECT ON TABLES TO
        voc_orchestrator, voc_llm_extract, voc_case_summary, voc_specialist_sync,
        voc_sheet_sync, voc_freshdesk_webhook, voc_pattern_detect, voc_stt_worker,
        voc_cdr_import, voc_email_dispatch, voc_coc_catalog, voc_hub_org,
        voc_request_journey, voc_penalty, voc_roster, voc_nps, voc_specialist_360,
        voc_customer_360;

-- ===========================================================================
-- 5. Lock down PUBLIC
-- ===========================================================================
REVOKE ALL ON training.vpp_mp_event   FROM PUBLIC;
REVOKE ALL ON training.complaint_link FROM PUBLIC;

-- ===========================================================================
-- 6. Self-record
-- ===========================================================================
INSERT INTO migrations.applied(name)
    VALUES ('073_training_bridges_init')
    ON CONFLICT DO NOTHING;

COMMIT;
