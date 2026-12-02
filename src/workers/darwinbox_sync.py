"""darwinbox-sync worker — spec 208 People Hub (supersedes spec 207 identity).

Daily pull of the Darwinbox employee-master dataset — the CANONICAL org-wide
people spine (6,082 rows, whole org, active + exited; enablement 2026-08-03) —
into people.employee, with SCD2 history, signal-driven lifecycle
(employee_status is primary; absence-from-feed is fallback with 2-sync
debounce), joiner/leaver/scope-change movement events, identity resolution
for FieldSpecialist-scope rows only (mobile → specialist.master, email →
training.user_registry, fuzzy name fallback), conflict quarantine, MPLE
actuation files, and the enriched roster export.

Namespace law (LOCKED, Mohan 2026-08-03): darwinbox_employee_id, emp_id
(Snowflake scheduler), specialist_id, mple_user_id are SEPARATE id namespaces.
No code here may write a Darwinbox id into emp_id or join across namespaces
except through the person row (mig-104 lesson). One legitimate same-namespace
write exists: training.user_registry.employee_code → emp_id (they are the
same Snowflake-derived namespace).

Verbs:
    python -m src.workers.darwinbox_sync sync [--dry-run]
    python -m src.workers.darwinbox_sync export-enriched [--out PATH]
    python -m src.workers.darwinbox_sync mple-files --kind {joiners|offboard-edit|offboard-delete} [--out PATH]

Env gates: DARWINBOX_BOOTSTRAP=1 (required when people.employee is empty),
DARWINBOX_ACCEPT_COUNT_DROP=1, DARWINBOX_ACCEPT_COUNT_JUMP=1.

Exit codes: 0 ok | 1 upstream | 2 data/shape/breaker | 3 config.
Single writer: role voc_darwinbox_sync (people.* only; resolution sources read-only).
"""

from __future__ import annotations

import collections
import csv
import datetime as dt
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any, Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import DarwinboxSyncSummary

app = typer.Typer(add_completion=False)
logger = setup_worker_logging("darwinbox-sync")

SYNC_STATE_KEY = "darwinbox.employee_master"
BREAKER_DROP_RATIO = 0.9  # incoming actives < 90% of previous actives → trip
BREAKER_JUMP_RATIO = 1.5  # incoming total > 150% of previous total → trip
LEAVER_DEBOUNCE_SYNCS = 2
FUZZY_MIN = 0.93
LIVE_STATUSES = ("active", "pending")

# Darwinbox employee_status → internal lifecycle. Unknown values are a schema
# drift signal: the row is skipped-with-error (but stays in the PRESENCE list
# so the absence pass can never exit a person who is present in the feed;
# review finding 2026-08-03). >20 skips aborts the sync.
STATUS_MAP = {"Active": "active", "Pending": "pending", "Inactive": "exited"}

# FieldSpecialist scope — validated by live probe 2026-08-03: word-boundary 'specialist'
# over dept+sub-function+designation matches 857/1698 Active+Pending rows vs
# the wave-1 server-filtered dataset of 859 Logistics FieldSpecialist. Hunter / Runner
# / Connector / Lab are OUT (matches training.user_registry.is_specialist usage).
# \b prevents substring false-positives (a future 'Telspecialistine' dept).
# G-guard: people-specialist-scope-* thresholds in ops/data-quality-check.sh.
SCOPE_RE = re.compile(r"\bspecialist", re.IGNORECASE)

TRACKED_EVENT_FIELDS = {
    "manager_darwinbox_id": "manager_change",
    "departments_hierarchy": "dept_change",
    "designation": "designation_change",
    "office_city": "location_change",
}
HISTORY_FIELDS = [
    "first_name",
    "last_name",
    "employee_status",
    "date_of_joining",
    "date_of_exit",
    "departments_hierarchy",
    "sub_function",
    "designation",
    "company_email",
    "personal_email",
    "manager_darwinbox_id",
    "manager_name",
    "mobile_e164_10",
    "office_city",
    "office_state",
    # spec 208 org fields (date_of_birth deliberately NOT diffed — PII churn
    # in history buys nothing; the column itself is TrainingAcademy-walled)
    "l2_manager_employee_id",
    "l2_manager_name",
    "hod_employee_id",
    "hod_email",
]
CODE_RE = re.compile(r"\(([A-Z]+_\d+)\)\s*$")

# Shared with academy_api/routes.py (_GHOSTS_SQL wraps this) — ONE definition
# of "registry-active FieldSpecialist user with no live FieldSpecialist-scope HR row" so the
# review screen and the offboard-delete file can never disagree.
# Ghost = active MPLE account with NO active HR person AT ALL (2026-08-05).
# The former p.is_specialist_scope condition predates spec 206: when MPLE was
# FieldSpecialist-only, a transfer out of the FieldSpecialist universe meant "delete the MPLE
# account". Post-206 the learner spine is ALL active MPLE users, so that
# condition flagged every non-FieldSpecialist learner (~170 CRM/CCS/CT/OMT staff) as
# ghosts headed for the Delete .xlsx. Match keys hardened the same day:
#  - email: trimmed of stray trailing commas (seen in prod), lowercased both sides
#  - emp_id: kept (separate namespace, blank for 906/1749 active rows)
#  - darwinbox_employee_id: zero-padding-normalized (MPLE '0490' vs HR '490')
#  - mobile: last-10-digit match (FieldSpecialist carry personal gmail in MPLE, so
#    email never matches them; phone does)
# TTBS vendor accounts (employee_code 'TTBS%') have no Darwinbox rows by
# design — excluded per Mohan 2026-08-05.
GHOSTS_WHERE = """
    r.is_active AND r.mple_user_id <> ''
      AND r.employee_code NOT LIKE 'TTBS%'
      AND NOT EXISTS (
          SELECT 1 FROM people.employee p
          WHERE p.status = 'active'
            AND (TRIM(BOTH ' ,' FROM LOWER(COALESCE(r.email,''))) = LOWER(COALESCE(p.company_email,''))
                 OR r.employee_code = p.emp_id
                 OR (r.employee_code ~ '^[0-9]+$'
                     AND p.darwinbox_employee_id ~ '^[0-9]+$'
                     AND ltrim(r.employee_code, '0') = ltrim(p.darwinbox_employee_id, '0'))
                 OR (NULLIF(regexp_replace(COALESCE(r.phone_number,''), '[^0-9]', '', 'g'), '') IS NOT NULL
                     AND RIGHT(regexp_replace(r.phone_number, '[^0-9]', '', 'g'), 10)
                         = RIGHT(COALESCE(p.mobile_e164_10,''), 10))))
"""


