"""V2-REPORT — weekly and monthly report (spec 217, pack/V2-REPORT).

One aggregate query family over ``specialist_wbr.order_fact`` (entity 30, R7).
Period buckets (ISO week · calendar month · trainer-incentive 21st→20th) are
computed in SQL over ``e_date`` (the IST window column). No rollup layer, no
``golden_flow.*`` reads, no writes except the CSV handler's ``rbac.access_log``
row (GOV-1).

Envelope (shared lld §3): ``as_of`` = ``build_run.ended_at`` of the latest
succeeded run — never ``now()``; ``test_excluded`` = that run's
``reconciliation_result->'test_excluded'`` — never a literal.

Absent substrate is a 503 with the locked detail string, never a fallback.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.shared.auth_gate import AccessContext, require_tier

router = APIRouter(
    prefix="/v1/report",
    tags=["report"],
    dependencies=[Depends(verify_internal_key), Depends(get_ctx), Depends(require_tier("org_viewer"))],
)

FACT_TABLE_MISSING_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"
BUILD_RUN_MISSING_DETAIL = "build run not wired"
DV_FEED_MISSING_DETAIL = "difficult-vein feed not wired"
FLOOR_DATE = date(2026, 1, 1)  # R5
REM5_FLOOR_ORDERS = 30  # design/V2-REPORT.html: "suppressed below 30 orders" → "n too low"
PROVISIONAL_WINDOW_DAYS = 7  # shared lld §3: period_end within 7 days of as_of

PeriodType = Literal["iso_week", "calendar_month", "incentive"]
Dimension = Literal["total", "city", "channel", "tenure_cohort", "age_segment", "city_tenure"]
ScopeKind = Literal["national", "city", "hubs"]  # shell vocabulary (frontend/src/lib/v2shell.ts)

# MEA-8 landed: R19_ORDER lives in src/lib/wbr_metrics/registry.py (the single
# source — METRIC-REGISTRY.md §Display order, plus asks 5–6: age-segment rates
# follow the R19 floor). Re-exported here via __all__ for existing consumers.
from src.lib.wbr_metrics.registry import R19_ORDER  # noqa: E402
from src.lib.wbr_metrics.wire import (  # noqa: E402
    covered_den_expr,
    covered_num_expr,
    resolve_hematoma,
)

INCENTIVE_METRIC_ID = "trainer-incentive-vpp-per-1000"  # Family E — incentive period only
RATE_METRICS: frozenset[str] = frozenset(
    {
        "vpp-per-1000",
        "mpp-per-1000",
        "hematoma-per-1000",
        "nps-response-rate",
        "vpp-per-1000-paediatric",
        "vpp-per-1000-geriatric",
        INCENTIVE_METRIC_ID,
    }
)

# Tenure bands — design/V2-REPORT.html TENURE list, verbatim labels.
TENURE_BANDS: tuple[str, ...] = ("0 to 3 months", "3 to 6 months", "6 to 12 months", "1 to 2 years", "over 2 years")
TENURE_UNKNOWN = "tenure unknown"
# Age segments — METRIC-REGISTRY §Family F: three series, never one blended rate; the
# third is a residual and is said exactly this way. A booking can be both pediatric
# and geriatric, so these do not partition the total.
AGE_SEGMENTS: tuple[str, ...] = ("Pediatric", "Geriatric", "Neither pediatric nor geriatric")
# Channel — entity 36 five buckets; e-Clinic is not split until MEA-7 (GAP-5).
CHANNEL_BUCKETS: tuple[tuple[str, str], ...] = (
    ("At-Home", "live"),
    ("ServiceHub", "live"),
    ("e-Clinic", "needs_live_wire"),
    ("Camp", "live"),
    ("Partner", "live"),
)
CHANNEL_NOT_SPLIT_LABEL = "channel not yet split"

_TENURE_BAND_SQL = (
    "CASE WHEN f.tenure_months IS NULL THEN 'tenure unknown' "
    "WHEN f.tenure_months < 3 THEN '0 to 3 months' "
    "WHEN f.tenure_months < 6 THEN '3 to 6 months' "
    "WHEN f.tenure_months < 12 THEN '6 to 12 months' "
    "WHEN f.tenure_months < 24 THEN '1 to 2 years' "
    "ELSE 'over 2 years' END"
)

_BUCKET_SQL: dict[str, str] = {
    "iso_week": "date_trunc('week', f.e_date)::date",
    "calendar_month": "date_trunc('month', f.e_date)::date",
    # 21st→20th: shift back 20 days, truncate to month, land on the 21st.
    "incentive": "(date_trunc('month', f.e_date - INTERVAL '20 days')::date + 20)",
}

_DIM_SQL: dict[str, str] = {
    "total": "NULL::text",
    "city": "f.city",
    "channel": "f.channel",
    "tenure_cohort": _TENURE_BAND_SQL,
    "age_segment": "s.seg",
    "city_tenure": f"f.city || ' × ' || {_TENURE_BAND_SQL}",
}

# mig 212: is_paediatric / is_geriatric are GENERATED from the patient-age range —
# the locked ANY-patient rule. Never re-derive from patient_age or age_bucket.
_AGE_SEG_LATERAL = (
    " CROSS JOIN LATERAL unnest(ARRAY["
    "CASE WHEN f.is_paediatric THEN 'Pediatric' END, "
    "CASE WHEN f.is_geriatric THEN 'Geriatric' END, "
    "CASE WHEN f.is_paediatric IS FALSE AND f.is_geriatric IS FALSE THEN 'Neither pediatric nor geriatric' END"
    "]) AS s(seg)"
)


# --------------------------------------------------------------------------- #
# Pure period helpers (unit-tested without a DB)                                #
# --------------------------------------------------------------------------- #


def incentive_period_bounds(day: date) -> tuple[date, date]:
    """The 21st→20th period containing ``day``: (start on a 21st, end on a 20th)."""
    shifted = day - timedelta(days=20)
    start = date(shifted.year, shifted.month, 21)
    next_start = date(shifted.year + (shifted.month == 12), 1 if shifted.month == 12 else shifted.month + 1, 21)
    return start, next_start - timedelta(days=1)


def snap_since(day: date, period_type: str) -> date:
    if period_type == "iso_week":
        return day - timedelta(days=day.weekday())
    if period_type == "calendar_month":
        return date(day.year, day.month, 1)
    return incentive_period_bounds(day)[0]


def snap_until(day: date, period_type: str) -> date:
    if period_type == "iso_week":
        return day + timedelta(days=6 - day.weekday())
    if period_type == "calendar_month":
        nxt = date(day.year + (day.month == 12), 1 if day.month == 12 else day.month + 1, 1)
        return nxt - timedelta(days=1)
    return incentive_period_bounds(day)[1]


def period_end(start: date, period_type: str) -> date:
    return snap_until(start, period_type)


def period_key(start: date, period_type: str) -> str:
    if period_type == "iso_week":
        iso = start.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    if period_type == "calendar_month":
        return start.strftime("%Y-%m")
    return start.isoformat()


def _dm(d: date) -> str:
    return f"{d.day} {d.strftime('%b')}"


def period_label(start: date, end: date, period_type: str, provisional: bool) -> str:
    tag = ", provisional" if provisional else ""
    if period_type == "iso_week":
        return f"ISO week {start.isocalendar()[1]} ({_dm(start)}–{_dm(end)}{tag})"
    if period_type == "calendar_month":
        return f"{start.strftime('%B %Y')} ({_dm(start)}–{_dm(end)}{tag})"
    return f"Incentive period ({_dm(start)}–{_dm(end)}{tag})"


def build_series_sql(period_type: str, dimension: str, scope_kind: str, value_filter: bool) -> str:
    """The one aggregate query family (lld §4). Params: $1 since, $2 until, then
    $3 = city_code | hub_ids (non-national), then the dimension value if filtered."""
    where = ["f.task_status = 3", "f.e_date >= $1", "f.e_date <= $2"]
    n = 3
    if scope_kind == "city":
        where.append(f"f.city = ${n}")
        n += 1
    elif scope_kind == "hubs":
        where.append(f"f.hub_id = ANY(${n}::bigint[])")
        n += 1
    lateral = _AGE_SEG_LATERAL if dimension == "age_segment" else ""
    dim_filter = f"WHERE dim_value = ${n}" if value_filter else ""
    return f"""
