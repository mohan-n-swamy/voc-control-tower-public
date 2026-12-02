#!/usr/bin/env python3
"""Translate ops/systemd/*.timer + *.service into suspended k8s CronJobs.

Usage:
    python deploy/ops-cluster/gen_cronjobs.py --image ghcr.io/example-org/voc-control-tower:<tag> \
        [--secret-keys-from-cluster] > deploy/ops-cluster/cronjobs.yaml

Every CronJob is emitted with `suspend: true`. The VPS is still the live writer
until cutover (CUTOVER-CHECKLIST B7); un-suspend only after that.

Translation rules:
  * `docker run ... voc-ct-voc-orchestrator <cmd>` -> container running <cmd> in
    the voc-ct-main image, envFrom secret `voc-ct-env`.
  * `-e PG_HOST/PG_PORT` dropped: the secret already points at RDS.
  * `-e K=${X}` -> secretKeyRef X; when X is not in the secret, the unit's own
    `Environment=` value, else "" (what systemd expanded it to on the VPS).
  * `PG_USER=voc_<role>` without a password gets VOC_PG_<ROLE>_PASSWORD.
  * DSNs that embed `voc-ct-db:5432` are rebuilt from $(PG_HOST):$(PG_PORT).
  * `voc-dashboard-sa.json` mounts -> secret `voc-ct-google-sa` at the same path.
  * gws-work mounts -> secret `voc-ct-gws-work` copied into a writable emptyDir
    (gws rewrites token_cache.json on refresh).
  * Host-only units (docker prune, systemd retry, host audits) are skipped.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shlex
import subprocess
import sys

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UNITS = os.path.join(REPO, "ops", "systemd")
NS = "ops"
SECRET = "voc-ct-env"
SA_SECRET = "voc-ct-google-sa"
GWS_SECRET = "voc-ct-gws-work"
S3_STATE = "s3://example-ops-bucket/voc-control-tower/state"

SKIP = {
    "voc-ct-docker-prune": "host docker maintenance; no docker daemon in k8s",
    "voc-ct-retry@": "systemd retry template; replaced by Job backoffLimit",
    "voc-ct-state-of-system": "renders VPS host state (systemctl/docker)",
    "voc-ct-pilot-readiness-audit": "audits the VPS host over ssh",
}

HOST_REWRITES = {
    "email-dispatch": "voc-ct-email-dispatch",
    "app.example.org": "voc.ops.example.org",
}

DROP_ENV = {"PG_HOST", "PG_PORT", "HOME"}

FLAGS_WITH_ARG = {
    "-e", "--env", "-v", "--volume", "--env-file", "--network", "--name", "-u", "--user",
    "-w", "--workdir", "--entrypoint", "--memory", "-m", "--memory-swap", "--cpus",
    "--add-host", "--label", "--log-driver", "--log-opt", "--stop-timeout", "--pull",
    "--tmpfs", "--shm-size",
}


def read_unit(path: str) -> dict:
    out: dict = {}
    txt = re.sub(r"\\\n", " ", open(path).read())
    sec = None
    for line in txt.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", ";")):
            continue
        m = re.match(r"^\[(\w+)\]$", s)
        if m:
            sec = m.group(1)
            continue
        if "=" in s and sec:
            k, v = s.split("=", 1)
            out.setdefault((sec, k.strip()), []).append(v.strip())
    return out


def parse_docker(cmd: str) -> dict | None:
    i = cmd.find("docker run")
    if i < 0:
        return None
    seg = cmd[i + len("docker run"):].rstrip().rstrip("'")
    lex = shlex.shlex(seg, posix=True, punctuation_chars=";&|")
    lex.whitespace_split = True
    lex.commenters = ""
    toks = []
    for tok in lex:
        if tok in ("&&", "||", ";"):
            break
        toks.append(tok)
    env, vols, mem, image, args, j = {}, [], None, None, [], 0
    while j < len(toks):
        t = toks[j]
        if image is None and t.startswith("-"):
            if "=" in t and t.split("=", 1)[0] in FLAGS_WITH_ARG:
                f, a = t.split("=", 1)
            elif t in FLAGS_WITH_ARG:
                f, a = t, toks[j + 1]
                j += 1
            else:
                f, a = t, None
            if f in ("-e", "--env"):
                k, eq, v = a.partition("=")
                env[k] = v if eq else None
            elif f in ("-v", "--volume"):
                vols.append(a)
            elif f in ("--memory", "-m"):
                mem = a
        elif image is None:
            image = t
        else:
            args.append(t)
        j += 1
    return {"env": env, "vols": vols, "mem": mem, "image": image, "args": args}


def oncal_to_cron(spec: str) -> str:
    s = re.sub(r"\s+UTC$", "", spec.strip())
    dow = None
    m = re.match(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+(.*)$", s)
    if m:
        dow = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].index(m.group(1))
        s = m.group(2)
    dom = "*"
    m = re.match(r"^\*-\*-(\d\d|\*)\s+(.*)$", s)
    if m:
        dom = "*" if m.group(1) == "*" else str(int(m.group(1)))
        s = m.group(2)
    parts = s.split(":")
    hour, minute = (parts[0], parts[1]) if len(parts) >= 2 else (None, None)
    if hour is None:
        raise ValueError(f"unsupported OnCalendar: {spec}")

    def field(v: str, top: int) -> str:
        if v == "*":
            return "*"
        if "/" in v:
            a, b = v.split("/")
            a = int(a)
            return f"*/{int(b)}" if a == 0 else f"{a}-{top}/{int(b)}"
        out = []
        for x in v.split(","):
            if ".." in x:
                lo, hi = x.split("..")
                out.append(f"{int(lo)}-{int(hi)}")
            else:
                out.append(str(int(x)))
        return ",".join(out)

    return f"{field(minute, 59)} {field(hour, 23)} {dom} * {'*' if dow is None else dow}"


def schedules(timer: dict) -> list[str]:
    """One cron expression per OnCalendar line; a CronJob holds only one."""
    if "OnCalendar" in timer:
        return list(dict.fromkeys(oncal_to_cron(v) for v in timer["OnCalendar"]))
    if "OnUnitActiveSec" in timer:
        v = timer["OnUnitActiveSec"][0]
        n = int(re.match(r"(\d+)\s*min", v).group(1))
        return ["* * * * *" if n == 1 else f"*/{n} * * * *"]
    raise ValueError(f"no schedule: {timer}")


def timeout_seconds(v: str | None, default: int) -> int:
    if not v or v == "infinity":
        return default
    m = re.match(r"^(\d+)\s*(s|sec|m|min|h)?$", v)
    n, u = int(m.group(1)), m.group(2) or "s"
    return n * {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600}[u]


def mem_limit(v: str | None) -> str:
    if not v:
        return "1Gi"
    n = int(re.match(r"(\d+)", v).group(1))
    unit = v[-1].lower()
    mib = n * 1024 if unit == "g" else n
    return f"{max(mib, 384)}Mi"


def rewrite_hosts(v: str) -> str:
    for a, b in HOST_REWRITES.items():
        v = re.sub(rf"(?<![\w.-]){re.escape(a)}(?![\w-])", b, v)
    return v


class EnvBuilder:
    def __init__(self, secret_keys: set[str], svc_env: dict[str, str]):
        self.keys = secret_keys
        self.svc_env = svc_env
        self.items: list[dict] = []
        self.names: set[str] = set()
        self.refs_needed: list[str] = []

    def ref(self, name: str, key: str) -> None:
        item = {"name": name, "valueFrom": {"secretKeyRef": {"name": SECRET, "key": key}}}
        if key not in self.keys:
            item["valueFrom"]["secretKeyRef"]["optional"] = True
        self._add(item)

    def lit(self, name: str, value: str) -> None:
        self._add({"name": name, "value": value})

    def _add(self, item: dict) -> None:
        if item["name"] in self.names:
            return
        self.names.add(item["name"])
        self.items.append(item)

    def add(self, k: str, v: str | None) -> None:
        if k in DROP_ENV or v is None:
            return
        m = re.fullmatch(r"\$\{?([A-Z_][A-Z0-9_]*)\}?", v)
        if m:
            x = m.group(1)
            if x in self.keys:
                if x != k:
                    self.ref(k, x)
            elif x in self.svc_env:
                self.lit(k, self.svc_env[x])
            else:
                # Unset on the VPS too: systemd expanded it to "". An absent env
                # entry would instead leak the envFrom value (e.g. admin PG_PASSWORD).
                self.lit(k, "")
            return
        if "$" in v:
            for x in re.findall(r"\$\{?([A-Z_][A-Z0-9_]*)\}?", v):
                self.refs_needed.append(x)
            v = v.replace("voc-ct-db:5432", "$(PG_HOST):$(PG_PORT)")
            v = re.sub(r"\$\{?([A-Z_][A-Z0-9_]*)\}?", r"$(\1)", v)
            self.refs_needed += ["PG_HOST", "PG_PORT"]
        self.lit(k, rewrite_hosts(v))

    def pair_role_password(self) -> None:
        """PG_USER without PG_PASSWORD would inherit the secret's admin password."""
        user = next((i.get("value") for i in self.items if i["name"] == "PG_USER"), None)
        if user and user.startswith("voc_") and "PG_PASSWORD" not in self.names:
            self.ref("PG_PASSWORD", f"VOC_PG_{user[4:].upper()}_PASSWORD")

    def render(self) -> list[dict]:
        self.pair_role_password()
        head = []
        for x in dict.fromkeys(self.refs_needed):
            if x not in self.names:
                head.append({"name": x, "valueFrom": {"secretKeyRef": {"name": SECRET, "key": x}}})
        return head + self.items


