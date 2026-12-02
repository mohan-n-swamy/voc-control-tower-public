-- 243_mple_user_no_code.sql — MPLE users the registry sync cannot key, made visible, 2026-10-23.
--
-- mple_user_registry_sync skips any MPLE user with no employeeCode (training.user_registry is
-- keyed on it). The skip only logged the opaque MPLE id, so these people were invisible in
-- TrainingAcademy: 20–38 every night in October 2026. Learner Alpha (9001) and Learner Beta (9002) sat
-- there 17–22 Oct while ops reported them "missing". This table holds who they are, so the
-- People Movements identity review can list them for a fix in MPLE.
--
-- Writer: voc_training (the sync), upsert per skipped user each run; rows not re-seen after a
-- complete roster walk are deleted (fixed in MPLE, or gone). Reader: voc_orchestrator (TrainingAcademy API).
BEGIN;

CREATE TABLE IF NOT EXISTS training.mple_user_no_code (
    mple_user_id   text PRIMARY KEY CHECK (mple_user_id <> ''),
    name           text,
    email          text,
    phone_number   text,
    designation    text,
    zone           text,
    department     text,
    first_seen_at  timestamptz NOT NULL DEFAULT now(),
    last_seen_at   timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON training.mple_user_no_code TO voc_training;
GRANT SELECT ON training.mple_user_no_code TO voc_orchestrator;

INSERT INTO migrations.applied(name) VALUES ('243_mple_user_no_code') ON CONFLICT DO NOTHING;

COMMIT;
