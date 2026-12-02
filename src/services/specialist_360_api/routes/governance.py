"""
Governance reads + append-only writes for V2-GOV (spec 217, components C15c-C15k).

GET  /v1/governance/summary          sentence slots (R43) — values only, template is client-side
GET  /v1/governance/log              access + export log, filters on purpose / subject_specialist_id ONLY
GET  /v1/governance/log/export.csv   PUB-1 server-side CSV; self-logs (GOV-1) in one transaction
POST /v1/governance/log/{id}/review  GOV-4 mark — append; a re-mark supersedes, never UPDATEs
GET  /v1/governance/freshness        3 nightly jobs + 6 feeds; UNRUN renders blind, never green
GET  /v1/governance/build-status     partition state; 3040 Suspended renders degraded, never zero
GET  /v1/governance/audit-trail      intervention + cohort family, supersessions visible, read-only
GET  /v1/governance/scopes           grants · dormant · pending-from-Darwinbox · unresolved HMO ids
POST /v1/governance/rebuild-request  GAP-8 / RCN-5 — appends a request; NEVER runs a build

Gate: every route rank >= 20 (`require_tier("rbac_admin")`); rebuild additionally
gated to the `VOC_CT_DQ_OWNERS` env list (hld §9, risks R9).

Single-writer discipline (hld §6 choice B): this module never writes `rbac.user_role`
or `rbac.action_scope` — scope grants live in auth_gate's /admin/rbac/grant-scope.
It writes `rbac.access_log` only for the CSV self-log (GOV-1 symmetry), and only
INSERTs anywhere (E5).

This module never filters, counts or orders on `rbac.access_log.notes` — the
docstring sentence is the only place the word appears (SCREEN-LIST:452).

Absent substrate (migration 202 / 213 not applied, cohort tables missing) returns
503 with `{"message", "blocked_on"}` (lld §3 envelope) — never invented rows.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.config import settings
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.shared.auth_gate import AccessContext, require_tier

router = APIRouter(
    prefix="/v1/governance",
    tags=["governance"],
    dependencies=[Depends(verify_internal_key), Depends(get_ctx), Depends(require_tier("rbac_admin"))],
)

SERVICE_NAME = "specialist-360-api"
GOV_SCOPE_TYPES = ("national", "city", "hubs")

# Entity 33 export states (E1a band 33xx)
EXPORT_REQUESTED = 3310
EXPORT_DENIED = 3340
EXPORT_COMPLETED = 3350

# Entity 30 partition states
PARTITION_REBUILD_PENDING = 3030
PARTITION_SUSPENDED = 3040
PARTITION_REBUILT = 3060

ACTIONS = ("exit-evidence view", "exit-evidence download", "joiner-list export", "PII reveal", "CSV export")
ActionName = Literal["exit-evidence view", "exit-evidence download", "joiner-list export", "PII reveal", "CSV export"]

JOB_NAMES = ("fact build", "sheet render", "reconciliation")
FEED_NAMES = (
    "scorecard sync",
    "penalty sync",
    "MPLE module sync",
    "people (Darwinbox)",
    "hematoma (Customer VOC ingest)",
    "difficult vein",
)
# sync.state source patterns per feed. A feed whose pattern matches no row renders
# "not wired" — never an invented timestamp. Difficult vein has no feed yet (C6).
FEED_SOURCE_LIKE = {
    "scorecard sync": "%scorecard%",
    "MPLE module sync": "%mple%",
    "people (Darwinbox)": "%darwinbox%",
    "hematoma (Customer VOC ingest)": "%hematoma%",
}
FEED_FRESH_WITHIN = timedelta(hours=36)


# --------------------------------------------------------------------------- #
# Helpers                                                                        #
# --------------------------------------------------------------------------- #


def _substrate_503(exc: Exception, blocked_on: list[str]) -> HTTPException:
    msg = str(exc)
    low = msg.lower()
    if "does not exist" in low or "permission denied" in low or "undefined" in low:
        return HTTPException(
            status_code=503,
            detail={"message": "governance substrate not wired", "blocked_on": blocked_on, "error": msg[:160]},
        )
    raise exc


def _iso(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)


def _ctx_of(request: Request) -> AccessContext:
    ctx: Optional[AccessContext] = getattr(request.state, "access_context", None)
    if ctx is None:
        raise HTTPException(status_code=500, detail="AccessContext missing on request.state")
    return ctx


def _dq_owners() -> set[str]:
    raw = settings.voc_ct_dq_owners or ""
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


# --------------------------------------------------------------------------- #
# SQL                                                                            #
# --------------------------------------------------------------------------- #

_SENTENCE_SLOTS_SQL = """
WITH win AS (SELECT now() - make_interval(days => $1) AS s)
SELECT
  (SELECT COUNT(*) FROM rbac.access_log a JOIN win ON a.accessed_at >= win.s
     WHERE a.endpoint LIKE '%exit-evidence%' AND a.method = 'GET' AND a.status_code = 200)      AS exit_view_count,
  (SELECT COUNT(*) FROM specialist_wbr.export_log e JOIN win ON e.requested_at >= win.s
     WHERE e.report_id = 'exit-evidence' AND e.state_code = 3350)                                AS exit_download_count,
  (SELECT COUNT(DISTINCT a.email) FROM rbac.access_log a JOIN win ON a.accessed_at >= win.s
     WHERE a.endpoint LIKE '%exit-evidence%')                                                    AS exit_people_count,
  (SELECT COUNT(*) = COUNT(a.purpose) FROM rbac.access_log a JOIN win ON a.accessed_at >= win.s
     WHERE a.endpoint LIKE '%exit-evidence%' AND a.status_code = 200)                            AS all_with_purpose,
  (SELECT COUNT(*) FROM specialist_wbr.export_log e JOIN win ON e.requested_at >= win.s
     WHERE e.report_id = 'joiner-list' AND e.state_code = 3350)                                  AS joiner_export_count,
  (SELECT COUNT(*) FROM rbac.access_log a JOIN win ON a.accessed_at >= win.s WHERE a.pii_revealed) AS pii_reveal_count
