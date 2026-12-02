"""
Exit evidence — V2-EXIT (spec 217), the restricted mode of the FieldSpecialist record.

Prefix /v1/specialist/{specialist_id}/exit-evidence. Pack: specs/217-specialist-360-v2/pack/V2-EXIT/.

Gate, in order, on EVERY route:
  1. R49 deploy gate (LOCKED, decisions-G9-R6-R49-LOCKED.md §R49): unless the env
     EXIT_EVIDENCE_HR_SIGNED_OFF is exactly "1", every route answers 423 Locked with
     the gate's own sentence. Runs as a router-level dependency, BEFORE any header is
     read or any connection is taken, so nothing about the record leaks while HR has
     not signed off.
  2. Transport floor: the shared require_tier("voc_agent") from src/shared/auth_gate.
  3. City head or above, deny default: tier level >= city_head (G-9 ladder) OR the
     caller's people.employee designation is DES_379 / DES_632 / DES_837 (prd R38)
     OR the caller is on the EXIT_TRAINING_DIRECTOR_EMAILS env list.

Writes on this surface (verification §4): rbac.access_log (open + CSV, always with
purpose + subject_specialist_id), specialist_wbr.export_log (CSV), specialist_wbr.outcome_event
(append-only, E5: supersede, never update in place). Nothing else is written.

Reads: specialist_wbr.order_fact (mig 201/212), specialist_wbr.intervention (mig 200, read-only),
specialist_wbr.build_run (as-of), specialist_wbr.outcome_event (mig 204).

Every rate carries its n. Below a floor the rate is null and the client says "n too
low"; an unwired feed is NEEDS_LIVE_WIRE, never a number.
"""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.lib.wbr_metrics.timebase import ist_today
from src.services.specialist_360_api.auth import extract_accessor_email
from src.services.specialist_360_api.deps import get_db
from src.shared.auth_gate import TIER_ORDER, VOC_TIERS, AccessContext, require_tier
from src.shared.logging_setup import get_logger

logger = get_logger("specialist-360-api.exit_evidence")

# --------------------------------------------------------------------------- #
# Locked constants                                                              #
# --------------------------------------------------------------------------- #

R49_ENV = "EXIT_EVIDENCE_HR_SIGNED_OFF"
R49_DETAIL = (
    "Ships last. Deployed only after HR signs off the staffing-review outcome "
    "vocabulary, the employee-response evidence policy, and the access-log reviewer "
    "and cadence."
)
TRAINING_DIRECTOR_ENV = "EXIT_TRAINING_DIRECTOR_EMAILS"
CITY_HEAD_DESIGNATIONS: tuple[str, ...] = ("DES_379", "DES_632", "DES_837")

PURPOSE_CLOSED: tuple[str, ...] = ("capacity review", "grievance", "audit")
OUTCOMES: tuple[str, ...] = ("retained", "reassigned", "review_closed")  # R-13, LOCKED
REASSIGN_SEGMENTS: tuple[str, ...] = ("pediatric", "geriatric", "difficult_vein")
PEER_SEGMENTS: tuple[str, ...] = ("pediatric", "geriatric", "difficult_vein", "normal")

# Floors (METRIC-REGISTRY low-n-floor:859, R46, JOBS D.2)
LOW_N_FLOOR = 100
DV_VPP_FLOOR = 20
DV_RESCHEDULE_FLOOR = 5
DECISION_WEEKS = 8
WINDOW_DAYS = 30  # rolling window for rates, exposure, peers, raw rows and CSV
BEFORE_AFTER_DAYS = 30  # each side of an intervention
TREND_WINDOWS: dict[str, int] = {"8w": 56, "6m": 182}
DV_CAVEAT = "avoidance risk, not proof; ≥5 DV events before review"
EXPORT_ROW_CAP = 20_000

SERVICE_NAME = "specialist-360-api"
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"

# State codes (E1a). Band 39 = outcome_event, band 23 = intervention.
OUTCOME_ACTIVE = 3920
OUTCOME_INACTIVE = 3930
OUTCOME_SUPERSEDED = 3960
INTERVENTION_ACTIVE = 2320

SERIES_IDS: tuple[str, ...] = (
    "vpp_per_1000_normal",
    "vpp_per_1000_pediatric",
    "vpp_per_1000_geriatric",
    "dv_vpp_per_1000",
)


# --------------------------------------------------------------------------- #
# Gate                                                                          #
# --------------------------------------------------------------------------- #


def r49_gate() -> None:
    """R49 deploy gate. 423 on every route until HR signs off (env exactly '1')."""
    if os.environ.get(R49_ENV, "").strip() != "1":
        raise HTTPException(status_code=423, detail=R49_DETAIL)


router = APIRouter(tags=["exit-evidence"], dependencies=[Depends(r49_gate)])


def _tier_sql() -> str:
    cases = " ".join(f"WHEN '{t}' THEN {TIER_ORDER[t]}" for t in VOC_TIERS)
    return f"""
        SELECT tier
          FROM rbac.user_role
         WHERE email = $1
           AND active = TRUE
           AND (expires_at IS NULL OR expires_at > NOW())
           AND tier = ANY($2::text[])
         ORDER BY CASE tier {cases} ELSE 0 END DESC, granted_at DESC
         LIMIT 1
    """