WITH dimmed AS (
  SELECT
    {_BUCKET_SQL[period_type]} AS period_start,
    {_DIM_SQL[dimension]} AS dim_value,
    f.specialist_id, f.denominator_specialist_id, f.state_code,
    f.is_painful, f.is_mpp, f.is_hematoma, f.hematoma_wire_state,
    f.nps, f.nps_lte3, f.is_paediatric, f.is_geriatric
  FROM specialist_wbr.order_fact f{lateral}
  WHERE {' AND '.join(where)}
)
SELECT
  period_start,
  dim_value,
  COUNT(*) FILTER (WHERE specialist_id = denominator_specialist_id)                        AS orders_completed,
  COUNT(*) FILTER (WHERE is_painful)                                               AS vpp_abs,
  COUNT(*) FILTER (WHERE is_mpp)                                                   AS mpp_abs,
  {covered_num_expr("", completed="TRUE")} AS hematoma_abs,
  {covered_den_expr("", completed="TRUE")} AS hematoma_den,
  COUNT(*) FILTER (WHERE nps IS NOT NULL)                                          AS nps_surveys,
  SUM(nps)                                                                         AS nps_sum,
  COUNT(*) FILTER (WHERE nps_lte3)                                                 AS nps_detractors,
  COUNT(*) FILTER (WHERE is_painful OR nps_lte3 OR is_mpp)                         AS painful_prick_events,
  COUNT(*) FILTER (WHERE is_painful AND is_paediatric)                             AS paed_vpp_abs,
  COUNT(*) FILTER (WHERE specialist_id = denominator_specialist_id AND is_paediatric)      AS paed_orders,
  COUNT(*) FILTER (WHERE is_painful AND is_geriatric)                              AS ger_vpp_abs,
  COUNT(*) FILTER (WHERE specialist_id = denominator_specialist_id AND is_geriatric)       AS ger_orders,
  COALESCE(bool_or(state_code = 3040), FALSE)                                      AS degraded
