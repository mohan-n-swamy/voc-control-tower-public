#!/usr/bin/env bash
# Move voc-control-tower from the VPS (app.example.org) to app-ops-cluster.
#
#   check              row counts per table + migration ledger, VPS voc-ct-db vs RDS,
#                      and the image / suspend state of every voc-ct workload
#   sync-db [dump]     dump the VPS database (or reuse a dump file), restore it into a
#                      fresh RDS database, then swap names. The current RDS database is
#                      kept whole as voc_control_tower_old_<timestamp>.
#   sync-state         copy the VPS state the CronJobs keep in S3 (nps sheet watermark)
#   stop-vps           stop + disable every voc-ct timer on the VPS and stop its app
#                      containers (voc-ct-db and nginx-proxy stay up for rollback)
#   resume-cluster     unsuspend the CronJobs whose VPS timer was enabled at sync time
#
# Cutover order: stop-vps -> sync-db -> sync-state -> resume-cluster, then point
# app.example.org at voc.ops.example.org and re-point the Freshdesk webhook.
# Every external side effect (email, sheets, TelephonyProvider, osTicket, paid LLM calls) is
# driven by a CronJob, so nothing double-fires until resume-cluster.
#
# Needs: ssh key for the VPS, kubectl context "ops", AWS credentials for 000000000000.
set -euo pipefail

VPS="root@app.example.org"
SSH_KEY="${SSH_KEY:-$HOME/Desktop/ops_ssh_key}"
KCTX="${KCTX:-ops}"
NS=ops
HELPER=voc-dbcopy
DB=voc_control_tower
RDS_HOST=postgres.example-cluster.ap-south-1.rds.amazonaws.com
RDS_SECRET='rds!db-00000000-0000-4000-8000-000000000000'
S3_STATE=s3://example-ops-bucket/voc-control-tower/state
DUMP_DIR="${DUMP_DIR:-$HOME/ops-vps-migration/voc-dump}"
# Timers with no CronJob: host housekeeping, and the systemd retry template.
VPS_ONLY_TIMERS='^voc-ct-(docker-prune|retry@)'

vps() { ssh -i "$SSH_KEY" -o ServerAliveInterval=30 "$VPS" "$@"; }
kc() { kubectl --context="$KCTX" -n "$NS" "$@"; }
vps_psql() { vps "docker exec -i voc-ct-db psql -U voc_ct_admin -d $DB -X -v ON_ERROR_STOP=1 -At -F' '"; }
rds_psql() { local d="$1"; shift; kc exec -i "$HELPER" -- env PGSSLMODE=require psql -h "$RDS_HOST" -U postgres -d "$d" -X -v ON_ERROR_STOP=1 -At -F' ' "$@"; }

COUNT_SQL="select n.nspname||'.'||c.relname,
 case when c.reltuples < 2000000 then (xpath('/row/c/text()', query_to_xml(format('select count(*) c from %I.%I',n.nspname,c.relname),false,true,'')))[1]::text
      else '~'||c.reltuples::bigint end
from pg_class c join pg_namespace n on n.oid=c.relnamespace
where c.relkind='r' and n.nspname not like 'pg\\_%' and n.nspname <> 'information_schema' order by 1;"

helper_up() {
  if [ "$(kc get pod "$HELPER" -o jsonpath='{.status.phase}' 2>/dev/null)" != Running ]; then
    kc delete pod "$HELPER" --ignore-not-found >/dev/null
    kc apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $HELPER, namespace: $NS}
spec:
  restartPolicy: Never
  tolerations: [{key: ns, operator: Equal, value: ops, effect: NoSchedule}]
  containers:
    - name: pg
      image: pgvector/pgvector:pg16
      command: [sleep, "172800"]
      resources: {requests: {cpu: "2", memory: 2Gi}}