async def _resolve_tier(conn: Any, email: str) -> str:
    row = await conn.fetchrow(_tier_sql(), email, list(VOC_TIERS))
    return row["tier"] if row else "org_viewer"


def _training_director_emails() -> list[str]:
    raw = os.environ.get(TRAINING_DIRECTOR_ENV, "")
    return [e.strip().lower() for e in raw.split(",") if e.strip()]


async def _city_head_or_above(conn: Any, ctx: AccessContext) -> bool:
    """Deny default. Tier ladder first (G-9 LOCKED), then position, then env list."""
    if TIER_ORDER.get(ctx.tier, 0) >= TIER_ORDER["city_head"]:
        return True
    try:
        row = await conn.fetchrow(
            """
            SELECT 1
              FROM people.employee e
             WHERE lower(e.company_email) = $1
               AND (e.designation_code = ANY($2::text[])
                    OR lower(e.company_email) = ANY($3::text[]))
             LIMIT 1
            """,
            ctx.email,
            list(CITY_HEAD_DESIGNATIONS),
            _training_director_emails(),
        )
    except Exception as exc:  # permission denied / relation absent → deny, loudly
        logger.warning("exit_evidence_resolver_unavailable email=%s err=%s", ctx.email, exc)
        return False
    return row is not None


async def require_exit_access(
    request: Request,
    accessor: str = Depends(extract_accessor_email),
    conn: Any = Depends(get_db),
) -> AccessContext:
    """Transport floor + city-head-or-above resolver. 401 / 403, never open."""
    email = (accessor or "").strip().lower()
    if not email:
        raise HTTPException(status_code=401, detail="X-Auth-Email missing.")
    ctx = AccessContext(email=email, tier=await _resolve_tier(conn, email))
    request.state.access_context = ctx
    require_tier("voc_agent")(request)
    if not await _city_head_or_above(conn, ctx):
        raise HTTPException(
            status_code=403,
            detail="Exit evidence is available to city heads and above.",
        )
    return ctx


# --------------------------------------------------------------------------- #
# Access log (entity 35) — written BEFORE content returns                        #
# --------------------------------------------------------------------------- #


async def _log_access(
    conn: Any,
    *,
    ctx: AccessContext,
    endpoint: str,
    method: str,
    purpose: str,
    subject_specialist_id: int,
) -> int:
    """asyncpg twin of src.shared.auth_gate.log_access with the mig 202 columns."""
    return await conn.fetchval(
        """
        INSERT INTO rbac.access_log
            (email, resolved_tier, service, endpoint, method,
             status_code, pii_revealed, notes, purpose, subject_specialist_id)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        RETURNING access_id
        """,
        ctx.email,
        ctx.tier,
        SERVICE_NAME,
        endpoint,
        method,
        200,
        False,
        None,
        purpose,
        subject_specialist_id,
    )


async def _require_open(conn: Any, ctx: AccessContext, specialist_id: int, access_id: Optional[int]) -> int:
    """The access_id must be an open of THIS record by THIS caller (SCENARIO-MATRIX:548)."""
    if access_id is None:
        raise HTTPException(status_code=422, detail="access_id is required — open the record first.")
    row = await conn.fetchrow(
        """
        SELECT access_id
          FROM rbac.access_log
         WHERE access_id = $1
           AND lower(email) = $2
           AND subject_specialist_id = $3
           AND purpose IS NOT NULL
        """,
        access_id,
        ctx.email,
        specialist_id,
    )
    if row is None:
        raise HTTPException(
            status_code=422,
            detail="access_id does not belong to an open of this record by you.",
        )
    return int(access_id)


def _validate_purpose(purpose: Optional[str]) -> str:
    if purpose not in PURPOSE_CLOSED:
        raise HTTPException(
            status_code=422,
            detail="purpose must be one of capacity review|grievance|audit",
        )
    return purpose


# --------------------------------------------------------------------------- #
# Pure helpers (one definition, server-side)                                     #
# --------------------------------------------------------------------------- #


def rate_per_1000(numerator: int, n: int, floor: int) -> Optional[float]:
    """Registry rate per 1,000 completed orders; None below the floor (never 0)."""
    if n < floor or n <= 0:
        return None
    return round(numerator * 1000.0 / n, 1)


def classify_intervention(
    before_rate: Optional[float],
    before_n: int,
    after_rate: Optional[float],
    after_n: int,
) -> str:
    """intervention-verdict-individual: not_enough_data below the volume floor."""
    if before_rate is None or after_rate is None or before_n < LOW_N_FLOOR or after_n < LOW_N_FLOOR:
        return "not_enough_data"
    if after_rate < before_rate:
        return "improved"
    if after_rate > before_rate:
        return "worsened"
    return "unchanged"


def tried_state(intervention_count: int, completed_orders_since: Optional[int], weeks_since: Optional[float]) -> str:
    if intervention_count == 0:
        return "not_tried"
    if (completed_orders_since or 0) < LOW_N_FLOOR or (weeks_since or 0.0) < DECISION_WEEKS:
        return "too_early"
    return "supported"


def _iso(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v)


def _fact_guard(exc: Exception) -> HTTPException:
    msg = str(exc).lower()
    if "does not exist" in msg or "permission denied" in msg:
        return HTTPException(status_code=503, detail=FACT_ABSENT_DETAIL)
    raise exc


# --------------------------------------------------------------------------- #
# Reads                                                                         #
# --------------------------------------------------------------------------- #