"""

# Log read: purpose / subject_specialist_id are the ONLY content filters (C4a).
_LOG_SELECT = """
SELECT a.access_id, a.accessed_at, a.email AS viewer, a.resolved_tier,
       a.endpoint, a.method, a.status_code, a.pii_revealed,
       a.purpose, a.subject_specialist_id,
       e.report_id, e.format, e.row_count, e.state_code AS export_state,
       (SELECT m.name_canonical FROM specialist.master m WHERE m.specialist_id = a.subject_specialist_id) AS subject_name,
       (SELECT s.scope_type || ':' || s.scope_value
          FROM rbac.user_role u JOIN rbac.action_scope s ON s.user_role_id = u.user_role_id
         WHERE u.email = a.email AND u.active AND s.active
           AND s.scope_type IN ('national','city','hubs')
         ORDER BY s.granted_at DESC LIMIT 1) AS scope,
       r.review_id, r.mark, r.reviewer, r.reviewed_at
  FROM rbac.access_log a
  LEFT JOIN specialist_wbr.export_log e
         ON e.actor_email = a.email AND e.requested_at = a.accessed_at
  LEFT JOIN LATERAL (
        SELECT rv.review_id, rv.mark, rv.reviewer, rv.reviewed_at
          FROM specialist_wbr.access_review rv
         WHERE rv.access_id = a.access_id
           AND NOT EXISTS (SELECT 1 FROM specialist_wbr.access_review nx WHERE nx.supersedes_id = rv.review_id)
         ORDER BY rv.reviewed_at DESC LIMIT 1) r ON TRUE
 WHERE a.accessed_at >= now() - make_interval(days => $1)