def _get_conn():
    """Writer connection — ALWAYS the registered voc_darwinbox_sync role via
    sync_db (its own precedence handles overrides). A bare DATABASE_URL from
    the shared .env must NOT hijack the single-writer identity (adversary
    finding 2026-07-31: it logged the worker in as voc_orchestrator).
    Test monkey-patch target."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_darwinbox_sync", autocommit=False)


def _resolver_dsn():
    """DSN for NameResolver (it cannot use our conn). None → fuzzy skipped."""
    try:
        from src.lib.sync_db import _resolve_dsn

        return _resolve_dsn("voc_darwinbox_sync")
    except Exception:  # noqa: BLE001
        return None


# ── normalize ────────────────────────────────────────────────────────────────


def norm_mobile(raw: str) -> str:
    digits = "".join(c for c in (raw or "") if c.isdigit())
    return digits[-10:] if len(digits) >= 10 else ""


def parse_dmy(raw: str) -> Optional[dt.date]:
    """'14-Jul-2023' → date. Empty/garbage → None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return dt.datetime.strptime(raw, "%d-%b-%Y").date()
    except ValueError:
        return None


def derive_scope(dept: str, sub: Optional[str], desig: Optional[str]) -> bool:
    """FieldSpecialist scope — probed pattern (see SCOPE_RE comment)."""
    blob = f"{dept} {sub or ''} {desig or ''}"
    return bool(SCOPE_RE.search(blob))


def normalize(row: dict) -> dict:
    """Darwinbox row → people.employee column dict. Unknown keys → extra.

    All 21 known dataset fields (2026-08-03 enablement) are explicitly mapped
    so no PII-class field can fall through to the extra JSONB (spec 208 §D2-12).
    """
    known = {
        "first_name",
        "last_name",
        "employee_status",
        "date_of_joining",
        "date_of_exit",
        "departments_hierarchy",
        "sub-function",
        "designation",
        "company_email_id",
        "personal_email_id",
        "direct_manager_employee_id",
        "direct_manager_name",
        "primary_mobile_number",
        "office_city",
        "office_state",
        "employee_id",
        "date_of_birth",
        "hod_email_id",
        "hod_employee_id",
        "l2_manager",
        "l2_manager_employee_id",
    }
    sub = (row.get("sub-function") or "").strip() or None
    desig = (row.get("designation") or "").strip() or None
    dept = (row.get("departments_hierarchy") or "").strip()
    raw_status = (row.get("employee_status") or "").strip()
    email = (row.get("company_email_id") or "").strip().lower() or None
    out = {
        "darwinbox_employee_id": (row.get("employee_id") or "").strip(),
        "darwinbox_key": email,
        "first_name": (row.get("first_name") or "").strip(),
        "last_name": (row.get("last_name") or "").strip(),
        "employee_status": raw_status,
        "status": STATUS_MAP.get(raw_status),
        "date_of_joining": parse_dmy(row.get("date_of_joining", "")),
        "date_of_exit": parse_dmy(row.get("date_of_exit", "")),
        "date_of_birth": parse_dmy(row.get("date_of_birth", "")),
        "departments_hierarchy": dept,
        "sub_function": sub,
        "sub_function_code": (CODE_RE.search(sub).group(1) if sub and CODE_RE.search(sub) else None),
        "designation": desig,
        "designation_code": (CODE_RE.search(desig).group(1) if desig and CODE_RE.search(desig) else None),
        "company_email": email,
        "personal_email": ((row.get("personal_email_id") or "").strip().lower() or None),
        "manager_darwinbox_id": ((row.get("direct_manager_employee_id") or "").strip() or None),
        "manager_name": ((row.get("direct_manager_name") or "").strip() or None),
        "l2_manager_employee_id": ((row.get("l2_manager_employee_id") or "").strip() or None),
        "l2_manager_name": ((row.get("l2_manager") or "").strip() or None),
        "hod_employee_id": ((row.get("hod_employee_id") or "").strip() or None),
        "hod_email": ((row.get("hod_email_id") or "").strip().lower() or None),
        "mobile_e164_10": norm_mobile(row.get("primary_mobile_number", "")),
        "office_city": ((row.get("office_city") or "").strip() or None),
        "office_state": ((row.get("office_state") or "").strip() or None),
        "is_specialist_scope": derive_scope(dept, sub, desig),
        "extra": json.dumps({k: v for k, v in row.items() if k not in known}),
    }
    if not out["darwinbox_employee_id"]:
        raise ValueError(f"row without employee_id: {row.get('first_name')!r}")
    if out["status"] is None:
        raise ValueError(f"unknown employee_status {raw_status!r} for employee_id " f"{out['darwinbox_employee_id']!r}")
    if not out["mobile_e164_10"]:
        out["mobile_e164_10"] = "0000000000"  # keep NOT NULL; unresolved anyway
    return out


# ── movement planning (pure — unit-tested) ───────────────────────────────────


