-- 207_v2_specialist_record.sql — spec 217 FieldSpecialist 360 v2, screen V2-specialist (C1).
--
-- Number is from lld.md §1 migration LEDGER (207 = "V2-specialist (reserved)"),
-- NOT from ls db/migrations: 206 is reserved for V2-LOG, so free-on-disk is
-- not free. 200 (intervention), 203 (trainer_request + certification_due_v)
-- and 201 (order_fact) are applied in prod; this file GRANTs on them and
-- never re-creates them.
--
-- Creates:
--   specialist_wbr.difficult_vein_event — E24 stub so C9b can classify a
--     legitimate clinical refusal (2430) before the MEA-5 / GAP-2 feed lands.
--     The feed's UPSERT owns the rows; this CREATE is IF NOT EXISTS and must
--     not fight MEA-5. classified_by / classified_at / classify_reason /
--     state_code are the columns C9b writes — a MEA-5 shape without them is a
--     STOP, not a fork.
--   write grants for the specialist-360 API role on intervention (23),
--     trainer_request (40) and difficult_vein_event (24).
--
-- Never touches TrainingAcademy.* (R62/R66) or training_offline.* (R65).

CREATE SCHEMA IF NOT EXISTS specialist_wbr;

CREATE TABLE IF NOT EXISTS specialist_wbr.difficult_vein_event (
  event_id              BIGSERIAL PRIMARY KEY,
  request_id            TEXT NOT NULL,
  specialist_id             BIGINT NOT NULL,
  occurred_at           TIMESTAMPTZ NOT NULL,
  hub_id                BIGINT,
  city_code             TEXT,
  raw_reason            TEXT,
  resolved_by_specialist_id BIGINT,
  source_natural_id     TEXT,
  classified_by         TEXT,                 -- set only on the 2430 mark
  classified_at         TIMESTAMPTZ,
  classify_reason       TEXT,                 -- required on 2430
  state_code            INT NOT NULL DEFAULT 2420
                          CHECK (state_code BETWEEN 2410 AND 2470),
  UNIQUE (request_id, specialist_id, occurred_at)
);
CREATE INDEX IF NOT EXISTS idx_dv_event_specialist_at
  ON specialist_wbr.difficult_vein_event (specialist_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_dv_event_state
  ON specialist_wbr.difficult_vein_event (state_code) WHERE state_code IN (2420, 2430);

-- Write grants (role per lld.md §0 R-16: voc_specialist_360 is the API reader/writer).
-- Guarded: the role exists on prod (S1P0 P5 census) but a fresh dev database
-- may not have it yet, and a missing role must not fail the whole migration.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_specialist_360') THEN
    GRANT SELECT, INSERT, UPDATE ON specialist_wbr.intervention TO voc_specialist_360;
    GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.intervention_intervention_id_seq TO voc_specialist_360;
    GRANT SELECT, INSERT, UPDATE ON specialist_wbr.trainer_request TO voc_specialist_360;
    GRANT USAGE, SELECT ON SEQUENCE specialist_wbr.trainer_request_request_id_seq TO voc_specialist_360;
    GRANT SELECT, UPDATE ON specialist_wbr.difficult_vein_event TO voc_specialist_360;
  END IF;
END
$$;

INSERT INTO migrations.applied(name) VALUES ('207_v2_specialist_record')
  ON CONFLICT DO NOTHING;