"""

_ACTION_PREDICATE = {
    "exit-evidence view": "a.endpoint LIKE '%exit-evidence%' AND a.method = 'GET' AND a.status_code = 200 AND e.export_id IS NULL",
    "exit-evidence download": "e.report_id = 'exit-evidence'",
    "joiner-list export": "e.report_id = 'joiner-list'",
    "PII reveal": "a.pii_revealed",
    "CSV export": "e.format = 'csv' AND e.report_id NOT IN ('exit-evidence','joiner-list')",
}


def _build_log_query(
    action: Optional[str], person: Optional[str], purpose: Optional[str], subject: Optional[int], days: int
) -> tuple[str, list[Any]]:
    sql = _LOG_SELECT
    params: list[Any] = [days]
    if action:
        sql += f"\n   AND ({_ACTION_PREDICATE[action]})"
    if person:
        params.append(person.strip().lower())
        sql += f"\n   AND a.email = ${len(params)}"
    if purpose:
        params.append(purpose)
        sql += f"\n   AND a.purpose = ${len(params)}"
    if subject is not None:
        params.append(subject)
        sql += f"\n   AND a.subject_specialist_id = ${len(params)}"
    sql += "\n ORDER BY a.accessed_at DESC"
    return sql, params


def _action_of(d: dict[str, Any]) -> str:
    if d.get("report_id") == "exit-evidence":
        return "exit-evidence download"
    if d.get("report_id") == "joiner-list":
        return "joiner-list export"
    if d.get("pii_revealed"):
        return "PII reveal"
    if d.get("format") == "csv":
        return "CSV export"
    if "exit-evidence" in (d.get("endpoint") or ""):
        return "exit-evidence view"
    return f"{d.get('method') or ''} {d.get('endpoint') or ''}".strip()


def _log_row(d: dict[str, Any]) -> dict[str, Any]:
    subject_or_export = d.get("subject_name") or (
        str(d["subject_specialist_id"]) if d.get("subject_specialist_id") is not None else d.get("report_id")
    )
    review = None
    if d.get("review_id") is not None:
        review = {
            "review_id": d["review_id"],
            "mark": d["mark"],
            "reviewer": d["reviewer"],
            "reviewed_at": _iso(d["reviewed_at"]),
        }
    return {
        "access_id": d["access_id"],
        "accessed_at": _iso(d["accessed_at"]),
        "viewer": d["viewer"],
        "resolved_tier": d.get("resolved_tier"),
        "action": _action_of(d),
        "subject_or_export": subject_or_export,
        "purpose": d.get("purpose"),
        "scope": d.get("scope"),
        "status_code": d.get("status_code"),
        "export_state": d.get("export_state"),
        "denied": (d.get("status_code") == 403) or (d.get("export_state") == EXPORT_DENIED),
        "review": review,
    }


_PENDING_SQL = """
WITH positions AS (
  -- HMO by hub register (R38: hub_org.hub.hmo_specialist_id, never specialist.master.hmo_email)
  SELECT v.company_email AS email, 'hmo' AS role, 'hubs' AS scope_type,
         (SELECT json_agg(h.hub_id::text ORDER BY h.hub_id)::text FROM hub_org.hub h
           WHERE h.hmo_specialist_id = e.specialist_id AND h.is_active) AS suggested_value,
         (SELECT MIN(h.city_code) FROM hub_org.hub h WHERE h.hmo_specialist_id = e.specialist_id AND h.is_active) AS city
    FROM people.employee e JOIN people.hierarchy_v v ON v.person_id = e.person_id
   WHERE e.specialist_id IS NOT NULL
     AND EXISTS (SELECT 1 FROM hub_org.hub h WHERE h.hmo_specialist_id = e.specialist_id AND h.is_active)
  UNION ALL
  -- LM / city head by designation code (R38 chain), city from the hubs their HMOs hold
  SELECT v.company_email,
         CASE WHEN e.designation_code IN ('DES_379','DES_632','DES_837') THEN 'city_head' ELSE 'logistic_manager' END,
         'city',
         (SELECT MIN(h.city_code) FROM people.hierarchy_v h1
            JOIN people.employee e_hmo ON e_hmo.person_id = h1.person_id
            JOIN hub_org.hub h ON h.hmo_specialist_id = e_hmo.specialist_id AND h.is_active
           WHERE h1.manager_person_id = e.person_id OR h1.l2_person_id = e.person_id),
         NULL
    FROM people.employee e JOIN people.hierarchy_v v ON v.person_id = e.person_id
   WHERE e.designation_code IN ('DES_626','DES_231','DES_379','DES_632','DES_837')
),
grants AS (
  SELECT u.email, u.tier, s.scope_id, s.scope_type, s.scope_value
    FROM rbac.user_role u JOIN rbac.action_scope s ON s.user_role_id = u.user_role_id
   WHERE u.active AND s.active AND s.scope_type IN ('national','city','hubs')
)
SELECT 'join' AS kind, p.email, p.role AS suggested_tier, p.scope_type AS suggested_scope_type,
       p.suggested_value AS suggested_scope_value, NULL::bigint AS scope_id, NULL::text AS current_scope
  FROM positions p
 WHERE p.email IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM grants g WHERE g.email = lower(p.email))
UNION ALL
SELECT 'move', g.email, p.role, p.scope_type, p.suggested_value, g.scope_id, g.scope_type || ':' || g.scope_value
  FROM grants g JOIN positions p ON lower(p.email) = g.email
 WHERE g.scope_type = 'city' AND p.scope_type = 'city'
   AND p.suggested_value IS NOT NULL AND g.scope_value <> p.suggested_value
UNION ALL
SELECT 'leaver', g.email, NULL, NULL, NULL, g.scope_id, g.scope_type || ':' || g.scope_value
  FROM grants g
 WHERE NOT EXISTS (SELECT 1 FROM people.hierarchy_v v WHERE lower(v.company_email) = g.email)
 ORDER BY 1, 2
"""

_GRANTS_SQL = """
SELECT s.scope_id, u.user_role_id, u.email, u.tier, s.scope_type, s.scope_value, s.granted_at, s.active,
       (SELECT MAX(a.accessed_at) FROM rbac.access_log a
         WHERE a.email = u.email AND a.status_code = 200) AS last_used,
       COALESCE((SELECT MAX(a.accessed_at) FROM rbac.access_log a
         WHERE a.email = u.email AND a.status_code = 200) < now() - interval '60 days', TRUE) AS dormant
  FROM rbac.user_role u JOIN rbac.action_scope s ON s.user_role_id = u.user_role_id
 WHERE u.active = TRUE AND s.active = TRUE AND s.scope_type IN ('national','city','hubs')
 ORDER BY s.granted_at DESC
