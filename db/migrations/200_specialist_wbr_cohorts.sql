CREATE SCHEMA IF NOT EXISTS specialist_wbr;

-- E20 cohort
CREATE TABLE specialist_wbr.cohort (
  cohort_id        BIGSERIAL PRIMARY KEY,
  cohort_name      TEXT NOT NULL,
  cohort_type      TEXT NOT NULL,          -- entity 38 vocabulary: hematoma|painful_prick_vpp|paediatric|difficult_vein|geriatric|post_induction_refresher
  metric_id        TEXT NOT NULL,          -- entity 28, the metric this cohort exists to move
  owning_team      TEXT,
  badge_color      TEXT NOT NULL,          -- R18
  badge_label      TEXT NOT NULL,          -- R18
  description      TEXT,
  state_code       INT  NOT NULL DEFAULT 2010,
  created_by       TEXT NOT NULL,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  superseded_by_cohort_id BIGINT
);
ALTER TABLE specialist_wbr.cohort
  ADD CONSTRAINT cohort_state_chk CHECK (state_code BETWEEN 2010 AND 2070);

-- E21 cohort_wave  natural key (cohort_id, wave_no)
CREATE TABLE specialist_wbr.cohort_wave (
  wave_id                BIGSERIAL PRIMARY KEY,
  cohort_id              BIGINT NOT NULL REFERENCES specialist_wbr.cohort,
  wave_no                INT   NOT NULL,
  delivery_mode          TEXT  NOT NULL,   -- from TrainingAcademy.course_config: 'online' | 'in_person' (R59)
  selection_window_start DATE NOT NULL,    -- CHECK >= DATE '2026-01-01' (R5)
  selection_window_end   DATE NOT NULL,
  selection_rule         TEXT  NOT NULL,   -- the literal predicate, stored, not remembered
  trained_on             DATE,             -- the pivot date; set at close (NOM-4)
  member_count           INT   NOT NULL DEFAULT 0,
  baseline_window        INTERVAL NOT NULL DEFAULT '12 weeks',
  outcome_window         INTERVAL NOT NULL DEFAULT '12 weeks',
  created_by             TEXT NOT NULL,
  created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
  closed_at              TIMESTAMPTZ,
  supersedes_wave_id     BIGINT REFERENCES specialist_wbr.cohort_wave,
  superseded_by_wave_id  BIGINT REFERENCES specialist_wbr.cohort_wave,
  state_code             INT NOT NULL DEFAULT 2110,
  CONSTRAINT wave_state_chk      CHECK (state_code BETWEEN 2110 AND 2180),
  CONSTRAINT wave_window_chk     CHECK (selection_window_start <= selection_window_end),
  CONSTRAINT wave_noholdout_chk  CHECK (TRUE)  -- R36: there IS no hold-out column; constraint documented, not created
);
CREATE UNIQUE INDEX wave_natkey ON specialist_wbr.cohort_wave (cohort_id, wave_no);
ALTER TABLE specialist_wbr.cohort_wave
  ADD CONSTRAINT wave_floor_chk CHECK (selection_window_start >= DATE '2026-01-01');

-- E22 cohort_member  natural key (wave_id, specialist_id, joined_at), append-only E5
CREATE TABLE specialist_wbr.cohort_member (
  member_id         BIGSERIAL PRIMARY KEY,
  wave_id           BIGINT NOT NULL REFERENCES specialist_wbr.cohort_wave,
  cohort_id         BIGINT NOT NULL REFERENCES specialist_wbr.cohort,
  specialist_id         BIGINT NOT NULL,       -- resolved via specialist_360.identity
  joined_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  left_at           TIMESTAMPTZ,           -- NULL = still a member / still a listed candidate
  nomination_source TEXT NOT NULL,         -- 'screen_nominated' | 'uploaded' | 'promoted_from_prior_wave'
  not_selected_reason_code TEXT,           -- closed list: 'below_n_floor' | 'exited' | 'already_in_cohort' | 'other'
  not_selected_reason_text TEXT,           -- required iff code = 'other'
  baseline_rate     NUMERIC,
  baseline_n        INT,
  outcome_rate      NUMERIC,
  outcome_n         INT,
  recurred          BOOLEAN,
  added_by          TEXT NOT NULL,
  confirmed_by      TEXT,
  confirmed_at      TIMESTAMPTZ,
  state_code        INT NOT NULL DEFAULT 2210,
  CONSTRAINT member_state_chk CHECK (state_code BETWEEN 2210 AND 2270),
  CONSTRAINT member_reason_chk CHECK (
    (not_selected_reason_code IS NULL) OR
    (not_selected_reason_code <> 'other' AND not_selected_reason_text IS NULL) OR
    (not_selected_reason_code = 'other' AND not_selected_reason_text IS NOT NULL))
);
CREATE UNIQUE INDEX member_natkey ON specialist_wbr.cohort_member (wave_id, specialist_id, joined_at);