EOF
    kc wait --for=condition=Ready "pod/$HELPER" --timeout=300s >/dev/null
  fi
  # Master password goes to the pod over stdin into ~/.pgpass, never on a command line.
  # .pgpass needs ':' and '\' escaped; the RDS-managed password can contain both.
  aws secretsmanager get-secret-value --region ap-south-1 --secret-id "$RDS_SECRET" \
      --query SecretString --output text \
    | python3 -c "import json,sys;d=json.load(sys.stdin);p=d['password'].replace('\\\\','\\\\\\\\').replace(':','\\\\:');print('$RDS_HOST:5432:*:'+d['username']+':'+p)" \
    | kc exec -i "$HELPER" -- sh -c 'umask 077; cat > /root/.pgpass'
}

check() {
  helper_up
  vps_psql <<<"$COUNT_SQL" > /tmp/voc-vps-counts.txt
  rds_psql "$DB" <<<"$COUNT_SQL" > /tmp/voc-rds-counts.txt
  printf '%-60s %-14s %s\n' TABLE VPS RDS
  join -a1 -a2 -e - -o 0,1.2,2.2 /tmp/voc-vps-counts.txt /tmp/voc-rds-counts.txt \
    | awk '{flag=($2==$3)?"":"  <-- differs"; printf "%-60s %-14s %s%s\n",$1,$2,$3,flag}'
  echo; echo "migration ledger (VPS-only / RDS-only):"
  diff <(vps_psql <<<"select name from migrations.applied order by 1") \
       <(rds_psql "$DB" <<<"select name from migrations.applied order by 1") || true
  echo; kc get deploy -l '!x' -o custom-columns=NAME:.metadata.name,READY:.status.readyReplicas,IMAGE:.spec.template.spec.containers[0].image \
    | grep -E '^(NAME|voc-ct-)'
  echo; kc get cronjob -o custom-columns=NAME:.metadata.name,SUSPEND:.spec.suspend,SCHEDULE:.spec.schedule | grep -E '^(NAME|voc-ct-)'
}

