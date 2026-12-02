-- 224_shell_context_hub_org_grants.sql — V2-SHELL: let voc_people read the hub register.
--
-- Found 2026-08-31 by driving the live API with a valid internal key + X-Auth-Email:
--   GET /v1/people/shell/context → 500
--   psycopg.errors.InsufficientPrivilege: permission denied for schema hub_org
--
-- routes_shell.py:95-96 joins hub_org.hub → hub_org.city to resolve the caller's
-- HMO hubs and their city label. people-api runs as voc_people, which had no
-- privilege on that schema at all — so identity, role_label and the whole scope
-- switch died on every authenticated request. Unauthenticated probes returned 401
-- and never reached the query, which is why this survived deploy: a 401 and a
-- broken 500 look identical from outside the gate.
--
-- Read-only, additive; no DDL, no data.

GRANT USAGE ON SCHEMA hub_org TO voc_people;
GRANT SELECT ON hub_org.hub  TO voc_people;
GRANT SELECT ON hub_org.city TO voc_people;

INSERT INTO migrations.applied(name) VALUES ('224_shell_context_hub_org_grants')
  ON CONFLICT DO NOTHING;
