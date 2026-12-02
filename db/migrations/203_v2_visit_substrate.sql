CREATE SCHEMA IF NOT EXISTS training_offline;
CREATE SCHEMA IF NOT EXISTS specialist_wbr;

-- E41 training_offline.session — sole WRITER is V2-LOG; this slice CREATES the table
CREATE TABLE training_offline.session (
  session_id          BIGSERIAL PRIMARY KEY,
  place_id            BIGINT NOT NULL,          -- hub_org.hub.hub_id or ServiceHub place id
  place_kind          TEXT NOT NULL CHECK (place_kind IN ('hub','occ','training_centre')),
  occurred_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  course_name         TEXT NOT NULL,            -- TrainingAcademy.course_config.course_name, delivery_mode=in_person
  trainer_specialist_id   BIGINT,                   -- TrainingAcademy.trainer_registry.specialist_id (12), nullable
  logged_by           TEXT NOT NULL,
  entry_mode          TEXT NOT NULL CHECK (entry_mode IN ('field','training_centre')),
  logged_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  supersedes_id       BIGINT REFERENCES training_offline.session,
  superseded_by_id    BIGINT REFERENCES training_offline.session,
  void_reason         TEXT,
  state_code          SMALLINT NOT NULL DEFAULT 4110,
  CONSTRAINT session_state_chk CHECK (state_code BETWEEN 4110 AND 4170)
);
CREATE INDEX session_place_at ON training_offline.session (place_id, occurred_at DESC)
  WHERE state_code IN (4120, 4130);

-- E42 training_offline.attendance — sole WRITER is V2-LOG
CREATE TABLE training_offline.attendance (
  attendance_id       BIGSERIAL PRIMARY KEY,
  session_id          BIGINT NOT NULL REFERENCES training_offline.session,
  specialist_id           BIGINT NOT NULL,
  attended            BOOLEAN NOT NULL DEFAULT true,
  result              TEXT CHECK (result IS NULL OR result IN ('pass','fail','done')),
  score               NUMERIC,
  remark              TEXT,
  intervention_id     BIGINT,                   -- specialist_wbr.intervention (23); set by V2-LOG
  supersedes_id       BIGINT REFERENCES training_offline.attendance,
  superseded_by_id    BIGINT REFERENCES training_offline.attendance,
  void_reason         TEXT,
  state_code          SMALLINT NOT NULL DEFAULT 4210,
  CONSTRAINT attendance_state_chk CHECK (state_code BETWEEN 4210 AND 4270),
  CONSTRAINT attendance_result_chk CHECK (
    (attended = false AND result IS NULL) OR
    (attended = true  AND result IS NOT NULL)
  )
);
CREATE UNIQUE INDEX attendance_natkey ON training_offline.attendance (session_id, specialist_id)
  WHERE superseded_by_id IS NULL;

-- E40 specialist_wbr.trainer_request — Acquire writer is V2-specialist; Retire decline/withdraw also on V2-VISIT (R58)
CREATE TABLE specialist_wbr.trainer_request (
  request_id                   BIGSERIAL PRIMARY KEY,
  specialist_id                    BIGINT NOT NULL,
  hub_id                       BIGINT,                 -- denormalised for scope filter
  city_code                    TEXT,
  reason                       TEXT NOT NULL,          -- closed vocabulary; blank rejected at Acquire
  requested_by                 TEXT NOT NULL,          -- actor email
  requested_on                 TIMESTAMPTZ NOT NULL DEFAULT now(),
  due_on                       DATE,
  routed_to_specialist_id          BIGINT,                 -- trainer; NULL = unrouted
  closed_by_intervention_id    BIGINT,                 -- set on 4050
  terminal_reason              TEXT,                   -- required on 4030/4040; 'subject_exited' on auto-withdraw
  supersedes_id                BIGINT REFERENCES specialist_wbr.trainer_request,
  superseded_by_id             BIGINT REFERENCES specialist_wbr.trainer_request,
  state_code                   SMALLINT NOT NULL DEFAULT 4020,
  created_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT trainer_request_state_chk CHECK (state_code BETWEEN 4010 AND 4070),
  CONSTRAINT trainer_request_terminal_chk CHECK (
    (state_code IN (4020, 4010) AND terminal_reason IS NULL AND closed_by_intervention_id IS NULL) OR
    (state_code = 4050 AND closed_by_intervention_id IS NOT NULL) OR
    (state_code IN (4030, 4040) AND terminal_reason IS NOT NULL) OR
    (state_code IN (4060, 4070))
  )
);
CREATE INDEX trainer_request_pending ON specialist_wbr.trainer_request (state_code, requested_on)
  WHERE state_code = 4020;
CREATE INDEX trainer_request_scope ON specialist_wbr.trainer_request (city_code, hub_id, state_code);

