#!/usr/bin/env bash
# ops/sync-hmo-scope-grants.sh — derive HMO hubs-scope grants from the hub register.
#
# G-10 (spec 217 lld §6.1): an HMO's grant is {"type":"hubs","value":["<hub_id>",...]}
# derived from hub_org.hub.hmo_specialist_id (the 100% path per .qa/g10-hmo-scope-probe.md;
# NOT specialist.master.hmo_email, measured at 14%). Hub assignments drift, so this is a
# re-runnable sync, not a migration: run it after hub-register changes (or on a timer).
#
# Idempotent: refreshes scope on existing active (email, tier='hmo') rows, inserts
# missing ones, deactivates hmo rows whose email no longer manages any active hub.
#
# Usage (on the VPS, in /opt/voc-control-tower):
#   bash ops/sync-hmo-scope-grants.sh            # apply
#   DRY_RUN=1 bash ops/sync-hmo-scope-grants.sh  # counts only, no writes

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

set -a; . ./.env; set +a
DSN="postgresql://voc_ct_admin:${VOC_PG_ADMIN_PASSWORD}@${PG_HOST:-127.0.0.1}:${PG_PORT:-5434}/${PG_DB:-voc_control_tower}"

SQL=$(cat <<'EOSQL'
WITH register AS (
  SELECT pe.company_email AS email,
         jsonb_build_object(
           'type', 'hubs',
           'value', to_jsonb(array_agg(DISTINCT h.hub_id::text ORDER BY h.hub_id::text))
         ) AS scope
    FROM hub_org.hub h
    JOIN people.employee pe ON pe.specialist_id = h.hmo_specialist_id
   WHERE h.is_active
     AND h.hmo_specialist_id IS NOT NULL
     AND pe.company_email IS NOT NULL
   GROUP BY pe.company_email
),
refreshed AS (
  UPDATE rbac.user_role ur
     SET scope = r.scope, updated_at = now()
    FROM register r
   WHERE ur.email = r.email AND ur.tier = 'hmo' AND ur.active
     AND ur.scope IS DISTINCT FROM r.scope
  RETURNING ur.email
),
inserted AS (
  INSERT INTO rbac.user_role (email, tier, scope, granted_by, notes)
  SELECT r.email, 'hmo', r.scope, 'ops/sync-hmo-scope-grants.sh',
         'G-10 hubs grant derived from hub register'
    FROM register r
   WHERE NOT EXISTS (
           SELECT 1 FROM rbac.user_role ur
            WHERE ur.email = r.email AND ur.tier = 'hmo' AND ur.active)
  RETURNING email
),
deactivated AS (
  UPDATE rbac.user_role ur
     SET active = false, updated_at = now(),
         notes = COALESCE(ur.notes || ' · ', '') || 'deactivated by hmo sync (no active hubs)'
   WHERE ur.tier = 'hmo' AND ur.active
     AND ur.granted_by = 'ops/sync-hmo-scope-grants.sh'
     AND NOT EXISTS (SELECT 1 FROM register r WHERE r.email = ur.email)
  RETURNING ur.email
)
SELECT (SELECT count(*) FROM register)    AS hmos_in_register,
       (SELECT count(*) FROM refreshed)   AS grants_refreshed,
       (SELECT count(*) FROM inserted)    AS grants_inserted,
       (SELECT count(*) FROM deactivated) AS grants_deactivated;
EOSQL
)

if [[ "${DRY_RUN:-0}" == "1" ]]; then
  psql "${DSN}" -v ON_ERROR_STOP=1 -c "BEGIN; ${SQL}; ROLLBACK;"
  echo "[sync-hmo-scope-grants] DRY RUN — rolled back."
else
  psql "${DSN}" -v ON_ERROR_STOP=1 -1 -c "${SQL}"
  echo "[sync-hmo-scope-grants] applied."
fi
