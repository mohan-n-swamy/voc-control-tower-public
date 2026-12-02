from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.lib.wbr_metrics.timebase import ist_today
from src.lib.wbr_metrics.wire import (
    DV_VPP_FLOOR,
    covered_den_expr,
    covered_num_expr,
    dv_covered_predicate,
    dv_order_predicate,
    dv_painful_predicate,
    resolve_dv_vpp,
    resolve_hematoma,
)
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.routes.concentration import (
    _LOW_N_DRAWS,
    _TIER1_MIN_ABS,
    _TIER2_MIN_ABS,
    _poisson_ci_95,
)
from src.shared.auth_gate import AccessContext, require_tier

router = APIRouter(prefix="/v1/heatmap", tags=["heatmap"])

HEATMAP_COLUMN_IDS = ("vpp", "mpp", "hematoma", "dv_vpp", "dv_reschedules", "orders_total")
PENDING_REGISTRY_COLUMNS = ["mpp", "hematoma", "dv_vpp", "dv_reschedules"]
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"


class ExportLogBody(BaseModel):
    kind: Literal["png"]
    scope: str
    periodLabel: str
    channel: str
    segment: str


@dataclass(frozen=True)
class HeatmapParams:
    scope: str
    period_type: str
    period_days: int | None
    period_start: date
    period_end: date
    channel: str
    segment: str
    mode: str
    sort: str = "remarks_then_vpp"


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, TypeError):
        if isinstance(row, dict):
            return row.get(key, default)
        return getattr(row, key, default)


def _period_label(params: HeatmapParams) -> str:
    if params.period_type == "rolling":
        return f"{params.period_days or 90} days"
    return f"{params.period_start.isoformat()} to {params.period_end.isoformat()}"


def _csv_period_label(params: HeatmapParams) -> str:
    if params.period_type == "rolling":
        return f"{params.period_days or 90}d"
    return f"{params.period_start.isoformat()}_{params.period_end.isoformat()}"


def _parse_params(
    scope: str,
    period_type: str,
    period_days: int | None,
    period_start: date | None,
    period_end: date | None,
    channel: str,
    segment: str,
    mode: str,
    sort: str = "remarks_then_vpp",
) -> HeatmapParams:
    if period_type not in {"rolling", "week", "month"}:
        raise HTTPException(422, "unknown period_type")
    if channel not in {"all", "ServiceHub", "At-Home", "e-Clinic"}:
        raise HTTPException(422, "unknown channel")
    if segment not in {"all", "pediatric", "paediatric", "geriatric", "normal", "neither"}:
        raise HTTPException(422, "unknown segment")
    if mode not in {"per_1000", "absolute", "share"}:
        raise HTTPException(422, "unknown mode")
    if sort not in {
        "remarks_then_vpp",
        "vpp_ci_low_desc",
        "mpp_rate_desc",
        "hematoma_rate_desc",
        "orders_desc",
        "name_asc",
    }:
        raise HTTPException(422, "unknown sort")
    today = ist_today()
    if period_type == "rolling":
        days = period_days or 90
        if days not in {30, 60, 90}:
            raise HTTPException(422, "period_days must be 30, 60, or 90")
        start = today - timedelta(days=days)
        end = today + timedelta(days=1)
    else:
        if period_start is None or period_end is None:
            raise HTTPException(422, "period_start and period_end required")
        start = period_start
        end = period_end
        days = None
    if start < date(2026, 1, 1):
        raise HTTPException(422, "period_start must be >= 2026-01-01")
    if end <= start:
        raise HTTPException(422, "period_end must be after period_start")
    seg = "pediatric" if segment == "paediatric" else "normal" if segment == "neither" else segment
    effective_channel = "At-Home" if scope.startswith("hmo:") else channel
    return HeatmapParams(scope, period_type, days, start, end, effective_channel, seg, mode, sort)


async def _require_fact_table(conn: Any) -> None:
    exists = await conn.fetchval("SELECT to_regclass('specialist_wbr.order_fact') IS NOT NULL")
    if not exists:
        raise HTTPException(status_code=503, detail=FACT_ABSENT_DETAIL)