def gws_mount_targets(vols: list[str]) -> list[str]:
    out = []
    for v in vols:
        src, dst = v.split(":")[:2]
        if "gws" in src:
            out.append(dst.rstrip("/") + "/.config/gws")
    if out:
        out.append("/home/voc/.config/gws")
    return out


def sa_mount_targets(vols: list[str], env: dict) -> list[str]:
    out = []
    for v in vols:
        src, dst = v.split(":")[:2]
        if src.endswith("voc-dashboard-sa.json"):
            out.append(dst)
        elif src == "/opt/app-secrets":
            out.append(dst.rstrip("/") + "/voc-dashboard-sa.json")
    sa_env = env.get("VOC_CT_SA_PATH")
    if sa_env and sa_env not in out:
        out.append(sa_env)
    return out


def pod_spec(containers, volumes, init=None) -> dict:
    spec = {
        "serviceAccountName": "voc-ct",
        "restartPolicy": "Never",
        "securityContext": {"fsGroup": 1001},
        "tolerations": [{"key": "ns", "operator": "Equal", "value": "ops", "effect": "NoSchedule"}],
        "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [{"matchExpressions": [{"key": "ns", "operator": "In", "values": ["ops"]}]}]}}},
        "containers": containers,
    }
    if init:
        spec["initContainers"] = init
    if volumes:
        spec["volumes"] = volumes
    return spec


