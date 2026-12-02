"""
voc-orchestrator analytics routes — drive Screen 07 (Hub Leaderboard) and
Screen 08 (Weekly Digest).

Routes:
  GET  /v1/analytics/hub_leaderboard  — per-hub aggregates (cases · fatal · NPS)
  GET  /v1/analytics/weekly_digest    — most-recent biweekly_synthesis row

Both routes are read-only and gated by X-Internal-Key (router-level dependency).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.services.voc_orchestrator.deps import get_db
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var, require_internal_key

router = APIRouter(tags=["analytics"], dependencies=[Depends(require_internal_key)])
logger = get_logger("voc-orchestrator")


# --------------------------------------------------------------------------- #
# Hub Leaderboard                                                               #
# --------------------------------------------------------------------------- #


class HubLeaderboardRow(BaseModel):
    hub_id: int
    hub_name: str
    city_code: str | None = None
    city_name: str | None = None
    is_active: bool
    specialist_count: int  # active FieldSpecialist in this hub
    case_count: int  # callback_queue rows in window
    vpp_count: int  # rows where is_vpp = TRUE
    fatal_count: int  # synthesis_severity >= 4
    capture_issue_count: int  # synthesis_confidence < 0.70
    nps_avg: float | None = None  # mean of nps in window
    nps_detractor_share: float | None = None  # share with nps <= 1


class HubLeaderboardResponse(BaseModel):
    rows: list[HubLeaderboardRow]
    total_hubs: int
    window_days: int
    generated_at: datetime
    notes: list[str] = Field(default_factory=list)


@router.get(
    "/v1/analytics/hub_leaderboard",
    response_model=HubLeaderboardResponse,
    summary="Per-hub aggregate of cases · fatal · NPS over a rolling window",
)
async def hub_leaderboard(
    days: int = 7,
    only_active: bool = True,
    limit: int = 500,
    db: Annotated[Any, Depends(get_db)] = None,
) -> HubLeaderboardResponse:
    """Aggregates nps.callback_queue ⟕ workbench.case_summary_current per hub.

    Joins specialist.master to map specialist_id → hub_id → specialist.hubs.

    Returns one row per hub (active by default). Counts are scoped to the last
    `days` (default 7). Hubs with zero cases in the window still appear if
    they're active and have FieldSpecialist — total ≤ 500 hubs by default.

    Per docs/plans/dashboard-wiring-2026-05-09.md (Phase 4).
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")
    if not (1 <= days <= 90):
        raise HTTPException(status_code=422, detail="days must be 1..90")
    if not (1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="limit must be 1..500")

    sql = """
        WITH q AS (
            SELECT m.hub_id,
                   COUNT(*) FILTER (WHERE q.queue_id IS NOT NULL)            AS case_count,
                   COUNT(*) FILTER (WHERE q.is_vpp)                          AS vpp_count,
                   AVG(q.nps)::FLOAT                                         AS nps_avg,
                   SUM(CASE WHEN q.nps IS NOT NULL AND q.nps <= 1 THEN 1 ELSE 0 END)::FLOAT
                       / NULLIF(COUNT(q.nps), 0)                             AS nps_detractor_share
              FROM nps.callback_queue q
              JOIN specialist.master      m USING (specialist_id)
             WHERE q.inserted_at >= NOW() - ($1::int * INTERVAL '1 day')
             GROUP BY m.hub_id
        ),
        cs AS (
            SELECT m.hub_id,
                   SUM(CASE WHEN cs.synthesis_severity >= 4 THEN 1 ELSE 0 END)::INT
                       AS fatal_count,
                   SUM(CASE WHEN cs.synthesis_confidence < 0.70 THEN 1 ELSE 0 END)::INT
                       AS capture_issue_count
              FROM workbench.case_summary_current cs
              JOIN nps.callback_queue qq ON qq.queue_id = cs.case_id
              JOIN specialist.master      m  ON m.specialist_id = qq.specialist_id
             WHERE qq.inserted_at >= NOW() - ($1::int * INTERVAL '1 day')
             GROUP BY m.hub_id
        ),
        e AS (
            SELECT hub_id, COUNT(*) AS specialist_count
              FROM specialist.master
             WHERE status = 'active' AND is_deleted = FALSE
             GROUP BY hub_id
        )
        SELECT h.hub_id, h.hub_name, h.city_code, h.city_name, h.is_active,
               COALESCE(e.specialist_count, 0)              AS specialist_count,
               COALESCE(q.case_count, 0)                AS case_count,
               COALESCE(q.vpp_count, 0)                 AS vpp_count,
               COALESCE(cs.fatal_count, 0)              AS fatal_count,
               COALESCE(cs.capture_issue_count, 0)      AS capture_issue_count,
               q.nps_avg, q.nps_detractor_share
          FROM specialist.hubs h
          LEFT JOIN q  ON q.hub_id  = h.hub_id
          LEFT JOIN cs ON cs.hub_id = h.hub_id
          LEFT JOIN e  ON e.hub_id  = h.hub_id
         WHERE h.is_test_hub = FALSE
           AND ($2::bool = FALSE OR h.is_active = TRUE)
         ORDER BY (COALESCE(cs.fatal_count, 0) + COALESCE(q.vpp_count, 0)) DESC,
                  COALESCE(q.case_count, 0) DESC,
                  h.hub_name ASC
         LIMIT $3
    """
    try:
        rows = await db.fetch(sql, days, only_active, limit)
    except Exception as exc:
        logger.error("hub_leaderboard DB error", extra={"request_id": rid, "error": str(exc)})
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    out: list[HubLeaderboardRow] = []
    for r in rows:
        d = dict(r)
        if d.get("nps_avg") is not None:
            d["nps_avg"] = float(d["nps_avg"])
        if d.get("nps_detractor_share") is not None:
            d["nps_detractor_share"] = float(d["nps_detractor_share"])
        out.append(HubLeaderboardRow(**d))

    notes: list[str] = []
    if not out:
        notes.append("no hubs returned — specialist.hubs may be empty (run specialist_sync first)")

    logger.info(
        "hub_leaderboard ok",
        extra={
            "request_id": rid,
            "route": "GET /v1/analytics/hub_leaderboard",
            "rows": len(out),
            "days": days,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        },
    )
    return HubLeaderboardResponse(
        rows=out,
        total_hubs=len(out),
        window_days=days,
        generated_at=datetime.now(timezone.utc),
        notes=notes,
    )