async def _fact_has_columns(conn: Any, names: tuple[str, ...]) -> bool:
    rows = await conn.fetch(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'specialist_wbr'
          AND table_name = 'order_fact'
          AND column_name = ANY($1::text[])
        """,
        list(names),
    )
    found = {_row_get(r, "column_name") for r in rows}
    return all(n in found for n in names)


async def _build_meta(conn: Any) -> tuple[datetime, dict[str, int], bool]:
    as_of = await conn.fetchval(
        """
        SELECT COALESCE(MAX(ended_at), NOW())
        FROM specialist_wbr.build_run
        WHERE state_code = 3120 OR status = 'succeeded'
        """
    )
    meta = await conn.fetchrow(
        """
        SELECT
          COALESCE(MAX((reconciliation_result->'test_excluded'->>'specialist')::int), 0) AS specialist,
          COALESCE(MAX((reconciliation_result->'test_excluded'->>'hubs')::int), 0) AS hubs,
          -- Degraded only when a failure is NEWER than the newest success.
          -- This had no WHERE clause at all: it scanned the whole build_run
          -- history, so any failure that ever happened raised "Build failed for
          -- a partition in range - grid incomplete" forever. On prod
          -- 2026-08-31 the newest success (Aug 31 01:43) was already newer than
          -- the newest failure (Aug 30 07:52) and the grid was complete, yet
          -- every heat map still carried the banner. A warning that can never
          -- clear is one users learn to ignore - including on the day it is
          -- real. The message also claimed a range the query never applied.
          BOOL_OR(
            (state_code = 3040 OR status = 'failed')
            AND ended_at > COALESCE(
              (SELECT MAX(ended_at) FROM specialist_wbr.build_run
                WHERE state_code = 3120 OR status = 'succeeded'),
              '-infinity'::timestamptz)
          ) AS degraded
        FROM specialist_wbr.build_run
        """
    )
    if as_of is None:
        raise HTTPException(status_code=503, detail="build run not wired")
    return (
        as_of,
        {"specialist": int(_row_get(meta, "specialist", 0) or 0), "hubs": int(_row_get(meta, "hubs", 0) or 0)},
        bool(_row_get(meta, "degraded", False)),
    )


def _where_sql(params: HeatmapParams) -> tuple[str, list[Any]]:
    clauses = ["f.e_date >= $1", "f.e_date < $2", "f.state_code NOT IN (3060, 3070)"]
    args: list[Any] = [params.period_start, params.period_end]
    if params.scope != "national":
        if params.scope.startswith("hmo:"):
            try:
                args.append(int(params.scope.split(":", 1)[1]))
            except ValueError as exc:
                raise HTTPException(422, "invalid hmo scope") from exc
            clauses.append(f"f.hmo_specialist_id = ${len(args)}")
        else:
            args.append(params.scope.upper())
            clauses.append(f"UPPER(f.city) = ${len(args)}")
    if params.channel != "all":
        args.append(params.channel)
        clauses.append(f"f.channel = ${len(args)}")
    if params.segment == "pediatric":
        clauses.append("f.is_paediatric IS TRUE")
    elif params.segment == "geriatric":
        clauses.append("f.is_geriatric IS TRUE")
    elif params.segment == "normal":
        clauses.append("f.is_paediatric IS FALSE AND f.is_geriatric IS FALSE")
    return " AND ".join(clauses), args


async def _heatmap_base(conn: Any, params: HeatmapParams) -> list[Any]:
    where, args = _where_sql(params)
    return await conn.fetch(
        f"""
        SELECT
          f.specialist_id,
          MAX(f.emp_id) AS emp_id,
          MAX(f.name) AS name,
          MAX(f.hub_id) AS hub_id,
          COALESCE(MAX(f.hub_name), 'Unknown hub') AS hub_name,
          COALESCE(MAX(f.city), 'UNK') AS city,
          MAX(f.channel) AS channel,
          MAX(f.hmo_specialist_id) AS hmo_specialist_id,
          MAX(f.hmo_name) AS hmo_name,
          BOOL_OR(f.hmo_specialist_id = f.specialist_id) AS is_hmo,
          COUNT(DISTINCT f.request_id) FILTER (WHERE f.task_status = 3) AS orders_total,
          COUNT(DISTINCT f.request_id) FILTER (WHERE f.task_status = 3 AND f.is_painful IS TRUE) AS vpp_num,
          COUNT(DISTINCT f.request_id) FILTER (WHERE f.task_status = 3 AND f.is_mpp IS TRUE) AS mpp_num,
          {covered_num_expr("f", distinct_on="request_id")} AS hematoma_num,
          {covered_den_expr("f", distinct_on="request_id")} AS hematoma_den,
          BOOL_OR(f.multi_specialist_on_request IS TRUE AND f.is_hematoma IS TRUE) AS hematoma_multi_specialist,
          COUNT(DISTINCT f.request_id) FILTER (WHERE {dv_covered_predicate("f")}) AS dv_covered_orders,
          COUNT(DISTINCT f.request_id) FILTER (WHERE {dv_order_predicate("f")}) AS dv_den,
          COUNT(DISTINCT f.request_id) FILTER (WHERE {dv_painful_predicate("f")}) AS dv_num
        FROM specialist_wbr.order_fact f
        WHERE {where}
        GROUP BY f.specialist_id
        """,
        *args,
    )


def _rate(num: int | None, den: int | None) -> float | None:
    if not den:
        return None
    return round(float(num or 0) / float(den) * 1000, 1)


def _cell(column: str, numerator: int | None, denominator: int | None, *, multi: bool = False) -> dict[str, Any]:
    if column in {"dv_vpp", "dv_reschedules"}:
        return {
            "column": column,
            "rate_per_1000": None,
            "numerator": None,
            "denominator": None,
            "band": None,
            "floor_state": "needs_live_wire",
            "suppressed": True,
            "multi_specialist": False,
            "ci_low": None,
            "ci_high": None,
            "wire_state": "needs_live_wire",
        }
    if column == "orders_total":
        return {
            "column": column,
            "rate_per_1000": None,
            "numerator": denominator or 0,
            "denominator": denominator or 0,
            "band": None,
            "floor_state": "ok" if denominator else "no_draws",
            "suppressed": False,
            "multi_specialist": False,
            "ci_low": None,
            "ci_high": None,
            "wire_state": "live",
        }
    if not denominator:
        return {
            "column": column,
            "rate_per_1000": None,
            "numerator": numerator or 0,
            "denominator": 0,
            "band": None,
            "floor_state": "no_draws",
            "suppressed": True,
            "multi_specialist": multi,
            "ci_low": None,
            "ci_high": None,
            "wire_state": "live",
        }
    suppressed = denominator < _LOW_N_DRAWS
    ci_low, ci_high = _poisson_ci_95(int(numerator or 0), int(denominator))
    band = None
    if column == "vpp" and not suppressed:
        n = int(numerator or 0)
        band = "h0" if n == 0 else "h1" if n < _TIER2_MIN_ABS else "h2" if n < _TIER1_MIN_ABS else "h3"
    return {
        "column": column,
        "rate_per_1000": None if suppressed else _rate(numerator, denominator),
        "numerator": int(numerator or 0),
        "denominator": int(denominator),
        "band": band,
        "floor_state": "n_too_low" if suppressed else "ok",
        "suppressed": suppressed,
        "multi_specialist": multi,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "wire_state": "live",
    }


def _hematoma_cell(*, total_den: int, covered_den: int, covered_num: int, multi: bool) -> dict[str, Any]:
    """The hematoma cell, derived from the fact table's own wire column.

    This used to hardcode ``wire_state: "live"`` and divide by every completed
    order in scope, which asserted the rows MEA-4 cannot yet speak for as
    non-hematomas. All three surfaces now share ``resolve_hematoma`` so the grid,
    the record and the scorecard cannot disagree (SCREEN-LIST V2-specialist).
    """
    got = resolve_hematoma(total_den=total_den, covered_den=covered_den, covered_num=covered_num, floor=_LOW_N_DRAWS)
    ci_low, ci_high = (
        _poisson_ci_95(got.numerator, got.denominator)
        if got.numerator is not None and got.denominator
        else (None, None)
    )
    return {
        "column": "hematoma",
        "rate_per_1000": got.rate_per_1000,
        "numerator": got.numerator,
        "denominator": got.denominator,
        "band": None,
        "floor_state": got.floor_state,
        "suppressed": got.suppressed,
        # A dark cell states nothing about multi-FieldSpecialist attribution either.
        "multi_specialist": multi if not got.needs_live_wire else False,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "wire_state": got.wire_state,
    }


def _row_payload(row: Any) -> dict[str, Any]:
    den = int(_row_get(row, "orders_total", 0) or 0)
    dv = resolve_dv_vpp(
        total_den=den,
        covered_orders=int(_row_get(row, "dv_covered_orders", 0) or 0),
        dv_den=int(_row_get(row, "dv_den", 0) or 0),
        dv_num=int(_row_get(row, "dv_num", 0) or 0),
    )
    cells = [
        _cell("vpp", int(_row_get(row, "vpp_num", 0) or 0), den),
        _cell("mpp", int(_row_get(row, "mpp_num", 0) or 0), den),
        _hematoma_cell(
            total_den=den,
            covered_den=int(_row_get(row, "hematoma_den", 0) or 0),
            covered_num=int(_row_get(row, "hematoma_num", 0) or 0),
            multi=bool(_row_get(row, "hematoma_multi_specialist", False)),
        ),
        {
            "column": "dv_vpp",
            "rate_per_1000": dv.rate_per_1000,
            "numerator": dv.numerator,
            "denominator": dv.denominator,
            "band": None,
            "floor_state": dv.floor_state,
            "suppressed": dv.suppressed,
            "multi_specialist": False,
            "ci_low": None,
            "ci_high": None,
            "wire_state": dv.wire_state,
        },
        _cell("dv_reschedules", None, None),
        _cell("orders_total", None, den),
    ]
    remarks = []
    if den == 0:
        remarks.append("no draws")
    if any(c["floor_state"] == "n_too_low" for c in cells[:3]):
        remarks.append("below the 100-order floor")
    if bool(_row_get(row, "hematoma_multi_specialist", False)):
        remarks.append("multi-FieldSpecialist hematoma attribution")
    return {
        "specialist_id": int(_row_get(row, "specialist_id")),
        "emp_id": _row_get(row, "emp_id") or "",
        "name": _row_get(row, "name") or "—",
        "is_hmo": bool(_row_get(row, "is_hmo", False)),
        "drew": den > 0,
        "cells": cells,
        "remarks": remarks,
        "cohort_badges": [],
    }


def _group(rows: list[Any]) -> list[dict[str, Any]]:
    cities: dict[str, dict[str, Any]] = {}
    for r in rows:
        row = _row_payload(r)
        city_code = (_row_get(r, "city") or "UNK").upper()
        city = cities.setdefault(
            city_code, {"city_code": city_code, "city_name": city_code, "hub_count": 0, "specialist_count": 0, "hubs": {}}
        )
        hub_name = _row_get(r, "hub_name") or "Unknown hub"
        channel = _row_get(r, "channel") or "mixed"
        if channel == "ServiceHub":
            hub_key = f"occ:{city_code}"
            hub_name = "ServiceHub — no HMO"
            hmo_name = None
            channel_chip = "ServiceHub"
            hub_id = None
        else:
            hub_id = _row_get(r, "hub_id")
            hub_key = str(hub_id or hub_name)
            hmo_name = _row_get(r, "hmo_name")
            channel_chip = channel if channel in {"At-Home", "e-Clinic"} else "mixed"
        hub = city["hubs"].setdefault(
            hub_key,
            {
                "hub_id": hub_id,
                "hub_name": hub_name,
                "channel_chip": channel_chip,
                "hmo_name": hmo_name,
                "specialist_count": 0,
                "rows": [],
            },
        )
        hub["rows"].append(row)
    out = []
    for city in cities.values():
        hubs = []
        for hub in city["hubs"].values():
            hub["rows"].sort(key=lambda rr: (not rr["drew"], -(rr["cells"][0]["ci_low"] or -1), rr["name"]))
            hub["specialist_count"] = len(hub["rows"])
            hubs.append(hub)
        hubs.sort(key=lambda h: h["hub_name"])
        city["hub_count"] = len(hubs)
        city["specialist_count"] = sum(h["specialist_count"] for h in hubs)
        out.append({k: v for k, v in city.items() if k != "hubs"} | {"hubs": hubs})
    return sorted(out, key=lambda c: c["city_code"])


def _legend() -> dict[str, Any]:
    return {
        "bands": {"vpp": {"h0": "0 events", "h1": "1 event", "h2": "2-3 events", "h3": ">=4 events"}},
        "floors": {
            "vpp": _LOW_N_DRAWS,
            "mpp": _LOW_N_DRAWS,
            "hematoma": _LOW_N_DRAWS,
            "dv_vpp": DV_VPP_FLOOR,
            "dv_reschedules": 5,
        },
        "pending_registry_columns": PENDING_REGISTRY_COLUMNS,
    }


def _flatten_rows(cities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for city in cities:
        for hub in city["hubs"]:
            for row in hub["rows"]:
                out.append({"city": city, "hub": hub, "row": row})
    return out


def _footer(cities: list[dict[str, Any]], test_excluded: dict[str, int]) -> dict[str, Any]:
    flat = _flatten_rows(cities)
    return {
        "drew_count": sum(1 for x in flat if x["row"]["drew"]),
        "idle_count": sum(1 for x in flat if not x["row"]["drew"]),
        "suppressed_cells": sum(1 for x in flat for c in x["row"]["cells"] if c["suppressed"]),
        "test_excluded": test_excluded,
    }


def _sentence_slots(
    cities: list[dict[str, Any]], params: HeatmapParams, test_excluded: dict[str, int]
) -> dict[str, Any]:
    flat = _flatten_rows(cities)
    drew = [x for x in flat if x["row"]["drew"]]
    above_floor = [x for x in drew if x["row"]["cells"][0]["floor_state"] == "ok"]
    painful = sum(x["row"]["cells"][0]["numerator"] or 0 for x in drew)
    concentrated = [x for x in above_floor if (x["row"]["cells"][0]["numerator"] or 0) >= _TIER1_MIN_ABS]
    concentrated_painful = sum(x["row"]["cells"][0]["numerator"] or 0 for x in concentrated)
    return {
        "concentrated_specialist_count": len(concentrated),
        "fleet_share_pct": round(len(concentrated) / len(drew) * 100, 1) if drew else None,
        "drew_in_window_base": len(drew),
        "painful_share_pct": round(concentrated_painful / painful * 100, 1) if painful else None,
        "above_floor_count": len(above_floor),
        "persisted_count": None,
        "avoidance_risk_count": None,
        "dv_pain_count": None,
        "suppressed_cell_count": sum(1 for x in flat for c in x["row"]["cells"] if c["suppressed"]),
        "rostered_idle_count": sum(1 for x in flat if not x["row"]["drew"]),
        "test_excluded_specialists": test_excluded["specialist"],
        "test_excluded_hubs": test_excluded["hubs"],
        "period_label": _period_label(params),
        "scope_label": params.scope,
    }


def _sort_rows(rows: list[Any], sort: str) -> list[Any]:
    if sort == "name_asc":
        return sorted(rows, key=lambda r: (_row_get(r, "name") or ""))
    if sort == "orders_desc":
        return sorted(rows, key=lambda r: -(int(_row_get(r, "orders_total", 0) or 0)))
    key_col = {"vpp_ci_low_desc": "vpp_num", "mpp_rate_desc": "mpp_num", "hematoma_rate_desc": "hematoma_num"}.get(
        sort, "vpp_num"
    )
    return sorted(rows, key=lambda r: (-(int(_row_get(r, key_col, 0) or 0)), _row_get(r, "name") or ""))


async def _grid_payload(conn: Any, params: HeatmapParams) -> dict[str, Any]:
    await _require_fact_table(conn)
    as_of, test_excluded, degraded = await _build_meta(conn)
    rows = _sort_rows(await _heatmap_base(conn, params), params.sort)
    cities = _group(rows)
    footer = _footer(cities, test_excluded)
    return {
        "scope": params.scope,
        "scope_label": params.scope,
        "period_type": params.period_type,
        "period_days": params.period_days,
        "period_start": params.period_start,
        "period_end": params.period_end,
        "period_label": _period_label(params),
        "channel": params.channel,
        "segment": params.segment,
        "mode": params.mode,
        "is_provisional": (as_of.date() - params.period_end).days < 7,
        "as_of": as_of,
        "test_excluded": test_excluded,
        "sentence_slots": _sentence_slots(cities, params, test_excluded),
        "cities": cities,
        "footer": footer,
        "reschedule_group": {"state": "not_yet_sourced", "label": "Reschedules by reason — not yet sourced"},
        "legend": _legend(),
        "degraded": {"state_code": 3040, "message": "Build failed for a partition in range"} if degraded else None,
    }


def _params_dep(
    scope: str = Query("national"),
    period_type: str = Query("rolling"),
    period_days: int | None = Query(90),
    period_start: date | None = None,
    period_end: date | None = None,
    channel: str = Query("all"),
    segment: str = Query("all"),
    mode: str = Query("per_1000"),
    sort: str = Query("remarks_then_vpp"),
) -> HeatmapParams:
    return _parse_params(scope, period_type, period_days, period_start, period_end, channel, segment, mode, sort)


ANALYTICS_READ_DEPS = [Depends(get_ctx), Depends(require_tier("org_viewer"))]


async def _log_heatmap_export(conn: Any, *, ctx: AccessContext, endpoint: str, method: str, notes: str) -> None:
    await conn.execute(
        """
        INSERT INTO rbac.access_log
            (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
        ctx.email,
        ctx.tier,
        "specialist-360-api",
        endpoint,
        method,
        200,
        False,
        notes,
    )


@router.get("/grid", dependencies=ANALYTICS_READ_DEPS)
async def heatmap_grid(
    params: HeatmapParams = Depends(_params_dep),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    return await _grid_payload(conn, params)


@router.get("/cell", dependencies=ANALYTICS_READ_DEPS)
async def heatmap_cell(
    specialist_id: int = Query(...),
    column: Literal["vpp", "mpp", "hematoma", "dv_vpp", "dv_reschedules", "orders_total"] = Query(...),
    params: HeatmapParams = Depends(_params_dep),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    payload = await _grid_payload(conn, params)
    for item in _flatten_rows(payload["cities"]):
        row = item["row"]
        if row["specialist_id"] != specialist_id:
            continue
        cell = next(c for c in row["cells"] if c["column"] == column)
        return {
            "specialist_id": row["specialist_id"],
            "name": row["name"],
            "column": column,
            "cell": cell,
            "numerator_n": cell["numerator"],
            "denominator_n": cell["denominator"],
            "persistence": {"streak": None, "periods_hit": None, "share_refused": None},
            "last_intervention": None,
            "dv_sentence": None if cell["wire_state"] == "needs_live_wire" else None,
            "wire_state": cell["wire_state"],
            "drill": {
                "numerator": f"heatmap:{specialist_id}:{column}:numerator",
                "denominator": f"heatmap:{specialist_id}:{column}:denominator",
            },
            "period_start": params.period_start,
            "period_end": params.period_end,
        }
    raise HTTPException(404, "specialist/column not in scope")


@router.get("/row/{specialist_id}/strip", dependencies=ANALYTICS_READ_DEPS)
async def heatmap_row_strip(
    specialist_id: int,
    params: HeatmapParams = Depends(_params_dep),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    payload = await _grid_payload(conn, params)
    if not any(x["row"]["specialist_id"] == specialist_id for x in _flatten_rows(payload["cities"])):
        raise HTTPException(404, "specialist not in scope")
    training_available = await _fact_has_columns(conn, ("specialist_id",))
    return {
        "specialist_id": specialist_id,
        "training": [] if training_available else [],
        "certification": [],
        "ladder_level": None,
        "cohort_badges": [],
        "last_intervention": None,
        "series": [
            {"name": "pediatric", "wire_state": "live", "n": None, "markers": []},
            {"name": "geriatric", "wire_state": "live", "n": None, "markers": []},
            {"name": "difficult_vein", "wire_state": "needs_live_wire", "n": None, "markers": []},
            {"name": "normal", "wire_state": "live", "n": None, "markers": []},
        ],
        "exposure": {"hub_share": None, "scope_share": None},
    }


@router.get("/audit", dependencies=ANALYTICS_READ_DEPS)
async def heatmap_audit(
    column: Literal["vpp", "mpp", "hematoma", "dv_vpp", "dv_reschedules", "orders_total"] = Query("vpp"),
    params: HeatmapParams = Depends(_params_dep),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    payload = await _grid_payload(conn, params)
    ranked = []
    low_n = []
    total = 0
    for item in _flatten_rows(payload["cities"]):
        row = item["row"]
        cell = next(c for c in row["cells"] if c["column"] == column)
        den = cell["denominator"] or 0
        num = cell["numerator"] or 0
        floor = DV_VPP_FLOOR if column == "dv_vpp" else _LOW_N_DRAWS
        if column == "dv_reschedules" or cell["suppressed"] or den < floor:
            low_n.append({"specialist_id": row["specialist_id"], "name": row["name"], "denominator": den, "floor": floor})
            continue
        total += num
        ranked.append((row["specialist_id"], num))
    curve = []
    running = 0
    for idx, (eid, num) in enumerate(sorted(ranked, key=lambda x: -x[1]), start=1):
        running += num
        curve.append(
            {"rank": idx, "cumulative_share_pct": round(running / total * 100, 1) if total else 0.0, "specialist_id": eid}
        )
    return {"column": column, "curve": curve, "low_n_exclusions": low_n, "low_n_count": len(low_n)}


CSV_HEADER = [
    "city",
    "hub",
    "channel",
    "hmo_name",
    "specialist_id",
    "emp_id",
    "name",
    "drew",
    "vpp_rate",
    "vpp_n",
    "vpp_num",
    "vpp_floor_state",
    "vpp_suppressed",
    "mpp_rate",
    "mpp_n",
    "mpp_num",
    "mpp_floor_state",
    "mpp_suppressed",
    "hematoma_rate",
    "hematoma_n",
    "hematoma_num",
    "hematoma_floor_state",
    "hematoma_multi_specialist",
    "hematoma_suppressed",
    "dv_vpp_rate",
    "dv_vpp_n",
    "dv_vpp_floor_state",
    "dv_vpp_suppressed",
    "dv_reschedules_count",
    "dv_reschedules_floor_state",
    "dv_reschedules_suppressed",
    "orders_total",
    "remarks",
    "suppressed_any",
]


@router.get("/export.csv", dependencies=ANALYTICS_READ_DEPS)
async def heatmap_export_csv(
    params: HeatmapParams = Depends(_params_dep),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    payload = await _grid_payload(conn, params)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            f"# scope={params.scope} period={_csv_period_label(params)} channel={params.channel} segment={params.segment} mode={params.mode} as_of={payload['as_of']} test_excluded={payload['test_excluded']['specialist']}e/{payload['test_excluded']['hubs']}h"
        ]
    )
    writer.writerow(CSV_HEADER)
    flat = _flatten_rows(payload["cities"])
    for item in flat:
        row = item["row"]
        cells = {c["column"]: c for c in row["cells"]}
        writer.writerow(
            [
                item["city"]["city_code"],
                item["hub"]["hub_name"],
                item["hub"]["channel_chip"],
                item["hub"]["hmo_name"] or "",
                row["specialist_id"],
                row["emp_id"],
                row["name"],
                str(row["drew"]).lower(),
                cells["vpp"]["rate_per_1000"] or "",
                cells["vpp"]["denominator"] or "",
                cells["vpp"]["numerator"] or "",
                cells["vpp"]["floor_state"],
                str(cells["vpp"]["suppressed"]).lower(),
                cells["mpp"]["rate_per_1000"] or "",
                cells["mpp"]["denominator"] or "",
                cells["mpp"]["numerator"] or "",
                cells["mpp"]["floor_state"],
                str(cells["mpp"]["suppressed"]).lower(),
                cells["hematoma"]["rate_per_1000"] or "",
                cells["hematoma"]["denominator"] or "",
                cells["hematoma"]["numerator"] or "",
                cells["hematoma"]["floor_state"],
                str(cells["hematoma"]["multi_specialist"]).lower(),
                str(cells["hematoma"]["suppressed"]).lower(),
                cells["dv_vpp"]["rate_per_1000"] if cells["dv_vpp"]["rate_per_1000"] is not None else "",
                cells["dv_vpp"]["denominator"] if cells["dv_vpp"]["denominator"] is not None else "",
                cells["dv_vpp"]["floor_state"],
                str(cells["dv_vpp"]["suppressed"]).lower(),
                "",
                cells["dv_reschedules"]["floor_state"],
                "true",
                cells["orders_total"]["denominator"] or 0,
                "; ".join(row["remarks"]),
                str(any(c["suppressed"] for c in row["cells"])).lower(),
            ]
        )
    await _log_heatmap_export(
        conn,
        ctx=ctx,
        endpoint="/v1/heatmap/export.csv",
        method="GET",
        notes=f"heatmap_csv scope={params.scope} period={_csv_period_label(params)} channel={params.channel} segment={params.segment}",
    )
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"hotspots_{params.scope}_{_csv_period_label(params)}_{params.channel}_{params.segment}_{ts}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(flat)),
            "Cache-Control": "no-store",
        },
    )


@router.post("/export-log", dependencies=ANALYTICS_READ_DEPS)
async def heatmap_export_log(
    body: ExportLogBody,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, bool]:
    await _log_heatmap_export(
        conn,
        ctx=ctx,
        endpoint="/v1/heatmap/export-log",
        method="POST",
        notes=f"heatmap_{body.kind} scope={body.scope} period={body.periodLabel} channel={body.channel} segment={body.segment}",
    )
    return {"ok": True}