def _since(days: int) -> date:
    return ist_today() - timedelta(days=days)


async def _as_of(conn: Any) -> dict[str, Any]:
    try:
        row = await conn.fetchrow(
            """
            SELECT ended_at, reconciliation_result
              FROM specialist_wbr.build_run
             WHERE status = 'succeeded'
             ORDER BY ended_at DESC NULLS LAST
             LIMIT 1
            """
        )
    except Exception as exc:
        logger.warning("exit_evidence_as_of_unavailable err=%s", exc)
        row = None
    if row is None:
        return {"as_of": None, "test_excluded": {"specialist": None, "hubs": None}, "blocked_on": ["specialist_wbr.build_run"]}
    recon = row["reconciliation_result"]
    if isinstance(recon, str):
        try:
            recon = json.loads(recon)
        except ValueError:
            recon = {}
    te = (recon or {}).get("test_excluded") or {}
    return {
        "as_of": _iso(row["ended_at"]),
        "test_excluded": {"specialist": te.get("specialist"), "hubs": te.get("hubs")},
        "blocked_on": [],
    }


async def _specialist_header(conn: Any, specialist_id: int) -> dict[str, Any]:
    row = await conn.fetchrow(
        """
        SELECT name, hub_id, hub_name, city, tenure_months
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1
         ORDER BY e_date DESC
         LIMIT 1
        """,
        specialist_id,
    )
    return {
        "specialist_id": specialist_id,
        "name": row["name"] if row else None,
        "hub": row["hub_name"] if row else None,
        "hub_id": row["hub_id"] if row else None,
        "city": row["city"] if row else None,
        "tenure_months": row["tenure_months"] if row else None,
    }


async def _tried(conn: Any, specialist_id: int) -> dict[str, Any]:
    row = await conn.fetchrow(
        """
        WITH latest AS (
          SELECT i.intervention_id, i.occurred_on
            FROM specialist_wbr.intervention i
           WHERE i.specialist_id = $1
             AND i.state_code = $2
           ORDER BY i.occurred_on DESC
           LIMIT 1
        )
        SELECT
          (SELECT COUNT(*) FROM specialist_wbr.intervention
            WHERE specialist_id = $1 AND state_code = $2)                 AS intervention_count,
          (SELECT occurred_on FROM latest)                              AS last_on,
          (SELECT COUNT(*) FROM specialist_wbr.order_fact f, latest l
            WHERE f.specialist_id = $1
              AND f.task_status = 3
              AND f.e_date >= l.occurred_on)                            AS completed_orders_since,
          (SELECT EXTRACT(EPOCH FROM (now() - occurred_on::timestamptz)) / 604800.0
             FROM latest)                                               AS weeks_since
        """,
        specialist_id,
        INTERVENTION_ACTIVE,
    )
    count = int(row["intervention_count"] or 0) if row else 0
    last_on = row["last_on"] if row else None
    since = int(row["completed_orders_since"]) if row and row["completed_orders_since"] is not None else None
    weeks = round(float(row["weeks_since"]), 1) if row and row["weeks_since"] is not None else None
    state = tried_state(count, since, weeks)
    supported_from = None
    if state == "too_early" and last_on is not None:
        supported_from = (last_on + timedelta(weeks=DECISION_WEEKS)).isoformat()
    return {
        "state": state,
        "decision_supported_from": supported_from,
        "intervention_count": count,
        "completed_orders_since": since if count else None,
        "weeks_since": weeks if count else None,
        "last_intervention_on": _iso(last_on),
    }