def plan_movement(
    new_status: str, new_scope: bool, pre_status: Optional[str], pre_scope: Optional[bool]
) -> Optional[str]:
    """Decide THE single movement signal for a row this sync.

    Returns 'joiner' | 'rejoiner' | 'leaver' | 'scope_in' | 'scope_out' | None.

    Rules (spec 208 §D2-1 + review findings 2026-08-03):
    - joiner iff incoming Active AND (first sight | pending→active); rejoiner
      for exited→active. Inactive first-sights are silent history backfill.
    - leaver iff observed Active/missing → Inactive transition (immediate,
      no debounce). Pending→Inactive (rescinded) and backfills are silent.
    - scope_change only when NO joiner/leaver fired (status-stable internal
      transfer). A rehire-into-scope emits ONE joiner, not joiner+scope_in
      (double rows in joiners_v = duplicate MPLE uploads); an exit that also
      drops scope emits ONE leaver (scope_out's blanket void would self-ack
      the leaver emitted milliseconds earlier).
    """
    if new_status == "active" and pre_status in (None, "pending"):
        return "joiner"
    if new_status == "active" and pre_status == "exited":
        return "rejoiner"
    if new_status == "exited" and pre_status in ("active", "missing"):
        return "leaver"
    if pre_status is not None and pre_scope is not None and pre_scope != new_scope:
        return "scope_in" if new_scope else "scope_out"
    return None


def _event_payload(n: dict, **extra: Any) -> str:
    """One payload shape for every Python-side movement event."""
    payload = {
        "name": f'{n["first_name"]} {n["last_name"]}'.strip(),
        "dept": n["departments_hierarchy"].split("|")[0],
        "designation": n["designation"],
        "manager_name": n["manager_name"],
        "city": n["office_city"],
    }
    payload.update(extra)
    return json.dumps(payload)


def gate_reason(
    prev_active: int, prev_total: int, n_active_in: int, n_total: int, env: dict
) -> Optional[tuple[str, int]]:
    """Pre-write gates (pure — unit-tested). Returns (message, exit_code) or
    None. All gates trip BEFORE any write (spec 208 §D2-2/5): a tripped
    breaker must stop events from being emitted, not just skip a phase."""
    if prev_total == 0 and env.get("DARWINBOX_BOOTSTRAP") != "1":
        return (
            "people.employee is EMPTY and DARWINBOX_BOOTSTRAP != 1 — "
            "refusing an implicit bootstrap (would silently pre-ack "
            "every joiner)",
            int(ExitCode.CONFIG),
        )
    if (
        prev_active > 0
        and n_active_in < prev_active * BREAKER_DROP_RATIO
        and env.get("DARWINBOX_ACCEPT_COUNT_DROP") != "1"
    ):
        return (f"drop breaker: incoming actives {n_active_in} < 90% of " f"previous {prev_active}", int(ExitCode.DATA))
    if prev_total > 0 and n_total > prev_total * BREAKER_JUMP_RATIO and env.get("DARWINBOX_ACCEPT_COUNT_JUMP") != "1":
        return (
            f"jump breaker: incoming total {n_total} > 150% of "
            f"previous {prev_total} — upstream scope flip? "
            "(Jul-31 flood lesson)",
            int(ExitCode.DATA),
        )
    return None


# ── resolve ──────────────────────────────────────────────────────────────────

NOT_ATTEMPTED = {
    "emp_id": None,
    "specialist_id": None,
    "mple_user_id": None,
    "resolution": "not_attempted",
    "resolution_confidence": None,
}


