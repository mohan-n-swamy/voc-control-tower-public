"""M26 search_specialist — /v2/specialist/{id}/full-detail composer.

Fans out across 7 owning module APIs to assemble a single FieldSpecialist 360
"everything page" payload for the search-specialist detail screen.

Pattern (mirrors voc_complaints_api.routes_full):
  - asyncio.gather(return_exceptions=False) with each panel wrapped in
    asyncio.wait_for(timeout=300ms).
  - Per-panel try/except → on failure (timeout, missing grant, missing
    table) the panel returns None and other panels survive.
  - Each panel acquires its own pool connection (no shared txn).
  - FieldSpecialist identity is MANDATORY — if missing, 404 the whole request.

M26 iter-2 mechanism (audit m26-stress-test-iter1 §F2/§F7/§Q5):
  - Payload carries `meta.degraded_panels: list[str]` listing every panel
    that returned None due to exception OR timeout. Empty list on happy path.
    Replaces honor-system silent-None with an operator-visible mechanism.
  - Payload carries `meta.computed_at` (ISO timestamp) for staleness tracing.

Sources fanned out (all read-only SELECT):
  - specialist_360.identity              — base identity row + recent stats
  - specialist.master + hub_org.hub      — current hub assignment
  - penalty.event                    — penalty summary + recent 5
  - roster.daily (via .current view) — roster status + history-5 (hub_id rotation)
  - nps.response                     — 180d count + mean + latest-5 quotes
  - TelephonyProvider.call_summary            — call-summary count 180d + recent 3
  - voc_complaints.case              — open + closed-30d + recent 5
  - training.snapshot                — completion % + last sync (via emp_id JOIN)
  - workbench.case_summary_current   — recent 5 narrative summaries (best-effort)

Out-of-scope v1.1+:
  - M22 CAPA detail panel (M22 not shipped)
  - M21 action_tracking TAT panel (M21 not shipped)

Auth: get_ctx — every NorthstarOps-authenticated viewer can hit /full-detail.
PII masking applied for org_viewer tier (raw mobile, raw address,
customer-side names) via mask_pii_for_tier. Hardcoded by the M24 RBAC lib.

Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 26 + row 300.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path
from prometheus_client import Counter, Histogram

from src.services.specialist_360_api import pool as pool_module
from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.photo_store import apply_photo_overrides
from src.shared.auth_gate import AccessContext, mask_pii_for_tier

router = APIRouter(prefix="/v2/specialist", tags=["full_detail"])
logger = logging.getLogger("specialist-360-api.full_detail")

# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

# 300ms per panel — slightly larger than voc_complaints_api /full (200ms)
# because this fans out across MORE schemas (training + voc_complaints +
# workbench live in their own grants).
PANEL_TIMEOUT_S = 0.300

# Windows
NPS_WINDOW_DAYS = 180
TelephonyProvider_WINDOW_DAYS = 180
CLOSED_RECENT_WINDOW_DAYS = 30

# Recent-N limits
PENALTY_RECENT_LIMIT = 5
NPS_RECENT_LIMIT = 5
TelephonyProvider_RECENT_LIMIT = 3
VOC_CASE_RECENT_LIMIT = 5
ROSTER_HISTORY_LIMIT = 5
CASE_SUMMARY_RECENT_LIMIT = 5

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "specialist_360_full_detail_requests_total",
    "/v2/specialist/{id}/full-detail request count by status",
    ["status"],
)

REQ_LATENCY = Histogram(
    "specialist_360_full_detail_request_seconds",
    "/v2/specialist/{id}/full-detail end-to-end latency seconds",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0),
)

PANEL_OUTCOME = Counter(
    "specialist_360_full_detail_panel_outcome_total",
    "Per-panel outcome inside /full-detail (ok/timeout/error)",
    ["panel", "outcome"],
)


# --------------------------------------------------------------------------- #
# Panel fetchers — each acquires its own pool conn                             #
# --------------------------------------------------------------------------- #


async def _fetch_specialist_base(specialist_id: int) -> Optional[dict[str, Any]]:
    """MANDATORY panel. Returns the FieldSpecialist identity row + recent stats.

    Reads specialist_360.identity (M4) — same shape as composition_v2._identity_row
    but inlined here so we don't carry the cross-module dependency.
    """
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT specialist_id, emp_id, name_canonical,
                   RIGHT(mobile_number, 4) AS mobile_last4,
                   photo_url,
                   EXTRACT(YEAR FROM dob)::int AS dob_year,
                   doj, leaver_date,
                   is_part_time, persona_raw, status, is_deleted,
                   snowflake_synced_at,
                   CASE WHEN doj IS NULL THEN NULL
                        ELSE (COALESCE(leaver_date, CURRENT_DATE) - doj)::int
                   END AS tenure_days
              FROM specialist_360.identity
             WHERE specialist_id = $1
            """,
            specialist_id,
        )
        return (await apply_photo_overrides(conn, [row]))[0] if row else None


