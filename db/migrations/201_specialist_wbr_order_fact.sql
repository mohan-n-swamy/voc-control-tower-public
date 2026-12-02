-- 201_specialist_wbr_order_fact.sql — FieldSpecialist 360 v2 (spec 217), entity 30 (ENTITY-MODEL.md §30).
--
-- R7: ONE nightly-built order-grain fact table, 1 Jan 2026 onward. Every screen, drill and
-- export reads it. R1 stands for rollups: no other new layer exists.
-- Grain: one row per (request_id, specialist_id) — the metric registry's event uniqueness
-- (build_wbr_definitions.py:98: two FieldSpecialist can legitimately file on one request; never
-- collapse by REQUEST_ID alone). ENTITY-MODEL §30 says "PK request_id"; that PK is impossible
-- against the byte-locked definitions, so the pack reconciles it here (lld.md §Reconciliation
-- R-1): composite PK + denominator_specialist_id = MAX(specialist_id) per request (orders-specialist-link).
-- Bucket column: created_at (= SPECIALIST_SCORECARD.CREATED_AT, registry §Locked definitions);
-- e_date is its IST calendar date and is the ONLY window column screens may filter on.
-- R42: test entities never land here — the build excludes them; the CHECK on is_test proves it.
-- R5: e_date >= 2026-01-01 is a table constraint, not a query convention.
BEGIN;

CREATE SCHEMA IF NOT EXISTS specialist_wbr;