def resolve_row(conn, n: dict, resolver=None) -> tuple[dict, Optional[dict]]:
    """Return (link fields, conflict-or-None) for one normalized row. lld §4.

    Gates itself: every resolution source (specialist.master, user_registry,
    fuzzy) is FieldSpecialist-only — non-FieldSpecialist or non-live rows come back
    not_attempted (spec 208 §D2-3; the gate lives HERE so no future caller
    can accidentally run an exited row through the fuzzy resolver)."""
    if not (n["is_specialist_scope"] and n["status"] in LIVE_STATUSES):
        return dict(NOT_ATTEMPTED), None
    links: dict[str, Any] = {
        "emp_id": None,
        "specialist_id": None,
        "mple_user_id": None,
        "resolution": "unresolved",
        "resolution_confidence": None,
    }
    conflict: Optional[dict] = None
    with conn.cursor() as cur:
        # (a) mobile exact vs specialist.master (expression-indexed, mig 190)
        cur.execute(
            """SELECT specialist_id, emp_id, name_canonical, status
               FROM specialist.master
               WHERE RIGHT(regexp_replace(COALESCE(mobile_number,''),'\\D','','g'),10) = %s""",
            (n["mobile_e164_10"],),
        )
        cands = cur.fetchall()
        if len(cands) == 1:
            links.update(
                specialist_id=cands[0][0], emp_id=cands[0][1], resolution="mobile_unique", resolution_confidence=1.0
            )
        elif len(cands) > 1:
            active = [c for c in cands if c[3] == "active"]
            conflict = {
                "conflict_type": "dup_mobile",
                "candidates": [{"specialist_id": c[0], "emp_id": c[1], "name": c[2], "status": c[3]} for c in cands],
            }
            if len(active) == 1:
                links.update(
                    specialist_id=active[0][0], emp_id=active[0][1], resolution="mobile_unique", resolution_confidence=0.9
                )
        # (b) email vs user_registry (adds mple link; may also fill emp_id —
        # legitimate same-namespace write: employee_code ≡ emp_id)
        if n["darwinbox_key"]:
            cur.execute(
                """SELECT employee_code, mple_user_id FROM training.user_registry
                   WHERE LOWER(email) = %s""",
                (n["darwinbox_key"],),
            )
            reg = cur.fetchall()
            if len(reg) == 1:
                links["mple_user_id"] = reg[0][1] or None
                if not links["emp_id"]:
                    links["emp_id"] = reg[0][0]
                if links["resolution"] == "unresolved":
                    links.update(resolution="email_registry", resolution_confidence=1.0)
        # (c) fuzzy name fallback (resolver shared across the run; dsn-less
        # environments skip fuzzy instead of silently matching nothing)
        if links["resolution"] == "unresolved" and resolver is not None:
            full = f'{n["first_name"]} {n["last_name"]}'.strip()
            res = resolver.resolve(full, hub_hint=n["office_city"], source="darwinbox_sync", confidence_min=FUZZY_MIN)
            if res.specialist_id is not None:
                links.update(
                    specialist_id=res.specialist_id, resolution="fuzzy_name", resolution_confidence=round(res.confidence, 3)
                )
        # Dup-link guard v2 (spec 208 §D2-8): never let two people rows share
        # one specialist/mple identity. Discriminates by darwinbox_employee_id
        # (email can be NULL org-wide) and PREFERS THE LIVE ROW — a link held
        # by an exited stint is stolen for the active person (rehire-new-id
        # edge), with an informational conflict; never quarantine the live row.
        for link_col in ("specialist_id", "mple_user_id"):
            if links[link_col] is None:
                continue
            cur.execute(
                f"""SELECT person_id, status, darwinbox_employee_id
                    FROM people.employee
                    WHERE {link_col} = %s AND darwinbox_employee_id <> %s""",
                (links[link_col], n["darwinbox_employee_id"]),
            )
            claims = cur.fetchall()
            if not claims:
                continue
            live_claims = [c for c in claims if c[1] != "exited"]
            if not live_claims:
                # steal from the exited stint(s); reset their resolution
                # fields too — a stint stripped of its links must not keep
                # claiming resolution='mobile_unique' (review finding)
                cur.execute(
                    f"""UPDATE people.employee
                        SET {link_col} = NULL,
                            emp_id = CASE WHEN %(is_specialist)s THEN NULL
                                          ELSE emp_id END,
                            resolution = 'not_attempted',
                            resolution_confidence = NULL,
                            updated_at = NOW()
                        WHERE person_id = ANY(%(pids)s)""",
                    {"is_specialist": link_col == "specialist_id", "pids": [c[0] for c in claims]},
                )
                if conflict is None:
                    conflict = {
                        "conflict_type": "status_disagreement",
                        "candidates": [
                            {link_col: links[link_col], "stolen_from_exited_stints": [c[2] for c in claims]}
                        ],
                    }
            else:
                # a live row already owns it → this row loses the link
                if conflict is None:
                    conflict = {
                        "conflict_type": "dup_mobile",
                        "candidates": [{link_col: links[link_col], "claimed_by": "another people row"}],
                    }
                if link_col == "specialist_id":
                    links.update(specialist_id=None, emp_id=None, resolution="unresolved", resolution_confidence=None)
                else:
                    links["mple_user_id"] = None
        # (d) status disagreement (informational conflict)
        if links["specialist_id"] is not None and conflict is None:
            cur.execute("SELECT status FROM specialist.master WHERE specialist_id = %s", (links["specialist_id"],))
            row = cur.fetchone()
            if row and row[0] != "active":
                conflict = {
                    "conflict_type": "status_disagreement",
                    "candidates": [{"specialist_id": links["specialist_id"], "status": row[0]}],
                }
    return links, conflict


# ── sync ─────────────────────────────────────────────────────────────────────

# FOR UPDATE pre-read: person_id + HISTORY_FIELDS + status + is_specialist_scope
_PRE_READ_SQL = """SELECT person_id, {fields}, status, is_specialist_scope
                   FROM people.employee WHERE darwinbox_employee_id = %s
                   FOR UPDATE""".format(fields=", ".join(HISTORY_FIELDS))