async def _fetch_current_hub(specialist_id: int) -> Optional[dict[str, Any]]:
    """Current hub assignment via specialist.master.hub_id → hub_org.hub.

    Falls back to hub_org.hub.hmo_specialist_id reverse-lookup when the
    FieldSpecialist is an HMO but not directly assigned to that hub row.
    """
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT h.hub_id, h.hub_name, h.city_code, h.channel,
                   h.hmo_specialist_id,
                   (h.hmo_specialist_id = $1) AS is_hmo
              FROM specialist.master m
              JOIN hub_org.hub h ON h.hub_id = m.hub_id
             WHERE m.specialist_id = $1
             LIMIT 1
            """,
            specialist_id,
        )
        if row:
            return dict(row)
        row = await conn.fetchrow(
            """
            SELECT hub_id, hub_name, city_code, channel, hmo_specialist_id,
                   TRUE AS is_hmo
              FROM hub_org.hub
             WHERE hmo_specialist_id = $1
               AND is_active = TRUE
             LIMIT 1
            """,
            specialist_id,
        )
    return dict(row) if row else None


async def _fetch_penalty_summary(specialist_id: int) -> Optional[dict[str, Any]]:
    """Penalty totals + recent 5 events (active only).

    Reads penalty.event (M6). Active = is_active=TRUE.
    """
    async with pool_module.acquire() as conn:
        agg_row = await conn.fetchrow(
            """
            SELECT COUNT(*)                                       AS total_events,
                   COALESCE(SUM(penalty_rs) FILTER (WHERE is_active=TRUE), 0)
                                                                  AS total_rs,
                   COALESCE(SUM(points)     FILTER (WHERE is_active=TRUE), 0)
                                                                  AS total_points,
                   COUNT(*) FILTER (WHERE is_active=TRUE)         AS active_count,
                   COUNT(*) FILTER (WHERE is_active=FALSE)        AS voided_count
              FROM penalty.event
             WHERE specialist_id = $1
            """,
            specialist_id,
        )
        recent = await conn.fetch(
            """
            SELECT penalty_event_id, penalty_date, category, issue_type,
                   reason, points, penalty_rs, request_id, is_active,
                   source, inserted_at
              FROM penalty.event
             WHERE specialist_id = $1
             ORDER BY penalty_date DESC, penalty_event_id DESC
             LIMIT $2
            """,
            specialist_id,
            PENALTY_RECENT_LIMIT,
        )
    return {
        "total_events": int(agg_row["total_events"]) if agg_row else 0,
        "total_rs": int(agg_row["total_rs"]) if agg_row else 0,
        "total_points": int(agg_row["total_points"]) if agg_row else 0,
        "active_count": int(agg_row["active_count"]) if agg_row else 0,
        "voided_count": int(agg_row["voided_count"]) if agg_row else 0,
        "recent_5": [dict(r) for r in recent],
    }


async def _fetch_roster_status(specialist_id: int) -> Optional[dict[str, Any]]:
    """Current roster status + last N hub assignments from roster.daily.

    Uses roster.current view if present (last-known row per specialist_id),
    else falls back to MAX(calendar_date) on roster.daily.
    """
    async with pool_module.acquire() as conn:
        # roster.current is a view in M7 (last row per specialist_id)
        cur_row = await conn.fetchrow(
            """
            SELECT calendar_date AS last_rostered_date,
                   (CURRENT_DATE - calendar_date) AS days_since,
                   is_off, shift_tags, hub_id, hub_name, city_code,
                   is_pte, task_count
              FROM roster.current
             WHERE specialist_id = $1
            """,
            specialist_id,
        )
        hub_history = await conn.fetch(
            """
            SELECT calendar_date, hub_id, hub_name, city_code, is_off, shift_tags
              FROM roster.daily
             WHERE specialist_id = $1
             ORDER BY calendar_date DESC
             LIMIT $2
            """,
            specialist_id,
            ROSTER_HISTORY_LIMIT,
        )
    current = dict(cur_row) if cur_row else None
    # "Active" surface = last roster date within 14 days
    active = False
    if current and current.get("last_rostered_date"):
        days = current.get("days_since")
        active = days is not None and days <= 14
    return {
        "active": active,
        "current": current,
        "hub_history_last_5": [dict(r) for r in hub_history],
    }


async def _fetch_nps_summary(specialist_id: int) -> Optional[dict[str, Any]]:
    """NPS count + mean over 180d + latest 5 quotes.

    Reads nps.response (M8). specialist_id is the canonical join key.

    Per-metric gates (canonical WBR / wbr_queries.py):
      - count_180d / mean / bad_count → completed_at window + nps IS NOT NULL
      - painful_count → source_created_at window, NO nps gate (autosaved prick
        answers are real pain data)
      - latest quotes include autosaved rows; order by
        COALESCE(completed_at, last_autosave_at, source_created_at)
    """
    async with pool_module.acquire() as conn:
        agg_row = await conn.fetchrow(
            """
            SELECT COUNT(*) FILTER (
                     WHERE completed_at >= NOW() - make_interval(days => $2)
                       AND nps IS NOT NULL
                   )                                              AS count_180d,
                   ROUND(AVG(nps) FILTER (
                     WHERE completed_at >= NOW() - make_interval(days => $2)
                       AND nps IS NOT NULL
                   )::numeric, 2)                                 AS mean,
                   COUNT(*) FILTER (
                     WHERE is_bad_nps
                       AND completed_at >= NOW() - make_interval(days => $2)
                       AND nps IS NOT NULL
                   )                                              AS bad_count,
                   COUNT(*) FILTER (
                     WHERE is_painful
                       AND source_created_at >= NOW() - make_interval(days => $2)
                   )                                              AS painful_count
              FROM nps.response_live
             WHERE specialist_id = $1
            """,
            specialist_id,
            NPS_WINDOW_DAYS,
        )
        latest = await conn.fetch(
            """
            SELECT feedback_uuid, request_id, nps, needle_prick_experience,
                   appearance, feedback_comments AS comment, completed_at,
                   is_painful, is_grooming_fail, is_multi_prick,
                   hub_name, city_code
              FROM nps.response_live
             WHERE specialist_id = $1
             ORDER BY COALESCE(completed_at, last_autosave_at, source_created_at) DESC NULLS LAST
             LIMIT $2
            """,
            specialist_id,
            NPS_RECENT_LIMIT,
        )
    return {
        "window_days": NPS_WINDOW_DAYS,
        "count_180d": int(agg_row["count_180d"]) if agg_row else 0,
        "mean": float(agg_row["mean"]) if agg_row and agg_row["mean"] is not None else None,
        "bad_count": int(agg_row["bad_count"]) if agg_row else 0,
        "painful_count": int(agg_row["painful_count"]) if agg_row else 0,
        "latest_5_quotes": [dict(r) for r in latest],
    }


async def _fetch_TelephonyProvider_summary(specialist_id: int) -> Optional[dict[str, Any]]:
    """TelephonyProvider call-summary count + recent 3.

    Reads TelephonyProvider.call_summary (M11 W1). specialist_id FK present.
    """
    async with pool_module.acquire() as conn:
        agg_row = await conn.fetchrow(
            """
            SELECT COUNT(*) AS count_180d
              FROM TelephonyProvider.call_summary
             WHERE specialist_id = $1
               AND generated_at >= NOW() - make_interval(days => $2)
            """,
            specialist_id,
            TelephonyProvider_WINDOW_DAYS,
        )
        recent = await conn.fetch(
            """
            SELECT summary_id, request_id, summary_text, key_quote,
                   sentiment, next_action_hint, confidence,
                   llm_provider, llm_model, generated_at
              FROM TelephonyProvider.call_summary
             WHERE specialist_id = $1
             ORDER BY generated_at DESC
             LIMIT $2
            """,
            specialist_id,
            TelephonyProvider_RECENT_LIMIT,
        )
    return {
        "window_days": TelephonyProvider_WINDOW_DAYS,
        "count_180d": int(agg_row["count_180d"]) if agg_row else 0,
        "recent_3": [dict(r) for r in recent],
    }


async def _fetch_voc_complaints(specialist_id: int) -> Optional[dict[str, Any]]:
    """Open cases + closed-in-last-30d count + recent 5 by received_at desc.

    Reads voc_complaints.case (M16). pipeline_status enum drives the
    open vs closed split.
    """
    OPEN_STATUSES = ("new", "triaged", "investigating", "reopened")
    CLOSED_STATUSES = ("resolved", "closed")
    async with pool_module.acquire() as conn:
        agg_row = await conn.fetchrow(
            f"""
            SELECT COUNT(*) FILTER (WHERE pipeline_status = ANY($2))   AS open_cases,
                   COUNT(*) FILTER (WHERE pipeline_status = ANY($3)
                                      AND COALESCE(closed_at, resolved_at)
                                          >= NOW() - INTERVAL '{CLOSED_RECENT_WINDOW_DAYS} days'
                                   )                                   AS closed_30d
              FROM voc_complaints.case
             WHERE specialist_id = $1
            """,
            specialist_id,
            list(OPEN_STATUSES),
            list(CLOSED_STATUSES),
        )
        recent = await conn.fetch(
            """
            SELECT voc_case_id, source, request_id, received_at,
                   voc_category, voc_subcategory, sentiment,
                   pipeline_status, assigned_to, summary
              FROM voc_complaints.case
             WHERE specialist_id = $1
             ORDER BY received_at DESC
             LIMIT $2
            """,
            specialist_id,
            VOC_CASE_RECENT_LIMIT,
        )
    return {
        "open_cases": int(agg_row["open_cases"]) if agg_row else 0,
        "closed_30d": int(agg_row["closed_30d"]) if agg_row else 0,
        "recent_5": [dict(r) for r in recent],
    }


async def _fetch_training(specialist_id: int) -> Optional[dict[str, Any]]:
    """Training completion % + last sync timestamp.

    Source = training.snapshot (canonical indexed rollup), keyed on
    employee_code → JOIN via specialist_360.identity.emp_id. Populated daily by
    src/workers/training_snapshot_sync.py (05:30 UTC, after mple_module_sync),
    which aggregates training.mple_module_event. (2026-06-29: snapshot was
    empty + writer-less; the worker was added and the reader repointed back
    here — snapshot is the indexed substrate for leaderboards/completion.)

    FALLBACK if a snapshot row is missing (worker not yet run / new specialist):
    the live per-module truth is training.mple_module_event keyed on specialist_id
    with person_link rollup (used by the /training list endpoint) — but here we
    return a null-completion note rather than aggregate live, to keep this panel
    a single indexed read. deroster_history not in the MPLE feed → empty list.
    """
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT s.total_modules,
                   s.completed_modules,
                   s.is_fully_complete,
                   s.completion_percentage,
                   s.mple_synced_at,
                   s.updated_at AS last_activity_at
              FROM specialist_360.identity i
              JOIN training.snapshot s ON s.employee_code = i.emp_id
             WHERE i.specialist_id = $1
            """,
            specialist_id,
        )
    if row is None:
        return {
            "completion_pct": None,
            "total_modules": None,
            "completed_modules": None,
            "is_fully_complete": None,
            "last_activity_at": None,
            "mple_synced_at": None,
            "deroster_history": [],
            "note": "no training.snapshot row for this specialist (snapshot worker not yet run?)",
        }
    return {
        "completion_pct": float(row["completion_percentage"]) if row["completion_percentage"] is not None else None,
        "total_modules": row["total_modules"],
        "completed_modules": row["completed_modules"],
        "is_fully_complete": row["is_fully_complete"],
        "last_activity_at": row["last_activity_at"],
        "mple_synced_at": row["mple_synced_at"],
        "deroster_history": [],
        "note": None,
    }