CREATE TABLE specialist_wbr.order_fact (
  -- Event
  request_id               TEXT        NOT NULL,             -- specialist.scorecard.request_id (alnum, city prefix, e.g. HYD1002036)
  specialist_id                BIGINT      NOT NULL,             -- the FieldSpecialist on this scorecard event
  alnum_request_id         TEXT        NOT NULL,             -- = request_id; R4 field name kept
  request_id_numeric       BIGINT,                           -- request_journey.journey.request_id_numeric, else prefix-strip
  created_at               TIMESTAMPTZ NOT NULL,             -- scorecard.created_at_sf — THE bucket column (registry)
  completed_at             TIMESTAMPTZ,                      -- customer_360.order_patient.order_completed_at (NULL when unjoined)
  e_date                   DATE        NOT NULL,             -- (created_at AT TIME ZONE 'Asia/Kolkata')::date — the window column
  task_completed_on        DATE,                             -- scorecard.extra->>'E_DATE' (registry: task-completion date, reference only)
  task_status              SMALLINT    NOT NULL,             -- 3 completed · 10 cancelled (Snowflake constant; E1 external-standard carve-out)
  -- FieldSpecialist
  emp_id                   TEXT,
  name                     TEXT        NOT NULL,
  tenure_months            INT,                              -- months between specialist.master.doj and e_date; NULL when doj unknown
  doj                      DATE,
  -- Placement (as of event date: roster.daily, else specialist.master)
  hub_id                   BIGINT,
  hub_name                 TEXT,
  city                     TEXT,                             -- hub_org.city.city_code; DEL is reported as GGN downstream (registry city-normalisation)
  channel                  TEXT,                             -- 'At-Home' | 'ServiceHub' | 'e-Clinic' (e-Clinic only after MEA-7)
  collection_type          TEXT,                             -- raw scorecard.collection_type::text (locked int map, never re-derived)
  -- Leadership (R38/R40: HMO from the hub register; Area / Logistic Manager by hierarchy position)
  hmo_specialist_id            BIGINT,
  hmo_name                 TEXT,
  hmo_emp_id               TEXT,
  area_manager_name        TEXT,
  area_manager_emp_id      TEXT,
  -- Signal (survey-sourced; nps.response latest per request×specialist)
  nps                      SMALLINT,
  needle_prick_experience  TEXT,
  prick_count              TEXT,
  is_painful               BOOLEAN     NOT NULL DEFAULT FALSE,   -- scorecard.vpp_pain_flag (worst-3 Wong-Baker mirror)
  is_mpp                   BOOLEAN     NOT NULL DEFAULT FALSE,   -- prick_count = 'MoreThanTwo' only
  nps_lte3                 BOOLEAN     NOT NULL DEFAULT FALSE,   -- nps IS NOT NULL AND nps <= 3
  is_hematoma              BOOLEAN,                              -- NULL until MEA-4 (Customer VOC sheet ingest) lands
  hematoma_wire_state      TEXT        NOT NULL DEFAULT 'needs_live_wire' CHECK (hematoma_wire_state IN ('needs_live_wire','live')),
  feedback_comment         TEXT,
  -- Patient
  patient_age              SMALLINT,
  age_segment              TEXT        CHECK (age_segment IS NULL OR age_segment IN ('paediatric','geriatric','neither')),
  -- Governance
  grooming_violation_count INT         NOT NULL DEFAULT 0,      -- penalty.event category='grooming', is_active, same penalty_date
  penalty_issue_type       TEXT,                                 -- FATAL|NON_FATAL|ATTITUDE|INTEGRITY, '|'-joined when several
  -- Complaint
  voc_case_id              BIGINT,
  case_status              TEXT,                                 -- voc_complaints.case.pipeline_status
  -- Cohort (membership as of the event date — ENTITY-MODEL §22, never current membership)
  cohort_id                BIGINT,
  cohort_name              TEXT,
  wave_id                  BIGINT,
  wave                     TEXT,                                 -- wave_no as text
  trained_at               DATE,                                 -- cohort_wave.trained_on
  in_cohort_at_event_time  BOOLEAN     NOT NULL DEFAULT FALSE,
  -- Difficult vein (entity 24/25 feeds — MEA-5 / MEA-6 probe-blocked)
  is_dv_flagged            BOOLEAN,
  is_dv_reschedule         BOOLEAN,
  dv_wire_state            TEXT        NOT NULL DEFAULT 'needs_live_wire' CHECK (dv_wire_state IN ('needs_live_wire','live')),
  -- PII (the only patient-contact field; reveal goes through POST /v1/specialist/{id}/reveal-pii)
  patient_number_masked    TEXT,
  -- Denominator attribution + integrity
  denominator_specialist_id    BIGINT,                               -- MAX(specialist_id) per request_id (registry orders-specialist-link)
  multi_specialist_on_request  BOOLEAN     NOT NULL DEFAULT FALSE,   -- R55: >1 FieldSpecialist on the request
  is_test                  BOOLEAN     NOT NULL DEFAULT FALSE CHECK (is_test = FALSE),  -- ban-the-shape: R42 exclusion is at build; no test row can exist
  state_code               SMALLINT    NOT NULL DEFAULT 3020 CHECK (state_code BETWEEN 3010 AND 3070),
  partition_month          DATE        GENERATED ALWAYS AS (date_trunc('month', e_date::timestamp)::date) STORED,
  built_run_id             BIGINT,                               -- specialist_wbr.build_run.run_id (C15a table); NULL on the first build before C15a
  built_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (request_id, specialist_id),
  CONSTRAINT order_fact_r5_floor CHECK (e_date >= DATE '2026-01-01'),
  CONSTRAINT order_fact_task_status CHECK (task_status IN (3, 10))
);

CREATE INDEX idx_order_fact_e_date       ON specialist_wbr.order_fact (e_date);
CREATE INDEX idx_order_fact_specialist_date  ON specialist_wbr.order_fact (specialist_id, e_date);
CREATE INDEX idx_order_fact_hub_date     ON specialist_wbr.order_fact (hub_id, e_date);
CREATE INDEX idx_order_fact_city_date    ON specialist_wbr.order_fact (city, e_date);
CREATE INDEX idx_order_fact_hmo_date     ON specialist_wbr.order_fact (hmo_specialist_id, e_date) WHERE hmo_specialist_id IS NOT NULL;
CREATE INDEX idx_order_fact_partition    ON specialist_wbr.order_fact (partition_month);
CREATE INDEX idx_order_fact_numeric      ON specialist_wbr.order_fact (request_id_numeric) WHERE request_id_numeric IS NOT NULL;
CREATE INDEX idx_order_fact_painful      ON specialist_wbr.order_fact (e_date) WHERE is_painful;