def cronjob(name, sched, pod, deadline, backoff, source_unit, note=None) -> dict:
    meta = {
        "name": name,
        "namespace": NS,
        "labels": {
            "app.kubernetes.io/part-of": "voc-control-tower",
            "app.kubernetes.io/component": "cronjob",
        },
        "annotations": {"voc-ct/source-unit": source_unit},
    }
    if note:
        meta["annotations"]["voc-ct/note"] = note
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": meta,
        "spec": {
            "schedule": sched,
            "timeZone": "Etc/UTC",
            "suspend": True,
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": 300,
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 3,
            "jobTemplate": {
                "metadata": {"labels": meta["labels"] | {"voc-ct/cronjob": name}},
                "spec": {
                    "backoffLimit": backoff,
                    "activeDeadlineSeconds": deadline,
                    "ttlSecondsAfterFinished": 86400,
                    "template": {
                        "metadata": {"labels": meta["labels"] | {"voc-ct/cronjob": name}},
                        "spec": pod,
                    },
                },
            },
        },
    }


def cronjobs(name, scheds, pod, deadline, backoff, source_unit, note=None) -> list[dict]:
    """A timer with N OnCalendar lines becomes N CronJobs: <name>, <name>-s2, ..."""
    out = []
    for i, sched in enumerate(scheds):
        n = name if i == 0 else f"{name}-s{i + 1}"
        extra = None if len(scheds) == 1 else f"schedule {i + 1} of {len(scheds)} from {source_unit}.timer"
        out.append(cronjob(n, sched, pod, deadline, backoff, source_unit, "; ".join(x for x in (note, extra) if x) or None))
    return out


