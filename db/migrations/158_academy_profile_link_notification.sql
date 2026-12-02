-- 158_academy_profile_link_notification.sql
-- Durable, idempotent S7 queue for /me emails absent from user_registry.
-- The request path only upserts this table; Slack delivery is asynchronous.

BEGIN;

CREATE TABLE TrainingAcademy.profile_link_notification (
    notification_id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL
        CHECK (char_length(BTRIM(email)) BETWEEN 3 AND 320),
    email_normalized TEXT GENERATED ALWAYS AS (LOWER(BTRIM(email))) STORED,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'delivering', 'failed', 'sent')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    request_count INTEGER NOT NULL DEFAULT 1 CHECK (request_count >= 1),
    next_attempt_at TIMESTAMPTZ,
    last_error TEXT,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_at TIMESTAMPTZ,
    locked_by TEXT,
    delivered_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT profile_link_notification_email_unique UNIQUE (email_normalized),
    CONSTRAINT profile_link_notification_lock_pair_check
        CHECK ((locked_at IS NULL) = (locked_by IS NULL)),
    CONSTRAINT profile_link_notification_delivery_check
        CHECK ((status = 'sent') = (delivered_at IS NOT NULL))
);

CREATE INDEX idx_profile_link_notification_due
    ON TrainingAcademy.profile_link_notification (
        COALESCE(next_attempt_at, requested_at), notification_id
    )
    WHERE status IN ('pending', 'failed');

ALTER TABLE TrainingAcademy.profile_link_notification OWNER TO voc_academy;
ALTER SEQUENCE TrainingAcademy.profile_link_notification_notification_id_seq OWNER TO voc_academy;

-- voc_orchestrator is both the API login and the timer-worker login. Keep its
-- authority column-scoped: no DELETE and no ability to rewrite email identity.
GRANT SELECT, INSERT ON TrainingAcademy.profile_link_notification TO voc_orchestrator;
GRANT UPDATE (
    status, attempts, request_count, next_attempt_at, last_error,
    last_seen_at, locked_at, locked_by, delivered_at, updated_at
) ON TrainingAcademy.profile_link_notification TO voc_orchestrator;
GRANT USAGE, SELECT
    ON SEQUENCE TrainingAcademy.profile_link_notification_notification_id_seq
    TO voc_orchestrator;
REVOKE DELETE ON TrainingAcademy.profile_link_notification FROM voc_orchestrator;
REVOKE ALL ON TrainingAcademy.profile_link_notification FROM PUBLIC;

INSERT INTO migrations.applied(name)
VALUES ('158_academy_profile_link_notification')
    ON CONFLICT DO NOTHING;

COMMIT;