# --------------------------------------------------------------------------- #
# Weekly Digest                                                                 #
# --------------------------------------------------------------------------- #


class WeeklyDigestResponse(BaseModel):
    report_id: int | None = None
    iso_year: int | None = None
    iso_week: int | None = None
    generated_at: datetime | None = None
    headline: str | None = None
    exec_summary: list[str] = Field(default_factory=list)
    body_md: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    available: bool = False
    notes: list[str] = Field(default_factory=list)


@router.get(
    "/v1/analytics/weekly_digest",
    response_model=WeeklyDigestResponse,
    summary="Latest biweekly_synthesis report (drives Screen 08)",
)
async def weekly_digest(
    week: str | None = None,
    db: Annotated[Any, Depends(get_db)] = None,
) -> WeeklyDigestResponse:
    """Returns the latest biweekly_synthesis report row.

    If `week` is provided as YYYY-Www (e.g. '2026-W20'), filters to that ISO
    week. Otherwise returns the most recent report.

    Falls back to a `available=False` payload (no error) if the report table
    is empty or the worker hasn't run yet — UI can render a "not generated"
    placeholder rather than an error.

    Per docs/plans/dashboard-wiring-2026-05-09.md (Phase 4).
    """
    t0 = time.monotonic()
    rid = request_id_var.get()
    if db is None:
        raise HTTPException(status_code=503, detail="DB pool not available.")

    iso_year: int | None = None
    iso_week: int | None = None
    if week:
        try:
            yr, _w, wk = week.partition("-W")
            iso_year = int(yr)
            iso_week = int(wk)
            if not (1 <= iso_week <= 53):
                raise ValueError("iso_week out of range")
        except Exception:
            raise HTTPException(status_code=422, detail="week must be YYYY-Www, e.g. 2026-W20")

    # workbench.biweekly_report is created by the biweekly_synthesis worker.
    # Probe its existence first — if missing, return available=False rather
    # than 500. This keeps Screen 08 usable on fresh deploys.
    try:
        exists_row = await db.fetchrow(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                 WHERE table_schema = 'workbench' AND table_name = 'biweekly_report'
            ) AS exists
            """
        )
        table_exists = bool(exists_row and exists_row["exists"])
    except Exception as exc:
        logger.error("weekly_digest probe error", extra={"request_id": rid, "error": str(exc)})
        raise HTTPException(status_code=503, detail=f"DB error: {exc}") from exc

    if not table_exists:
        return WeeklyDigestResponse(
            available=False,
            iso_year=iso_year,
            iso_week=iso_week,
            notes=["workbench.biweekly_report table not present — run the biweekly_synthesis worker"],
        )

    if iso_year is not None and iso_week is not None:
        sql = """
            SELECT report_id, iso_year, iso_week, generated_at, headline,
                   exec_summary, body_md, metrics
              FROM workbench.biweekly_report
             WHERE iso_year = $1 AND iso_week = $2
             ORDER BY generated_at DESC
             LIMIT 1
        """
        params: tuple[Any, ...] = (iso_year, iso_week)
    else:
        sql = """
            SELECT report_id, iso_year, iso_week, generated_at, headline,
                   exec_summary, body_md, metrics
              FROM workbench.biweekly_report
             ORDER BY generated_at DESC
             LIMIT 1
        """
        params = ()

    try:
        row = await db.fetchrow(sql, *params)
    except Exception as exc:
        # Table exists but expected columns may differ — degrade to "not available".
        logger.warning(
            "weekly_digest schema mismatch — degrading to available=false",
            extra={"request_id": rid, "error": str(exc)[:200]},
        )
        return WeeklyDigestResponse(
            available=False,
            iso_year=iso_year,
            iso_week=iso_week,
            notes=[f"workbench.biweekly_report exists but schema mismatch: {str(exc)[:160]}"],
        )

    if row is None:
        return WeeklyDigestResponse(
            available=False,
            iso_year=iso_year,
            iso_week=iso_week,
            notes=["no biweekly_report rows found for the requested window"],
        )

    d = dict(row)
    exec_summary = d.get("exec_summary") or []
    if isinstance(exec_summary, str):
        # If stored as a single string, split on newlines.
        exec_summary = [line.strip("- ").strip() for line in exec_summary.splitlines() if line.strip()]
    metrics = d.get("metrics") or {}
    if not isinstance(metrics, dict):
        metrics = {}

    logger.info(
        "weekly_digest ok",
        extra={
            "request_id": rid,
            "route": "GET /v1/analytics/weekly_digest",
            "report_id": d.get("report_id"),
            "iso_week": d.get("iso_week"),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        },
    )
    return WeeklyDigestResponse(
        available=True,
        report_id=d.get("report_id"),
        iso_year=d.get("iso_year"),
        iso_week=d.get("iso_week"),
        generated_at=d.get("generated_at"),
        headline=d.get("headline"),
        exec_summary=list(exec_summary)[:5],
        body_md=d.get("body_md"),
        metrics=metrics,
    )