async def _interventions(conn: Any, specialist_id: int) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT i.intervention_id, i.occurred_on, i.type, i.remark, i.source, i.state_code,
               (SELECT COUNT(*) FROM specialist_wbr.order_fact f
                 WHERE f.specialist_id = i.specialist_id AND f.task_status = 3
                   AND f.e_date >= i.occurred_on - $2::int AND f.e_date < i.occurred_on) AS before_n,
               (SELECT COUNT(*) FROM specialist_wbr.order_fact f
                 WHERE f.specialist_id = i.specialist_id AND f.task_status = 3 AND f.is_painful
                   AND f.e_date >= i.occurred_on - $2::int AND f.e_date < i.occurred_on) AS before_painful,
               (SELECT COUNT(*) FROM specialist_wbr.order_fact f
                 WHERE f.specialist_id = i.specialist_id AND f.task_status = 3
                   AND f.e_date >= i.occurred_on AND f.e_date < i.occurred_on + $2::int) AS after_n,
               (SELECT COUNT(*) FROM specialist_wbr.order_fact f
                 WHERE f.specialist_id = i.specialist_id AND f.task_status = 3 AND f.is_painful
                   AND f.e_date >= i.occurred_on AND f.e_date < i.occurred_on + $2::int) AS after_painful
          FROM specialist_wbr.intervention i
         WHERE i.specialist_id = $1
         ORDER BY i.occurred_on DESC, i.intervention_id DESC
        """,
        specialist_id,
        BEFORE_AFTER_DAYS,
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        before_n, after_n = int(r["before_n"] or 0), int(r["after_n"] or 0)
        before_rate = rate_per_1000(int(r["before_painful"] or 0), before_n, LOW_N_FLOOR)
        after_rate = rate_per_1000(int(r["after_painful"] or 0), after_n, LOW_N_FLOOR)
        out.append(
            {
                "intervention_id": r["intervention_id"],
                "occurred_on": _iso(r["occurred_on"]),
                "type": r["type"],
                "remark": r["remark"],
                "source": r["source"],
                "metric": "vpp_per_1000",
                "before_rate": before_rate,
                "before_n": before_n,
                "after_rate": after_rate,
                "after_n": after_n,
                "verdict": classify_intervention(before_rate, before_n, after_rate, after_n),
                "state_code": r["state_code"],
            }
        )
    return out


async def _trend(conn: Any, specialist_id: int, window: str, interventions: list[dict[str, Any]]) -> dict[str, Any]:
    days = TREND_WINDOWS[window]
    since = _since(days)
    rows = await conn.fetch(
        """
        SELECT date_trunc('week', e_date)::date AS wk,
               COUNT(*) FILTER (WHERE NOT COALESCE(is_paediatric, false) AND NOT COALESCE(is_geriatric, false)
                                  AND NOT (COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live')) AS normal_n,
               COUNT(*) FILTER (WHERE is_painful AND NOT COALESCE(is_paediatric, false) AND NOT COALESCE(is_geriatric, false)
                                  AND NOT (COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live')) AS normal_p,
               COUNT(*) FILTER (WHERE COALESCE(is_paediatric, false)) AS ped_n,
               COUNT(*) FILTER (WHERE is_painful AND COALESCE(is_paediatric, false)) AS ped_p,
               COUNT(*) FILTER (WHERE COALESCE(is_geriatric, false)) AS ger_n,
               COUNT(*) FILTER (WHERE is_painful AND COALESCE(is_geriatric, false)) AS ger_p,
               COUNT(*) FILTER (WHERE COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live') AS dv_n,
               COUNT(*) FILTER (WHERE is_painful AND COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live') AS dv_p,
               COUNT(*) FILTER (WHERE dv_wire_state = 'live') AS live_rows
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND task_status = 3 AND e_date >= $2
         GROUP BY 1
         ORDER BY 1
        """,
        specialist_id,
        since,
    )
    dv_live = any(int(r["live_rows"] or 0) > 0 for r in rows)

    def points(nk: str, pk: str, floor: int) -> list[dict[str, Any]]:
        return [
            {
                "d": _iso(r["wk"]),
                "v": rate_per_1000(int(r[pk] or 0), int(r[nk] or 0), floor),
                "n": int(r[nk] or 0),
            }
            for r in rows
        ]

    series = [
        {"metric": "vpp_per_1000_normal", "wire_state": "live", "points": points("normal_n", "normal_p", LOW_N_FLOOR)},
        {"metric": "vpp_per_1000_pediatric", "wire_state": "live", "points": points("ped_n", "ped_p", LOW_N_FLOOR)},
        {"metric": "vpp_per_1000_geriatric", "wire_state": "live", "points": points("ger_n", "ger_p", LOW_N_FLOOR)},
        {
            "metric": "dv_vpp_per_1000",
            "wire_state": "live" if dv_live else "NEEDS_LIVE_WIRE",
            "points": points("dv_n", "dv_p", DV_VPP_FLOOR) if dv_live else [],
        },
    ]
    dv_marker_rows = await conn.fetch(
        """
        SELECT DISTINCT e_date
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND e_date >= $2
           AND COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live'
         ORDER BY e_date
        """,
        specialist_id,
        since,
    )
    since_iso = since.isoformat()
    markers = {
        "intervention": [
            {"on": i["occurred_on"], "intervention_id": i["intervention_id"]}
            for i in interventions
            if i["state_code"] == INTERVENTION_ACTIVE and i["occurred_on"] and i["occurred_on"] >= since_iso
        ],
        "dv": [{"on": _iso(r["e_date"])} for r in dv_marker_rows],
    }
    return {
        "windows": list(TREND_WINDOWS.keys()),
        "window": window,
        "since": since_iso,
        "series": series,
        "markers": markers,
    }


async def _dv_pair(conn: Any, specialist_id: int) -> dict[str, Any]:
    since = _since(WINDOW_DAYS)
    row = await conn.fetchrow(
        """
        SELECT COUNT(*) FILTER (WHERE task_status = 3 AND COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live') AS dv_n,
               COUNT(*) FILTER (WHERE task_status = 3 AND is_painful AND COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live') AS dv_p,
               COUNT(*) FILTER (WHERE COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live') AS dv_events,
               COUNT(*) FILTER (WHERE COALESCE(is_dv_reschedule, false) AND dv_resch_wire_state = 'live') AS dv_resched,
               COUNT(*) FILTER (WHERE dv_wire_state = 'live') AS live_rows,
               COUNT(*) FILTER (WHERE dv_resch_wire_state = 'live') AS resch_live_rows
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND e_date >= $2
        """,
        specialist_id,
        since,
    )
    live_rows = int(row["live_rows"] or 0) if row else 0
    dv_n = int(row["dv_n"] or 0) if row else 0
    dv_events = int(row["dv_events"] or 0) if row else 0
    dv_resched = int(row["dv_resched"] or 0) if row else 0
    resch_live_rows = int(row["resch_live_rows"] or 0) if row else 0
    if live_rows == 0:
        status = "NEEDS_LIVE_WIRE"
    elif dv_n < DV_VPP_FLOOR:
        status = "n_too_low"
    else:
        status = "ok"
    return {
        "dv_vpp_per_1000": rate_per_1000(int(row["dv_p"] or 0), dv_n, DV_VPP_FLOOR) if row and live_rows else None,
        "dv_vpp_n": dv_n,
        "dv_reschedules": dv_resched if (resch_live_rows and dv_events >= DV_RESCHEDULE_FLOOR) else None,
        "dv_events_n": dv_events,
        "caveat": DV_CAVEAT,
        "status": status,
        "window_days": WINDOW_DAYS,
    }


async def _peers(conn: Any, specialist_id: int, window_days: int) -> list[dict[str, Any]]:
    since = _since(window_days)
    rows = await conn.fetch(
        """
        WITH me AS (
          SELECT hub_id
            FROM specialist_wbr.order_fact
           WHERE specialist_id = $1 AND task_status = 3 AND e_date >= $2 AND hub_id IS NOT NULL
           GROUP BY hub_id
           ORDER BY COUNT(*) DESC
           LIMIT 1
        ),
        seg AS (
          SELECT f.specialist_id, f.is_painful,
                 CASE
                   WHEN COALESCE(f.is_dv_flagged, false) AND f.dv_wire_state = 'live' THEN 'difficult_vein'
                   WHEN COALESCE(f.is_paediatric, false) THEN 'pediatric'
                   WHEN COALESCE(f.is_geriatric, false) THEN 'geriatric'
                   ELSE 'normal'
                 END AS segment
            FROM specialist_wbr.order_fact f, me
           WHERE f.hub_id = me.hub_id AND f.task_status = 3 AND f.e_date >= $2
        )
        SELECT segment,
               COUNT(*) FILTER (WHERE specialist_id = $1)                    AS this_n,
               COUNT(*) FILTER (WHERE specialist_id = $1 AND is_painful)     AS this_p,
               COUNT(*) FILTER (WHERE specialist_id <> $1)                   AS peer_n,
               COUNT(*) FILTER (WHERE specialist_id <> $1 AND is_painful)    AS peer_p,
               COUNT(DISTINCT specialist_id) FILTER (WHERE specialist_id <> $1)  AS peer_specialists
          FROM seg
         GROUP BY segment
        """,
        specialist_id,
        since,
    )
    by_seg = {r["segment"]: r for r in rows}
    out: list[dict[str, Any]] = []
    for seg in PEER_SEGMENTS:
        r = by_seg.get(seg)
        floor = DV_VPP_FLOOR if seg == "difficult_vein" else LOW_N_FLOOR
        this_n = int(r["this_n"] or 0) if r else 0
        peer_n = int(r["peer_n"] or 0) if r else 0
        this_rate = rate_per_1000(int(r["this_p"] or 0), this_n, floor) if r else None
        peer_rate = rate_per_1000(int(r["peer_p"] or 0), peer_n, floor) if r else None
        gap = round(this_rate - peer_rate, 1) if this_rate is not None and peer_rate is not None else None
        out.append(
            {
                "segment": seg,
                "this_rate": this_rate,
                "this_n": this_n,
                "peer_rate": peer_rate,
                "peer_n": peer_n,
                "peer_specialists": int(r["peer_specialists"] or 0) if r else 0,
                "gap": gap,
            }
        )
    return out


async def _below_fold(conn: Any, specialist_id: int) -> dict[str, Any]:
    since = _since(WINDOW_DAYS)
    row = await conn.fetchrow(
        """
        SELECT COUNT(*) FILTER (WHERE grooming_violation_count > 0 OR penalty_issue_type IS NOT NULL) AS violations_n,
               COUNT(DISTINCT voc_case_id)                                                            AS complaints_n,
               COUNT(*) FILTER (WHERE task_status = 3)                                                AS completed,
               COUNT(*) FILTER (WHERE task_status = 3 AND COALESCE(is_paediatric, false))             AS ped,
               COUNT(*) FILTER (WHERE task_status = 3 AND COALESCE(is_geriatric, false))              AS ger,
               COUNT(*) FILTER (WHERE task_status = 3 AND COALESCE(is_dv_flagged, false) AND dv_wire_state = 'live') AS dv,
               COUNT(*) FILTER (WHERE dv_wire_state = 'live')                                         AS live_rows,
               COUNT(*)                                                                               AS raw_row_count
          FROM specialist_wbr.order_fact
         WHERE specialist_id = $1 AND e_date >= $2
        """,
        specialist_id,
        since,
    )
    completed = int(row["completed"] or 0) if row else 0
    live_rows = int(row["live_rows"] or 0) if row else 0

    def share(k: str) -> Optional[float]:
        if not row or completed == 0:
            return None
        return round(int(row[k] or 0) * 100.0 / completed, 1)

    return {
        "violations_n": int(row["violations_n"] or 0) if row else 0,
        "complaints_n": int(row["complaints_n"] or 0) if row else 0,
        "exposure": {
            "pediatric_share": share("ped"),
            "geriatric_share": share("ger"),
            "dv_share": share("dv") if live_rows else None,
            "completed_orders": completed,
        },
        "raw_row_count": int(row["raw_row_count"] or 0) if row else 0,
    }


async def _outcomes(conn: Any, specialist_id: int) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT outcome_id, outcome, review_date, reassign_segments, reason, decided_by,
               decided_at, access_id, supersedes_id, superseded_by_id, void_reason, state_code
          FROM specialist_wbr.outcome_event
         WHERE specialist_id = $1
         ORDER BY decided_at DESC, outcome_id DESC
        """,
        specialist_id,
    )
    return [
        {
            "outcome_id": r["outcome_id"],
            "outcome": r["outcome"],
            "review_date": _iso(r["review_date"]),
            "reassign_segments": list(r["reassign_segments"] or []),
            "reason": r["reason"],
            "decided_by": r["decided_by"],
            "decided_at": _iso(r["decided_at"]),
            "access_id": r["access_id"],
            "supersedes_id": r["supersedes_id"],
            "superseded_by_id": r["superseded_by_id"],
            "void_reason": r["void_reason"],
            "state_code": r["state_code"],
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# EXV-1 open                                                                     #
# --------------------------------------------------------------------------- #


class OpenBody(BaseModel):
    purpose: str


@router.post(
    "/v1/specialist/{specialist_id}/exit-evidence/open",
    summary="Open exit evidence for one FieldSpecialist — access-logged with purpose BEFORE any content",
)
async def open_exit_evidence(
    specialist_id: int,
    body: OpenBody,
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    purpose = _validate_purpose(body.purpose)
    access_id = await _log_access(
        conn,
        ctx=ctx,
        endpoint=f"/v1/specialist/{specialist_id}/exit-evidence/open",
        method="POST",
        purpose=purpose,
        subject_specialist_id=specialist_id,
    )
    return {
        "access_id": access_id,
        "purpose": purpose,
        "subject_specialist_id": specialist_id,
        "viewer_email": ctx.email,
        "viewer_tier": ctx.tier,
        "opened_at": datetime.now(timezone.utc).isoformat(),
    }


# --------------------------------------------------------------------------- #
# EXV-2 reads                                                                    #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/exit-evidence",
    summary="Composite exit-evidence read for one FieldSpecialist (requires an open access_id)",
)
async def get_exit_evidence(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    window: Literal["8w", "6m"] = Query(default="6m"),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    aid = await _require_open(conn, ctx, specialist_id, access_id)
    try:
        header = await _specialist_header(conn, specialist_id)
        tried = await _tried(conn, specialist_id)
        interventions = await _interventions(conn, specialist_id)
        trend = await _trend(conn, specialist_id, window, interventions)
        dv_pair = await _dv_pair(conn, specialist_id)
        peers = await _peers(conn, specialist_id, WINDOW_DAYS)
        below_fold = await _below_fold(conn, specialist_id)
        outcomes = await _outcomes(conn, specialist_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise _fact_guard(exc) from exc
    stamp = await _as_of(conn)
    return {
        "specialist": header,
        "tried": tried,
        "sentence_slots": {
            "name": header["name"],
            "hub": header["hub"],
            "tenure_months": header["tenure_months"],
            "intervention_count": tried["intervention_count"],
            "completed_orders_since": tried["completed_orders_since"],
            "weeks_since": tried["weeks_since"],
            "last_intervention_on": tried["last_intervention_on"],
            "decision_supported_from": tried["decision_supported_from"],
        },
        "interventions": interventions,
        "trend": trend,
        "dv_pair": dv_pair,
        "peers": peers,
        "below_fold": below_fold,
        "outcomes": outcomes,
        "access_id": aid,
        "viewer_email": ctx.email,
        "period": {
            "grain": "rolling",
            "days": WINDOW_DAYS,
            "since": _since(WINDOW_DAYS).isoformat(),
            "until": ist_today().isoformat(),
        },
        "provisional": True,
        "as_of": stamp["as_of"],
        "test_excluded": stamp["test_excluded"],
        "blocked_on": stamp["blocked_on"],
    }


@router.get("/v1/specialist/{specialist_id}/exit-evidence/interventions", summary="Intervention history slice")
async def get_interventions(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    aid = await _require_open(conn, ctx, specialist_id, access_id)
    try:
        return {"interventions": await _interventions(conn, specialist_id), "access_id": aid}
    except Exception as exc:
        raise _fact_guard(exc) from exc


@router.get("/v1/specialist/{specialist_id}/exit-evidence/trend", summary="Four-series trend slice")
async def get_trend(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    window: Literal["8w", "6m"] = Query(default="6m"),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    aid = await _require_open(conn, ctx, specialist_id, access_id)
    try:
        interventions = await _interventions(conn, specialist_id)
        return {"trend": await _trend(conn, specialist_id, window, interventions), "access_id": aid}
    except Exception as exc:
        raise _fact_guard(exc) from exc


@router.get("/v1/specialist/{specialist_id}/exit-evidence/dv", summary="Difficult-vein pair slice")
async def get_dv(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    aid = await _require_open(conn, ctx, specialist_id, access_id)
    try:
        return {"dv_pair": await _dv_pair(conn, specialist_id), "access_id": aid}
    except Exception as exc:
        raise _fact_guard(exc) from exc


@router.get("/v1/specialist/{specialist_id}/exit-evidence/peers", summary="Within-segment peer slice")
async def get_peers(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    window_days: int = Query(default=WINDOW_DAYS, ge=7, le=365),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    aid = await _require_open(conn, ctx, specialist_id, access_id)
    try:
        return {"peers": await _peers(conn, specialist_id, window_days), "window_days": window_days, "access_id": aid}
    except Exception as exc:
        raise _fact_guard(exc) from exc


@router.get("/v1/specialist/{specialist_id}/exit-evidence/below-fold", summary="Below-the-fold slice")
async def get_below_fold(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    aid = await _require_open(conn, ctx, specialist_id, access_id)
    try:
        return {"below_fold": await _below_fold(conn, specialist_id), "access_id": aid}
    except Exception as exc:
        raise _fact_guard(exc) from exc


# --------------------------------------------------------------------------- #
# EXV-3 write — the only action (append-only, E5)                                #
# --------------------------------------------------------------------------- #


class OutcomeBody(BaseModel):
    access_id: Optional[int] = None
    outcome: str
    review_date: Optional[date] = None
    reassign_segments: list[str] = Field(default_factory=list)
    reason: str = ""


def _validate_outcome_fields(outcome: str, review_date: Optional[date], segments: list[str], reason: str) -> None:
    if outcome not in OUTCOMES:
        raise HTTPException(status_code=422, detail="outcome must be one of retained|reassigned|review_closed")
    if not reason or not reason.strip():
        raise HTTPException(
            status_code=422, detail="reason is required — an unexplained staffing decision is not recorded."
        )
    if outcome == "retained" and review_date is None:
        raise HTTPException(status_code=422, detail="review_date is required when outcome is retained.")
    if outcome == "reassigned":
        if not segments:
            raise HTTPException(
                status_code=422, detail="reassign_segments must name at least one draw when outcome is reassigned."
            )
        bad = [s for s in segments if s not in REASSIGN_SEGMENTS]
        if bad:
            raise HTTPException(
                status_code=422, detail=f"reassign_segments outside pediatric|geriatric|difficult_vein: {bad}"
            )


@router.post(
    "/v1/specialist/{specialist_id}/exit-evidence/outcome",
    status_code=201,
    summary="Record a staffing-review outcome (append-only; reason required)",
)
async def record_outcome(
    specialist_id: int,
    body: OutcomeBody,
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _validate_outcome_fields(body.outcome, body.review_date, body.reassign_segments, body.reason)
    aid = await _require_open(conn, ctx, specialist_id, body.access_id)
    row = await conn.fetchrow(
        """
        INSERT INTO specialist_wbr.outcome_event
          (specialist_id, outcome, review_date, reassign_segments, reason,
           decided_by, access_id, state_code)
        VALUES ($1, $2, $3, $4::text[], $5, $6, $7, $8)
        RETURNING outcome_id, decided_at, state_code
        """,
        specialist_id,
        body.outcome,
        body.review_date,
        body.reassign_segments if body.outcome == "reassigned" else [],
        body.reason.strip(),
        ctx.email,
        aid,
        OUTCOME_ACTIVE,
    )
    return {"outcome_id": row["outcome_id"], "decided_at": _iso(row["decided_at"]), "state_code": row["state_code"]}


class SupersedeBody(BaseModel):
    access_id: Optional[int] = None
    mode: Literal["reattribute", "not_an_outcome", "correct"]
    target_specialist_id: Optional[int] = None
    outcome: Optional[str] = None
    review_date: Optional[date] = None
    reassign_segments: Optional[list[str]] = None
    reason: str = ""
    void_reason: str = ""


@router.post(
    "/v1/specialist/{specialist_id}/exit-evidence/outcome/{outcome_id}/supersede",
    status_code=201,
    summary="Supersede an outcome (re-attribute · not an outcome · correct) — never an in-place edit",
)
async def supersede_outcome(
    specialist_id: int,
    outcome_id: int,
    body: SupersedeBody,
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    if not body.void_reason or not body.void_reason.strip():
        raise HTTPException(status_code=422, detail="void_reason is required.")
    aid = await _require_open(conn, ctx, specialist_id, body.access_id)
    original = await conn.fetchrow(
        """
        SELECT outcome_id, specialist_id, outcome, review_date, reassign_segments, reason, state_code
          FROM specialist_wbr.outcome_event
         WHERE outcome_id = $1 AND specialist_id = $2
        """,
        outcome_id,
        specialist_id,
    )
    if original is None:
        raise HTTPException(status_code=404, detail="outcome not found on this record.")
    if original["state_code"] != OUTCOME_ACTIVE:
        raise HTTPException(status_code=409, detail="only an Active (3920) outcome may be superseded.")

    target = specialist_id
    if body.mode == "reattribute":
        if body.target_specialist_id is None or body.target_specialist_id == specialist_id:
            raise HTTPException(
                status_code=422, detail="target_specialist_id (a different FieldSpecialist) is required to re-attribute."
            )
        target = body.target_specialist_id
    new_outcome = body.outcome or original["outcome"]
    new_review = body.review_date if body.review_date is not None else original["review_date"]
    new_segments = (
        body.reassign_segments if body.reassign_segments is not None else list(original["reassign_segments"] or [])
    )
    new_reason = body.reason.strip() or (original["reason"] or "")
    _validate_outcome_fields(new_outcome, new_review, new_segments, new_reason)
    new_state = OUTCOME_INACTIVE if body.mode == "not_an_outcome" else OUTCOME_ACTIVE

    async with conn.transaction():
        new_row = await conn.fetchrow(
            """
            INSERT INTO specialist_wbr.outcome_event
              (specialist_id, outcome, review_date, reassign_segments, reason,
               decided_by, access_id, supersedes_id, void_reason, state_code)
            VALUES ($1, $2, $3, $4::text[], $5, $6, $7, $8, $9, $10)
            RETURNING outcome_id
            """,
            target,
            new_outcome,
            new_review,
            new_segments if new_outcome == "reassigned" else [],
            new_reason,
            ctx.email,
            aid,
            outcome_id,
            body.void_reason.strip(),
            new_state,
        )
        status = await conn.execute(
            """
            UPDATE specialist_wbr.outcome_event
               SET state_code = $1, superseded_by_id = $2
             WHERE outcome_id = $3 AND state_code = $4
            """,
            OUTCOME_SUPERSEDED,
            new_row["outcome_id"],
            outcome_id,
            OUTCOME_ACTIVE,
        )
        if isinstance(status, str) and status.strip().endswith(" 0"):
            raise HTTPException(status_code=409, detail="outcome was superseded concurrently.")
    return {
        "outcome_id": new_row["outcome_id"],
        "original_outcome_id": outcome_id,
        "original_state_code": OUTCOME_SUPERSEDED,
        "new_state_code": new_state,
        "specialist_id": target,
    }


# --------------------------------------------------------------------------- #
# Hardened CSV (R37; SCREEN-LIST:49 narrowed floor — raw rows only)              #
# --------------------------------------------------------------------------- #

_CSV_COLUMNS: tuple[str, ...] = (
    "request_id",
    "specialist_id",
    "e_date",
    "created_at",
    "completed_at",
    "task_status",
    "hub_id",
    "hub_name",
    "city",
    "channel",
    "collection_type",
    "nps",
    "is_painful",
    "is_mpp",
    "nps_lte3",
    "is_hematoma",
    "hematoma_wire_state",
    "patient_age_min",
    "patient_age_max",
    "is_paediatric",
    "is_geriatric",
    "grooming_violation_count",
    "penalty_issue_type",
    "voc_case_id",
    "case_status",
    "cohort_name",
    "wave",
    "in_cohort_at_event_time",
    "is_dv_flagged",
    "is_dv_reschedule",
    "dv_wire_state",
    "dv_resch_wire_state",
)


@router.get(
    "/v1/specialist/{specialist_id}/exit-evidence/export.csv",
    summary="Hardened CSV: one FieldSpecialist's raw rows, purpose re-selected, access- and export-logged, watermarked",
)
async def export_exit_csv(
    specialist_id: int,
    access_id: Optional[int] = Query(default=None),
    purpose: Optional[str] = Query(default=None),
    ctx: AccessContext = Depends(require_exit_access),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    purpose_v = _validate_purpose(purpose)
    await _require_open(conn, ctx, specialist_id, access_id)
    since = _since(WINDOW_DAYS)
    cols = ", ".join(_CSV_COLUMNS)
    try:
        rows = await conn.fetch(
            f"""
            SELECT {cols}
              FROM specialist_wbr.order_fact
             WHERE specialist_id = $1 AND e_date >= $2
             ORDER BY e_date, request_id
             LIMIT $3
            """,
            specialist_id,
            since,
            EXPORT_ROW_CAP + 1,
        )
    except Exception as exc:
        raise _fact_guard(exc) from exc
    truncated = len(rows) > EXPORT_ROW_CAP
    rows = rows[:EXPORT_ROW_CAP]
    stamp = await _as_of(conn)
    now = datetime.now(timezone.utc)
    period = f"{since.isoformat()}..{ist_today().isoformat()}"

    # Both log rows land in ONE transaction before the first byte (GOV-1, R37).
    endpoint = f"/v1/specialist/{specialist_id}/exit-evidence/export.csv"
    async with conn.transaction():
        download_access_id = await _log_access(
            conn, ctx=ctx, endpoint=endpoint, method="GET", purpose=purpose_v, subject_specialist_id=specialist_id
        )
        await conn.execute(
            """
            INSERT INTO specialist_wbr.export_log
              (report_id, actor_email, resolved_tier, format, filters, period,
               row_count, pii_included, purpose, completed_at)
            VALUES ('exit-evidence', $1, $2, 'csv', $3::jsonb, $4, $5, FALSE, $6, $7)
            """,
            ctx.email,
            ctx.tier,
            json.dumps({"specialist_id": specialist_id, "window_days": WINDOW_DAYS, "access_id": access_id}),
            period,
            len(rows),
            purpose_v,
            now,
        )

    watermark = f"{ctx.email} {now.isoformat()} access_id={download_access_id}"
    buf = io.StringIO()
    buf.write(
        f"# scope=specialist:{specialist_id} period={period} filters=this-specialist-only "
        f"as_of={stamp['as_of'] or '-'} test_excluded={json.dumps(stamp['test_excluded'])} "
        f"purpose={purpose_v} watermark={watermark}\n"
    )
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(list(_CSV_COLUMNS))
    for r in rows:
        d = dict(r)
        writer.writerow(["" if d.get(c) is None else _iso(d.get(c)) for c in _CSV_COLUMNS])
    if truncated:
        buf.write(f"# truncated: row cap {EXPORT_ROW_CAP} reached\n")
    text = buf.getvalue()
    buf.close()
    filename = f"exit-evidence_{specialist_id}_{now.strftime('%Y-%m-%d')}.csv"
    return StreamingResponse(
        iter([text]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
            "X-Watermark": watermark,
            "X-Access-Id": str(download_access_id),
        },
    )