# Restore into ${DB}_new as voc_ct_admin so every object keeps its VPS owner and ACL
# (the services' least-privilege grants, incl. column grants on people.employee).
# RDS has no superuser, so the ownership checks a VPS superuser skips are real here:
# owner roles get CREATE on the database and on schemas they own objects in, only for
# the restore.
sync_db() {
  local dump="${1:-}" ts; ts="$(date +%Y%m%d_%H%M%S)"
  if [ -z "$dump" ]; then
    mkdir -p "$DUMP_DIR"; chmod 700 "$DUMP_DIR"; dump="$DUMP_DIR/voc_control_tower-$ts.dump"
    echo "dumping VPS voc-ct-db -> $dump"
    vps "docker exec voc-ct-db pg_dump -U voc_ct_admin -d $DB -Fc -Z6 --lock-wait-timeout=60s" > "$dump"
  fi
  # Reading the TOC also refuses a truncated dump before RDS is touched. Extensions belong
  # to the master user and are created up front; public already exists.
  pg_restore -l "$dump" > "$dump.toc"
  grep -v -E ' EXTENSION | SCHEMA - public | COMMENT - SCHEMA public ' "$dump.toc" > "$dump.all"
  grep -E '^[0-9]+; [0-9]+ [0-9]+ SCHEMA - ' "$dump.all" > "$dump.schemas" || true
  grep -v -E '^[0-9]+; [0-9]+ [0-9]+ SCHEMA - ' "$dump.all" > "$dump.rest"

  # Roles that own something on the VPS, and (role, schema) pairs where the owner lacks
  # CREATE on the schema. Both lists come from the live VPS catalog.
  local owners temp_grants
  owners=$(vps_psql <<'SQL' | tr '\n' ' '
select distinct quote_ident(r) from (
  select pg_get_userbyid(nspowner) r from pg_namespace where nspname !~ '^pg_' and nspname <> 'information_schema'
  union select pg_get_userbyid(relowner) from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
  union select pg_get_userbyid(proowner) from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
  union select pg_get_userbyid(typowner) from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
) x where r not in ('pg_database_owner');
SQL
)
  # Read the schema ACL directly: voc_ct_admin is superuser on the VPS, so
  # has_schema_privilege() would hide the grants it needs on RDS.
  temp_grants=$(vps_psql <<'SQL'
with o as (
  select relnamespace ns, relowner r from pg_class
  union select pronamespace, proowner from pg_proc
  union select typnamespace, typowner from pg_type)
select distinct format('%I %I', n.nspname, pg_get_userbyid(o.r))
from o join pg_namespace n on n.oid=o.ns
where n.nspname !~ '^pg_' and n.nspname <> 'information_schema' and o.r <> n.nspowner
  and not exists (select 1 from aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
                  where a.grantee in (o.r, 0) and a.privilege_type = 'CREATE');
SQL
)
  echo "owner roles: $owners"
  helper_up
  for r in $owners; do
    [ "$(rds_psql postgres <<<"select 1 from pg_roles where rolname='${r//\"/}'")" = 1 ] \
      || { echo "role $r missing on RDS; create it before sync-db" >&2; exit 1; }
  done
  # pg_restore runs as voc_ct_admin and hands each object to its VPS owner, which
  # needs SET on that role (RDS grants CREATEROLE creators ADMIN only).
  for r in $owners; do
    [ "$r" = voc_ct_admin ] && continue
    [ "$(rds_psql postgres <<<"select 1 from pg_auth_members where roleid='$r'::regrole and member='voc_ct_admin'::regrole and set_option")" = 1 ] \
      || { echo "voc_ct_admin lacks SET on $r: GRANT $r TO voc_ct_admin WITH INHERIT FALSE, SET TRUE" >&2; exit 1; }
  done

  echo "copying $(du -h "$dump" | cut -f1) dump into the cluster"
  kc exec -i "$HELPER" -- sh -c 'cat > /tmp/voc.dump' < "$dump"
  kc cp "$dump.schemas" "$HELPER:/tmp/voc.schemas"
  kc cp "$dump.rest" "$HELPER:/tmp/voc.rest"
  [ "$(kc exec "$HELPER" -- stat -c %s /tmp/voc.dump)" = "$(stat -f %z "$dump" 2>/dev/null || stat -c %s "$dump")" ] \
    || { echo "dump copy truncated" >&2; exit 1; }

  local new="${DB}_new"
  if [ -n "$(rds_psql postgres <<<"select 1 from pg_database where datname='$new'")" ]; then
    echo "$new already exists on RDS (an earlier run?). Rename or drop it by hand first." >&2; exit 1
  fi
  echo "creating $new"
  rds_psql postgres <<SQL
CREATE DATABASE $new OWNER voc_ct_owner;
ALTER DATABASE $new SET synchronous_commit = on;
SQL
  # Same CONNECT grants as the current database, plus the VPS's CREATE for voc_ct_admin.
  rds_psql "$DB" <<SQL | rds_psql "$new"
select format('GRANT CONNECT ON DATABASE $new TO %I;', a.grantee::regrole)
from pg_database d, aclexplode(d.datacl) a where d.datname='$DB' and a.grantee <> 0 and a.privilege_type='CONNECT';
SQL
  rds_psql "$new" <<SQL
GRANT CREATE ON DATABASE $new TO voc_ct_admin;
CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pgcrypto SCHEMA public;
CREATE EXTENSION IF NOT EXISTS vector SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements SCHEMA public;
SQL
  for r in $owners; do rds_psql "$new" -c "GRANT CREATE ON DATABASE $new TO $r"; done

  echo "restoring schemas"
  kc exec "$HELPER" -- env PGSSLMODE=require pg_restore -h "$RDS_HOST" -U postgres -d "$new" --role=voc_ct_admin \
      -L /tmp/voc.schemas --exit-on-error /tmp/voc.dump
  # kubectl exec -i would swallow the rest of the loop's stdin; feed it /dev/null.
  while read -r s r; do [ -n "$s" ] && rds_psql "$new" -c "GRANT CREATE ON SCHEMA $s TO $r" </dev/null; done <<<"$temp_grants"

  echo "restoring data (4 jobs)"
  kc exec "$HELPER" -- env PGSSLMODE=require pg_restore -h "$RDS_HOST" -U postgres -d "$new" --role=voc_ct_admin \
      -L /tmp/voc.rest --exit-on-error -j 4 /tmp/voc.dump

  while read -r s r; do [ -n "$s" ] && rds_psql "$new" -c "REVOKE CREATE ON SCHEMA $s FROM $r" </dev/null; done <<<"$temp_grants"
  for r in $owners; do [ "$r" = voc_ct_admin ] || rds_psql "$new" -c "REVOKE CREATE ON DATABASE $new FROM $r"; done
  rds_psql "$new" -c "ANALYZE"
  kc exec "$HELPER" -- rm -f /tmp/voc.dump /tmp/voc.schemas /tmp/voc.rest

  echo "verifying $new against the dump-time VPS counts"
  rds_psql "$new" <<<"$COUNT_SQL" > /tmp/voc-new-counts.txt
  local missing
  missing=$(join -v1 <(vps_psql <<<"$COUNT_SQL") /tmp/voc-new-counts.txt | wc -l | tr -d ' ')
  [ "$missing" = 0 ] || { echo "$missing VPS tables missing from $new; not swapping" >&2; exit 1; }

  local old="${DB}_old_${ts}"
  echo "swapping: $DB -> $old, $new -> $DB"
  local i
  for i in 1 2 3 4 5; do
    if rds_psql postgres <<SQL
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('$DB','$new') AND pid <> pg_backend_pid();
ALTER DATABASE $DB RENAME TO $old;
SQL
    then break; fi
    echo "rename blocked by a new connection, retry $i"; sleep 2
  done
  rds_psql postgres <<<"select 1 from pg_database where datname='$old'" | grep -q 1 || { echo "rename failed" >&2; exit 1; }
  for i in 1 2 3 4 5; do
    rds_psql postgres <<SQL && break
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$new' AND pid <> pg_backend_pid();
ALTER DATABASE $new RENAME TO $DB;
SQL
    sleep 2
  done
  echo "restored; previous RDS database kept as $old"
  # Pools hold connections to the renamed database; restart every app deployment.
  kc get deploy -o name | grep '/voc-ct-' | grep -v -E '/voc-ct-(redis|proxy)$' \
    | xargs -n1 kubectl --context="$KCTX" -n "$NS" rollout restart
  check
}

