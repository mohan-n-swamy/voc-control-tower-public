-- 233_ops_tower_init.sql — Operations Control Tower substrate (spec 219).
--
-- Contract: specs/219-ops-control-tower/design/ops-tower-contract.md.
-- Writers:
--   voc_metrics_writer — the workers (src/workers/ops_tower_lab_sync.py,
--                        ops_tower_hub_sync.py): derived facts only.
--   voc_orchestrator   — voc-complaints-api /v1/ops-tower/*: reads everything,
--                        INSERTs human actions only (acks, marks, handover,
--                        change notes, exception actions). Human-action tables
--                        are append-only: no UPDATE or DELETE is granted (E5).
-- States are integer codes in ops_tower.code (E1, E1a xxyy).
BEGIN;

CREATE SCHEMA IF NOT EXISTS ops_tower;

-- ---------------------------------------------------------------- codes (E1/E1a)
CREATE TABLE ops_tower.code (
    code           SMALLINT PRIMARY KEY CHECK (code BETWEEN 1000 AND 9999),
    place          SMALLINT NOT NULL,
    place_name     TEXT     NOT NULL,
    alias          TEXT     NOT NULL,
    description    TEXT,
    sort_order     SMALLINT NOT NULL,
    active         BOOLEAN  NOT NULL DEFAULT TRUE,
    effective_from DATE     NOT NULL DEFAULT DATE '2026-09-26',
    CHECK (code / 100 = place)
);
COMMENT ON TABLE ops_tower.code IS
  'State codes for the Operations Control Tower (E1a: xxyy, xx = place). Aliases are mutable; codes are permanent.';

INSERT INTO ops_tower.code (code, place, place_name, alias, description, sort_order) VALUES
 (1101, 11, 'case',       'Watch',              'Past the order''s logistic TAT, no Missing rule met', 10),
 (1102, 11, 'case',       'Missing',            'A Missing rule fired', 20),
 (1103, 11, 'case',       'Acknowledged',       'An operator has seen it; the alarm stays red, steady', 30),
 (1104, 11, 'case',       'Searching',          'First call logged', 40),
 (1105, 11, 'case',       'Arrived',            'Every tube has an outcome and at least one arrived', 50),
 (1106, 11, 'case',       'Recollection booked','VoC booked a recollection', 60),
 (1107, 11, 'case',       'Declared lost',      'Declared lost by the shift lead', 70),
 (1108, 11, 'case',       'Closed',             'Every tube has an outcome and any VoC handoff is accepted', 80),
 (1210, 12, 'line state', 'Normal',             'Within limits', 10),
 (1220, 12, 'line state', 'Slower',             'A cycle-time rule fired this hour', 20),
 (1230, 12, 'line state', 'Stopped',            'Output under half the normal hour with a growing backlog', 30),
 (1240, 12, 'line state', 'No baseline',        'Fewer than 4 comparable hours in the baseline', 40),
 (1250, 12, 'line state', 'Quiet',              'No work in and none out this hour', 50),
 (1310, 13, 'event kind', 'Slower',             NULL, 10),
 (1320, 13, 'event kind', 'Stopped',            NULL, 20),
 (1410, 14, 'event lifecycle', 'Open',          'Signalled within the last 2 hours', 10),
 (1420, 14, 'event lifecycle', 'Closed',        '2 hours without a signal', 20),
 (1430, 14, 'event lifecycle', 'Withdrawn',     'Late data removed the signal; kept for its marks', 30),
 (1510, 15, 'acceptance verdict', 'True alarm', NULL, 10),
 (1520, 15, 'acceptance verdict', 'False alarm', NULL, 20),
 (1530, 15, 'acceptance verdict', 'Cannot tell', NULL, 30),
 (1610, 16, 'chart status', 'In limits',        NULL, 10),
 (1620, 16, 'chart status', 'Worse than limit', 'Signal on the adverse side', 20),
 (1630, 16, 'chart status', 'Better than limit','Signal on the favourable side: find out why', 30),
 (1640, 16, 'chart status', 'No baseline',      NULL, 40),
 (1710, 17, 'source health', 'Fresh',           NULL, 10),
 (1720, 17, 'source health', 'Late',            'Older than two pull cycles', 20),
 (1730, 17, 'source health', 'Down',            'Last pull failed', 30),
 (1810, 18, 'tube outcome', 'Arrived',          'Set by the system on a first-ever receipt', 10),
 (1820, 18, 'tube outcome', 'Not drawn',        NULL, 20),
 (1830, 18, 'tube outcome', 'Left behind',      NULL, 30),
 (1840, 18, 'tube outcome', 'Sent later',       NULL, 40),
 (1850, 18, 'tube outcome', 'Lost',             NULL, 50),
 (1860, 18, 'tube outcome', 'Damaged',          NULL, 60),
 (1870, 18, 'tube outcome', 'Data error',       NULL, 70),
 (1880, 18, 'tube outcome', 'Valid reason',     NULL, 80),
 (1910, 19, 'handover',     'Offered',          NULL, 10),
 (1920, 19, 'handover',     'Accepted',         NULL, 20),
 (2010, 20, 'case activity', 'Detected',        'The detector opened or grew the case', 10),
 (2015, 20, 'case activity', 'Reopened',        'A new unresolved tube, or a correction left one unresolved', 15),
 (2020, 20, 'case activity', 'Acknowledged',    NULL, 20),
 (2025, 20, 'case activity', 'Claimed',         NULL, 30),
 (2030, 20, 'case activity', 'Transferred',     NULL, 40),
 (2035, 20, 'case activity', 'Call logged',     NULL, 50),
 (2040, 20, 'case activity', 'Group call logged', NULL, 60),
 (2045, 20, 'case activity', 'Next check set',  NULL, 70),
 (2050, 20, 'case activity', 'Ticket linked',   NULL, 80),
 (2055, 20, 'case activity', 'Outcome set',     NULL, 90),
 (2060, 20, 'case activity', 'Outcome corrected', 'A new outcome that supersedes an earlier one', 100),
 (2065, 20, 'case activity', 'Handed to VoC',   NULL, 110),
 (2070, 20, 'case activity', 'VoC accepted',    NULL, 120),
 (2075, 20, 'case activity', 'Declared lost',   NULL, 130),
 (2080, 20, 'case activity', 'Arrived',         'First-ever lab receipt, set by the system', 140),
 (2085, 20, 'case activity', 'Cleared by recorded reason', 'Left the detector on a recorded reason, set by the system', 150),
 (2090, 20, 'case activity', 'Closed',          NULL, 160),
 (2095, 20, 'case activity', 'Recollection booked', NULL, 170),
 (2210, 22, 'voc handoff',  'Not needed',       NULL, 10),
 (2220, 22, 'voc handoff',  'Handed off',       'Waiting for VoC to accept', 20),
 (2230, 22, 'voc handoff',  'Accepted',         NULL, 30);

-- ---------------------------------------------------------------- labs on the wall
CREATE TABLE ops_tower.lab (
    lab_id     INT      PRIMARY KEY,           -- Citadel TEST_DETAILS.PROCESSING_LAB_ID
    lab_name   TEXT     NOT NULL,
    city_code  TEXT     NOT NULL,
    wall_order SMALLINT UNIQUE,                -- NULL = not on a wall (decision U2)
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO ops_tower.lab (lab_id, lab_name, city_code, wall_order) VALUES
 (1,   'Bengaluru lab 1',   'BLR', 1),
 (141, 'Bengaluru lab 141', 'BLR', 2),
 (67,  'Bengaluru lab 67',  'BLR', 3),
 (33,  'Hyderabad lab 33',  'HYD', 4),
 (52,  'Mumbai lab 52',     'MUM', 5),
 (10,  'Delhi lab 10',      'DEL', 6),
 (21,  'Noida lab 21',      'NOA', 7),
 (165, 'Pune lab 165',      'PNQ', 8),
 (0,   'Bengaluru lab 0',   'BLR', NULL);

-- ---------------------------------------------------------------- hourly lab facts (derived)
CREATE TABLE ops_tower.lab_hour (
    lab_id         INT         NOT NULL,
    department     TEXT        NOT NULL,       -- Citadel DEPARTMENT (external vocabulary)
    hour_start     TIMESTAMPTZ NOT NULL,       -- start of the IST hour, stored as an instant
    tests_in       INT         NOT NULL DEFAULT 0,  -- tests whose first-ever receipt fell in the hour
    results_out    INT         NOT NULL DEFAULT 0,  -- tests whose first result was entered in the hour
    cycle_n        INT         NOT NULL DEFAULT 0,  -- results_out with receipt within 48 h before
    cycle_mean_min NUMERIC(10,2),
    cycle_sd_min   NUMERIC(10,2),
    pulled_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (lab_id, department, hour_start)
);
CREATE INDEX ix_lab_hour_time ON ops_tower.lab_hour (hour_start);

CREATE TABLE ops_tower.lab_day (
    lab_id      INT          NOT NULL,
    department  TEXT         NOT NULL,
    day         DATE         NOT NULL,         -- IST date of the first result
    results_out INT          NOT NULL,
    cycle_n     INT          NOT NULL,
    median_min  NUMERIC(10,2),                 -- cycle minutes, receipt to first result, receipt within 48 h
    p90_min     NUMERIC(10,2),
    pulled_at   TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (lab_id, department, day)
);

CREATE TABLE ops_tower.lab_queue (
    lab_id     INT         NOT NULL,
    department TEXT        NOT NULL,
    at         TIMESTAMPTZ NOT NULL,
    queue      INT         NOT NULL,           -- received in the last 48 h, no result, not cancelled or rejected
    PRIMARY KEY (lab_id, department, at)
);

-- ---------------------------------------------------------------- line events (derived by the engine)
CREATE TABLE ops_tower.line_event (
    event_id          BIGSERIAL   PRIMARY KEY,
    lab_id            INT         NOT NULL,
    department        TEXT        NOT NULL,
    kind_code         SMALLINT    NOT NULL REFERENCES ops_tower.code (code) CHECK (kind_code IN (1310, 1320)),
    started_at        TIMESTAMPTZ NOT NULL,
    ended_at          TIMESTAMPTZ NOT NULL,     -- end of the last signalled hour
    lifecycle_code    SMALLINT    NOT NULL REFERENCES ops_tower.code (code) CHECK (lifecycle_code IN (1410, 1420, 1430)),
    hours_signalled   SMALLINT    NOT NULL,
    rules             TEXT[]      NOT NULL,     -- 'rule1','rule2','rule3','rule5','stopped'
    tests_out         INT         NOT NULL,
    tests_in          INT         NOT NULL,
    peak_mean_min     NUMERIC(10,2),
    centre_min        NUMERIC(10,2),
    rule_version      TEXT        NOT NULL,
    first_detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (ended_at > started_at)
);
CREATE INDEX ix_line_event_lab ON ops_tower.line_event (lab_id, department, started_at);
CREATE INDEX ix_line_event_time ON ops_tower.line_event (started_at);

-- Human actions on line events: append-only (E5). Latest row wins.
CREATE TABLE ops_tower.line_event_ack (
    ack_id   BIGSERIAL   PRIMARY KEY,
    event_id BIGINT      NOT NULL REFERENCES ops_tower.line_event (event_id),
    acked_by TEXT        NOT NULL,
    acked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_line_event_ack_event ON ops_tower.line_event_ack (event_id);

CREATE TABLE ops_tower.line_event_mark (
    mark_id      BIGSERIAL   PRIMARY KEY,
    event_id     BIGINT      NOT NULL REFERENCES ops_tower.line_event (event_id),
    verdict_code SMALLINT    NOT NULL REFERENCES ops_tower.code (code) CHECK (verdict_code IN (1510, 1520, 1530)),
    lab_knew     BOOLEAN,                        -- NULL = not known
    lab_knew_at  TIMESTAMPTZ,                    -- when the lab knew, if said; gives the alarm's lead time
    note         TEXT        CHECK (note IS NULL OR length(note) <= 500),
    marked_by    TEXT        NOT NULL,
    marked_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_line_event_mark_event ON ops_tower.line_event_mark (event_id, marked_at DESC);

-- ---------------------------------------------------------------- hub daily metrics (derived nightly)
CREATE TABLE ops_tower.hub_day (
    hub_id      BIGINT      NOT NULL,
    day         DATE        NOT NULL,           -- IST date
    metric_key  TEXT        NOT NULL CHECK (metric_key IN ('late_share', 'vpp_per_1000', 'hub_wait_min', 'transit_min')),
    value       NUMERIC(12,4),
    n           INT         NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (hub_id, day, metric_key)
);
CREATE INDEX ix_hub_day_day ON ops_tower.hub_day (day);

-- ---------------------------------------------------------------- source pulls (log)
CREATE TABLE ops_tower.source_pull (
    pull_id         BIGSERIAL   PRIMARY KEY,
    source_key      TEXT        NOT NULL CHECK (source_key IN
                    ('citadel_results', 'citadel_receipts', 'lab_queue', 'golden_flow', 'wbr_order_fact', 'logistics_legs', 'tracer', 'line_engine')),
    started_at      TIMESTAMPTZ NOT NULL,
    finished_at     TIMESTAMPTZ,
    ok              BOOLEAN     NOT NULL,
    rows            INT         NOT NULL DEFAULT 0,
    newest_event_at TIMESTAMPTZ,
    seconds         NUMERIC(10,2),
    error           TEXT
);
CREATE INDEX ix_source_pull_key ON ops_tower.source_pull (source_key, started_at DESC);

-- ---------------------------------------------------------------- operator records (append-only)
CREATE TABLE ops_tower.handover (
    handover_id BIGSERIAL   PRIMARY KEY,
    room        TEXT        NOT NULL CHECK (room IN ('lab', 'logistics')),
    offered_by  TEXT        NOT NULL,
    offered_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    items       JSONB       NOT NULL,           -- [{kind, ref, owner, next_check_at, note}]
    note        TEXT        CHECK (note IS NULL OR length(note) <= 2000)
);
CREATE TABLE ops_tower.handover_accept (
    handover_id BIGINT      PRIMARY KEY REFERENCES ops_tower.handover (handover_id),
    accepted_by TEXT        NOT NULL,
    accepted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE ops_tower.change_note (
    note_id      BIGSERIAL   PRIMARY KEY,
    scope        TEXT        NOT NULL CHECK (scope IN ('lab', 'hub')),
    ref          TEXT        NOT NULL,          -- lab_id:department or hub_id
    effective_at TIMESTAMPTZ NOT NULL,
    note         TEXT        NOT NULL CHECK (length(note) BETWEEN 3 AND 2000),
    entered_by   TEXT        NOT NULL,
    entered_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE ops_tower.exception_action (
    action_id     BIGSERIAL   PRIMARY KEY,
    exception_key TEXT        NOT NULL,         -- e.g. hub:123:late_share:2026-09-25
    note          TEXT        NOT NULL CHECK (length(note) BETWEEN 3 AND 2000),
    recorded_by   TEXT        NOT NULL,
    recorded_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_exception_action_key ON ops_tower.exception_action (exception_key);

-- ---------------------------------------------------------------- missing-vial cases (PRD 7.1, 7.2)
-- One case per request, one outcome per tube. State and owner are projections written in the
-- same transaction as the event that changes them (E5); the event log is append-only.
CREATE TABLE ops_tower.vial_case (
    case_id            BIGSERIAL   PRIMARY KEY,
    request_id         TEXT        NOT NULL,          -- OMS alnum request id, e.g. HYD9000001
    city_code          TEXT        NOT NULL,
    collection_type    TEXT        NOT NULL CHECK (collection_type IN ('at_home', 'occ')),
    hub_id             BIGINT,
    hub_name           TEXT,
    lab_id             INT,
    collected_at       TIMESTAMPTZ NOT NULL,
    opened_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    late_detected      BOOLEAN     NOT NULL DEFAULT FALSE,
    rule_version       TEXT        NOT NULL,
    state_code         SMALLINT    NOT NULL REFERENCES ops_tower.code (code)
                       CHECK (state_code BETWEEN 1101 AND 1108),
    acknowledged_at    TIMESTAMPTZ,
    acknowledged_by    TEXT,
    first_call_at      TIMESTAMPTZ,
    owner              TEXT,
    next_action        TEXT        CHECK (next_action IS NULL OR length(next_action) <= 200),
    next_action_due_at TIMESTAMPTZ,
    voc_handoff_code   SMALLINT    NOT NULL DEFAULT 2210 REFERENCES ops_tower.code (code)
                       CHECK (voc_handoff_code IN (2210, 2220, 2230)),
    tickets            TEXT[]      NOT NULL DEFAULT '{}',
    call_order         JSONB       NOT NULL DEFAULT '[]', -- [{role, name, phone}] FieldSpecialist, runner, hub manager, centre or desk
    closed_at          TIMESTAMPTZ,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ux_vial_case_open_request ON ops_tower.vial_case (request_id) WHERE state_code <> 1108;
CREATE INDEX ix_vial_case_city_state ON ops_tower.vial_case (city_code, state_code);

CREATE TABLE ops_tower.vial_case_tube (
    tube_id           BIGSERIAL   PRIMARY KEY,
    case_id           BIGINT      NOT NULL REFERENCES ops_tower.vial_case (case_id),
    sample_id         TEXT        NOT NULL,           -- Citadel SAMPLES.ID
    vial_type         TEXT        NOT NULL,
    barcode           TEXT,
    collected_at      TIMESTAMPTZ NOT NULL,
    scanned_at        TIMESTAMPTZ,                    -- barcode scan at collection: labelled, not proof of filling
    lane              TEXT        NOT NULL CHECK (lane IN ('watch', 'centre', 'bag', 'desk')),
    rule_fired        TEXT,                           -- which Missing rule, in words
    missing_at        TIMESTAMPTZ,                    -- when a Missing rule first fired for this tube
    last_seen_place   TEXT        NOT NULL CHECK (last_seen_place IN ('with_specialist', 'centre', 'hub', 'line', 'lab', 'unknown')),
    last_seen_at      TIMESTAMPTZ,
    sister_first_received_at TIMESTAMPTZ,
    first_received_at TIMESTAMPTZ,                    -- first-ever lab receipt of this tube
    tests             TEXT[]      NOT NULL DEFAULT '{}',
    report_eta        TIMESTAMPTZ,
    outcome_code      SMALLINT    REFERENCES ops_tower.code (code) CHECK (outcome_code IS NULL OR outcome_code BETWEEN 1810 AND 1880),
    outcome_at        TIMESTAMPTZ,
    outcome_by        TEXT,
    outcome_note      TEXT,
    detected_last_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (case_id, sample_id)
);
CREATE INDEX ix_vial_case_tube_sample ON ops_tower.vial_case_tube (sample_id);

CREATE TABLE ops_tower.vial_case_event (
    event_id  BIGSERIAL   PRIMARY KEY,
    case_id   BIGINT      NOT NULL REFERENCES ops_tower.vial_case (case_id),
    tube_id   BIGINT      REFERENCES ops_tower.vial_case_tube (tube_id),
    kind_code SMALLINT    NOT NULL REFERENCES ops_tower.code (code) CHECK (kind_code BETWEEN 2010 AND 2099),
    actor     TEXT        NOT NULL,                   -- an email, or 'tracer' for the system
    at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload   JSONB       NOT NULL DEFAULT '{}'
);
CREATE INDEX ix_vial_case_event_case ON ops_tower.vial_case_event (case_id, at);

-- ---------------------------------------------------------------- grants
GRANT USAGE ON SCHEMA ops_tower TO voc_metrics_writer, voc_orchestrator;

GRANT SELECT ON ALL TABLES IN SCHEMA ops_tower TO voc_metrics_writer, voc_orchestrator;
GRANT INSERT, UPDATE, DELETE ON ops_tower.lab_hour, ops_tower.lab_day, ops_tower.lab_queue, ops_tower.hub_day TO voc_metrics_writer;
GRANT INSERT, UPDATE ON ops_tower.line_event TO voc_metrics_writer;
GRANT INSERT ON ops_tower.source_pull TO voc_metrics_writer;
GRANT USAGE ON SEQUENCE ops_tower.line_event_event_id_seq, ops_tower.source_pull_pull_id_seq TO voc_metrics_writer;
-- The tracer (voc_metrics_writer) and the operator API (voc_orchestrator) both write case projections;
-- only INSERT on the event log.
GRANT INSERT, UPDATE ON ops_tower.vial_case, ops_tower.vial_case_tube TO voc_metrics_writer, voc_orchestrator;
GRANT INSERT ON ops_tower.vial_case_event TO voc_metrics_writer, voc_orchestrator;
GRANT USAGE ON SEQUENCE ops_tower.vial_case_case_id_seq, ops_tower.vial_case_tube_tube_id_seq,
                ops_tower.vial_case_event_event_id_seq TO voc_metrics_writer, voc_orchestrator;

GRANT INSERT ON ops_tower.line_event_ack, ops_tower.line_event_mark, ops_tower.handover,
                ops_tower.handover_accept, ops_tower.change_note, ops_tower.exception_action TO voc_orchestrator;
GRANT USAGE ON SEQUENCE ops_tower.line_event_ack_ack_id_seq, ops_tower.line_event_mark_mark_id_seq,
                ops_tower.handover_handover_id_seq, ops_tower.change_note_note_id_seq,
                ops_tower.exception_action_action_id_seq TO voc_orchestrator;

-- The hub worker computes late share and VPP from these, as voc_metrics_writer.
GRANT USAGE ON SCHEMA hub_org, specialist_wbr TO voc_metrics_writer;
GRANT SELECT ON hub_org.hub, hub_org.city, specialist_wbr.order_fact TO voc_metrics_writer;

INSERT INTO migrations.applied(name) VALUES ('233_ops_tower_init') ON CONFLICT DO NOTHING;

COMMIT;
