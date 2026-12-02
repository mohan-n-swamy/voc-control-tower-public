"""voc_complaints_api Phase 1b — queue + stats endpoints.

5 read endpoints over voc_complaints.case + voc_complaints.sync_state
+ voc_complaints.sheet_write_queue:

  GET /v1/voc/kanban                  — 6-column dashboard + per-associate lanes
  GET /v1/voc/triage                  — workbench inbox queue (new/triaged/investigating)
  GET /v1/voc/stats/by-source         — counts per source x pipeline_status (7d)
  GET /v1/voc/stats/freshness         — sync watermarks + queue depth + capa-pending
  GET /v1/voc/stats/associate-load    — per assignee open-count + median age

All gated by X-Internal-Key. Reader role: voc_orchestrator.
Spec: docs/plans/m16-voc-complaints-stage1.md §7 lines 481-488.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes import _CASE_COLS, _row_to_dict
from src.services.voc_complaints_api.schemas import ALLOWED_SOURCES
from src.services.voc_complaints_api.schemas_queue import (
    KanbanResponse,
    StatsAssociateLoadResponse,
    StatsBySourceResponse,
    StatsFreshnessResponse,
    TriageResponse,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

# --------------------------------------------------------------------------- #
# Workflow cutover (Mohan 2026-07-24).                                          #
# The team reset the active kanban/workflow on 2026-07-23; before that they     #
# logged everything in the VOC sheet. So the active pipeline (kanban + triage)  #
# shows ONLY cases received on/after the cutover. Pre-cutover cases stay fully   #
# SEARCHABLE (routes_search.py has no date filter) and their /full panels work   #
# — they are records, not active workflow items. This is a read-filter, never a  #
# data change; flip the date (or clear it) when the backfill should re-enter.    #
# Env override VOC_KANBAN_CUTOVER lets ops move it without a code deploy.         #
# --------------------------------------------------------------------------- #

VOC_KANBAN_CUTOVER = os.environ.get("VOC_KANBAN_CUTOVER", "2026-07-23T00:00:00+05:30")

# --------------------------------------------------------------------------- #
# Dual-sink audit helper (DPDPA compliance — matches routes_call_attempts.py)   #
# --------------------------------------------------------------------------- #


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    notes: str,
    pii_field: str = "customer_name",
    status_code: int = 200,
) -> None:
    """Write to BOTH audit sinks in one transaction.

    Sink 1: rbac.access_log  (M24 RBAC access log via log_access)
    Sink 2: audit.pii_access (M18 PII audit log via audit.log_reveal SECURITY DEFINER)

    Both sinks receive a row regardless of tier — DPDPA compliance requires
    logging WHO accessed the queue view AND what tier they had, even for
    masked (org_viewer) reads.

    Failure is best-effort: log + swallow so the audit insert never blocks
    the response.
    """
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"queue-read: endpoint={endpoint} tier={ctx.tier}" + (" (pii_masked)" if not pii_revealed else "")
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Sink 1 — rbac.access_log (M24)
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method="GET",
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                # Sink 2 — audit.pii_access (M18, canonical PII audit).
                # audit.log_reveal() is SECURITY DEFINER (owned by voc_audit);
                # voc_orchestrator role has EXECUTE per mig 062.  Queue endpoints
                # return case rows which carry customer_name; kanban/triage both
                # apply mask_pii_for_tier() so org_viewer sees only ****<last4>.
                # accessor_role carries the tier so reviewers can distinguish
                # org_viewer (masked) from voc_agent (full reveal).
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, NULL, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        pii_field,  # p_field
                        ctx.email,  # p_accessor
                        ctx.tier,  # p_accessor_role
                        endpoint,  # p_request_id_context (queue endpoints have no case id)
                        reason,  # p_reason
                    ),
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


# Service id stamped into rbac.access_log.service.
_SERVICE = "voc-complaints-api"

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_queue"])
logger = logging.getLogger("voc-complaints-api")

# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

KANBAN_LANES: tuple[str, ...] = (
    "new",
    "triaged",
    "investigating",
    "resolved",
    "closed_today",
    "reopened",
)

KANBAN_PER_LANE_CAP = 20
TRIAGE_DEFAULT_LIMIT = 50
TRIAGE_MAX_LIMIT = 200
DEFAULT_STATS_WINDOW_DAYS = 7

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_queue_requests_total",
    "voc_complaints_api queue/stats request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_queue_request_latency_seconds",
    "voc_complaints_api queue/stats latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Helper — empty kanban column                                                  #
# --------------------------------------------------------------------------- #


def _empty_column() -> dict[str, Any]:
    return {"count": 0, "cases": []}


def _bucket_for_row(pipeline_status: str, closed_today: bool) -> Optional[str]:
    """Map a case row to its kanban lane.

    Lane semantics:
      - new / triaged / investigating / resolved / reopened — direct status match
      - closed_today — pipeline_status='closed' AND closed_at >= today (IST/UTC start of day)
    Cases that are closed but NOT today are not surfaced on the kanban (out of scope).
    """
    if pipeline_status == "closed":
        return "closed_today" if closed_today else None
    if pipeline_status in KANBAN_LANES:
        return pipeline_status
    return None


# --------------------------------------------------------------------------- #
# GET /v1/voc/kanban                                                           #
# --------------------------------------------------------------------------- #


@router.get(
    "/kanban",
    summary="6-column kanban dashboard (+ mine + available_to_claim when assigned_to set)",
    response_model=KanbanResponse,
    # mine + available_to_claim are Optional in the Pydantic schema; without
    # this flag FastAPI emits them as `null` in the JSON wire even when not
    # populated, and the frontend's Object.entries(resp).map(...).count blew
    # up with "Cannot read properties of null (reading 'count')" → React
    # unmount → blank dashboard (2026-05-17 pilot blocker). Drop unset
    # optionals at serialize time so the wire matches the TS contract.
    response_model_exclude_none=True,
    dependencies=[Depends(require_internal_key)],
)
async def kanban(
    assigned_to: Optional[str] = Query(None, max_length=256),
    since: Optional[str] = Query(
        None,
        description="ISO-8601 timestamp; restrict cases to received_at >= since",
    ),
    include_legacy: bool = Query(
        False,
        description=(
            "When false (default), excludes source='legacy_sheet' (historical "
            "complaints from the voc-dashboard era, ~14K rows). Set true to "
            "surface legacy rows on kanban for back-investigation. Mohan "
            "2026-05-18: legacy carries enrichment but is not active workload."
        ),
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # Build a single SQL pass that returns per-lane rows already capped at
    # KANBAN_PER_LANE_CAP via a windowed ROW_NUMBER, plus the lane count.
    # This keeps p50 < 100ms on 12K rows by avoiding 6 separate scans.

    # Lane bucket = CASE pipeline_status...
    # closed_today := pipeline_status='closed' AND closed_at::date = CURRENT_DATE
    lane_case = """
        CASE
            WHEN pipeline_status = 'new' THEN 'new'
            WHEN pipeline_status = 'triaged' THEN 'triaged'
            WHEN pipeline_status = 'investigating' THEN 'investigating'
            WHEN pipeline_status = 'resolved' THEN 'resolved'
            WHEN pipeline_status = 'reopened' THEN 'reopened'
            WHEN pipeline_status = 'closed' AND closed_at IS NOT NULL
                 AND closed_at >= date_trunc('day', NOW())
                 AND closed_at <  date_trunc('day', NOW()) + INTERVAL '1 day'
                THEN 'closed_today'
            ELSE NULL
        END
    """

    clauses: list[str] = []
    params: list[Any] = []
    # NOTE 2026-05-29: a `capture_issue_flag IS NOT FALSE` filter was tried here
    # to hide "not a complaint" rows, but capture_issue_flag defaults to FALSE
    # for OPEN cases (it's only computed TRUE at close-time), so it hid the entire
    # active pipeline. Reverted. The right lever for non-complaint noise is the
    # upstream is_painful fix (vpp_tiers worst-3), which stops false cases being
    # created — not a kanban-read filter.
    # Workflow cutover (2026-07-24): the active pipeline shows only cases received
    # on/after VOC_KANBAN_CUTOVER (2026-07-23). Pre-cutover cases stay searchable
    # (routes_search.py, no date filter) — records, not active workflow. Always
    # applied; an explicit `since` may further restrict but never loosen below it.
    clauses.append("received_at >= %s")
    params.append(VOC_KANBAN_CUTOVER)
    if since is not None and since > VOC_KANBAN_CUTOVER:
        clauses.append("received_at >= %s")
        params.append(since)
    if not include_legacy:
        # Hide legacy_sheet rows from kanban by default — they have full
        # enrichment (case_signals, calls, summary) but are not active
        # workload. Cases remain searchable + /full panel works as usual.
        clauses.append("source <> 'legacy_sheet'")
        # Also hide cases that are mirrored in the Customer VOC sheet
        # (legacy_complaint_id NOT NULL). Mohan 2026-05-18: 'mark legacy and
        # autofill' — these are tracked in the sheet, not the workbench.
        clauses.append("legacy_complaint_id IS NULL")
    where_received = ("AND " + " AND ".join(clauses)) if clauses else ""

    sql_main = f"""
        WITH lane_tagged AS (
            SELECT
                {_CASE_COLS},
                {lane_case} AS lane
            FROM voc_complaints.case
            WHERE TRUE
              {where_received}
        ),
        with_rn AS (
            SELECT *,
                   ROW_NUMBER() OVER (PARTITION BY lane ORDER BY received_at DESC) AS rn,
                   COUNT(*)     OVER (PARTITION BY lane)                            AS lane_count
            FROM lane_tagged
            WHERE lane IS NOT NULL
        )
        SELECT * FROM with_rn
        WHERE rn <= %s
        ORDER BY lane, rn
    """
    params_main: list[Any] = list(params) + [KANBAN_PER_LANE_CAP]

    # Always include the 6 base lanes (zeroed if empty).
    response: dict[str, Any] = {lane: _empty_column() for lane in KANBAN_LANES}

    # When assigned_to passed, also surface "mine" (their lanes, all
    # statuses except closed/duplicate) and "available_to_claim"
    # (unassigned + status IN (new, reopened)).
    sql_mine = f"""
        SELECT {_CASE_COLS}
        FROM voc_complaints.case
        WHERE assigned_to = %s
          AND pipeline_status IN ('new','triaged','investigating','resolved','reopened')
          {where_received}
        ORDER BY received_at DESC
        LIMIT %s
    """
    sql_avail = f"""
        SELECT {_CASE_COLS}
        FROM voc_complaints.case
        WHERE assigned_to IS NULL
          AND pipeline_status IN ('new','reopened')
          {where_received}
        ORDER BY received_at DESC
        LIMIT %s
    """

    with REQ_LATENCY.labels(endpoint="kanban").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_main, params_main)
                rows = cur.fetchall()
                cols = [d[0] for d in cur.description]

                # lane + lane_count are the last two columns of with_rn
                # (after _CASE_COLS) — find by name to be defensive.
                lane_idx = cols.index("lane") if "lane" in cols else None
                count_idx = cols.index("lane_count") if "lane_count" in cols else None

                for row in rows:
                    record = dict(zip(cols, row, strict=False))
                    lane = record.get("lane")
                    cnt = record.get("lane_count", 0)
                    if not lane:
                        continue
                    # strip helper cols from the case payload
                    for k in ("lane", "lane_count", "rn"):
                        record.pop(k, None)
                    response[lane]["cases"].append(record)
                    response[lane]["count"] = int(cnt) if cnt is not None else 0

                _ = (lane_idx, count_idx)  # quiet linter; indices used via name lookup

                if assigned_to:
                    cur.execute(
                        sql_mine,
                        list(params) + [assigned_to] + [KANBAN_PER_LANE_CAP],
                    )
                    mine_rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
                    response["mine"] = {
                        "count": len(mine_rows),
                        "cases": mine_rows,
                    }
                    cur.execute(sql_avail, list(params) + [KANBAN_PER_LANE_CAP])
                    avail_rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
                    response["available_to_claim"] = {
                        "count": len(avail_rows),
                        "cases": avail_rows,
                    }

    # Dual-sink audit outside the DB read block — DPDPA compliance.
    # Sink 1 (rbac.access_log) + Sink 2 (audit.pii_access) both written
    # regardless of tier; org_viewer masked reads are still logged.
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/voc/kanban",
        notes=f"voc_complaints.kanban.read:{since or '-'}",
        pii_field="customer_name",
    )

    REQ_COUNTER.labels(endpoint="kanban", status="200").inc()
    return mask_pii_for_tier(response, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/triage                                                           #
# --------------------------------------------------------------------------- #


@router.get(
    "/triage",
    summary="Workbench inbox — pipeline_status IN (new,triaged,investigating) ORDER BY received_at DESC",
    response_model=TriageResponse,
    dependencies=[Depends(require_internal_key)],
)
async def triage(
    since: Optional[str] = Query(None, description="ISO-8601; received_at >= since"),
    source: Optional[str] = Query(
        None,
        description=("Comma-separated source list. " f"Allowed: {', '.join(ALLOWED_SOURCES)}"),
    ),
    limit: int = Query(TRIAGE_DEFAULT_LIMIT, ge=1, le=TRIAGE_MAX_LIMIT),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    clauses: list[str] = [
        "pipeline_status IN ('new','triaged','investigating')",
    ]
    params: list[Any] = []
    # Workflow cutover (2026-07-05) — same as /kanban: active triage shows only
    # cases received on/after VOC_KANBAN_CUTOVER. Pre-cutover cases stay searchable.
    clauses.append("received_at >= %s")
    params.append(VOC_KANBAN_CUTOVER)
    if since is not None and since > VOC_KANBAN_CUTOVER:
        clauses.append("received_at >= %s")
        params.append(since)
    if source is not None:
        sources = [s.strip() for s in source.split(",") if s.strip()]
        unknown = [s for s in sources if s not in ALLOWED_SOURCES]
        if unknown:
            REQ_COUNTER.labels(endpoint="triage", status="400").inc()
            raise HTTPException(
                status_code=400,
                detail=(f"Unknown source(s): {', '.join(unknown)}. " f"Allowed: {', '.join(ALLOWED_SOURCES)}"),
            )
        clauses.append("source = ANY(%s)")
        params.append(sources)

    where = "WHERE " + " AND ".join(clauses)
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case " f"{where} " "ORDER BY received_at DESC LIMIT %s"
    params_final = list(params) + [limit]

    with REQ_LATENCY.labels(endpoint="triage").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params_final)
                rows = [_row_to_dict(cur, r) for r in cur.fetchall()]

    # Dual-sink audit outside the DB read block — DPDPA compliance.
    # Sink 1 (rbac.access_log) + Sink 2 (audit.pii_access) both written
    # regardless of tier; org_viewer masked reads are still logged.
    _emit_access_log(
        ctx=ctx,
        endpoint="/v1/voc/triage",
        notes=f"voc_complaints.triage.read:since={since or '-'}",
        pii_field="customer_name",
    )

    REQ_COUNTER.labels(endpoint="triage", status="200").inc()
    payload: dict[str, Any] = {"count": len(rows), "limit": limit, "cases": rows}
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/stats/by-source                                                  #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate counts / sync watermarks only, no customer data
@router.get(
    "/stats/by-source",
    summary="Counts per (source, pipeline_status) over trailing 7d",
    response_model=StatsBySourceResponse,
    dependencies=[Depends(require_internal_key)],
)
async def stats_by_source(
    window_days: int = Query(DEFAULT_STATS_WINDOW_DAYS, ge=1, le=90),
) -> dict[str, Any]:
    sql = """
        SELECT source, pipeline_status, COUNT(*) AS count
        FROM voc_complaints.case
        WHERE received_at >= NOW() - (%s::int * INTERVAL '1 day')
        GROUP BY source, pipeline_status
        ORDER BY source, pipeline_status
    """
    with REQ_LATENCY.labels(endpoint="stats_by_source").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (window_days,))
                rows = [
                    {
                        "source": r[0],
                        "pipeline_status": r[1],
                        "count": int(r[2]),
                    }
                    for r in cur.fetchall()
                ]
    REQ_COUNTER.labels(endpoint="stats_by_source", status="200").inc()
    return {"window_days": window_days, "rows": rows}


# --------------------------------------------------------------------------- #
# GET /v1/voc/stats/freshness                                                  #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — aggregate counts / sync watermarks only, no customer data
@router.get(
    "/stats/freshness",
    summary="Per-source sync watermarks + pending sheet writes + capa-pending count",
    response_model=StatsFreshnessResponse,
    dependencies=[Depends(require_internal_key)],
)
async def stats_freshness() -> dict[str, Any]:
    sql_sync = """
        SELECT source,
               last_received_at,
               last_run_at,
               last_run_status,
               last_run_rows_inserted,
               last_run_rows_updated,
               last_error
        FROM voc_complaints.sync_state
        ORDER BY source
    """
    sql_queue = """
        SELECT COUNT(*)
        FROM voc_complaints.sheet_write_queue
        WHERE appended_at IS NULL
    """
    sql_capa = """
        SELECT COUNT(*)
        FROM voc_complaints.case AS c
        WHERE c.capa_handoff_id IS NOT NULL
          AND c.capa_completed_at IS NULL
          AND NOT EXISTS (
              SELECT 1
              FROM voc_complaints.capa_link AS l
              WHERE l.voc_case_id = c.voc_case_id
          )
    """
    with REQ_LATENCY.labels(endpoint="stats_freshness").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_sync)
                sources = [
                    {
                        "source": r[0],
                        "last_received_at": r[1],
                        "last_run_at": r[2],
                        "last_run_status": r[3],
                        "last_run_rows_inserted": r[4],
                        "last_run_rows_updated": r[5],
                        "last_error": r[6],
                    }
                    for r in cur.fetchall()
                ]
                cur.execute(sql_queue)
                queue_row = cur.fetchone()
                queue_pending = int(queue_row[0]) if queue_row else 0
                cur.execute(sql_capa)
                capa_row = cur.fetchone()
                capa_pending = int(capa_row[0]) if capa_row else 0

    REQ_COUNTER.labels(endpoint="stats_freshness", status="200").inc()
    return {
        "sources": sources,
        "sheet_write_queue_pending": queue_pending,
        "capa_pending": capa_pending,
    }


# --------------------------------------------------------------------------- #
# GET /v1/voc/stats/associate-load                                             #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — associate workload aggregates - employee names, not customer PII
@router.get(
    "/stats/associate-load",
    summary="Per assigned_to open-case count + median age in hours",
    response_model=StatsAssociateLoadResponse,
    dependencies=[Depends(require_internal_key)],
)
async def stats_associate_load() -> dict[str, Any]:
    sql = """
        SELECT
            assigned_to,
            COUNT(*) AS open_count,
            PERCENTILE_CONT(0.5) WITHIN GROUP (
                ORDER BY EXTRACT(EPOCH FROM (NOW() - received_at)) / 3600.0
            ) AS median_age_hours
        FROM voc_complaints.case
        WHERE assigned_to IS NOT NULL
          AND pipeline_status NOT IN ('closed','duplicate')
        GROUP BY assigned_to
        ORDER BY open_count DESC, assigned_to
    """
    with REQ_LATENCY.labels(endpoint="stats_associate_load").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = [
                    {
                        "assigned_to": r[0],
                        "open_count": int(r[1]),
                        "median_age_hours": float(r[2]) if r[2] is not None else None,
                    }
                    for r in cur.fetchall()
                ]
    REQ_COUNTER.labels(endpoint="stats_associate_load", status="200").inc()
    return {"rows": rows}