def container(image, command, env, mounts, mem="1Gi") -> dict:
    c = {
        "name": "job",
        "image": image,
        "command": command,
        "envFrom": [{"secretRef": {"name": SECRET}}],
        "env": [{"name": "PYTHONUSERBASE", "value": "/home/voc/.local"}, {"name": "PYTHONPATH", "value": "/app"}]
        + [e for e in env if e["name"] not in ("PYTHONPATH",)],
        "resources": {"requests": {"cpu": "50m", "memory": "256Mi"}, "limits": {"cpu": "1", "memory": mem}},
    }
    if mounts:
        c["volumeMounts"] = mounts
    return c


def gws_init(image) -> dict:
    return {
        "name": "gws-keyring",
        "image": image,
        "command": ["sh", "-c",
                    "cp -L /gws-ro/*.json /gws-ro/credentials.enc /gws-ro/account_timezone "
                    "/gws-ro/.encryption_key /gws/ && chmod 600 /gws/* /gws/.encryption_key"],
        "volumeMounts": [{"name": "gws-ro", "mountPath": "/gws-ro", "readOnly": True},
                         {"name": "gws", "mountPath": "/gws"}],
        "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "64Mi"}},
    }


def build(image: str, secret_keys: set[str]) -> tuple[list[dict], list[str]]:
    docs, report = [], []
    for tpath in sorted(glob.glob(f"{UNITS}/*.timer")):
        unit = os.path.basename(tpath)[:-6]
        name = re.sub(r"^in\.NorthstarOps\.voc-ct\.", "voc-ct-", unit)
        if not name.startswith("voc-ct-"):
            name = "voc-ct-" + name
        if unit in SKIP:
            report.append(f"SKIP  {unit}: {SKIP[unit]}")
            continue
        t = read_unit(tpath)
        timer = {k[1]: v for k, v in t.items() if k[0] == "Timer"}
        s = read_unit(f"{UNITS}/{unit}.service")
        scheds = schedules(timer)
        sched = " | ".join(scheds)
        svc_env = {}
        for e in s.get(("Service", "Environment"), []):
            k, _, v = e.strip('"').partition("=")
            svc_env[k] = v
        deadline = timeout_seconds((s.get(("Service", "TimeoutStartSec")) or [None])[0], 3600)
        frequent = any(x.startswith(("*", "*/")) or re.match(r"^[\d,/-]+ \* ", x) for x in scheds)
        backoff = 0 if frequent else 2
        execs = s.get(("Service", "ExecStart"), [])
        special = SPECIAL.get(unit)
        if special:
            pod, note = special(image, secret_keys)
            docs += cronjobs(name, scheds, pod, deadline, backoff, unit, note)
            report.append(f"OK*   {name:48s} {sched:18s} (special: {note})")
            continue
        steps = [parse_docker(re.sub(r"^[-@:+!]+", "", c)) for c in execs]
        if not steps or any(x is None for x in steps):
            raise SystemExit(f"{unit}: unhandled ExecStart")
        eb = EnvBuilder(secret_keys, svc_env)
        vols_all, mem = [], None
        for st in steps:
            for k, v in st["env"].items():
                eb.add(k, v)
            vols_all += st["vols"]
            mem = mem or st["mem"]
        mounts, volumes, init = [], [], None
        sa_targets = sa_mount_targets(vols_all, {k: v for st in steps for k, v in st["env"].items() if v})
        if sa_targets:
            volumes.append({"name": "google-sa", "secret": {"secretName": SA_SECRET, "defaultMode": 0o440}})
            for p in dict.fromkeys(sa_targets):
                mounts.append({"name": "google-sa", "mountPath": p, "subPath": "voc-dashboard-sa.json", "readOnly": True})
        gws_targets = gws_mount_targets(vols_all)
        if gws_targets:
            volumes += [{"name": "gws-ro", "secret": {"secretName": GWS_SECRET, "defaultMode": 0o440}},
                        {"name": "gws", "emptyDir": {"medium": "Memory", "sizeLimit": "16Mi"}}]
            for p in dict.fromkeys(gws_targets):
                mounts.append({"name": "gws", "mountPath": p})
            init = [gws_init(image)]
        for v in vols_all:
            src, dst = v.split(":")[:2]
            if dst in ("/app/data/outputs", "/app/state", "/tmp"):
                vn = "scratch-" + re.sub(r"[^a-z0-9]+", "-", dst.lower()).strip("-")
                volumes.append({"name": vn, "emptyDir": {}})
                mounts.append({"name": vn, "mountPath": dst})
        if any(":/run/secrets/voc-capa-bridge-token" in v for v in vols_all):
            volumes.append({"name": "capa-token", "secret": {"secretName": "voc-ct-capa-bridge-token", "optional": True, "defaultMode": 0o440}})
            mounts.append({"name": "capa-token", "mountPath": "/run/secrets/voc-capa-bridge-token", "subPath": "token", "readOnly": True})
        cmds = [st["args"] for st in steps]
        if len(cmds) == 1:
            command = [rewrite_hosts(a) for a in cmds[0]]
        else:
            command = ["sh", "-c", "set -e\n" + "\n".join(shlex.join(c) for c in cmds)]
        if unit == "voc-ct-nps-sheet-sync":
            command = ["sh", "-c", NPS_WRAP.replace("{cmd}", shlex.join(command))]
        if unit == "voc-ct-wbr-city-sheet":
            mem = "2g"
        if unit == "voc-ct-golden-flow":
            mem = "3g"
        cont = container(image, command, eb.render(), mounts, mem_limit(mem))
        docs += cronjobs(name, scheds, pod_spec([cont], volumes, init), deadline, backoff, unit)
        flags = []
        if sa_targets:
            flags.append("google-sa")
        if gws_targets:
            flags.append("gws")
        report.append(f"OK    {name:48s} {sched:18s} {' '.join(flags)}")
    return docs, report