"""

_UNRESOLVED_HMO_SQL = """
SELECT h.hmo_specialist_id, h.hub_id, h.hub_name, h.city_code,
       (SELECT v.specialist_id IS NOT NULL) AS resolves
  FROM hub_org.hub h
  LEFT JOIN people.employee v ON v.specialist_id = h.hmo_specialist_id
 WHERE h.hmo_specialist_id IS NOT NULL AND h.is_active
 ORDER BY h.city_code, h.hub_id
"""

_PARTITION_SQL = """
SELECT p.partition_month,
       MAX(p.state_code) AS max_state,
       COUNT(*) AS fact_rows,
       (SELECT r.affected_periods FROM specialist_wbr.rebuild_request r
         WHERE r.partition_month = p.partition_month AND r.completed_run_id IS NULL
         ORDER BY r.requested_at DESC LIMIT 1) AS pending_correction_periods,
       (SELECT MAX(b.ended_at) FROM specialist_wbr.build_run b
         WHERE b.status = 'succeeded'
           AND (b.partition_month = p.partition_month OR b.partition_month IS NULL)) AS last_built
  FROM specialist_wbr.order_fact_part p
 GROUP BY p.partition_month ORDER BY p.partition_month DESC
"""

_AUDIT_SQL = """
SELECT * FROM (
  SELECT 'intervention' AS kind, i.intervention_id AS id, i.logged_at AS occurred_at, i.logged_by AS actor,
         i.specialist_id::text AS subject,
         CASE WHEN i.supersedes_id IS NOT NULL THEN 'Intervention corrected' ELSE 'Intervention recorded' END
           || ' (' || i.type || ', ' || i.source || ')' AS summary,
         i.superseded_by_id AS superseded_by,
         (SELECT n.logged_at FROM specialist_wbr.intervention n WHERE n.intervention_id = i.superseded_by_id) AS corrected_on,
         (SELECT n.logged_by FROM specialist_wbr.intervention n WHERE n.intervention_id = i.superseded_by_id) AS corrected_by,
         i.void_reason AS correction_note
    FROM specialist_wbr.intervention i
  UNION ALL
  SELECT 'cohort', c.cohort_id, c.created_at, c.created_by, c.cohort_name,
         'Cohort created (' || c.metric_id || ')', c.superseded_by_cohort_id,
         (SELECT n.created_at FROM specialist_wbr.cohort n WHERE n.cohort_id = c.superseded_by_cohort_id),
         (SELECT n.created_by FROM specialist_wbr.cohort n WHERE n.cohort_id = c.superseded_by_cohort_id),
         NULL
    FROM specialist_wbr.cohort c
  UNION ALL
  SELECT 'cohort', w.wave_id, COALESCE(w.closed_at, w.created_at), w.created_by,
         (SELECT c.cohort_name FROM specialist_wbr.cohort c WHERE c.cohort_id = w.cohort_id) || ' wave ' || w.wave_no,
         CASE WHEN w.closed_at IS NOT NULL THEN 'Cohort wave closed' ELSE 'Cohort wave opened' END,
         w.superseded_by_wave_id,
         (SELECT n.created_at FROM specialist_wbr.cohort_wave n WHERE n.wave_id = w.superseded_by_wave_id),
         (SELECT n.created_by FROM specialist_wbr.cohort_wave n WHERE n.wave_id = w.superseded_by_wave_id),
         NULL
    FROM specialist_wbr.cohort_wave w
  UNION ALL
  SELECT 'cohort', m.member_id, m.joined_at, m.added_by, m.specialist_id::text,
         'Cohort membership added (' || m.nomination_source || ')', NULL, NULL, NULL,
         m.not_selected_reason_text
    FROM specialist_wbr.cohort_member m
) t
WHERE t.occurred_at >= now() - make_interval(days => $1)
  AND ($2::text IS NULL OR t.kind = $2)