-- E23 intervention (shared with V2-specialist/V2-LOG; this pack creates the table, writes only at close)
CREATE TABLE specialist_wbr.intervention (
  intervention_id  BIGSERIAL PRIMARY KEY,
  specialist_id        BIGINT NOT NULL,
  occurred_on      DATE NOT NULL,          -- = trained_on when source='cohort' (ITV-2)
  type             TEXT NOT NULL,          -- = TrainingAcademy.course_config.course_name (R65)
  remark           TEXT,                   -- required for non-certifying kinds
  cohort_id        BIGINT REFERENCES specialist_wbr.cohort,
  wave_id          BIGINT REFERENCES specialist_wbr.cohort_wave,
  trainer_id       BIGINT,                 -- nullable: no screen moves trainer states (GAP-P6)
  attendance_id    BIGINT,                 -- set when emitted by a Training session (41/42)
  source           TEXT NOT NULL CHECK (source IN ('cohort','in_person','mple')),  -- R65/R66, the only three
  logged_by        TEXT NOT NULL,
  logged_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  supersedes_id    BIGINT REFERENCES specialist_wbr.intervention,
  superseded_by_id BIGINT REFERENCES specialist_wbr.intervention,
  void_reason      TEXT,
  state_code       INT NOT NULL DEFAULT 2310,
  CONSTRAINT intervention_state_chk CHECK (state_code BETWEEN 2310 AND 2370)
);

CREATE TABLE specialist_wbr.state_code (
  state_code     SMALLINT PRIMARY KEY,   -- 2210
  place_code     SMALLINT NOT NULL,      -- 22
  place_alias    TEXT NOT NULL,          -- 'cohort_member'   (mutable)
  state_alias    TEXT NOT NULL,          -- 'Active'          (mutable; rename = admin row edit)
  universal_yy   SMALLINT NOT NULL,      -- 20 (= universal state this code maps to; 80 = place-specific)
  description    TEXT NOT NULL,
  sort_order     SMALLINT NOT NULL,
  active         BOOLEAN NOT NULL DEFAULT true,
  effective_from DATE NOT NULL
);