NPS_WRAP = """set -e
python - <<'PY'
import boto3, botocore
s3 = boto3.client("s3")
try:
    s3.download_file("example-ops-bucket", "voc-control-tower/state/nps_sheet_watermark.txt", "/app/state/nps_sheet_watermark.txt")
except botocore.exceptions.ClientError as e:
    raise SystemExit(f"watermark not in S3 ({e}); seed {S3}/nps_sheet_watermark.txt from the VPS first")
PY
{cmd}
python -c 'import boto3; boto3.client("s3").upload_file("/app/state/nps_sheet_watermark.txt", "example-ops-bucket", "voc-control-tower/state/nps_sheet_watermark.txt", ExtraArgs={"ServerSideEncryption": "AES256"})'
""".replace("{S3}", S3_STATE)


def special_case_signals(image, keys):
    env = [{"name": "SERVICE_NAME", "value": "voc-complaints"},
           {"name": "DATABASE_URL", "valueFrom": {"secretKeyRef": {"name": SECRET, "key": "DSN_ORCHESTRATOR"}}}]
    c = container(image, ["python3", "-m", "src.workers.case_signals_sync", "poll"], env, [])
    return pod_spec([c], []), "was docker exec into voc-ct-voc-complaints; same env as that deployment"


def special_sunset_guard(image, keys):
    script = ('STATUS=$(curl -s -o /dev/null -w "%{http_code}" --max-redirs 0 '
              '-H "Host: voc.ops.example.org" http://voc-ct-proxy/specialist-360/); '
              'if [ "$STATUS" = "301" ]; then echo "specialist-360-sunset-guard: OK (301)"; '
              'else echo "specialist-360-sunset-guard: ALERT /specialist-360/ returned $STATUS (expected 301)"; exit 1; fi')
    c = container(image, ["sh", "-c", script], [], [], "128Mi")
    c["resources"]["requests"]["memory"] = "32Mi"
    c.pop("envFrom")
    return pod_spec([c], []), "checks the in-cluster voc-ct-proxy instead of VPS nginx"