FROM dimmed
{dim_filter}
GROUP BY 1, 2
ORDER BY 1 DESC, 2
"""


# --------------------------------------------------------------------------- #
# Substrate gates                                                                #
# --------------------------------------------------------------------------- #


async def _require_fact_table(conn: Any) -> None:
    try:
        exists = await conn.fetchval("SELECT to_regclass('specialist_wbr.order_fact') IS NOT NULL")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=FACT_TABLE_MISSING_DETAIL) from exc
    if not exists:
        raise HTTPException(status_code=503, detail=FACT_TABLE_MISSING_DETAIL)


async def _latest_run(conn: Any) -> dict[str, Any]:
    """as_of + test_excluded + wire_state from the latest succeeded build_run (31)."""
    try:
        row = await conn.fetchrow(
            """
            SELECT run_id, ended_at, reconciliation_result
              FROM specialist_wbr.build_run
             WHERE status = 'succeeded' AND ended_at IS NOT NULL
             ORDER BY ended_at DESC
             LIMIT 1
            """
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=BUILD_RUN_MISSING_DETAIL) from exc
    if row is None:
        raise HTTPException(status_code=503, detail=BUILD_RUN_MISSING_DETAIL)
    rr = row["reconciliation_result"]
    if isinstance(rr, str):
        rr = json.loads(rr)
    rr = rr or {}
    te = rr.get("test_excluded") or {}
    ws = rr.get("wire_state") or {}
    ended: datetime = row["ended_at"]
    if ended.tzinfo is None:
        ended = ended.replace(tzinfo=timezone.utc)
    return {
        "run_id": row["run_id"],
        "as_of": ended.astimezone(timezone.utc),
        "test_excluded": {"specialist": te.get("specialist"), "hubs": te.get("hubs")},
        "test_rule": rr.get("test_rule"),
        "denominator_basis": rr.get("denominator_basis"),
        "wire_state": {
            "hematoma": ws.get("hematoma", "needs_live_wire"),
            "difficult_vein": ws.get("difficult_vein", "needs_live_wire"),
            "reschedule_reason": ws.get("reschedule_reason", "needs_live_wire"),
        },
    }


async def _resolve_scope(conn: Any, ctx: AccessContext, scope: str) -> dict[str, Any]:
    """Shell vocabulary: national · city (caller's city) · hubs (caller's HMO hubs).

    Resolution mirrors people_api/routes_shell.py — hubs from hub_org.hub.hmo_specialist_id,
    city from those hubs. A narrow scope the hierarchy cannot resolve is 403, never a
    silent widen. (require_scope() is not applied: every rbac.user_role.scope is `{}`
    today and the route floor is rank 0 — lld §6.1; noted in the build report.)
    """
    if scope == "national":
        return {"kind": "national"}
    try:
        emp = await conn.fetchrow(
            "SELECT specialist_id FROM people.employee WHERE company_email = lower($1) LIMIT 1",
            ctx.email,
        )
        hubs = []
        if emp and emp["specialist_id"] is not None:
            hubs = await conn.fetch(
                "SELECT hub_id, city_code AS city FROM hub_org.hub WHERE hmo_specialist_id = $1 AND is_active",
                emp["specialist_id"],
            )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"scope resolution unavailable: {str(exc)[:120]}") from exc
    if not hubs:
        raise HTTPException(status_code=403, detail=f"Scope not granted: requested {scope}.")
    hub_ids = [int(h["hub_id"]) for h in hubs]
    city_code = hubs[0]["city"]
    if scope == "city":
        return {"kind": "city", "city_code": city_code}
    return {"kind": "hubs", "city_code": city_code, "hub_ids": hub_ids}


def _window(since: date | None, until: date | None, period_type: str, today: date) -> dict[str, Any]:
    raw_since = since or FLOOR_DATE
    raw_until = until or today
    snapped_since = snap_since(raw_since, period_type)
    clamped = snapped_since < FLOOR_DATE
    # The bucket containing 1 Jan 2026 (ISO W1 starts 29 Dec 2025; the incentive period
    # starts 21 Dec 2025) still begins before the R5 floor; the query floors at
    # e_date >= 2026-01-01, so that bucket is PARTIAL (2930), never dropped or silent.
    snapped_until = snap_until(raw_until, period_type)
    if snapped_until < FLOOR_DATE:
        raise HTTPException(status_code=422, detail="until: window must end on or after 2026-01-01 (R5 floor)")
    if snapped_until < snapped_since:
        raise HTTPException(status_code=422, detail="since: must be on or before until")
    return {
        "grain": period_type,
        "since": max(snapped_since, FLOOR_DATE),
        "until": snapped_until,
        "clamped_to_floor": clamped,
    }


def _rate(num: int | None, den: int | None) -> float | None:
    if num is None or not den or den < REM5_FLOOR_ORDERS:
        return None
    return round(num / den * 1000, 1)


def _cells(r: dict[str, Any], period_type: str, hematoma_wire: str) -> list[dict[str, Any]]:
    orders = int(r["orders_completed"] or 0)
    surveys = int(r["nps_surveys"] or 0)
    # Derived through the shared resolver (src/lib/wbr_metrics/wire.py), the same one
    # the heat map, the record and the scorecard use — this screen used to divide a
    # wire-covered numerator by EVERY completed order, undercounting at partial
    # coverage. `hematoma_wire` (build-run meta) stays as an outer kill switch.
    hem = resolve_hematoma(
        total_den=orders,
        covered_den=int(r.get("hematoma_den") or 0),
        covered_num=int(r["hematoma_abs"] or 0),
        floor=REM5_FLOOR_ORDERS,
    )
    hematoma_live = not hem.needs_live_wire and hematoma_wire == "live"
    hem_abs = hem.numerator if hematoma_live else None
    hem_den = hem.denominator if hematoma_live else None
    nps_sum = r.get("nps_sum")
    values: dict[str, tuple[float | int | None, int | None, int | None, str]] = {
        "vpp-per-1000": (_rate(int(r["vpp_abs"] or 0), orders), int(r["vpp_abs"] or 0), orders, "live"),
        "vpp-absolute": (int(r["vpp_abs"] or 0), int(r["vpp_abs"] or 0), None, "live"),
        "mpp-per-1000": (_rate(int(r["mpp_abs"] or 0), orders), int(r["mpp_abs"] or 0), orders, "live"),
        "mpp-absolute": (int(r["mpp_abs"] or 0), int(r["mpp_abs"] or 0), None, "live"),
        "hematoma-per-1000": (
            hem.rate_per_1000 if hematoma_live else None,
            hem_abs,
            hem_den,
            "live" if hematoma_live else "needs_live_wire",
        ),
        "hematoma-absolute": (hem_abs, hem_abs, None, "live" if hematoma_live else "needs_live_wire"),
        "orders-completed": (orders, orders, None, "live"),
        "specialist-nps": (
            round(float(nps_sum) / surveys, 2) if surveys and nps_sum is not None else None,
            surveys,
            None,
            "live",
        ),
        "nps-detractors": (int(r["nps_detractors"] or 0), int(r["nps_detractors"] or 0), None, "live"),
        "nps-surveys": (surveys, surveys, None, "live"),
        "nps-response-rate": (round(100.0 * surveys / orders, 1) if orders else None, surveys, orders, "live"),
        "painful-prick-events": (
            int(r["painful_prick_events"] or 0),
            int(r["painful_prick_events"] or 0),
            None,
            "live",
        ),
        "vpp-per-1000-paediatric": (
            _rate(int(r["paed_vpp_abs"] or 0), int(r["paed_orders"] or 0)),
            int(r["paed_vpp_abs"] or 0),
            int(r["paed_orders"] or 0),
            "live",
        ),
        "vpp-per-1000-geriatric": (
            _rate(int(r["ger_vpp_abs"] or 0), int(r["ger_orders"] or 0)),
            int(r["ger_vpp_abs"] or 0),
            int(r["ger_orders"] or 0),
            "live",
        ),
        # Family E: numerator is VOC-verified painful; the fact table carries no verified
        # flag yet → null + needs_live_wire, NEVER survey vpp-per-1000 as a fallback.
        INCENTIVE_METRIC_ID: (None, None, orders, "needs_live_wire"),
    }
    order = list(R19_ORDER)
    if period_type == "incentive":
        order[0] = INCENTIVE_METRIC_ID
    out = []
    for mid in order:
        value, num, den, wire = values[mid]
        out.append(
            {
                "metric_id": mid,
                "value": value,
                "numerator": num,
                "denominator": den,
                "n_too_low": (
                    mid in RATE_METRICS
                    and wire == "live"
                    and value is None
                    and den is not None
                    and den < REM5_FLOOR_ORDERS
                ),
                "wire_state": wire,
            }
        )
    return out


def _period_rows(
    rows: list[Any], period_type: str, as_of: datetime, hematoma_wire: str
) -> tuple[list[dict[str, Any]], list[str] | None]:
    grouped: dict[date, list[dict[str, Any]]] = {}
    dim_values: list[str] = []
    for raw in rows:
        r = dict(raw)
        start: date = r["period_start"]
        grouped.setdefault(start, []).append(r)
        if r["dim_value"] is not None and r["dim_value"] not in dim_values:
            dim_values.append(r["dim_value"])
    as_of_day = as_of.date()
    periods = []
    for idx, start in enumerate(sorted(grouped, reverse=True)):
        end = period_end(start, period_type)
        provisional = idx == 0 or end >= as_of_day - timedelta(days=PROVISIONAL_WINDOW_DAYS)
        partial = start < FLOOR_DATE
        degraded = any(bool(r["degraded"]) for r in grouped[start])
        state_code, alias = (
            (3040, "Suspended")
            if degraded
            else ((2930, "Partial") if partial else ((3010, "Provisional") if provisional else (3020, "Active")))
        )
        periods.append(
            {
                "period_key": period_key(start, period_type),
                "period_label": period_label(start, end, period_type, provisional),
                "period_start": start.isoformat(),
                "period_end": end.isoformat(),
                "state_code": state_code,
                "state_alias": alias,
                "provisional": provisional,
                "partial": partial,
                "degraded": degraded,
                "rows": [
                    {"dim_value": r["dim_value"], "cells": _cells(r, period_type, hematoma_wire)}
                    for r in sorted(grouped[start], key=lambda x: (x["dim_value"] is None, str(x["dim_value"])))
                ],
            }
        )
    return periods, (sorted(dim_values) if dim_values else None)


def _slots(
    scope: dict[str, Any], period_type: str, latest: dict[str, Any] | None, run: dict[str, Any]
) -> dict[str, Any]:
    kind = scope["kind"]
    scope_label = (
        "National" if kind == "national" else ("your hubs" if kind == "hubs" else str(scope.get("city_code") or "—"))
    )
    period_type_label = {"iso_week": "ISO week", "calendar_month": "calendar month", "incentive": "incentive period"}[
        period_type
    ]
    cell: dict[str, dict[str, Any]] = {}
    # Slots are the TOTAL row's figures only (R43). A dimensioned series has no total row,
    # so its slots carry the period but every figure is null — the screen reads the
    # total series (or /summary) for the sentence, never the first dimension row.
    if latest is not None:
        total_row = next((r for r in latest["rows"] if r["dim_value"] is None), None)
        if total_row is not None:
            cell = {c["metric_id"]: c for c in total_row["cells"]}

    def v(mid: str) -> Any:
        c = cell.get(mid)
        return None if c is None else c["value"]

    start = date.fromisoformat(latest["period_start"]) if latest else None
    return {
        "scope_label": scope_label,
        "period_type_label": period_type_label,
        "period_number": start.isocalendar()[1] if (start and period_type == "iso_week") else None,
        "period_start": latest["period_start"] if latest else None,
        "period_end": latest["period_end"] if latest else None,
        "is_provisional": bool(latest["provisional"]) if latest else False,
        # Family E: the sentence's "VPP/1000" slot is SURVEY VPP only. On the incentive
        # view that id is absent from the cells, so the slot is honestly null (em dash) —
        # the verified-complaints figure never renders under the unqualified label.
        "vpp_per_1000": v("vpp-per-1000"),
        "mpp_per_1000": v("mpp-per-1000"),
        "hematoma_per_1000": v("hematoma-per-1000"),
        "orders_completed": v("orders-completed"),
        "nps_surveys": v("nps-surveys"),
        "nps_response_rate": v("nps-response-rate"),
        "specialist_nps": v("specialist-nps"),
        "nps_detractors": v("nps-detractors"),
        "vpp_per_1000_pediatric": v("vpp-per-1000-paediatric"),
        "vpp_per_1000_geriatric": v("vpp-per-1000-geriatric"),
        "test_excluded_specialists": run["test_excluded"]["specialist"],
        "test_excluded_hubs": run["test_excluded"]["hubs"],
    }


async def _report_base(
    conn: Any,
    ctx: AccessContext,
    *,
    scope: str,
    period_type: str,
    dimension: str,
    dimension_value: str | None,
    since: date | None,
    until: date | None,
) -> dict[str, Any]:
    """Shared by /series, /summary and /export.csv — one SQL, three consumers."""
    await _require_fact_table(conn)
    run = await _latest_run(conn)
    scope_obj = await _resolve_scope(conn, ctx, scope)
    window = _window(since, until, period_type, run["as_of"].date())
    sql = build_series_sql(period_type, dimension, scope_obj["kind"], dimension_value is not None)
    params: list[Any] = [window["since"], window["until"]]
    if scope_obj["kind"] == "city":
        params.append(scope_obj["city_code"])
    elif scope_obj["kind"] == "hubs":
        params.append(scope_obj["hub_ids"])
    if dimension_value is not None:
        params.append(dimension_value)
    try:
        rows = await conn.fetch(sql, *params)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).lower()
        if "does not exist" in msg or "permission denied" in msg:
            raise HTTPException(status_code=503, detail=FACT_TABLE_MISSING_DETAIL) from exc
        raise
    periods, dim_values = _period_rows(list(rows), period_type, run["as_of"], run["wire_state"]["hematoma"])
    latest = periods[0] if periods else None
    as_of_iso = run["as_of"].isoformat().replace("+00:00", "Z")
    return {
        "as_of": as_of_iso,
        "data_as_of": as_of_iso,
        "provisional": bool(latest and latest["provisional"]),
        "scope": scope_obj,
        "test_excluded": run["test_excluded"],
        "test_rule": run["test_rule"],
        "denominator_basis": run["denominator_basis"],
        "wire_state": run["wire_state"],
        "period": {
            "grain": window["grain"],
            "since": window["since"].isoformat(),
            "until": window["until"].isoformat(),
            "clamped_to_floor": window["clamped_to_floor"],
        },
        "period_type": period_type,
        "dimension": dimension,
        "dimension_value": dimension_value,
        "dimension_values": dim_values if dimension != "total" else None,
        "metric_order": [c["metric_id"] for c in periods[0]["rows"][0]["cells"]]
        if periods and periods[0]["rows"]
        else list(R19_ORDER),
        "periods": periods,
        "sentence_slots": _slots(scope_obj, period_type, latest, run),
        "rem5_floor_orders": REM5_FLOOR_ORDERS,
        # drill tokens are V2-RAW C3's (frontend/src/lib/drill.ts) — absent in this tree
        "blocked_on": ["frontend/src/lib/drill.ts (V2-RAW C3 drill token)"],
    }


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


@router.get("/series", summary="V2-REPORT period series (one aggregate family over specialist_wbr.order_fact)")
async def series(
    scope: ScopeKind = Query(default="national"),
    period_type: PeriodType = Query(default="iso_week"),
    dimension: Dimension = Query(default="total"),
    dimension_value: str | None = Query(default=None, max_length=80),
    since: date | None = Query(default=None),
    until: date | None = Query(default=None),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    return await _report_base(
        conn,
        ctx,
        scope=scope,
        period_type=period_type,
        dimension=dimension,
        dimension_value=dimension_value,
        since=since,
        until=until,
    )


@router.get("/values", summary="V2-REPORT dimension values (the Value dropdown)")
async def values(
    scope: ScopeKind = Query(default="national"),
    period_type: PeriodType = Query(default="iso_week"),
    dimension: Dimension = Query(default="total"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = period_type
    await _require_fact_table(conn)
    run = await _latest_run(conn)
    scope_obj = await _resolve_scope(conn, ctx, scope)

    async def _cities() -> list[str]:
        where = "WHERE city IS NOT NULL"
        params: list[Any] = []
        if scope_obj["kind"] == "city":
            where += " AND city = $1"
            params.append(scope_obj["city_code"])
        elif scope_obj["kind"] == "hubs":
            where += " AND hub_id = ANY($1::bigint[])"
            params.append(scope_obj["hub_ids"])
        rows = await conn.fetch(f"SELECT DISTINCT city FROM specialist_wbr.order_fact {where} ORDER BY city", *params)
        return [r["city"] for r in rows]

    vals: list[dict[str, Any]] = []
    if dimension == "city":
        vals = [{"value": c, "label": c, "wire_state": "live"} for c in await _cities()]
    elif dimension == "channel":
        vals = [
            {"value": c, "label": c if w == "live" else CHANNEL_NOT_SPLIT_LABEL, "wire_state": w, "channel": c}
            for c, w in CHANNEL_BUCKETS
        ]
    elif dimension == "tenure_cohort":
        vals = [{"value": t, "label": t, "wire_state": "live"} for t in TENURE_BANDS]
    elif dimension == "age_segment":
        vals = [{"value": a, "label": a, "wire_state": "live"} for a in AGE_SEGMENTS]
    elif dimension == "city_tenure":
        vals = [
            {"value": f"{c} × {t}", "label": f"{c} × {t}", "wire_state": "live"}
            for c in await _cities()
            for t in TENURE_BANDS
        ]
    return {
        "as_of": run["as_of"].isoformat().replace("+00:00", "Z"),
        "scope": scope_obj,
        "test_excluded": run["test_excluded"],
        "dimension": dimension,
        "values": vals,
    }


@router.get("/summary", summary="V2-REPORT first-sentence slots (R43) — values only, never prose")
async def summary(
    scope: ScopeKind = Query(default="national"),
    period_type: PeriodType = Query(default="iso_week"),
    since: date | None = Query(default=None),
    until: date | None = Query(default=None),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    base = await _report_base(
        conn,
        ctx,
        scope=scope,
        period_type=period_type,
        dimension="total",
        dimension_value=None,
        since=since,
        until=until,
    )
    return {
        "as_of": base["as_of"],
        "data_as_of": base["data_as_of"],
        "provisional": base["provisional"],
        "scope": base["scope"],
        "test_excluded": base["test_excluded"],
        "test_rule": base["test_rule"],
        "period": base["period"],
        "slots": base["sentence_slots"],
    }


@router.get("/dv-reschedules", summary="DV reschedules received — entity 25 feed (GAP-3)")
async def dv_reschedules() -> None:
    # Designed dashed state on the screen, never zeros (C7a).
    raise HTTPException(status_code=503, detail=DV_FEED_MISSING_DETAIL)


def _csv_document(base: dict[str, Any]) -> tuple[str, int]:
    out = io.StringIO()
    te = base["test_excluded"]
    out.write(
        f"# scope={base['scope']['kind']} period_type={base['period_type']} dimension={base['dimension']} "
        f"as_of={base['as_of']} test_excluded={te['specialist'] if te['specialist'] is not None else '—'}e/"
        f"{te['hubs'] if te['hubs'] is not None else '—'}h since={base['period']['since']} until={base['period']['until']}\n"
    )
    writer = csv.writer(out, quoting=csv.QUOTE_MINIMAL)
    order = base["metric_order"]
    header = ["period_label", "period_start", "period_end", "state", "dim_value"]
    for mid in order:
        header.append(mid)
        if mid in RATE_METRICS:
            header += [f"{mid}__numerator", f"{mid}__denominator"]
    writer.writerow(header)
    n = 0
    for p in base["periods"]:
        for r in p["rows"]:
            row: list[Any] = [
                p["period_label"],
                p["period_start"],
                p["period_end"],
                p["state_alias"],
                r["dim_value"] if r["dim_value"] is not None else "",
            ]
            for c in r["cells"]:
                if c["wire_state"] != "live":
                    row.append("not wired")
                elif c["value"] is None:
                    row.append("n too low" if c["n_too_low"] else "")
                else:
                    row.append(c["value"])
                if c["metric_id"] in RATE_METRICS:
                    row += [
                        c["numerator"] if c["numerator"] is not None else "",
                        c["denominator"] if c["denominator"] is not None else "",
                    ]
            writer.writerow(row)
            n += 1
    return out.getvalue(), n


@router.get("/export.csv", summary="V2-REPORT CSV twin of /series (server-side, GOV-1 access log)")
async def export_csv(
    scope: ScopeKind = Query(default="national"),
    period_type: PeriodType = Query(default="iso_week"),
    dimension: Dimension = Query(default="total"),
    dimension_value: str | None = Query(default=None, max_length=80),
    since: date | None = Query(default=None),
    until: date | None = Query(default=None),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    base = await _report_base(
        conn,
        ctx,
        scope=scope,
        period_type=period_type,
        dimension=dimension,
        dimension_value=dimension_value,
        since=since,
        until=until,
    )
    csv_text, n = _csv_document(base)
    # GOV-1: the access-log row IS the audit — inserted before the first byte; a failed
    # insert fails the export (never swallowed). Columns per src/shared/auth_gate.log_access.
    await conn.execute(
        """
        INSERT INTO rbac.access_log
            (email, resolved_tier, service, endpoint, method, status_code, pii_revealed, notes)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
        ctx.email,
        ctx.tier,
        "specialist-360-api",
        "report-export-csv",
        "GET",
        200,
        False,
        f"scope={scope}; period_type={period_type}; dimension={dimension}; rows={n}",
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"report-{scope}-{period_type}-{dimension}-{stamp}.csv"
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(n),
            "Cache-Control": "no-store",
        },
    )


__all__ = [
    "router",
    "R19_ORDER",
    "INCENTIVE_METRIC_ID",
    "RATE_METRICS",
    "FACT_TABLE_MISSING_DETAIL",
    "BUILD_RUN_MISSING_DETAIL",
    "incentive_period_bounds",
    "snap_since",
    "snap_until",
    "period_key",
    "period_label",
    "build_series_sql",
]