-- Seed state aliases into specialist_wbr.state_code if the table exists (ENTITY-MODEL §6.3);
-- else a local lookup view is acceptable until the shared registry migration lands.
INSERT INTO specialist_wbr.state_code (state_code, place_code, place_alias, state_alias, universal_yy, description, sort_order, active, effective_from)
VALUES
  (4010, 40, 'trainer_request', 'Provisional',            10, 'draft request', 1, true, DATE '2026-01-01'),
  (4020, 40, 'trainer_request', 'Active',                 20, 'pending',       2, true, DATE '2026-01-01'),
  (4030, 40, 'trainer_request', 'Inactive',               30, 'withdrawn',     3, true, DATE '2026-01-01'),
  (4040, 40, 'trainer_request', 'Suspended',              40, 'declined',      4, true, DATE '2026-01-01'),
  (4050, 40, 'trainer_request', 'Archived',               50, 'closed-by-intervention', 5, true, DATE '2026-01-01'),
  (4060, 40, 'trainer_request', 'Superseded',             60, 'superseded',    6, true, DATE '2026-01-01'),
  (4070, 40, 'trainer_request', 'Purged',                 70, 'purged',        7, true, DATE '2026-01-01')
ON CONFLICT (state_code) DO NOTHING;


CREATE OR REPLACE VIEW specialist_wbr.certification_due_v AS
WITH mandatory AS (
  SELECT tm.designation_code, tm.course_name, cc.validity_months
    FROM TrainingAcademy.training_matrix tm
    JOIN TrainingAcademy.course_config cc ON cc.course_name = tm.course_name
   WHERE tm.mandatory IS TRUE
),
mple AS (
  SELECT DISTINCT ON (s.employee_code, s.training_name)
         s.employee_code, s.training_name AS course_name,
         s.completed_at, s.ladder_level,
         'mple'::text AS stream
    FROM TrainingAcademy.learner_course_snapshot s
   ORDER BY s.employee_code, s.training_name, s.assigned_at DESC
   -- NEVER filter is_latest_wave (ENTITY-MODEL C4 / RF-16)
),
offline AS (
  SELECT DISTINCT ON (a.specialist_id, sess.course_name)
         a.specialist_id, sess.course_name,
         sess.occurred_at AS completed_at,
         a.result, a.score,
         'in_person'::text AS stream
    FROM training_offline.attendance a
    JOIN training_offline.session sess ON sess.session_id = a.session_id
   WHERE a.attended = true
     AND a.state_code = 4220
     AND sess.state_code = 4120
     AND a.superseded_by_id IS NULL
     AND sess.superseded_by_id IS NULL
   ORDER BY a.specialist_id, sess.course_name, sess.occurred_at DESC
),
-- learner→FieldSpecialist join: training.user_registry ↔ specialist_360.identity (learner_service.py:82-127 pattern)
joined AS (
  SELECT i.specialist_id, i.emp_id, m.designation_code, m.course_name, m.validity_months,
         COALESCE(o.stream, p.stream) AS stream,
         COALESCE(o.completed_at, p.completed_at) AS last_completed_at,
         o.result AS last_offline_result,
         p.ladder_level AS last_mple_level
    FROM specialist_360.identity i
    JOIN people.employee pe ON pe.specialist_id = i.specialist_id
    JOIN mandatory m ON m.designation_code = pe.designation_code  -- [W1 patch P2] STOP resolved: specialist_360.identity has no designation_code (050); real source is people.employee.designation_code (188:39), granted by 208
    LEFT JOIN offline o ON o.specialist_id = i.specialist_id AND o.course_name = m.course_name
    LEFT JOIN mple    p ON p.employee_code = i.emp_id AND p.course_name = m.course_name
   -- Active-only (Mohan, 2026-08-30). Without this the view listed leavers as certification-due.
   -- Measured on prod before the fix: 2360 of 3880 identity rows are inactive/deleted, and 42 of
   -- them carried a designation and so entered the view -- 15 of those were certified
   -- (8 completed, 7 expert_certified), i.e. leavers rendering as 'valid'. Not a harmless leak.
   WHERE i.status = 'active' AND i.is_deleted = FALSE
)
SELECT
  specialist_id, emp_id, course_name, stream,
  last_completed_at,
  CASE
    WHEN last_offline_result = 'fail' THEN 'failed'
    WHEN last_completed_at IS NULL
         AND (last_mple_level IS NULL
              OR last_mple_level NOT IN ('completed','expert_certified')) THEN 'never'
    WHEN validity_months IS NOT NULL
         AND last_completed_at + (validity_months || ' months')::interval < now() THEN 'due'
    ELSE 'valid'
  END AS due_state,                                          -- never | valid | due | failed
  CASE WHEN validity_months IS NOT NULL AND last_completed_at IS NOT NULL
       THEN (last_completed_at + (validity_months || ' months')::interval)::date
       ELSE NULL END AS expires_on,
  last_offline_result, last_mple_level, validity_months
FROM joined;

-- [W1 patch P1: ledger self-registration moved to end of file (repo contract CLAUDE.md:370-375)]
INSERT INTO migrations.applied(name) VALUES ('203_v2_visit_substrate') ON CONFLICT DO NOTHING;