COMMENT ON TABLE specialist_wbr.order_fact IS
  'Spec 217 entity 30 — the one nightly order-grain fact (R4/R7). Grain (request_id, specialist_id). Window column e_date (IST date of created_at). Test entities excluded at build (R42); e_date >= 2026-01-01 (R5). Denominator per FieldSpecialist = rows WHERE specialist_id = denominator_specialist_id AND task_status = 3 (scorecard basis, registry §C6 — labelled).';

-- FLOWS.md calls entity 30 specialist_wbr.enriched_order_fact; ENTITY-MODEL.md wins on the name.
-- The alias is a VIEW so slices written against the alias (V2-FLEET lld §2/§3, V2-WAVES coverage SQL)
-- resolve without editing their CODE. occurred_at = created_at for the same reason.
CREATE VIEW specialist_wbr.enriched_order_fact AS
  SELECT f.*, f.created_at AS occurred_at
  FROM specialist_wbr.order_fact f;

-- E1a state codes for places 30 (fact row) and 31 (build run) — registry shape from C8n (ENTITY-MODEL §6.3)
INSERT INTO specialist_wbr.state_code
  (state_code, place_code, place_alias, state_alias, universal_yy, description, sort_order, active, effective_from) VALUES
  (3010, 30, 'order_fact', 'Provisional', 10, 'built from an unsettled period (latest 7 days)', 1, true, DATE '2026-01-01'),
  (3020, 30, 'order_fact', 'Active',      20, 'current',                                          2, true, DATE '2026-01-01'),
  (3030, 30, 'order_fact', 'Inactive',    30, 'superseded period pending rebuild',               3, true, DATE '2026-01-01'),
  (3040, 30, 'order_fact', 'Suspended',   40, 'build failed for this partition — render degraded, never zero', 4, true, DATE '2026-01-01'),
  (3050, 30, 'order_fact', 'Archived',    50, 'settled',                                          5, true, DATE '2026-01-01'),
  (3060, 30, 'order_fact', 'Superseded',  60, 'rebuilt after a source correction',               6, true, DATE '2026-01-01'),
  (3070, 30, 'order_fact', 'Purged',      70, 'removed under a legal erasure obligation',        7, true, DATE '2026-01-01'),
  (3110, 31, 'build_run',  'Provisional', 10, 'running',                                          1, true, DATE '2026-01-01'),
  (3120, 31, 'build_run',  'Active',      20, 'succeeded, current',                               2, true, DATE '2026-01-01'),
  (3130, 31, 'build_run',  'Inactive',    30, 'partial — some partitions built',                  3, true, DATE '2026-01-01'),
  (3140, 31, 'build_run',  'Suspended',   40, 'failed — downstream screens render degraded',      4, true, DATE '2026-01-01'),
  (3150, 31, 'build_run',  'Archived',    50, 'historical run record',                            5, true, DATE '2026-01-01'),
  (3160, 31, 'build_run',  'Superseded',  60, 're-run replaced it',                               6, true, DATE '2026-01-01'),
  (3170, 31, 'build_run',  'Purged',      70, 'purged',                                           7, true, DATE '2026-01-01')
ON CONFLICT (state_code) DO NOTHING;

-- Grants: the build worker writes; the two API services read. Reader roles are granted only if
-- they exist, so the migration cannot fail on a role name (S1P0 P5 records which exist).
GRANT USAGE ON SCHEMA specialist_wbr TO voc_orchestrator;
GRANT SELECT, INSERT, UPDATE, DELETE ON specialist_wbr.order_fact TO voc_orchestrator;
GRANT SELECT ON specialist_wbr.enriched_order_fact TO voc_orchestrator;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    GRANT USAGE ON SCHEMA specialist_wbr TO voc_specialist_360;
    GRANT SELECT ON specialist_wbr.order_fact, specialist_wbr.enriched_order_fact, specialist_wbr.state_code TO voc_specialist_360;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_people') THEN
    GRANT USAGE ON SCHEMA specialist_wbr TO voc_people;
    GRANT SELECT ON specialist_wbr.state_code TO voc_people;
  END IF;
END $$;

COMMIT;

-- [W1 patch P1: ledger self-registration moved to end of file (repo contract CLAUDE.md:370-375)]
INSERT INTO migrations.applied(name) VALUES ('201_specialist_wbr_order_fact') ON CONFLICT DO NOTHING;
