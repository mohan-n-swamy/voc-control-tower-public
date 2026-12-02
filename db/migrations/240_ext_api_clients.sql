-- 240_ext_api_clients.sql — external API clients + access log (spec 221, 2026-10-01).
--
-- POST /ext/v1/specialist/lookup (specialist-360-api, routes/ext.py) serves one FieldSpecialist's
-- profile to systems outside the SSO perimeter. Each caller gets its own key:
--   key = "ohx_" + key_prefix (8 hex) + "_" + secret (64 hex)
-- Only sha256(key) is stored; the key itself is printed once by
-- scripts/ext_api_keys.py and never written anywhere.
--
-- ext_api.access_log is append-only (E5): one row per authenticated request,
-- whatever its outcome, written BEFORE the response leaves. It records how the
-- caller looked the FieldSpecialist up ('invalid' for a rejected body or query), never the
-- lookup value itself (a phone number must not land at rest here).
--
-- Grants: the service role reads clients and appends to the log. It cannot UPDATE
-- or DELETE either table, so a compromised service can neither un-revoke a key nor
-- rewrite the trail. Create / revoke run as the admin role via the script.

BEGIN;

CREATE SCHEMA IF NOT EXISTS ext_api;

CREATE TABLE ext_api.client (
    client_id  serial PRIMARY KEY,
    name       text NOT NULL UNIQUE CHECK (length(btrim(name)) > 0),
    key_prefix text NOT NULL UNIQUE CHECK (key_prefix ~ '^[0-9a-f]{8}$'),
    key_hash   bytea NOT NULL CHECK (length(key_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);

CREATE TABLE ext_api.access_log (
    access_id   bigserial PRIMARY KEY,
    client_id   int NOT NULL REFERENCES ext_api.client (client_id),
    lookup_kind text NOT NULL CHECK (lookup_kind IN ('specialist_id', 'employee_code', 'phone', 'invalid')),
    specialist_id   bigint,
    http_status smallint NOT NULL,
    at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX access_log_client_at_idx ON ext_api.access_log (client_id, at);
CREATE INDEX access_log_specialist_at_idx ON ext_api.access_log (specialist_id, at);

GRANT USAGE ON SCHEMA ext_api TO voc_specialist_360;
GRANT SELECT ON ext_api.client TO voc_specialist_360;
GRANT INSERT ON ext_api.access_log TO voc_specialist_360;
GRANT USAGE ON SEQUENCE ext_api.access_log_access_id_seq TO voc_specialist_360;

INSERT INTO migrations.applied(name) VALUES ('240_ext_api_clients') ON CONFLICT DO NOTHING;

COMMIT;
