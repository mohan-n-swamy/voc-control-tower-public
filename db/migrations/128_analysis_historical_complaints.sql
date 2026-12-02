-- 128_analysis_historical_complaints.sql
-- Raw ingest of both VOC Google Sheets — all 27 columns stored as TEXT.
-- Sheet 1: 1EXAMPLE_SHEET_ID_00000000000000000000000000 (tab "Customer VOC", ~9092 rows)
-- Sheet 2: 1EXAMPLE_SHEET_ID_00000000000000000000000000 (tab "Sheet1", ~5677 rows)
-- Purpose: analysis only — no transforms, no FK constraints, every cell preserved.
-- Writer: tools/ingest_voc_sheets.py (one-shot, idempotent on re-run)

BEGIN;

CREATE SCHEMA IF NOT EXISTS analysis;

CREATE TABLE IF NOT EXISTS analysis.historical_complaints (
    id                   BIGSERIAL PRIMARY KEY,
    -- provenance
    sheet_id             TEXT NOT NULL,   -- spreadsheet ID (locked constant)
    sheet_tab            TEXT NOT NULL,   -- tab name as read from API
    sheet_row_num        INT  NOT NULL,   -- 1-based row in sheet (row 1 = header)
    -- all 27 sheet columns stored verbatim as TEXT
    date_raw             TEXT,
    complaint_source     TEXT,
    ticket_id            TEXT,
    ticket_link          TEXT,
    request_id           TEXT,
    request_link         TEXT,
    channel              TEXT,
    order_source         TEXT,
    customer_name        TEXT,
    customer_contact     TEXT,
    date_of_connect      TEXT,
    month_raw            TEXT,
    resolution_date      TEXT,
    ticket_closure_date  TEXT,
    complaint_summary    TEXT,
    complaint_details    TEXT,
    complaint_identifier TEXT,
    voc_category         TEXT,
    voc_subcategory      TEXT,
    fatal                TEXT,
    issue_identified     TEXT,
    error_flag           TEXT,
    corrective_action    TEXT,
    status               TEXT,
    city                 TEXT,
    week_start           TEXT,
    subcategory          TEXT,
    rca_categories       TEXT,
    -- metadata
    ingested_at          TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (sheet_id, sheet_row_num)
);

CREATE INDEX IF NOT EXISTS idx_hc_sheet_id     ON analysis.historical_complaints(sheet_id);
CREATE INDEX IF NOT EXISTS idx_hc_ticket_id    ON analysis.historical_complaints(ticket_id);
CREATE INDEX IF NOT EXISTS idx_hc_request_id   ON analysis.historical_complaints(request_id);
CREATE INDEX IF NOT EXISTS idx_hc_date         ON analysis.historical_complaints(date_raw);
CREATE INDEX IF NOT EXISTS idx_hc_category     ON analysis.historical_complaints(voc_category);
CREATE INDEX IF NOT EXISTS idx_hc_city         ON analysis.historical_complaints(city);

-- voc_orchestrator: read + write (ingest script + future API queries)
GRANT USAGE                   ON SCHEMA analysis                                      TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE  ON analysis.historical_complaints                       TO voc_orchestrator;
GRANT USAGE, SELECT           ON SEQUENCE analysis.historical_complaints_id_seq       TO voc_orchestrator;

INSERT INTO migrations.applied(name)
VALUES ('128_analysis_historical_complaints')
    ON CONFLICT DO NOTHING;

COMMIT;