async def _fetch_case_summary_recent(specialist_id: int) -> Optional[list[dict[str, Any]]]:
    """Recent narrative summaries (W2 case_summary_synthesizer output).

    workbench.case_summary_current is a view of latest version per
    voc_case_id. voc_specialist_360 role may NOT be granted SELECT here —
    graceful-degrade via the panel-runner wrapper if the SELECT fails.
    """
    async with pool_module.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT cs.voc_case_id, cs.summary_text, cs.generated_at,
                   cs.llm_model, cs.llm_provider, cs.llm_cost_usd_total,
                   c.voc_category, c.voc_subcategory, c.pipeline_status
              FROM workbench.case_summary_current cs
              JOIN voc_complaints.case c USING (voc_case_id)
             WHERE c.specialist_id = $1
             ORDER BY cs.generated_at DESC
             LIMIT $2
            """,
            specialist_id,
            CASE_SUMMARY_RECENT_LIMIT,
        )
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------- #
# Panel runner — timeout + degradation                                          #
# --------------------------------------------------------------------------- #


async def _run_panel(
    name: str,
    coro_factory,
    degraded: Optional[list[str]] = None,
) -> Any:
    """Run a panel coroutine with PANEL_TIMEOUT_S guard.

    coro_factory is a no-arg callable that RETURNS a coroutine (so we
    can construct it lazily inside asyncio.wait_for — otherwise the
    coroutine starts running before wait_for and isn't cancellable).

    On timeout / error: returns None, increments PANEL_OUTCOME{outcome=...}.
    If `degraded` list is passed, appends the panel name on timeout/error so
    the caller can surface it in payload.meta.degraded_panels (M26 iter-2
    silent-degrade → mechanism per audit §F2/§F7).
    """
    try:
        result = await asyncio.wait_for(coro_factory(), timeout=PANEL_TIMEOUT_S)
        PANEL_OUTCOME.labels(panel=name, outcome="ok").inc()
        return result
    except asyncio.TimeoutError:
        PANEL_OUTCOME.labels(panel=name, outcome="timeout").inc()
        logger.warning(
            "/full-detail panel=%s timed out (>%sms)",
            name,
            int(PANEL_TIMEOUT_S * 1000),
        )
        if degraded is not None:
            degraded.append(name)
        return None
    except Exception as exc:  # noqa: BLE001
        PANEL_OUTCOME.labels(panel=name, outcome="error").inc()
        logger.warning(
            "/full-detail panel=%s failed: %s",
            name,
            str(exc)[:200],
        )
        if degraded is not None:
            degraded.append(name)
        return None


# --------------------------------------------------------------------------- #
# GET /v2/specialist/{specialist_id}/full-detail                                        #
# --------------------------------------------------------------------------- #


@router.get(
    "/{specialist_id}/full-detail",
    summary=(
        "M26 — Full FieldSpecialist 360 detail composer. Fan-out across "
        "identity/hub/penalty/roster/nps/TelephonyProvider/voc_complaints/training "
        "with 300ms per-panel timeout + graceful degradation."
    ),
    dependencies=[Depends(verify_internal_key)],
)
async def full_detail(
    specialist_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Compose the FieldSpecialist 360 "everything page" payload.

    Returns 404 if specialist_360.identity has no row for specialist_id. All
    other panels are best-effort — a panel that times out / fails /
    lacks grants returns None in the payload; siblings still render.

    Applies mask_pii_for_tier for org_viewer (raw mobile + address +
    customer-side names masked; mobile_last4 unchanged because it's a
    pre-masked field).
    """
    with REQ_LATENCY.time():
        # FieldSpecialist identity is MANDATORY — fail-fast 404 here.
        specialist = await _fetch_specialist_base(specialist_id)
        if specialist is None:
            REQ_COUNTER.labels(status="404").inc()
            raise HTTPException(
                status_code=404,
                detail=f"specialist_id {specialist_id} not in specialist_360.identity",
            )

        # Fan out the remaining panels in parallel.
        # Each panel runs inside asyncio.wait_for(PANEL_TIMEOUT_S).
        # degraded[] accumulates panels that timed-out or errored — surfaced
        # in payload.meta so operators can detect silent-degrade (M26 iter-2).
        degraded: list[str] = []
        results = await asyncio.gather(
            _run_panel("current_hub", lambda: _fetch_current_hub(specialist_id), degraded=degraded),
            _run_panel("penalty_summary", lambda: _fetch_penalty_summary(specialist_id), degraded=degraded),
            _run_panel("roster_status", lambda: _fetch_roster_status(specialist_id), degraded=degraded),
            _run_panel("nps_summary", lambda: _fetch_nps_summary(specialist_id), degraded=degraded),
            _run_panel("TelephonyProvider_summary", lambda: _fetch_TelephonyProvider_summary(specialist_id), degraded=degraded),
            _run_panel("voc_complaints", lambda: _fetch_voc_complaints(specialist_id), degraded=degraded),
            _run_panel("training", lambda: _fetch_training(specialist_id), degraded=degraded),
            _run_panel("case_summary_recent", lambda: _fetch_case_summary_recent(specialist_id), degraded=degraded),
            return_exceptions=False,
        )
        (
            current_hub,
            penalty_summary,
            roster_status,
            nps_summary,
            TelephonyProvider_summary,
            voc_complaints,
            training,
            case_summary_recent,
        ) = results

    REQ_COUNTER.labels(status="200").inc()
    payload: dict[str, Any] = {
        "specialist": specialist,
        "current_hub": current_hub,
        "penalty_summary": penalty_summary,
        "roster_status": roster_status,
        "nps_summary": nps_summary,
        "TelephonyProvider_summary": TelephonyProvider_summary,
        "voc_complaints": voc_complaints,
        "training": training,
        "case_summary_recent": case_summary_recent or [],
        # M26 iter-2: degraded_panels makes silent-degrade visible.
        # Empty list on happy path; non-empty when any panel timed-out or
        # threw. Audit ref m26-stress-test-iter1 §F2/§F7/§Q5.
        "meta": {
            "degraded_panels": degraded,
            "computed_at": datetime.now(timezone.utc).isoformat(),
        },
    }
    # M24 RBAC — org_viewer sees masked PII; voc_agent + stakeholder pass through.
    return mask_pii_for_tier(payload, ctx.tier)
