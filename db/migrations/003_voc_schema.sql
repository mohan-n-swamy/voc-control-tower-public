-- 003_voc_schema.sql
-- voc schema: complaint table (Phase 0 slim + Phase 1 extensions) + sheet_sync_run.
-- Sole writer: voc_sheet_sync (grants in 008_roles_and_grants.sql).
-- freshdesk-webhook also writes complaint on receipt (see grants).

CREATE SCHEMA IF NOT EXISTS voc;

-- ============================================================
-- voc.complaint — lifted from voc-dashboard SQLite; extended for Phase 1
-- Columns from voc-sheet-schema.md mapping (slim Phase 0 + Stage-1 extension cols).
-- ============================================================
CREATE TABLE IF NOT EXISTS voc.complaint (
    complaint_id            BIGSERIAL PRIMARY KEY,
    request_id              TEXT,
    ticket_id               TEXT UNIQUE,
    date                    DATE,
    channel                 TEXT,
    category                TEXT,
    subcategory             TEXT,
    city                    TEXT,
    source                  TEXT,                       -- 'freshdesk' / 'nps_callback' / 'sheet_import'
    test_identifier         TEXT,
    sheet_source            TEXT,
    sheet_row_num           INT,
    complaint_summary       TEXT,
    complaint_details       TEXT,
    issue_identified        TEXT,
    ticket_closure_date     DATE,
    error_flag              TEXT,
    fatal                   TEXT,
    corrective_action       TEXT,
    status                  TEXT,
    rca_categories          TEXT,
    specialist_id               BIGINT REFERENCES specialist.master(specialist_id),
    -- Stage-1 NPS callback linkage (§9.1 ALTER additions, included at table creation)
    source_extraction_id    BIGINT,                     -- FK to nps.extraction added after migration 004
    sheet_appended_at       TIMESTAMPTZ,
    sheet_appended_row      INT,
    sheet_reconciled_at     TIMESTAMPTZ,
    inserted_at             TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(sheet_source, sheet_row_num)
);

CREATE INDEX IF NOT EXISTS idx_complaint_request ON voc.complaint(request_id);
CREATE INDEX IF NOT EXISTS idx_complaint_date ON voc.complaint(date);
CREATE INDEX IF NOT EXISTS idx_complaint_specialist ON voc.complaint(specialist_id);
CREATE INDEX IF NOT EXISTS idx_complaint_category ON voc.complaint(category);

-- ============================================================
-- voc.sheet_sync_run — audit log for voc-sheet-sync cron runs
-- ============================================================
CREATE TABLE IF NOT EXISTS voc.sheet_sync_run (
    run_id          BIGSERIAL PRIMARY KEY,
    mode            TEXT NOT NULL,                      -- 'append' / 'reconcile'
    started_at      TIMESTAMPTZ DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    extraction_id   BIGINT,                             -- if mode='append'
    rows_appended   INT,
    rows_reconciled INT,
    drift_count     INT,                                -- reconcile mode: rows where Sheet != Postgres
    status          TEXT NOT NULL DEFAULT 'running',    -- running / ok / partial / error
    error           TEXT
);

INSERT INTO migrations.applied(name) VALUES ('003_voc_schema') ON CONFLICT DO NOTHING;