INSERT INTO specialist_wbr.state_code
  (state_code, place_code, place_alias,    state_alias,               universal_yy, description, sort_order, effective_from) VALUES
  -- 20 cohort
  (2010, 20, 'cohort',        'Provisional', 10, 'created, not yet confirmed', 1, DATE '2026-01-01'),
  (2020, 20, 'cohort',        'Active',      20, 'owns live waves',            2, DATE '2026-01-01'),
  (2030, 20, 'cohort',        'Inactive',    30, 'no live waves',              3, DATE '2026-01-01'),
  (2040, 20, 'cohort',        'Suspended',   40, 'excluded from verdicts, exclusion stated', 4, DATE '2026-01-01'),
  (2050, 20, 'cohort',        'Archived',    50, 'programme closed',           5, DATE '2026-01-01'),
  (2060, 20, 'cohort',        'Superseded',  60, 'replaced by a later cohort', 6, DATE '2026-01-01'),
  (2070, 20, 'cohort',        'Purged',      70, 'removed under DPDPA',        7, DATE '2026-01-01'),
  -- 21 cohort_wave (2180 is place-specific: ENTITY-MODEL.md §5.4, universal_yy=80)
  (2110, 21, 'cohort_wave',   'Provisional',             10, 'draft, members not confirmed', 1, DATE '2026-01-01'),
  (2120, 21, 'cohort_wave',   'Active',                  20, 'confirming members',           2, DATE '2026-01-01'),
  (2130, 21, 'cohort_wave',   'Inactive',                30, 'shelved before training',      3, DATE '2026-01-01'),
  (2140, 21, 'cohort_wave',   'Suspended',               40, 'excluded from verdicts, exclusion stated', 4, DATE '2026-01-01'),
  (2150, 21, 'cohort_wave',   'Archived (closed)',       50, 'closed; batch emitted',        5, DATE '2026-01-01'),
  (2160, 21, 'cohort_wave',   'Superseded',              60, 're-run as a new wave row',     6, DATE '2026-01-01'),
  (2170, 21, 'cohort_wave',   'Purged',                  70, 'removed under DPDPA',          7, DATE '2026-01-01'),
  (2180, 21, 'cohort_wave',   'Awaiting outcome window', 80, 'trained; verdict withheld until the window elapses (not 2130)', 8, DATE '2026-01-01'),
  -- 22 cohort_member
  (2210, 22, 'cohort_member', 'Provisional', 10, 'on the candidate list, not committed', 1, DATE '2026-01-01'),
  (2220, 22, 'cohort_member', 'Active',      20, 'confirmed member of the wave',   2, DATE '2026-01-01'),
  (2230, 22, 'cohort_member', 'Inactive',    30, 'left/not selected before training — the natural comparator', 3, DATE '2026-01-01'),
  (2240, 22, 'cohort_member', 'Suspended',   40, 'excluded from the verdict (e.g. exited the company), exclusion stated', 4, DATE '2026-01-01'),
  (2250, 22, 'cohort_member', 'Archived',    50, 'wave closed',                    5, DATE '2026-01-01'),
  (2260, 22, 'cohort_member', 'Superseded',  60, 'membership row corrected — new row appended', 6, DATE '2026-01-01'),
  (2270, 22, 'cohort_member', 'Purged',      70, 'removed under DPDPA',            7, DATE '2026-01-01'),
  -- 23 intervention
  (2310, 23, 'intervention',  'Provisional', 10, 'staged, not yet in effect', 1, DATE '2026-01-01'),
  (2320, 23, 'intervention',  'Active',      20, 'in effect',                 2, DATE '2026-01-01'),
  (2330, 23, 'intervention',  'Inactive',    30, 'ended',                     3, DATE '2026-01-01'),
  (2340, 23, 'intervention',  'Suspended',   40, 'excluded from the verdict, exclusion stated', 4, DATE '2026-01-01'),
  (2350, 23, 'intervention',  'Archived',    50, 'outcome window elapsed',    5, DATE '2026-01-01'),
  (2360, 23, 'intervention',  'Superseded',  60, 'corrected by a later intervention', 6, DATE '2026-01-01'),
  (2370, 23, 'intervention',  'Purged',      70, 'removed under DPDPA',       7, DATE '2026-01-01');

CREATE OR REPLACE VIEW specialist_wbr.latest_course_wave AS
SELECT DISTINCT ON (employee_code, training_name)
       employee_code, training_name, ladder_level, completed_at, due_date, is_mandatory
  FROM TrainingAcademy.learner_course_snapshot
 ORDER BY employee_code, training_name, assigned_at DESC;
-- certified := ladder_level IN ('completed','expert_certified')   (METRIC-REGISTRY certification-coverage:533-541)
-- NEVER reads is_latest_wave (RF-16); never reads avg_score_pct.

-- [W1 patch P1: ledger self-registration moved to end of file (repo contract CLAUDE.md:370-375)]
INSERT INTO migrations.applied(name) VALUES ('200_specialist_wbr_cohorts') ON CONFLICT DO NOTHING;