def _psql_job(image, script_cmd, extra_env=None, cm=None):
    env = [{"name": n, "valueFrom": {"secretKeyRef": {"name": SECRET, "key": n}}}
           for n in ("PG_HOST", "PG_PORT", "VOC_PG_ADMIN_PASSWORD")]
    env.append({"name": "DATABASE_URL",
                "value": "postgresql://voc_ct_admin:$(VOC_PG_ADMIN_PASSWORD)@$(PG_HOST):$(PG_PORT)/voc_control_tower"})
    env += extra_env or []
    mounts = [{"name": "scripts", "mountPath": "/scripts"}]
    volumes = [{"name": "scripts", "emptyDir": {}}]
    init = None
    if cm:
        volumes = [{"name": "scripts", "configMap": {"name": cm, "defaultMode": 0o555}}]
    else:
        init = [{
            "name": "copy-script", "image": image,
            "command": ["sh", "-c", "cp /app/scripts/refresh_specialist_360_mat_views.sh /scripts/"],
            "volumeMounts": mounts,
            "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "64Mi"}},
        }]
    c = {
        "name": "job", "image": "postgres:16-bookworm", "command": ["bash", "-c", script_cmd],
        "env": env, "volumeMounts": mounts,
        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"cpu": "500m", "memory": "256Mi"}},
    }
    spec = pod_spec([c], volumes, init)
    spec["serviceAccountName"] = "default"
    return spec


def special_refresh_mat_views(image, keys):
    return (_psql_job(image, "bash /scripts/refresh_specialist_360_mat_views.sh"),
            "psql job: script copied from the app image into postgres:16")


def special_data_quality(image, keys):
    env = [{"name": "DATA_QUALITY_PSQL_CMD", "value": "psql $(DATABASE_URL)"},
           {"name": "DQ_BASELINE_FILE", "value": "/scripts/dq-baseline.txt"}]
    # Exit 1 = only baseline guards failed; the VPS unit had SuccessExitStatus=1.
    cmd = "bash /scripts/data-quality-check.sh; rc=$?; [ $rc -eq 1 ] && exit 0; exit $rc"
    spec = _psql_job(image, cmd, env, cm="voc-ct-data-quality-script")
    spec["serviceAccountName"] = "voc-ct-data-quality"
    return (spec, "psql job; script from ConfigMap voc-ct-data-quality-script; worker liveness read from "
                  "CronJob status (data-quality-rbac.yaml); VPS INFRA guards will report blind")


