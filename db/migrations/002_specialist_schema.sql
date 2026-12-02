-- 002_specialist_schema.sql
-- specialist schema: master, master_history, event, scorecard, scorecard_schema_log,
-- name_resolver_unresolved.
-- Sole writer: voc_specialist_sync (grants in 008_roles_and_grants.sql).

CREATE SCHEMA IF NOT EXISTS specialist;

-- ============================================================
-- specialist.master — canonical FieldSpecialist record (SCD2 on tracked cols)
-- ============================================================
CREATE TABLE IF NOT EXISTS specialist.master (
    specialist_id               BIGINT PRIMARY KEY,
    emp_id                  TEXT,
    name_canonical          TEXT NOT NULL,
    name_variants           TEXT[] DEFAULT '{}',
    mobile_number           TEXT,                       -- 10-digit normalized
    mobile_raw              TEXT,
    address_line            TEXT,                       -- HR-CSV-sourced full street address
    address_city            TEXT,                       -- parsed; falls back to city_code
    address_pincode         TEXT,                       -- 6-digit Indian pincode
    address_state           TEXT,                       -- parsed
    photo_url               TEXT,
    dob                     DATE,
    doj                     DATE,
    sub_function            TEXT,
    hub_id                  BIGINT,
    hub_name                TEXT,
    city_code               TEXT,
    -- Employment shape
    is_pte                  BOOLEAN,                    -- Is Part-Time Employee; FALSE = full-time
    employment_type         TEXT,                       -- 'full_time' | 'part_time' | 'contractor' | 'unknown'
    is_off                  BOOLEAN,                    -- off-duty / inactive flag from specialist
    -- Hub Manager (HMO)
    hmo_emp_id              TEXT,
    hmo_name                TEXT,
    hmo_email               TEXT,
    -- Shift assignment (Stage-2 sync from RAW.PROD_DISPATCH_API)
    shift_name              TEXT,                       -- 'Morning' | 'Evening' | 'Night' | 'Split'
    shift_start_time        TIME,
    shift_end_time          TIME,
    shift_synced_at         TIMESTAMPTZ,
    -- Employment state
    is_deleted              BOOLEAN DEFAULT FALSE,
    manager_emp_id          TEXT,
    manager_email           TEXT,
    status                  TEXT,                       -- active / probation / abscond / leaver / derostered
    leaver_date             DATE,
    -- Roster state (auto-deroster on >=3 VPP violations)
    is_rostered             BOOLEAN DEFAULT TRUE,
    rostered_last_synced_at TIMESTAMPTZ,
    derostered_at           TIMESTAMPTZ,
    derostered_reason       TEXT,                       -- 'vpp_3x_auto' | 'integrity_violation' | 'leaver' | 'manual'
    derostered_action_id    BIGINT,                     -- FK to quality.action (Stage 3); nullable
    derostered_verified     BOOLEAN DEFAULT FALSE,
    -- Sync watermarks
    snowflake_synced_at     TIMESTAMPTZ,
    hr_csv_synced_at        TIMESTAMPTZ,
    extra                   JSONB DEFAULT '{}'::jsonb,
    created_at              TIMESTAMPTZ DEFAULT NOW(),
    updated_at              TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_master_status ON specialist.master(status);
CREATE INDEX IF NOT EXISTS idx_master_hub ON specialist.master(hub_id);
CREATE INDEX IF NOT EXISTS idx_master_mobile ON specialist.master(mobile_number);
CREATE INDEX IF NOT EXISTS idx_master_pincode ON specialist.master(address_pincode);
CREATE INDEX IF NOT EXISTS idx_master_rostered ON specialist.master(is_rostered);
CREATE INDEX IF NOT EXISTS idx_master_deroster_unverified ON specialist.master(derostered_at)
    WHERE derostered_at IS NOT NULL AND derostered_verified = FALSE;
-- pg_trgm index for name_resolver fuzzy matching
CREATE INDEX IF NOT EXISTS idx_master_name_trgm ON specialist.master USING gin (name_canonical gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_master_variants ON specialist.master USING gin (name_variants);

-- ============================================================
-- specialist.master_history — SCD2 audit for tracked columns
-- (hub_id, status, doj, leaver_date)
-- ============================================================
CREATE TABLE IF NOT EXISTS specialist.master_history (
    history_id  BIGSERIAL PRIMARY KEY,
    specialist_id   BIGINT NOT NULL REFERENCES specialist.master(specialist_id) ON DELETE CASCADE,
    column_name TEXT NOT NULL,                          -- 'hub_id' / 'status' / 'doj' / 'leaver_date'
    old_value   TEXT,
    new_value   TEXT,
    valid_from  TIMESTAMPTZ NOT NULL,
    valid_to    TIMESTAMPTZ,                            -- NULL = current
    source      TEXT
);

CREATE INDEX IF NOT EXISTS idx_master_history_specialist ON specialist.master_history(specialist_id, column_name, valid_from DESC);

-- ============================================================
-- specialist.event — append-only event log
-- ============================================================
CREATE TABLE IF NOT EXISTS specialist.event (
    event_id      BIGSERIAL PRIMARY KEY,
    specialist_id     BIGINT NOT NULL REFERENCES specialist.master(specialist_id) ON DELETE CASCADE,
    event_type    TEXT NOT NULL,
    event_subtype TEXT,
    event_date    DATE NOT NULL,
    payload       JSONB DEFAULT '{}'::jsonb,
    source        TEXT NOT NULL,                        -- 'specialist_sync' / 'llm-extract-worker' / 'pattern-detect' / 'manual'
    source_id     TEXT,
    case_id       BIGINT,                               -- nullable; FK to quality.action (Stage 3)
    inserted_at   TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(specialist_id, event_type, event_date, source_id)
);

CREATE INDEX IF NOT EXISTS idx_event_specialist ON specialist.event(specialist_id, event_date DESC);
CREATE INDEX IF NOT EXISTS idx_event_type ON specialist.event(event_type, event_date DESC);

-- ============================================================
-- specialist.scorecard — Snowflake SPECIALIST_SCORECARD mirror
-- Schema partially pre-defined; remainder introspected by specialist-sync worker.
-- ============================================================
CREATE TABLE IF NOT EXISTS specialist.scorecard (
    -- canonical / known columns (introspector preserves these names)
    request_id          TEXT NOT NULL,
    specialist_id           BIGINT REFERENCES specialist.master(specialist_id),
    patient_number      TEXT,                           -- customer phone (PII)
    patient_name        TEXT,                           -- customer name (PII)
    scheduled_at        TIMESTAMPTZ,
    arrived_time        TIMESTAMPTZ,
    collection_type     INT,                            -- 1 = at-home, 2 = ServiceHub
    task_status         INT,                            -- 3 = active/done, 10 = cancelled
    created_at_sf       TIMESTAMPTZ,                    -- source CREATED_AT
    deleted_at_sf       TIMESTAMPTZ,                    -- source DELETED_AT (NULL = active)
    -- VPP-related fields
    vpp_scale_value     INT,                            -- 0-3 if answered, NULL if not
    vpp_scale_answered  BOOLEAN,
    vpp_pain_flag       BOOLEAN,
    vpp_hematoma_flag   BOOLEAN,
    -- introspected payload — any column NOT pre-listed lands here
    extra               JSONB DEFAULT '{}'::jsonb,
    -- sync meta
    sync_inserted_at    TIMESTAMPTZ DEFAULT NOW(),
    sync_updated_at     TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (request_id, specialist_id)
);

CREATE INDEX IF NOT EXISTS idx_scorecard_specialist_date ON specialist.scorecard(specialist_id, created_at_sf DESC);
CREATE INDEX IF NOT EXISTS idx_scorecard_request ON specialist.scorecard(request_id);
CREATE INDEX IF NOT EXISTS idx_scorecard_patient_phone ON specialist.scorecard(patient_number);
CREATE INDEX IF NOT EXISTS idx_scorecard_vpp_pain ON specialist.scorecard(vpp_pain_flag) WHERE vpp_pain_flag IS TRUE;
CREATE INDEX IF NOT EXISTS idx_scorecard_collection_type ON specialist.scorecard(collection_type, created_at_sf DESC);
-- GIN on extra for ad-hoc queries on introspected fields
CREATE INDEX IF NOT EXISTS idx_scorecard_extra_gin ON specialist.scorecard USING gin(extra);

-- ============================================================
-- specialist.scorecard_schema_log — records DESCRIBE TABLE results
-- ============================================================
CREATE TABLE IF NOT EXISTS specialist.scorecard_schema_log (
    log_id          BIGSERIAL PRIMARY KEY,
    introspected_at TIMESTAMPTZ DEFAULT NOW(),
    columns         JSONB NOT NULL,                     -- [{name, type, ordinal, nullable}, ...]
    column_count    INT NOT NULL,
    diff_from_prev  JSONB,                              -- added/removed columns vs prior introspection
    notes           TEXT
);

-- ============================================================
-- specialist.name_resolver_unresolved — manual-review queue for misses
-- ============================================================
CREATE TABLE IF NOT EXISTS specialist.name_resolver_unresolved (
    raw_name            TEXT NOT NULL,
    source              TEXT NOT NULL,                  -- which caller hit this
    occurrences         INT DEFAULT 1,
    last_seen           TIMESTAMPTZ DEFAULT NOW(),
    resolved_specialist_id  BIGINT,                         -- manual fixup; no FK to allow nullable
    resolved_at         TIMESTAMPTZ,
    resolved_by         TEXT,
    PRIMARY KEY (raw_name, source)
);

INSERT INTO migrations.applied(name) VALUES ('002_specialist_schema') ON CONFLICT DO NOTHING;