ORDER BY t.occurred_at DESC
LIMIT 500
"""


# --------------------------------------------------------------------------- #
# Reads                                                                          #
# --------------------------------------------------------------------------- #


@router.get("/summary", summary="First-sentence slots (R43) — values only")
async def governance_summary(days: int = Query(default=30, ge=1, le=365), conn: Any = Depends(get_db)) -> dict:
    try:
        row = await conn.fetchrow(_SENTENCE_SLOTS_SQL, days)
        pending = await conn.fetch(_PENDING_SQL)
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(exc, ["rbac.access_log.purpose", "specialist_wbr.export_log", "people.hierarchy_v"]) from exc
    d = dict(row) if row else {}
    return {
        "sentence_slots": {
            "exit_view_count": d.get("exit_view_count"),
            "exit_download_count": d.get("exit_download_count"),
            "exit_people_count": d.get("exit_people_count"),
            "all_with_purpose": d.get("all_with_purpose"),
            "joiner_export_count": d.get("joiner_export_count"),
            "pii_reveal_count": d.get("pii_reveal_count"),
            "pending_scope_changes": len(pending),
        },
        "window_days": days,
        "as_of": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/log", summary="Access and export log (filters on purpose / subject only)")
async def governance_log(
    action: Optional[ActionName] = Query(default=None),
    person: Optional[str] = Query(default=None),
    purpose: Optional[Literal["capacity review", "grievance", "audit"]] = Query(default=None),
    subject: Optional[int] = Query(default=None, description="subject_specialist_id"),
    days: int = Query(default=30, ge=1, le=365),
    conn: Any = Depends(get_db),
) -> dict:
    sql, params = _build_log_query(action, person, purpose, subject, days)
    try:
        rows = await conn.fetch(sql, *params)
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(
            exc, ["rbac.access_log.purpose", "specialist_wbr.export_log", "specialist_wbr.access_review"]
        ) from exc
    out = [_log_row(dict(r)) for r in rows]
    return {"rows": out, "n": len(out), "window_days": days}


_CSV_HEADER = [
    "time",
    "viewer",
    "tier",
    "action",
    "subject_or_export",
    "purpose",
    "scope",
    "status_code",
    "review_mark",
    "reviewer",
]


@router.get("/log/export.csv", summary="CSV of the log — server-side, self-logging (PUB-1, GOV-1)")
async def governance_log_csv(
    request: Request,
    action: Optional[ActionName] = Query(default=None),
    person: Optional[str] = Query(default=None),
    purpose: Optional[Literal["capacity review", "grievance", "audit"]] = Query(default=None),
    subject: Optional[int] = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    ctx = _ctx_of(request)
    sql, params = _build_log_query(action, person, purpose, subject, days)
    filters = {"action": action, "person": person, "purpose": purpose, "subject": subject, "days": days}
    now = datetime.now(timezone.utc)
    try:
        rows = await conn.fetch(sql, *params)
        # GOV-1: the log's own export is logged — tier check already passed, the
        # access_log + export_log rows land in ONE transaction before the first byte.
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO rbac.access_log
                    (accessed_at, email, resolved_tier, service, endpoint, method, status_code, pii_revealed, purpose)
                VALUES ($1, $2, $3, $4, $5, 'GET', 200, FALSE, 'audit')
                """,
                now,
                ctx.email,
                ctx.tier,
                SERVICE_NAME,
                "/v1/governance/log/export.csv",
            )
            await conn.execute(
                """
                INSERT INTO specialist_wbr.export_log
                    (report_id, actor_email, resolved_tier, format, filters, period, row_count,
                     pii_included, purpose, requested_at, completed_at, state_code)
                VALUES ('governance-log', $1, $2, 'csv', $3::jsonb, $4, $5, FALSE, 'audit', $6, now(), $7)
                """,
                ctx.email,
                ctx.tier,
                json.dumps(filters),
                f"last {days} days",
                len(rows),
                now,
                EXPORT_COMPLETED,
            )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(exc, ["rbac.access_log", "specialist_wbr.export_log"]) from exc

    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(
        [
            "# governance access and export log",
            f"period=last {days} days",
            f"filters={json.dumps({k: v for k, v in filters.items() if v is not None and k != 'days'})}",
            f"as_of={now.isoformat()}",
            f"exported_by={ctx.email}",
        ]
    )
    writer.writerow(_CSV_HEADER)
    for r in rows:
        d = _log_row(dict(r))
        rv = d["review"] or {}
        writer.writerow(
            [
                d["accessed_at"],
                d["viewer"],
                d["resolved_tier"] or "",
                d["action"],
                d["subject_or_export"] or "",
                d["purpose"] or "",
                d["scope"] or "",
                d["status_code"] if d["status_code"] is not None else "",
                rv.get("mark") or "",
                rv.get("reviewer") or "",
            ]
        )
    text = buf.getvalue()
    buf.close()
    filename = f"governance-log-last{days}d-{now.strftime('%Y-%m-%d')}.csv"
    return StreamingResponse(
        iter([text]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )


def _job_state(status: Optional[str]) -> str:
    if status == "succeeded":
        return "green"
    if status == "partial":
        return "known baseline"
    if status == "failed":
        return "new failure"
    return "blind"  # running · unrun · absent — a timeout is never a pass


def _feed_state(status: Optional[str], last_ok: Optional[datetime], now: datetime) -> str:
    if status == "error":
        return "failed"
    if last_ok is None:
        return "not wired"
    if (now - last_ok) <= FEED_FRESH_WITHIN:
        return "fresh"
    return "stale"


@router.get("/freshness", summary="3 nightly jobs + 6 feeds — blind is not green")
async def governance_freshness(conn: Any = Depends(get_db)) -> dict:
    now = datetime.now(timezone.utc)
    blocked: list[str] = []

    latest_run: Optional[dict[str, Any]] = None
    latest_ok: Optional[dict[str, Any]] = None
    try:
        r = await conn.fetchrow("SELECT * FROM specialist_wbr.build_run ORDER BY started_at DESC LIMIT 1")
        latest_run = dict(r) if r else None
        r = await conn.fetchrow(
            "SELECT * FROM specialist_wbr.build_run WHERE status = 'succeeded' ORDER BY ended_at DESC NULLS LAST LIMIT 1"
        )
        latest_ok = dict(r) if r else None
    except Exception as exc:  # noqa: BLE001
        blocked.append(f"specialist_wbr.build_run: {str(exc)[:120]}")

    recon = None
    if latest_ok and latest_ok.get("reconciliation_result") is not None:
        raw = latest_ok["reconciliation_result"]
        recon = json.loads(raw) if isinstance(raw, str) else raw
    one_line = None
    if latest_ok:
        rr = recon or {}
        te = rr.get("test_excluded") if isinstance(rr, dict) else None
        one_line = {
            "orders": latest_ok.get("rows_upserted"),
            "surveys": rr.get("surveys") if isinstance(rr, dict) else None,
            "attribution_pct": rr.get("attribution_pct") if isinstance(rr, dict) else None,
            "test_excluded": {
                "specialist": te.get("specialist") if isinstance(te, dict) else None,
                "hubs": te.get("hubs") if isinstance(te, dict) else None,
            },
            "active_30d": rr.get("active_30d") if isinstance(rr, dict) else None,
        }

    fact_state = _job_state(latest_run.get("status") if latest_run else None)
    recon_state = "blind"
    if isinstance(recon, dict) and recon.get("state") in ("green", "known baseline", "new failure", "blind"):
        recon_state = str(recon["state"])
    elif latest_run and latest_run.get("status") == "succeeded" and recon is not None:
        recon_state = "green"

    jobs = [
        {
            "job": "fact build",
            "state": fact_state,
            "last_run_at": _iso(latest_run.get("started_at")) if latest_run else None,
            "as_of": _iso(latest_ok.get("ended_at")) if latest_ok else None,
            "run_status": latest_run.get("status") if latest_run else None,
            "one_line_result": one_line,
        },
        {
            # No runner writes an observable run row for the sheet render yet (GAP-4 orphan
            # scripts) — rendered blind with the orphans named, never green.
            "job": "sheet render",
            "state": "blind",
            "last_run_at": None,
            "as_of": None,
            "run_status": None,
            "orphan_scripts": [
                "build_wbr_age_segments.py",
                "build_wbr_specialist_tracker.py",
                "build_refresher_tracking.py",
            ],
        },
        {
            "job": "reconciliation",
            "state": recon_state,
            "last_run_at": _iso(latest_ok.get("ended_at")) if latest_ok else None,
            "as_of": _iso(latest_ok.get("ended_at")) if latest_ok else None,
            "run_status": latest_run.get("status") if latest_run else None,
        },
    ]

    feeds: list[dict[str, Any]] = []
    for name in FEED_NAMES:
        status: Optional[str] = None
        last_ok_at: Optional[datetime] = None
        as_of: Optional[datetime] = None
        try:
            if name == "penalty sync":
                r = await conn.fetchrow(
                    "SELECT status, finished_at FROM penalty.ingest_run ORDER BY started_at DESC LIMIT 1"
                )
                if r:
                    status = r["status"]
                    ok = await conn.fetchrow(
                        "SELECT MAX(finished_at) AS t FROM penalty.ingest_run WHERE status NOT IN ('error','running')"
                    )
                    last_ok_at = ok["t"] if ok else None
                    as_of = r["finished_at"]
            elif name in FEED_SOURCE_LIKE:
                r = await conn.fetchrow(
                    """
                    SELECT status, MAX(last_synced_at) AS last_ok, MAX(last_record_at) AS as_of
                      FROM sync.state WHERE source ILIKE $1 GROUP BY status
                     ORDER BY MAX(updated_at) DESC NULLS LAST LIMIT 1
                    """,
                    FEED_SOURCE_LIKE[name],
                )
                if r:
                    status, last_ok_at, as_of = r["status"], r["last_ok"], r["as_of"]
            # "difficult vein": no feed exists — not wired by construction (C6).
        except Exception as exc:  # noqa: BLE001
            blocked.append(f"{name}: {str(exc)[:120]}")
        feeds.append(
            {
                "feed": name,
                "state": _feed_state(status, last_ok_at, now),
                "last_success_at": _iso(last_ok_at),
                "as_of": _iso(as_of or last_ok_at),
                "source_status": status,
            }
        )

    return {"jobs": jobs, "feeds": feeds, "as_of": now.isoformat(), "blocked_on": blocked}


def _partition_state(max_state: Optional[int]) -> str:
    if max_state == PARTITION_SUSPENDED:
        return "suspended"  # the screen renders this as "degraded", never zero
    if max_state == PARTITION_REBUILD_PENDING:
        return "degraded"
    return "built"


@router.get("/build-status", summary="Fact-table partition state — suspended reads degraded, never zero")
async def governance_build_status(conn: Any = Depends(get_db)) -> dict:
    try:
        rows = await conn.fetch(_PARTITION_SQL)
        open_n = await conn.fetchval("SELECT COUNT(*) FROM specialist_wbr.rebuild_request WHERE completed_run_id IS NULL")
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(exc, ["specialist_wbr.order_fact (R7 fact build)", "specialist_wbr.order_fact_part"]) from exc
    parts = []
    for r in rows:
        d = dict(r)
        pm = d["partition_month"]
        parts.append(
            {
                "partition_month": pm.isoformat() if hasattr(pm, "isoformat") else str(pm),
                "state": _partition_state(d.get("max_state")),
                "state_code": d.get("max_state"),
                "fact_rows": d.get("fact_rows"),  # last-known count, even when suspended
                "last_built": _iso(d.get("last_built")),
                "pending_correction_periods": list(d.get("pending_correction_periods") or []),
            }
        )
    return {"partitions": parts, "open_rebuild_requests": int(open_n or 0)}


@router.get("/audit-trail", summary="Append-only trail — supersessions visible")
async def governance_audit_trail(
    entity: Optional[Literal["intervention", "cohort", "attribution"]] = Query(default=None),
    days: int = Query(default=90, ge=1, le=730),
    conn: Any = Depends(get_db),
) -> dict:
    if entity == "attribution":
        # V2-COMPLAINT's attribution-correction table is not named by any landed pack (C7 STOP).
        return {"rows": [], "n": 0, "blocked_on": ["attribution corrections: not wired"]}
    try:
        rows = await conn.fetch(_AUDIT_SQL, days, entity)
    except Exception as exc:  # noqa: BLE001
        low = str(exc).lower()
        if "does not exist" in low or "permission denied" in low:
            return {
                "rows": [],
                "n": 0,
                "blocked_on": ["cohort tables not built (migration 200 pending)"],
                "error": str(exc)[:160],
            }
        raise
    out = []
    for r in rows:
        d = dict(r)
        out.append(
            {
                "kind": d["kind"],
                "id": d["id"],
                "occurred_on": _iso(d["occurred_at"]),
                "actor": d["actor"],
                "subject": d["subject"],
                "summary": d["summary"],
                "superseded_by": d.get("superseded_by"),
                "corrected_on": _iso(d.get("corrected_on")),
                "corrected_by": d.get("corrected_by"),
                "correction_note": d.get("correction_note"),
            }
        )
    return {"rows": out, "n": len(out), "blocked_on": ["attribution corrections: not wired"]}


@router.get("/scopes", summary="Scope grants · dormant · pending-from-Darwinbox · unresolved HMO ids")
async def governance_scopes(conn: Any = Depends(get_db)) -> dict:
    try:
        grants = await conn.fetch(_GRANTS_SQL)
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(exc, ["rbac.action_scope"]) from exc

    pending: list[dict[str, Any]] = []
    pending_blocked: Optional[str] = None
    try:
        hier_n = await conn.fetchval("SELECT COUNT(*) FROM people.hierarchy_v")
        if not hier_n:
            pending_blocked = "hierarchy source unavailable — pending list not computed"
        else:
            pending = [dict(r) for r in await conn.fetch(_PENDING_SQL)]
    except Exception as exc:  # noqa: BLE001
        pending_blocked = f"hierarchy source unavailable — pending list not computed ({str(exc)[:100]})"

    unresolved: list[dict[str, Any]] = []
    total = 0
    hmo_blocked: Optional[str] = None
    try:
        for r in await conn.fetch(_UNRESOLVED_HMO_SQL):
            total += 1
            if not r["resolves"]:
                unresolved.append(
                    {
                        "hmo_specialist_id": r["hmo_specialist_id"],
                        "hub_id": r["hub_id"],
                        "hub_name": r["hub_name"],
                        "city": r["city_code"],
                    }
                )
    except Exception as exc:  # noqa: BLE001
        hmo_blocked = str(exc)[:120]

    return {
        "grants": [
            {
                "scope_id": g["scope_id"],
                "user_role_id": g["user_role_id"],
                "email": g["email"],
                "tier": g["tier"],
                "scope_type": g["scope_type"],
                "scope_value": g["scope_value"],
                "granted_at": _iso(g["granted_at"]),
                "last_used": _iso(g["last_used"]),
                "dormant": bool(g["dormant"]),
            }
            for g in grants
        ],
        "pending_from_darwinbox": [
            {
                "kind": p["kind"],
                "email": p["email"],
                "suggested_tier": p.get("suggested_tier"),
                "suggested_scope": (
                    {"scope_type": p["suggested_scope_type"], "scope_value": p["suggested_scope_value"]}
                    if p.get("suggested_scope_type")
                    else None
                ),
                "scope_id": p.get("scope_id"),
                "current_scope": p.get("current_scope"),
            }
            for p in pending
        ],
        "pending_blocked": pending_blocked,
        "unresolved_hmos": unresolved,
        "unresolved_hmos_note_count": None if hmo_blocked else len(unresolved),
        "unresolved_hmos_note_total": None if hmo_blocked else total,
        "unresolved_blocked": hmo_blocked,
    }


# --------------------------------------------------------------------------- #
# Writes — append-only                                                           #
# --------------------------------------------------------------------------- #


class ReviewRequest(BaseModel):
    mark: Literal["legitimate", "needs a conversation", "breach"]
    note: Optional[str] = Field(default=None, max_length=4000)


@router.post(
    "/log/{access_id}/review", status_code=201, summary="GOV-4 access-review mark (append; re-mark supersedes)"
)
async def governance_review(access_id: int, req: ReviewRequest, request: Request, conn: Any = Depends(get_db)) -> dict:
    ctx = _ctx_of(request)
    try:
        exists = await conn.fetchval("SELECT 1 FROM rbac.access_log WHERE access_id = $1", access_id)
        if not exists:
            raise HTTPException(status_code=404, detail=f"access_id={access_id} not in rbac.access_log")
        prior = await conn.fetchval(
            """
            SELECT rv.review_id FROM specialist_wbr.access_review rv
             WHERE rv.access_id = $1
               AND NOT EXISTS (SELECT 1 FROM specialist_wbr.access_review nx WHERE nx.supersedes_id = rv.review_id)
             ORDER BY rv.reviewed_at DESC LIMIT 1
            """,
            access_id,
        )
        row = await conn.fetchrow(
            """
            INSERT INTO specialist_wbr.access_review (access_id, mark, note, reviewer, supersedes_id)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING review_id, reviewed_at, reviewer, supersedes_id
            """,
            access_id,
            req.mark,
            req.note,
            ctx.email,
            prior,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(exc, ["specialist_wbr.access_review"]) from exc
    return {
        "review_id": row["review_id"],
        "reviewed_at": _iso(row["reviewed_at"]),
        "reviewer": row["reviewer"],
        "supersedes_id": row["supersedes_id"],
        "mark": req.mark,
    }


class RebuildRequest(BaseModel):
    partition_month: str = Field(..., description="YYYY-MM, >= 2026-01 (R5)")
    affected_periods: list[str] = Field(default_factory=list)
    reason: str = Field(..., max_length=4000)


_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


@router.post("/rebuild-request", status_code=201, summary="GAP-8 / RCN-5 rebuild request — never runs a build")
async def governance_rebuild_request(req: RebuildRequest, request: Request, conn: Any = Depends(get_db)) -> dict:
    ctx = _ctx_of(request)
    if ctx.email.strip().lower() not in _dq_owners():
        raise HTTPException(
            status_code=403,
            detail="Rebuild requests are restricted to the data-quality owner (VOC_CT_DQ_OWNERS).",
        )
    m = _MONTH_RE.match(req.partition_month.strip())
    if not m or not (1 <= int(m.group(2)) <= 12):
        raise HTTPException(status_code=422, detail="partition_month must be YYYY-MM")
    year, month = int(m.group(1)), int(m.group(2))
    if (year, month) < (2026, 1):
        raise HTTPException(status_code=422, detail="partition_month precedes the 1 Jan 2026 floor (R5)")
    if not req.reason.strip():
        raise HTTPException(status_code=422, detail="reason is required")
    try:
        row = await conn.fetchrow(
            """
            INSERT INTO specialist_wbr.rebuild_request (partition_month, affected_periods, reason, requested_by)
            VALUES (make_date($1, $2, 1), $3::text[], $4, $5)
            RETURNING request_id, requested_at
            """,
            year,
            month,
            [p.strip() for p in req.affected_periods if p and p.strip()],
            req.reason.strip(),
            ctx.email,
        )
    except Exception as exc:  # noqa: BLE001
        raise _substrate_503(exc, ["specialist_wbr.rebuild_request"]) from exc
    return {"request_id": row["request_id"], "requested_at": _iso(row["requested_at"])}


__all__ = ["router"]