def special_m28(image, keys):
    env = [{"name": "PG_USER", "value": "voc_metrics_writer"},
           {"name": "PG_PASSWORD", "valueFrom": {"secretKeyRef": {"name": SECRET, "key": "VOC_PG_METRICS_WRITER_PASSWORD"}}}]
    script = """set -e
python -m src.workers.m28_rollup_compute compute-daily --date "$(date -u -d yesterday +%Y-%m-%d)"
if [ "$(date -u +%u)" = 1 ]; then python -m src.workers.m28_rollup_compute compute-weekly; else echo "m28-rollup-weekly: skipped, not Monday UTC"; fi
if [ "$(date -u +%d)" = 01 ]; then python -m src.workers.m28_rollup_compute compute-monthly; else echo "m28-rollup-monthly: skipped, not 1st UTC"; fi
"""
    c = container(image, ["sh", "-c", script], env, [])
    return pod_spec([c], []), "three ExecStarts folded into one shell script"


def special_biweekly(image, keys):
    env = [{"name": "GOOGLE_SA_PATH", "value": "/opt/app-secrets/service-account.json"},
           {"name": "BACKFILL_STATE_DIR", "value": "/tmp"}]
    mounts = [{"name": "biweekly-sa", "mountPath": "/opt/app-secrets/service-account.json", "subPath": "service-account.json", "readOnly": True},
              {"name": "tmp", "mountPath": "/tmp"}]
    volumes = [{"name": "biweekly-sa", "secret": {"secretName": "voc-ct-biweekly-sa", "optional": True, "defaultMode": 0o440}},
               {"name": "tmp", "emptyDir": {}}]
    c = container(image, ["python", "-m", "src.workers.biweekly_synthesis", "--days", "14"], env, mounts)
    return pod_spec([c], volumes), "needs secret voc-ct-biweekly-sa (/opt/app-secrets/service-account.json + /opt/app-secrets/.env not in handover)"


def special_pat_expiry(image, keys):
    script = ('mkdir -p /tmp/env && printf "SNOWFLAKE_PAT=%s\\n" "$SNOWFLAKE_PAT" > /tmp/env/.env '
              '&& ENV_GLOB=/tmp/env/.env python3 /scripts/snowflake-pat-expiry-check.py')
    env = [{"name": "SNOWFLAKE_PAT", "valueFrom": {"secretKeyRef": {"name": SECRET, "key": "SNOWFLAKE_PAT"}}}]
    mounts = [{"name": "scripts", "mountPath": "/scripts"}, {"name": "tmp", "mountPath": "/tmp"}]
    volumes = [{"name": "scripts", "configMap": {"name": "voc-ct-pat-expiry-script", "defaultMode": 0o555}},
               {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}}]
    c = container(image, ["sh", "-c", script], env, mounts, "128Mi")
    c["resources"]["requests"]["memory"] = "32Mi"
    c.pop("envFrom")
    return (pod_spec([c], volumes),
            "was a host python3 run over /opt/*/.env; reads SNOWFLAKE_PAT from voc-ct-env, script from ConfigMap voc-ct-pat-expiry-script")


SPECIAL = {
    "voc-ct-snowflake-pat-expiry": special_pat_expiry,
    "case-signals-sync": special_case_signals,
    "in.NorthstarOps.voc-ct.specialist-360-sunset-guard": special_sunset_guard,
    "voc-ct-specialist-360-refresh-mat-views": special_refresh_mat_views,
    "voc-ct-data-quality": special_data_quality,
    "voc-ct-m28-rollup": special_m28,
    "in.NorthstarOps.voc-ct.biweekly-synthesis": special_biweekly,
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--context", default="ops")
    ap.add_argument("--report", action="store_true", help="print the translation report to stderr")
    a = ap.parse_args()
    raw = subprocess.check_output(["kubectl", f"--context={a.context}", "-n", NS, "get", "secret", SECRET, "-o", "json"])
    keys = set(json.loads(raw)["data"])
    docs, report = build(a.image, keys)
    yaml.safe_dump_all(docs, sys.stdout, sort_keys=False, width=1000)
    if a.report:
        print(f"# {len(docs)} CronJobs, {sum(r.startswith('SKIP') for r in report)} skipped", file=sys.stderr)
        print("\n".join(report), file=sys.stderr)


if __name__ == "__main__":
    main()