def _abort(conn, s: DarwinboxSyncSummary, msg: str, code: int) -> None:
    """Gate abort — record sync.state error (repo convention: status +
    error column, last_synced_at NOT advanced so freshness monitors see the
    stall; review finding 2026-08-03), surface, exit. Connection cleanup
    belongs to the caller's finally."""
    s.errors.append(msg)
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO sync.state (source, status, error, updated_at)
               VALUES (%s, 'breaker', %s, NOW())
               ON CONFLICT (source) DO UPDATE
               SET status = 'breaker', error = EXCLUDED.error,
                   updated_at = NOW()""",
            (SYNC_STATE_KEY, msg),
        )
    conn.commit()
    emit_summary(s)
    raise typer.Exit(code)


@app.command()
def sync(dry_run: bool = typer.Option(False, "--dry-run")) -> None:  # noqa: B008 -- Typer CLI declaration
    from src.lib.darwinbox_client import (
        DarwinboxClient,
        DarwinboxError,
        DarwinboxShapeError,
    )

    s = DarwinboxSyncSummary(
        fetched=0, upserted=0, joiners=0, leavers_emitted=0, leavers_pending=0, changes=0, conflicts=0, dry_run=dry_run
    )
    try:
        rows = DarwinboxClient().fetch_employees()
    except DarwinboxShapeError as exc:
        s.errors.append(str(exc))
        emit_summary(s)
        raise typer.Exit(ExitCode.DATA)
    except DarwinboxError as exc:
        s.errors.append(str(exc))
        emit_summary(s)
        raise typer.Exit(ExitCode.UPSTREAM)
    s.fetched = len(rows)

    # PRESENCE list is built from EVERY fetched row with an id — including
    # rows normalize() rejects (unknown status). A person present in the feed
    # must never be absence-exited because their status string drifted.
    present_ids = [(r.get("employee_id") or "").strip() for r in rows if (r.get("employee_id") or "").strip()]
    normed = []
    for r in rows:
        try:
            normed.append(normalize(r))
        except ValueError as exc:
            s.errors.append(f"row skipped: {exc}")
    if len(rows) - len(normed) > 20:
        s.errors.append("more than 20 unparseable rows — aborting before diff")
        emit_summary(s)
        raise typer.Exit(ExitCode.DATA)
    keys = [n["darwinbox_employee_id"] for n in normed]
    if len(set(keys)) != len(keys):
        s.errors.append("duplicate employee_id in dataset — anchor broken")
        emit_summary(s)
        raise typer.Exit(ExitCode.DATA)

    s.statuses = dict(collections.Counter(n["status"] for n in normed))
    n_active_in = s.statuses.get("active", 0)
    s.scope_specialist = sum(1 for n in normed if n["is_specialist_scope"])

    conn = _get_conn()
    resolver = None
    dsn = _resolver_dsn()
    if dsn:
        from src.lib.name_resolver import NameResolver

        resolver = NameResolver(database_url=dsn)
    else:
        s.errors.append("fuzzy resolution skipped: no resolver DSN")
    try:
        with conn.cursor() as cur:
            # one sync at a time — timer + manual run must not interleave
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('darwinbox_sync'))")
            cur.execute("SELECT count(*) FROM people.employee WHERE status = 'active'")
            prev_active = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM people.employee")
            prev_total = cur.fetchone()[0]

        bootstrap = prev_total == 0
        gate = gate_reason(prev_active, prev_total, n_active_in, len(normed), dict(os.environ))
        if gate is not None:
            s.breaker_tripped = True
            _abort(conn, s, gate[0], gate[1])

        for n in normed:
            links, conflict = resolve_row(conn, n, resolver=resolver)
            method = links["resolution"]
            s.resolved_by_method[method] = s.resolved_by_method.get(method, 0) + 1
            if conflict:
                s.conflicts += 1
                if not dry_run:
                    with conn.cursor() as cur:
                        cur.execute(
                            """INSERT INTO people.resolution_conflict
                               (darwinbox_employee_id, darwinbox_key,
                                conflict_type, candidates)
                               SELECT %s, %s, %s, %s
                               WHERE NOT EXISTS (
                                   SELECT 1 FROM people.resolution_conflict
                                   WHERE darwinbox_employee_id = %s
                                     AND conflict_type = %s
                                     AND resolved_at IS NULL)""",
                            (
                                n["darwinbox_employee_id"],
                                n["darwinbox_key"],
                                conflict["conflict_type"],
                                json.dumps(conflict["candidates"]),
                                n["darwinbox_employee_id"],
                                conflict["conflict_type"],
                            ),
                        )
            if dry_run:
                continue
            with conn.cursor() as cur:
                cur.execute(_PRE_READ_SQL, (n["darwinbox_employee_id"],))
                pre = cur.fetchone()
                pre_status = pre[-2] if pre is not None else None
                pre_scope = pre[-1] if pre is not None else None
                cur.execute(
                    """INSERT INTO people.employee
                       (darwinbox_employee_id, darwinbox_key, first_name, last_name,
                        employee_status, status, is_specialist_scope,
                        date_of_joining, date_of_exit, date_of_birth,
                        departments_hierarchy,
                        sub_function, sub_function_code, designation, designation_code,
                        company_email, personal_email, manager_darwinbox_id, manager_name,
                        l2_manager_employee_id, l2_manager_name,
                        hod_employee_id, hod_email,
                        mobile_e164_10, office_city, office_state,
                        emp_id, specialist_id, mple_user_id, resolution, resolution_confidence,
                        extra, darwinbox_synced_at, last_seen_at)
                       VALUES (%(darwinbox_employee_id)s, %(darwinbox_key)s,
                        %(first_name)s, %(last_name)s,
                        %(employee_status)s, %(status)s, %(is_specialist_scope)s,
                        %(date_of_joining)s, %(date_of_exit)s, %(date_of_birth)s,
                        %(departments_hierarchy)s,
                        %(sub_function)s, %(sub_function_code)s, %(designation)s,
                        %(designation_code)s, %(company_email)s, %(personal_email)s,
                        %(manager_darwinbox_id)s, %(manager_name)s,
                        %(l2_manager_employee_id)s, %(l2_manager_name)s,
                        %(hod_employee_id)s, %(hod_email)s,
                        %(mobile_e164_10)s, %(office_city)s, %(office_state)s,
                        %(emp_id)s, %(specialist_id)s, %(mple_user_id)s, %(resolution)s,
                        %(resolution_confidence)s, %(extra)s, NOW(), NOW())
                       ON CONFLICT (darwinbox_employee_id) DO UPDATE SET
                        darwinbox_key = EXCLUDED.darwinbox_key,
                        first_name = EXCLUDED.first_name,
                        last_name = EXCLUDED.last_name,
                        employee_status = EXCLUDED.employee_status,
                        status = EXCLUDED.status,
                        is_specialist_scope = EXCLUDED.is_specialist_scope,
                        date_of_joining = EXCLUDED.date_of_joining,
                        date_of_exit = EXCLUDED.date_of_exit,
                        date_of_birth = EXCLUDED.date_of_birth,
                        departments_hierarchy = EXCLUDED.departments_hierarchy,
                        sub_function = EXCLUDED.sub_function,
                        sub_function_code = EXCLUDED.sub_function_code,
                        designation = EXCLUDED.designation,
                        designation_code = EXCLUDED.designation_code,
                        company_email = EXCLUDED.company_email,
                        personal_email = EXCLUDED.personal_email,
                        manager_darwinbox_id = EXCLUDED.manager_darwinbox_id,
                        manager_name = EXCLUDED.manager_name,
                        l2_manager_employee_id = EXCLUDED.l2_manager_employee_id,
                        l2_manager_name = EXCLUDED.l2_manager_name,
                        hod_employee_id = EXCLUDED.hod_employee_id,
                        hod_email = EXCLUDED.hod_email,
                        mobile_e164_10 = EXCLUDED.mobile_e164_10,
                        office_city = EXCLUDED.office_city,
                        office_state = EXCLUDED.office_state,
                        emp_id = COALESCE(people.employee.emp_id, EXCLUDED.emp_id),
                        specialist_id = COALESCE(people.employee.specialist_id, EXCLUDED.specialist_id),
                        mple_user_id = COALESCE(people.employee.mple_user_id, EXCLUDED.mple_user_id),
                        resolution = CASE WHEN people.employee.resolution
                                               IN ('unresolved','not_attempted')
                                          THEN EXCLUDED.resolution
                                          ELSE people.employee.resolution END,
                        resolution_confidence = COALESCE(people.employee.resolution_confidence,
                                                         EXCLUDED.resolution_confidence),
                        absent_syncs = 0,
                        extra = EXCLUDED.extra,
                        darwinbox_synced_at = NOW(),
                        last_seen_at = NOW(),
                        updated_at = NOW()
                       RETURNING person_id""",
                    {**n, **links},
                )
                person_id = cur.fetchone()[0]
                s.upserted += 1
                move = plan_movement(n["status"], n["is_specialist_scope"], pre_status, pre_scope)
                if move in ("joiner", "rejoiner"):
                    s.joiners += 1
                    if move == "rejoiner":
                        # void stale unacked leaver events — an active person
                        # must never sit in the offboard queue
                        cur.execute(
                            """UPDATE people.movement_event
                               SET academy_acked_at = NOW(),
                                   payload = payload ||
                                       '{"voided_by":"system","void_reason":"rejoin"}'
                               WHERE person_id = %s AND event_type = 'leaver'
                                 AND academy_acked_at IS NULL""",
                            (person_id,),
                        )
                    cur.execute(
                        """INSERT INTO people.movement_event
                           (person_id, event_type, payload, academy_acked_at)
                           VALUES (%s, 'joiner', %s,
                                   CASE WHEN %s THEN NOW() ELSE NULL END)""",
                        (
                            person_id,
                            _event_payload(
                                n,
                                **({"bootstrap": True} if bootstrap else {}),
                                **({"rejoin": True} if move == "rejoiner" else {}),
                            ),
                            bootstrap,
                        ),
                    )
                elif move == "leaver":
                    # signal-driven leaver: the feed says Inactive — immediate,
                    # no debounce. was_specialist_scope preserves the offboard
                    # queue's view of them even if the exit row also dropped
                    # the FieldSpecialist designation (leavers_v filter, mig 190).
                    s.leavers_emitted += 1
                    cur.execute(
                        """INSERT INTO people.movement_event (person_id, event_type, payload)
                           VALUES (%s, 'leaver', %s)""",
                        (
                            person_id,
                            _event_payload(
                                n,
                                source="employee_status",
                                was_specialist_scope=bool(pre_scope or n["is_specialist_scope"]),
                                date_of_exit=(n["date_of_exit"].isoformat() if n["date_of_exit"] else None),
                            ),
                        ),
                    )
                elif move in ("scope_in", "scope_out"):
                    direction = "in" if move == "scope_in" else "out"
                    s.scope_changes += 1
                    if direction == "out":
                        # person left the FieldSpecialist universe — orphaned unacked
                        # events would sit invisible behind scoped views
                        cur.execute(
                            """UPDATE people.movement_event
                               SET academy_acked_at = NOW(),
                                   payload = payload ||
                                       '{"voided_by":"system","void_reason":"out_of_scope"}'
                               WHERE person_id = %s AND academy_acked_at IS NULL""",
                            (person_id,),
                        )
                    else:
                        # symmetric: re-entering scope voids a stale unacked
                        # scope-out so the person can't sit in BOTH queues
                        cur.execute(
                            """UPDATE people.movement_event
                               SET academy_acked_at = NOW(),
                                   payload = payload ||
                                       '{"voided_by":"system","void_reason":"back_in_scope"}'
                               WHERE person_id = %s AND event_type = 'scope_change'
                                 AND payload->>'direction' = 'out'
                                 AND academy_acked_at IS NULL""",
                            (person_id,),
                        )
                    cur.execute(
                        """INSERT INTO people.movement_event
                           (person_id, event_type, payload)
                           VALUES (%s, 'scope_change', %s)""",
                        (person_id, _event_payload(n, direction=direction)),
                    )
                if pre is not None:
                    pre_map = dict(zip(["person_id"] + HISTORY_FIELDS, pre[:-2], strict=False))
                    for f in HISTORY_FIELDS:
                        old, new = pre_map[f], n.get(f)
                        old_s = "" if old is None else str(old)
                        new_s = "" if new is None else str(new)
                        if old_s != new_s:
                            s.changes += 1
                            cur.execute(
                                """INSERT INTO people.employee_history
                                   (person_id, field_changed, old_value, new_value)
                                   VALUES (%s, %s, %s, %s)""",
                                (person_id, f, old_s, new_s),
                            )
                            ev = TRACKED_EVENT_FIELDS.get(f)
                            if ev:
                                cur.execute(
                                    """INSERT INTO people.movement_event
                                       (person_id, event_type, payload)
                                       VALUES (%s, %s, %s)""",
                                    (person_id, ev, json.dumps({"field": f, "old": old_s, "new": new_s})),
                                )

        if not dry_run:
            with conn.cursor() as cur:
                # absence fallback — feed regression safety net. Signal-driven
                # exits (above) are primary; rows merely MISSING from the feed
                # keep the 2-sync debounce. Vanished 'pending' rows (rescinded
                # offers) expire straight to exited with no leaver event.
                # present_ids (not keys) so status-unparseable rows are safe.
                cur.execute(
                    """UPDATE people.employee
                       SET status = 'exited', updated_at = NOW()
                       WHERE status = 'pending'
                         AND NOT (darwinbox_employee_id = ANY(%s))""",
                    (present_ids,),
                )
                cur.execute(
                    """UPDATE people.employee
                       SET absent_syncs = absent_syncs + 1,
                           status = 'missing', updated_at = NOW()
                       WHERE status IN ('active','missing')
                         AND NOT (darwinbox_employee_id = ANY(%s))
                       RETURNING person_id, absent_syncs""",
                    (present_ids,),
                )
                for person_id, absent in cur.fetchall():
                    if absent >= LEAVER_DEBOUNCE_SYNCS:
                        cur.execute(
                            """INSERT INTO people.movement_event (person_id, event_type, payload)
                               SELECT %s, 'leaver',
                                      jsonb_build_object('name', first_name || ' ' || last_name,
                                                         'dept', split_part(departments_hierarchy,'|',1),
                                                         'source', 'absence',
                                                         'was_specialist_scope', is_specialist_scope,
                                                         'last_seen_at', last_seen_at)
                               FROM people.employee e WHERE e.person_id = %s
                                 AND NOT EXISTS (
                                    SELECT 1 FROM people.movement_event le
                                    WHERE le.person_id = e.person_id
                                      AND le.event_type = 'leaver'
                                      AND le.detected_at > COALESCE((
                                          SELECT max(j.detected_at) FROM people.movement_event j
                                          WHERE j.person_id = e.person_id
                                            AND j.event_type = 'joiner'), '-infinity'))""",
                            (person_id, person_id),
                        )
                        if cur.rowcount:
                            s.leavers_emitted += 1
                        cur.execute(
                            """UPDATE people.employee SET status='exited',
                                       updated_at=NOW() WHERE person_id=%s""",
                            (person_id,),
                        )
                    else:
                        s.leavers_pending += 1
                cur.execute(
                    """INSERT INTO sync.state (source, last_synced_at, status, error)
                       VALUES (%s, NOW(), 'ok', NULL)
                       ON CONFLICT (source) DO UPDATE
                       SET last_synced_at = NOW(), status = 'ok', error = NULL""",
                    (SYNC_STATE_KEY,),
                )
            conn.commit()
        else:
            conn.rollback()
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 — worker boundary
        conn.rollback()
        s.errors.append(repr(exc))
        emit_summary(s)
        raise typer.Exit(ExitCode.DATA)
    finally:
        conn.close()

    emit_summary(s)
    raise typer.Exit(ExitCode.OK)


# ── export-enriched ──────────────────────────────────────────────────────────

# The specialist.master join is split into two single-condition LEFT JOINs
# (specialist_id arm + emp_id fallback arm) — an OR-join here is the exact plan
# shape that already burned this repo once (commit 5707256f).
ENRICHED_SQL = """
WITH p_side AS (
    SELECT COALESCE(p.resolution, 'unresolved') AS match,
           p.darwinbox_employee_id,
           p.first_name, p.last_name, p.employee_status, p.status AS people_status,
           p.is_specialist_scope,
           p.departments_hierarchy, p.sub_function, p.designation,
           p.company_email, p.personal_email,
           p.manager_darwinbox_id, p.manager_name,
           p.l2_manager_employee_id, p.l2_manager_name, p.hod_email,
           p.mobile_e164_10, p.office_city, p.office_state,
           p.date_of_joining AS dbx_doj, p.date_of_exit AS dbx_exit,
           COALESCE(m1.specialist_id, m2.specialist_id) AS specialist_id,
           COALESCE(m1.emp_id, m2.emp_id) AS emp_id,
           COALESCE(m1.name_canonical, m2.name_canonical) AS name_canonical,
           COALESCE(m1.status, m2.status) AS master_status,
           COALESCE(m1.doj, m2.doj) AS master_doj,
           COALESCE(m1.hub_name, m2.hub_name) AS hub_name,
           COALESCE(m1.city_code, m2.city_code) AS city_code,
           COALESCE(m1.hmo_name, m2.hmo_name) AS hmo_name,
           COALESCE(m1.hmo_email, m2.hmo_email) AS hmo_email,
           r.mple_user_id, r.designation AS registry_designation,
           r.department AS registry_department, r.is_active AS mple_active
    FROM people.employee p
    LEFT JOIN specialist.master m1 ON m1.specialist_id = p.specialist_id
    LEFT JOIN specialist.master m2 ON p.specialist_id IS NULL
                              AND p.emp_id IS NOT NULL
                              AND m2.emp_id = p.emp_id
    LEFT JOIN training.user_registry r
           ON r.employee_code = COALESCE(p.emp_id, m1.emp_id, m2.emp_id)
),
m_only AS (
    SELECT 'master_only_active' AS match,
           NULL AS darwinbox_employee_id,
           NULL AS first_name, NULL AS last_name, NULL AS employee_status,
           NULL AS people_status, NULL::boolean AS is_specialist_scope,
           NULL AS departments_hierarchy, NULL AS sub_function,
           NULL AS designation, NULL AS company_email, NULL AS personal_email,
           NULL AS manager_darwinbox_id, NULL AS manager_name,
           NULL AS l2_manager_employee_id, NULL AS l2_manager_name,
           NULL AS hod_email, NULL AS mobile_e164_10,
           NULL AS office_city, NULL AS office_state,
           NULL::date AS dbx_doj, NULL::date AS dbx_exit,
           m.specialist_id, m.emp_id, m.name_canonical, m.status AS master_status,
           m.doj AS master_doj, m.hub_name, m.city_code, m.hmo_name, m.hmo_email,
           r.mple_user_id, r.designation AS registry_designation,
           r.department AS registry_department, r.is_active AS mple_active
    FROM specialist.master m
    LEFT JOIN training.user_registry r ON r.employee_code = m.emp_id
    WHERE m.status = 'active'
      AND NOT EXISTS (
          SELECT 1 FROM people.employee p WHERE p.specialist_id = m.specialist_id)
      AND NOT EXISTS (
          SELECT 1 FROM people.employee p
          WHERE p.emp_id IS NOT NULL AND p.emp_id = m.emp_id)
)
SELECT * FROM p_side
UNION ALL
SELECT * FROM m_only
ORDER BY match, specialist_id NULLS LAST
"""


@app.command("export-enriched")
def export_enriched(out: Optional[Path] = typer.Option(None, "--out")) -> None:  # noqa: B008 -- Typer CLI declaration
    out = out or Path(f"exports/specialist_enriched_{dt.date.today().isoformat()}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(ENRICHED_SQL)
            cols = [d[0] for d in cur.description]
            with out.open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(cur.fetchall())
    finally:
        conn.close()
    print(json.dumps({"summary": {"out": str(out)}}), flush=True)


# ── mple-files ───────────────────────────────────────────────────────────────

MPLE_UPLOAD_HEADERS = [
    "SrNo",
    "First Name *",
    "Last Name",
    "Employee Code",
    "Head Qtr",
    "Unit",
    "Zone",
    "Region",
    "Designation",
    "Status",
    "Reporting Manager",
    "Mobile Country Name *",
    "Mobile",
    "Email *",
    "Role *",
    "Department",
    "Password",
]
MPLE_DELETE_HEADERS = ["Email", "EmployeeCode"]


def _strip_code(v: Optional[str]) -> str:
    return CODE_RE.sub("", v or "").strip()


def _active_emails(conn) -> set:
    """Emails currently owned by a live person. With UNIQUE(email) gone,
    Darwinbox can reassign an exited stint's email to a new hire — a delete
    file must never carry an email a live account answers to (review finding:
    MPLE bulk-delete keys on email)."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT company_email FROM people.employee
               WHERE status IN ('active','pending') AND company_email IS NOT NULL"""
        )
        return {r[0] for r in cur.fetchall()}


def build_mple_rows(conn, kind: str) -> list[list[str]]:
    view = "people.joiners_v" if kind == "joiners" else "people.leavers_v"
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT v.first_name, v.last_name, v.emp_id, v.office_city,
                   v.designation, h.effective_manager_email, v.mobile_e164_10,
                   v.company_email, v.departments_hierarchy
            FROM {view} v
            LEFT JOIN people.hierarchy_v h ON h.person_id = v.person_id
            ORDER BY v.detected_at""")
        rows = cur.fetchall()
    if kind == "offboard-delete":
        live = _active_emails(conn)
        # blank an email a live person now owns — delete by employee code only
        out = [["" if (r[7] or "") in live else (r[7] or ""), r[2] or ""] for r in rows]
        # plus ghosts: registry-active users with no active HR person at all
        # (spec-206 semantics; TTBS vendor accounts excluded). GHOSTS_WHERE is
        # the single shared definition (also used by the TrainingAcademy review screen).
        with conn.cursor() as cur:
            cur.execute(
                f"""SELECT COALESCE(r.email,''), r.employee_code
                    FROM training.user_registry r
                    WHERE {GHOSTS_WHERE}"""
            )
            seen = {(e, c) for e, c in out}
            for email, code in cur.fetchall():
                email = "" if email in live else email
                if (email, code) not in seen:
                    out.append([email, code or ""])
        return out
    status = "Active" if kind == "joiners" else "Inactive"
    out = []
    blocked = 0
    for r in rows:
        if kind == "joiners" and not r[7]:
            # MPLE upload requires "Email *" — hold the row back rather than
            # emit an invalid file (spec 208 §D2-13); it stays unacked in the
            # queue until HR fills the email in Darwinbox.
            blocked += 1
            continue
        mobile = r[6] if r[6] and r[6] != "0000000000" else ""
        # effective_manager_email (view) already walks manager → l2 → HOD
        # skipping exited rows — one escalation rule for every consumer.
        # random per-row password — MPLE's first-login reset behavior is
        # unconfirmed (Mohan 2026-07-31: "I don't know"), so never derive
        # guessable credentials from public fields.
        pw = "Or@" + secrets.token_urlsafe(8)
        out.append(
            [
                str(len(out) + 1),
                r[0],
                r[1] or "",
                r[2] or "",
                r[3] or "",
                "",
                "",
                "",
                _strip_code(r[4]),
                status,
                r[5] or "",
                "+91 (india)",
                mobile,
                r[7] or "",
                "user",
                (r[8] or "").split("|")[0],
                pw,
            ]
        )
    if blocked:
        logger.warning("mple %s: %d row(s) held back (missing company email)", kind, blocked)
    return out


@app.command("mple-files")
def mple_files(
    kind: str = typer.Option(..., "--kind"),  # noqa: B008 -- Typer CLI declaration
    out: Optional[Path] = typer.Option(None, "--out"),  # noqa: B008 -- Typer CLI declaration
) -> None:
    if kind not in ("joiners", "offboard-edit", "offboard-delete"):
        raise typer.Exit(ExitCode.CONFIG)
    from openpyxl import Workbook

    out = out or Path(f"exports/mple_{kind}_{dt.date.today().isoformat()}.xlsx")
    out.parent.mkdir(parents=True, exist_ok=True)
    conn = _get_conn()
    try:
        rows = build_mple_rows(conn, kind)
    finally:
        conn.close()
    wb = Workbook()
    ws = wb.active
    ws.append(MPLE_DELETE_HEADERS if kind == "offboard-delete" else MPLE_UPLOAD_HEADERS)
    for r in rows:
        ws.append(r)
    wb.save(out)
    print(json.dumps({"summary": {"out": str(out), "rows": len(rows)}}), flush=True)


if __name__ == "__main__":
    app()