sync_state() {
  vps 'cat /opt/voc-control-tower/state/nps_sheet_watermark.txt' \
    | aws s3 cp - "$S3_STATE/nps_sheet_watermark.txt" --sse AES256 --content-type text/plain --only-show-errors
  aws s3 ls "$S3_STATE/"
}

stop_vps() {
  vps "systemctl list-timers --all --no-legend 'voc-ct-*' 'case-signals-sync.timer' | awk '{print \$(NF-1)}' | grep '\\.timer\$' \
       | grep -v -E '$VPS_ONLY_TIMERS' > /root/voc-ct-timers-at-cutover.txt; cat /root/voc-ct-timers-at-cutover.txt | xargs -r systemctl disable --now"
  vps "cd /opt/voc-control-tower && docker compose stop \$(docker compose config --services | grep -v -E '^(voc-ct-db|nginx)')"
  vps "systemctl list-timers --all --no-pager 'voc-ct-*'"
}

resume_cluster() {
  local t c
  for t in $(vps 'cat /root/voc-ct-timers-at-cutover.txt'); do
    c="${t%.timer}"; c="voc-ct-${c#voc-ct-}"
    for x in $(kc get cronjob -o name | grep -E "/$c(-s[0-9]+)?\$"); do kc patch "$x" -p '{"spec":{"suspend":false}}'; done
  done
  kc get cronjob -o custom-columns=NAME:.metadata.name,SUSPEND:.spec.suspend | grep -E '^(NAME|voc-ct-)'
}

case "${1:-}" in
  check) check ;;
  sync-db) sync_db "${2:-}" ;;
  sync-state) sync_state ;;
  stop-vps) stop_vps ;;
  resume-cluster) resume_cluster ;;
  *) sed -n '2,19p' "$0"; exit 1 ;;
esac
