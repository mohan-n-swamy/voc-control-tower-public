# guard:snowflake-alias ignore
# Reason (2026-07-05): the alias-lint flagged the training queries (SELECT … AS
# training_event_id/course_name/status/… from training.mple_module_event) as
# unquoted-lowercase SF aliases. They are NOT Snowflake — they run on POSTGRES via
# asyncpg (`conn.fetch(...$1...)`), which returns LOWERCASE keys consumed by
# `TrainingEvent(**dict(r))`. Quoting them to satisfy the SF rule would UPPERCASE
# the keys and break the dict unpack. The one genuine SF-direct query in this file
# (/age-mix) must keep its aliases correct manually — the file-level skip is the
# only granularity the lint offers; prefer it over wrongly quoting Postgres aliases.
"""
Per-FieldSpecialist routes for specialist-360-api.

All routes:
  GET /v1/specialist/{id}                — full profile (cache-first)
  GET /v1/specialist/{id}/percentiles    — own-distribution P25/P50/P75
  GET /v1/specialist/{id}/violations     — penalty.event list (paginated)
  GET /v1/specialist/{id}/training       — academy_api learner enrollments (PW3 proxy)
  GET /v1/specialist/{id}/feedback       — LLM-picked best/worst quotes
  GET /v1/specialist/{id}/segments       — pediatric/geriatric segment stats (LEGACY — mat-view based, broken demographic coverage; see /age-mix)
  GET /v1/specialist/{id}/age-mix        — 3-bucket age distribution (SF-direct, 1h cache) — Mohan 2026-05-17 B43
  GET /v1/specialist/{id}/draws          — completed scorecard rows (paginated)
  GET /v1/specialist/_bulk               — batch profile fan-in (leaderboard)

Case-page consumers (§10b/10c/10d) — see routes/case_page_consumers.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import date, datetime, timezone
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.cache import (
    cache_key_percentiles,
    cache_key_profile,
    get_cached,
    set_cached,
)
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.models import (
    BulkProfileItem,
    BulkProfileResponse,
    DrawListResponse,
    DrawSummary,
    SpecialistIdentity,
    SpecialistProfile,
    FeedbackListResponse,
    FeedbackPick,
    PercentileWindow,
    SegmentStats,
    TrainingEvent,
    TrainingListResponse,
    TrainingResolution,
    TrainingTabResponse,
    ViolationEvent,
    ViolationListResponse,
)
from src.services.specialist_360_api.photo_store import apply_photo_overrides

router = APIRouter(tags=["specialist"])
log = logging.getLogger("specialist_360_api.routes.specialist")

_PAGE_SIZE = 20
_PROFILE_CACHE_TTL = 3600  # 1 hour (aligns with plan §8 Redis 1h TTL)
_PERCENTILE_CACHE_TTL = 3600  # same window
_CACHE_MAX_AGE_HOURS = 24  # profile_cache table staleness threshold


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


async def _fetch_identity(conn: Any, specialist_id: int) -> dict | None:
    """Read identity row from specialist.master. Returns None if not found.

    PII-A pass-2 fix 2026-05-14: strip raw PII columns. mobile_number, dob,
    address_line/city/state are no longer returned in the default payload —
    only the masked surrogates (mobile_last4, dob_year, address_city
    retained as it's coarse-geo, not full street). Full PII via
    POST /v1/specialist/{id}/reveal-pii (audit-logged via audit.log_reveal).
    """
    row = await conn.fetchrow(
        """
        SELECT specialist_id, emp_id, name_canonical,
               RIGHT(mobile_number, 4) AS MOBILE_LAST4,
               photo_url,
               EXTRACT(YEAR FROM dob)::int AS DOB_YEAR,
               doj, sub_function AS STRIPE_LEVEL, hub_id, hub_name, city_code,
               shift_name, employment_type, status, leaver_date,
               address_city, address_state, hmo_name
        FROM specialist.master
        WHERE specialist_id = $1
          AND is_deleted = FALSE
        """,
        specialist_id,
    )
    return (await apply_photo_overrides(conn, [row]))[0] if row else None


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id} — full profile                                            #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}",
    response_model=SpecialistProfile,
    summary="Full 360 profile for one FieldSpecialist",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_profile(
    specialist_id: int,
    fields: Optional[str] = Query(
        default=None,
        description="Comma-separated field groups: identity,percentiles,violations,training,feedback",
    ),
    conn: Any = Depends(get_db),
) -> SpecialistProfile:
    """
    Return full or partial 360 profile for one FieldSpecialist.

    Cache strategy (plan §4.6):
      1. Check in-memory cache (stub for Redis).
      2. Check specialist.profile_cache (Postgres denorm, refreshed nightly 04:45).
      3. Live compute from source tables if cache stale (>24h).
    """
    cache_key = cache_key_profile(specialist_id)
    cached = await get_cached(cache_key)
    if cached is not None:
        profile = SpecialistProfile.model_validate(cached)
        profile.identity = SpecialistIdentity(**(await apply_photo_overrides(conn, [profile.identity.model_dump()]))[0])
        return profile

    # Try profile_cache table
    cache_row = await conn.fetchrow(
        """
        SELECT payload, refreshed_at
        FROM specialist.profile_cache
        WHERE specialist_id = $1
        """,
        specialist_id,
    )
    if cache_row:
        age_hours = (datetime.now(tz=timezone.utc) - cache_row["refreshed_at"]).total_seconds() / 3600
        if age_hours < _CACHE_MAX_AGE_HOURS:
            payload = cache_row["payload"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            profile = SpecialistProfile.model_validate(payload)
            profile.identity = SpecialistIdentity(**(await apply_photo_overrides(conn, [profile.identity.model_dump()]))[0])
            await set_cached(cache_key, payload, ttl_seconds=_PROFILE_CACHE_TTL)
            return profile

    # Live compute
    identity_raw = await _fetch_identity(conn, specialist_id)
    if identity_raw is None:
        raise HTTPException(status_code=404, detail=f"FieldSpecialist {specialist_id} not found.")

    identity = SpecialistIdentity(**identity_raw)

    # Percentiles (both windows, always fetched for live compute).
    # vpp_per_1k column on the mat views is still there but no longer surfaced
    # (Mohan 2026-05-12: canonical VPP metric is vpp_painful_per_1000_* below).
    # SELECT explicit columns so we never pass vpp_per_1k into PercentileWindow.
    _PERC_COLS = (
        "specialist_id, nps_p25, nps_p50, nps_p75, "
        "ontime_minutes_p25, ontime_minutes_p50, ontime_minutes_p75, "
        "ontime_pct, refreshed_at"
    )
    perc_90d_row = await conn.fetchrow(
        f"SELECT {_PERC_COLS}, total_draws_90d " f"FROM specialist.distribution_90d WHERE specialist_id = $1",
        specialist_id,
    )
    perc_lt_row = await conn.fetchrow(
        f"SELECT {_PERC_COLS}, total_draws_lifetime " f"FROM specialist.distribution_lifetime WHERE specialist_id = $1",
        specialist_id,
    )

    def _to_percentile(row: Optional[dict], window: str) -> Optional[PercentileWindow]:
        if row is None:
            return None
        data = dict(row)
        total_draws = data.pop("total_draws_90d", None) or data.pop("total_draws_lifetime", None)
        return PercentileWindow(
            specialist_id=specialist_id,
            window=window,
            total_draws=total_draws,
            **{k: v for k, v in data.items() if k != "specialist_id"},
        )

    perc_90d = _to_percentile(perc_90d_row, "90d")
    perc_lt = _to_percentile(perc_lt_row, "lifetime")

    # Draw counts from mat views
    draw_90d = perc_90d.total_draws if perc_90d else None
    draw_lt = perc_lt.total_draws if perc_lt else None

    # VPP painful per 1000 (safety metric, migrations 036/037 + 135/136).
    # Read from the dedicated tables — refreshed nightly by
    # vpp_painful_per_1000_sync. CANONICAL since 2026-06-23: numerator = worst-3
    # painful (SCORECARD), denominator = completed draws (transaction_logs→TASKS),
    # i.e. the SAME query as the WBR sheet (src/lib/wbr_queries). NOT the old
    # SCORECARD-row COUNT(*) denominator (that drifted; see
    # memory/feedback_specialist360_vpp_must_match_wbr.md). Test/dummy FieldSpecialist filtered
    # at write-time by the worker.
    # Missing row → all three fields stay None (FieldSpecialist has no draws in window).
    vpp_painful_90d_row = await conn.fetchrow(
        """
        SELECT painful_count_90d,
               orders_completed_90d,
               vpp_painful_per_1000_90d
        FROM specialist.vpp_painful_per_1000_90d
        WHERE specialist_id = $1
        """,
        specialist_id,
    )
    vpp_painful_lt_row = await conn.fetchrow(
        """
        SELECT painful_count_lifetime,
               orders_completed_lifetime,
               vpp_painful_per_1000_lifetime
        FROM specialist.vpp_painful_per_1000_lifetime
        WHERE specialist_id = $1
        """,
        specialist_id,
    )
    vpp_painful_rate: Optional[float] = None
    vpp_painful_count: Optional[int] = None
    vpp_orders_completed: Optional[int] = None
    if vpp_painful_90d_row is not None:
        vpp_painful_count = vpp_painful_90d_row["painful_count_90d"]
        vpp_orders_completed = vpp_painful_90d_row["orders_completed_90d"]
        raw_rate = vpp_painful_90d_row["vpp_painful_per_1000_90d"]
        # NUMERIC(10,3) comes back as decimal.Decimal — cast to float for JSON.
        # NULL stays None (denominator was 0).
        vpp_painful_rate = float(raw_rate) if raw_rate is not None else None

    vpp_painful_rate_lt: Optional[float] = None
    vpp_painful_count_lt: Optional[int] = None
    vpp_orders_completed_lt: Optional[int] = None
    if vpp_painful_lt_row is not None:
        vpp_painful_count_lt = vpp_painful_lt_row["painful_count_lifetime"]
        vpp_orders_completed_lt = vpp_painful_lt_row["orders_completed_lifetime"]
        raw_rate_lt = vpp_painful_lt_row["vpp_painful_per_1000_lifetime"]
        vpp_painful_rate_lt = float(raw_rate_lt) if raw_rate_lt is not None else None

    # Determine which optional panels to include
    requested_fields: set[str] = set()
    if fields:
        requested_fields = {f.strip().lower() for f in fields.split(",")}

    violations = None
    training = None
    feedback = None

    if not fields or "violations" in requested_fields:
        v_rows = await conn.fetch(
            """
            SELECT penalty_event_id, specialist_id, penalty_date, category,
                   issue_type, reason, points, penalty_rs, request_id, is_active
            FROM penalty.event
            WHERE specialist_id IN (
                    SELECT specialist_id FROM specialist.person_link
                     WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
                  )
              AND is_active = TRUE
            ORDER BY penalty_date DESC
            LIMIT 50
            """,
            specialist_id,
        )
        violations = [ViolationEvent(**dict(r)) for r in v_rows]

    if not fields or "training" in requested_fields:
        # PW3 (2026-07-17): proxy academy_api (lld.md §10 path / PRD I4). No hand-rolled
        # training.mple_module_event SQL. Degraded empty if TrainingAcademy is down (SC-020).
        tab = await _fetch_training_tab(conn, specialist_id)
        training = tab.results

    if not fields or "feedback" in requested_fields:
        f_rows = await conn.fetch(
            """
            SELECT feedback_pick_id, specialist_id, kind, quote, request_id,
                   nps_score, feedback_date, picked_by_model
            FROM specialist.feedback_pick
            WHERE specialist_id IN (
                    SELECT specialist_id FROM specialist.person_link
                     WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
                  )
            ORDER BY picked_at DESC
            LIMIT 10
            """,
            specialist_id,
        )
        feedback = [FeedbackPick(**dict(r)) for r in f_rows]

    profile = SpecialistProfile(
        identity=identity,
        percentiles_90d=perc_90d,
        percentiles_lifetime=perc_lt,
        draw_count_90d=draw_90d,
        draw_count_lifetime=draw_lt,
        vpp_painful_per_1000_90d=vpp_painful_rate,
        vpp_painful_count_90d=vpp_painful_count,
        vpp_orders_completed_90d=vpp_orders_completed,
        vpp_painful_per_1000_lifetime=vpp_painful_rate_lt,
        vpp_painful_count_lifetime=vpp_painful_count_lt,
        vpp_orders_completed_lifetime=vpp_orders_completed_lt,
        violations=violations,
        training=training,
        feedback=feedback,
    )

    # mode="json" converts date / datetime fields to ISO-8601 strings so
    # json.dumps in cache.py doesn't choke. SpecialistProfile.model_validate
    # on the read path accepts ISO strings back into date fields.
    await set_cached(cache_key, profile.model_dump(mode="json"), ttl_seconds=_PROFILE_CACHE_TTL)
    return profile


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/percentiles                                               #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/percentiles",
    response_model=PercentileWindow,
    summary="Own-distribution P25/P50/P75 for one FieldSpecialist",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_percentiles(
    specialist_id: int,
    window: str = Query(default="90d", pattern="^(90d|lifetime)$"),
    conn: Any = Depends(get_db),
) -> PercentileWindow:
    """
    Return own-distribution NPS + VPP + on-time percentiles for the given window.

    Own-distribution: P25/P50/P75 of THIS FieldSpecialist's own order-level scores.
    NOT peer-percentile (that's /peer-percentile endpoint per plan §11).
    """
    cache_key = cache_key_percentiles(specialist_id, window)
    cached = await get_cached(cache_key)
    if cached is not None:
        return PercentileWindow.model_validate(cached)

    mv = "specialist.distribution_90d" if window == "90d" else "specialist.distribution_lifetime"
    total_draws_col = "total_draws_90d" if window == "90d" else "total_draws_lifetime"
    # Explicit column list — drops vpp_per_1k (2026-05-12: superseded by
    # SpecialistProfile.vpp_painful_per_1000_{window}). Mat-view column kept for
    # historical callers; this API surface is the canonical reader.
    row = await conn.fetchrow(
        f"""
        SELECT specialist_id, nps_p25, nps_p50, nps_p75,
               ontime_minutes_p25, ontime_minutes_p50, ontime_minutes_p75,
               ontime_pct, {total_draws_col}, refreshed_at
        FROM {mv} WHERE specialist_id = $1
        """,  # noqa: S608 — trusted constants
        specialist_id,
    )
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"No percentile data for FieldSpecialist {specialist_id} (window={window}). "
            "Mat view may not have refreshed yet.",
        )

    data = dict(row)
    # The total_draws column name differs between 90d and lifetime views
    total_draws = data.pop("total_draws_90d", None) or data.pop("total_draws_lifetime", None)

    result = PercentileWindow(
        specialist_id=specialist_id,
        window=window,
        total_draws=total_draws,
        **{k: v for k, v in data.items() if k not in ("specialist_id",)},
    )
    # mode="json" for date/datetime safety (defensive — PercentileWindow has
    # no date fields today but the contract is forward-compatible).
    await set_cached(cache_key, result.model_dump(mode="json"), ttl_seconds=_PERCENTILE_CACHE_TTL)
    return result


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/violations                                                #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/violations",
    response_model=ViolationListResponse,
    summary="Violation tile list from penalty.event",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_violations(
    specialist_id: int,
    source: Optional[str] = Query(default=None, description="Filter by source prefix"),
    domain: Optional[str] = Query(
        default=None,
        description="category filter: grooming|collection_sop|behavioural|inventory|store_handling",
    ),
    page: int = Query(default=1, ge=1),
    # 2026-05-17 B41 — caller-supplied page_size up to 500. E2 sidebar wants
    # the FULL list ("all violations we know of"); default 20 preserved for
    # any sibling that depends on it.
    page_size: int = Query(default=_PAGE_SIZE, ge=1, le=500),
    conn: Any = Depends(get_db),
) -> ViolationListResponse:
    """
    Return paginated violations for one FieldSpecialist from penalty.event.

    Per plan §18.10: each tile reads category-filtered rows ordered by date DESC.
    source= can be 'scheduler:SPECIALIST_PENALTY' or 'gsheet:...' for provenance filter.
    """
    offset = (page - 1) * page_size

    # Build parameterised WHERE clause. Person-link expansion (mig 107):
    # roll up violations across sibling specialist_ids for grouped persons.
    # Singletons collapse to their single self-row from specialist.person_link.
    wheres = [
        "specialist_id IN (SELECT specialist_id FROM specialist.person_link "
        "WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1))",
        "is_active = TRUE",
    ]
    params: list[Any] = [specialist_id]

    if domain:
        params.append(domain)
        wheres.append(f"category = ${len(params)}")

    if source:
        params.append(f"{source}%")
        wheres.append(f"source LIKE ${len(params)}")

    where_clause = " AND ".join(wheres)

    count_row = await conn.fetchrow(
        f"SELECT COUNT(*) AS N FROM penalty.event WHERE {where_clause}",  # noqa: S608
        *params,
    )
    total = count_row["n"] if count_row else 0

    params.extend([page_size, offset])
    rows = await conn.fetch(
        f"""
        SELECT penalty_event_id, specialist_id, penalty_date, category, issue_type,
               reason, points, penalty_rs, request_id, is_active
        FROM penalty.event
        WHERE {where_clause}
        ORDER BY penalty_date DESC
        LIMIT ${len(params) - 1} OFFSET ${len(params)}
        """,  # noqa: S608
        *params,
    )

    return ViolationListResponse(
        specialist_id=specialist_id,
        total=total,
        page=page,
        page_size=page_size,
        results=[ViolationEvent(**dict(r)) for r in rows],
    )


# --------------------------------------------------------------------------- #
# PW3 helpers — academy_api proxy (lld.md §10 path shape; repo auth header)    #
# --------------------------------------------------------------------------- #

_ACADEMY_TIMEOUT_S = 5.0
_ACADEMY_DEFAULT_URL = "http://academy-api:8024"


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    """Parse ISO-8601 datetime from TrainingAcademy JSON; None-safe."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _parse_iso_date(value: Any) -> Optional[date]:
    """Parse ISO date (YYYY-MM-DD) from TrainingAcademy JSON; None-safe."""
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _enrollment_events(
    specialist_id: int,
    enrollments: list[dict],
    default_status: str,
) -> list[TrainingEvent]:
    """Project one LLD §1.6 enrollment bucket → legacy TrainingEvent rows.

    Grain: one TrainingEvent per ScoreDetail when scores exist (matches the
    historical mple_module_event per-module row the E2Profile list expects);
    otherwise one row per enrollment (Assigned / empty-scores courses).
    """
    events: list[TrainingEvent] = []
    for enr in enrollments or []:
        if not isinstance(enr, dict):
            continue
        training_id = str(enr.get("training_id") or "")
        training_name = str(enr.get("training_name") or "")
        assigned_at = _parse_iso_dt(enr.get("assigned_at"))
        completed_at = _parse_iso_dt(enr.get("completed_at"))
        avg_score = enr.get("avg_score")
        scores = enr.get("scores") or []
        if not scores:
            events.append(
                TrainingEvent(
                    training_event_id=0,
                    specialist_id=specialist_id,
                    course_id=training_id,
                    course_name=training_name,
                    course_kind="course",
                    status=default_status,
                    assigned_at=assigned_at,
                    completed_at=completed_at,
                    posteval_score=float(avg_score) if avg_score is not None else None,
                    next_refresher_at=None,
                )
            )
            continue
        for sc in scores:
            if not isinstance(sc, dict):
                continue
            sc_completed = _parse_iso_dt(sc.get("completed_at"))
            sc_score = sc.get("score")
            events.append(
                TrainingEvent(
                    training_event_id=0,
                    specialist_id=specialist_id,
                    course_id=training_id,
                    course_name=str(sc.get("module_name") or training_name),
                    course_kind=str(sc.get("module_type") or "course"),
                    status=("completed" if sc_completed is not None else default_status),
                    assigned_at=assigned_at,
                    completed_at=sc_completed,
                    posteval_score=float(sc_score) if sc_score is not None else None,
                    next_refresher_at=None,
                )
            )
    return events


def _map_learner_to_tab(
    specialist_id: int,
    employee_code: str,
    profile: dict,
    *,
    degraded: bool = False,
) -> TrainingTabResponse:
    """Map TrainingAcademy LearnerProfileResponse JSON → TrainingTabResponse (lld §1.6→§10 name)."""
    completed = list(profile.get("enrollments_completed") or [])
    in_progress = list(profile.get("enrollments_in_progress") or [])
    not_started = list(profile.get("enrollments_not_started") or [])
    results: list[TrainingEvent] = []
    results.extend(_enrollment_events(specialist_id, completed, "completed"))
    results.extend(_enrollment_events(specialist_id, in_progress, "in_progress"))
    results.extend(_enrollment_events(specialist_id, not_started, "assigned"))
    raw_pct = profile.get("completion_pct")
    try:
        completion_pct = float(raw_pct) if raw_pct is not None else 0.0
    except (TypeError, ValueError):
        completion_pct = 0.0
    return TrainingTabResponse(
        specialist_id=specialist_id,
        employee_code=employee_code,
        completion_pct=completion_pct,
        enrollments_completed=completed,
        enrollments_in_progress=in_progress,
        enrollments_not_started=not_started,
        last_synced_at=_parse_iso_dt(profile.get("last_synced_at")),
        degraded=degraded,
        results=results,
    )


async def _fetch_training_tab(conn: Any, specialist_id: int) -> TrainingTabResponse:
    """Resolve emp_id → call academy_api /learner/{employee_code} → TrainingTabResponse.

    Auth (REPO CONTRACT — intentional LLD §10 divergence):
      header  X-Internal-Key
      env     VOC_CT_INTERNAL_API_KEY
      source  src/shared/middleware.py + C11 deps
    LLD §10's Authorization: Bearer / INTERNAL_ACADEMY_KEY sketch is NOT used.
    Base URL: ACADEMY_API_URL env (default http://academy-api:8024).
    Degraded empty on transport error / non-200 (SC-020 — never break FieldSpecialist profile).
    404 from TrainingAcademy → empty non-degraded (learner not in registry yet).
    """
    emp_code = await conn.fetchval(
        "SELECT emp_id FROM specialist.master " "WHERE specialist_id = $1 AND is_deleted = FALSE",
        specialist_id,
    )
    if not emp_code:
        # Unknown FieldSpecialist OR no emp_id link → empty tab (not a 404 on the training
        # surface; the identity route already 404s the profile itself).
        #
        # spec 215 Phase 1 (2026-08-14): this used to return degraded=False,
        # which asserts "this person has no training" when what we actually know
        # is "we could not resolve this person to a learner record". Measured: 1
        # in 4 learners with real training do not resolve, so that assertion was
        # wrong on ~25% of pages — shown to an associate deciding whether a
        # complaint is a training gap. NOT_RESOLVED keeps the two apart.
        return TrainingTabResponse(
            specialist_id=specialist_id,
            employee_code="",
            degraded=False,
            resolution=TrainingResolution.NOT_RESOLVED,
            results=[],
        )

    key = os.getenv("VOC_CT_INTERNAL_API_KEY", "")
    base = os.getenv("ACADEMY_API_URL", _ACADEMY_DEFAULT_URL).rstrip("/")
    url = f"{base}/v1/TrainingAcademy/learner/{emp_code}"
    headers = {"X-Internal-Key": key}

    try:
        async with httpx.AsyncClient(timeout=_ACADEMY_TIMEOUT_S) as client:
            resp = await client.get(url, headers=headers)
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        # No PII in logs — specialist_id + error class only.
        log.warning(
            "pw3_academy_proxy_transport specialist_id=%s err=%s",
            specialist_id,
            type(exc).__name__,
        )
        return TrainingTabResponse(
            specialist_id=specialist_id,
            employee_code=str(emp_code),
            degraded=True,
            resolution=TrainingResolution.LOOKUP_FAILED,
            results=[],
        )

    if resp.status_code == 404:
        # spec 215: TrainingAcademy has no learner for this employee_code. That is an
        # unresolved identity, not a person who did no training — the previous
        # degraded=False here asserted the latter.
        return TrainingTabResponse(
            specialist_id=specialist_id,
            employee_code=str(emp_code),
            degraded=False,
            resolution=TrainingResolution.NOT_RESOLVED,
            results=[],
        )
    if resp.status_code != 200:
        log.warning(
            "pw3_academy_proxy_http specialist_id=%s status=%s",
            specialist_id,
            resp.status_code,
        )
        return TrainingTabResponse(
            specialist_id=specialist_id,
            employee_code=str(emp_code),
            degraded=True,
            resolution=TrainingResolution.LOOKUP_FAILED,
            results=[],
        )

    try:
        profile = resp.json()
    except ValueError:
        log.warning("pw3_academy_proxy_bad_json specialist_id=%s", specialist_id)
        return TrainingTabResponse(
            specialist_id=specialist_id,
            employee_code=str(emp_code),
            degraded=True,
            resolution=TrainingResolution.LOOKUP_FAILED,
            results=[],
        )
    if not isinstance(profile, dict):
        return TrainingTabResponse(
            specialist_id=specialist_id,
            employee_code=str(emp_code),
            degraded=True,
            resolution=TrainingResolution.LOOKUP_FAILED,
            results=[],
        )
    return _map_learner_to_tab(specialist_id, str(emp_code), profile, degraded=False)


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/training                                                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/training",
    response_model=TrainingListResponse,
    summary="Training events via academy_api learner profile (PW3)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_training(
    specialist_id: int,
    status: Optional[str] = Query(
        default=None,
        description="Filter: overdue|upcoming|completed|assigned|in_progress|failed",
    ),
    conn: Any = Depends(get_db),
) -> TrainingListResponse:
    """Return training events for one FieldSpecialist, optionally filtered by status.

    PW3 (2026-07-17): proxies academy_api GET /v1/TrainingAcademy/learner/{employee_code}
    (lld.md §10 path shape; PRD I4 / SC-020). Resolves employee_code from
    specialist.master.emp_id. Auth header = X-Internal-Key (repo contract; NOT
    LLD §10 Bearer sketch). Maps LearnerProfileResponse enrollments →
    TrainingTabResponse → legacy TrainingListResponse wire (E2Profile
    SpecialistTrainingResponse unchanged). Empty list if learner unknown, emp_id
    missing, or TrainingAcademy degraded.
    """
    tab = await _fetch_training_tab(conn, specialist_id)
    results = tab.results
    if status:
        results = [e for e in results if e.status == status]
    # spec 215 Phase 1: resolution + degraded ride the wire. Dropping them here
    # is what made "no training" and "not resolved" indistinguishable to the UI.
    return TrainingListResponse(
        specialist_id=specialist_id,
        count=len(results),
        results=results,
        resolution=tab.resolution,
        degraded=tab.degraded,
    )


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/feedback                                                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/feedback",
    response_model=FeedbackListResponse,
    summary="LLM-picked best/worst feedback quotes",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_feedback(
    specialist_id: int,
    kind: Optional[str] = Query(default=None, description="Filter: best|worst"),
    conn: Any = Depends(get_db),
) -> FeedbackListResponse:
    """
    Return LLM-picked best/worst feedback quotes from specialist.feedback_pick.

    One best + one worst per FieldSpecialist per day (nightly Haiku batch, plan §9).
    Empty list if feedback_pick_worker has not yet run.
    """
    params: list[Any] = [specialist_id]
    # Person-link expansion (mig 107): roll up feedback picks across rejoin siblings.
    where = (
        "WHERE specialist_id IN ("
        "SELECT specialist_id FROM specialist.person_link "
        "WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1))"
    )
    if kind:
        params.append(kind)
        where += f" AND kind = ${len(params)}"

    rows = await conn.fetch(
        f"""
        SELECT feedback_pick_id, specialist_id, kind, quote, request_id,
               nps_score, feedback_date, picked_by_model
        FROM specialist.feedback_pick
        {where}
        ORDER BY picked_at DESC
        LIMIT 30
        """,  # noqa: S608
        *params,
    )

    return FeedbackListResponse(
        specialist_id=specialist_id,
        kind=kind,
        count=len(rows),
        results=[FeedbackPick(**dict(r)) for r in rows],
    )


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/segments                                                  #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/segments",
    response_model=SegmentStats,
    summary="Pediatric/geriatric segment stats from mat views",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_segments(
    specialist_id: int,
    segment: str = Query(description="pediatric|geriatric"),
    window: str = Query(default="90d", pattern="^(90d|lifetime)$"),
    conn: Any = Depends(get_db),
) -> SegmentStats:
    """
    Return draw count + VPP% + NPS avg for one FieldSpecialist in a patient segment.

    Source: specialist.distribution_segment_<segment>_<window> materialized view.
    Returns 404 if FieldSpecialist has no draws in the requested segment/window.
    """
    if segment not in ("pediatric", "geriatric"):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid segment '{segment}'. Must be 'pediatric' or 'geriatric'.",
        )

    mv = f"specialist.distribution_segment_{segment}_{window}"
    row = await conn.fetchrow(
        f"SELECT * FROM {mv} WHERE specialist_id = $1",  # noqa: S608
        specialist_id,
    )
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"No {segment} segment data for FieldSpecialist {specialist_id} (window={window}).",
        )

    data = dict(row)
    return SegmentStats(
        specialist_id=specialist_id,
        segment=segment,
        window=window,
        draws=data.get("draws"),
        vpp_pct=data.get("vpp_pct"),
        nps_avg=data.get("nps_avg"),
        refreshed_at=data.get("refreshed_at"),
    )


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/draws                                                     #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/{specialist_id}/draws",
    response_model=DrawListResponse,
    summary="Completed scorecard draws for one FieldSpecialist",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_draws(
    specialist_id: int,
    window: Optional[str] = Query(
        default=None,
        description="Optional window: '90d' restricts to last 90 days",
    ),
    page: int = Query(default=1, ge=1),
    conn: Any = Depends(get_db),
) -> DrawListResponse:
    """
    Return paginated completed draws (task_status=3) for one FieldSpecialist.

    Each draw row includes request_id (the canonical spine per plan §7)
    so the UI can deep-link to /v1/draw/{request_id}.
    """
    offset = (page - 1) * _PAGE_SIZE
    params: list[Any] = [specialist_id]
    where = "WHERE s.specialist_id = $1 AND s.task_status = 3 AND s.deleted_at_sf IS NULL"

    if window == "90d":
        where += " AND s.created_at_sf >= NOW() - INTERVAL '90 days'"

    count_row = await conn.fetchrow(
        f"SELECT COUNT(*) AS N FROM specialist.scorecard s {where}",  # noqa: S608
        *params,
    )
    total = count_row["n"] if count_row else 0

    params.extend([_PAGE_SIZE, offset])
    # Ax7 P1 drive-by fix 2026-05-20: patient_name is customer PII (per
    # feedback_hmo_email_not_pii.md). Default response now returns first-
    # initial only. Full name is available via the audit-logged customer-PII
    # reveal flow on the case page.
    rows = await conn.fetch(
        f"""
        SELECT s.request_id, s.specialist_id,
               CASE WHEN s.patient_name IS NOT NULL AND s.patient_name <> ''
                    THEN LEFT(s.patient_name, 1) || '.'
                    ELSE NULL
               END AS PATIENT_NAME,
               s.scheduled_at,
               s.arrived_time, s.vpp_pain_flag, s.created_at_sf
        FROM specialist.scorecard s
        {where}
        ORDER BY s.created_at_sf DESC
        LIMIT ${len(params) - 1} OFFSET ${len(params)}
        """,  # noqa: S608
        *params,
    )

    return DrawListResponse(
        specialist_id=specialist_id,
        total=total,
        page=page,
        page_size=_PAGE_SIZE,
        results=[DrawSummary(**dict(r)) for r in rows],
    )


# --------------------------------------------------------------------------- #
# GET /v1/specialist/{id}/age-mix                                                   #
# --------------------------------------------------------------------------- #
# 2026-05-17 B43 — Mohan, after the audit caught the segment mat views were
# 99.7% incomplete (only 12 of 3882 PG scorecard rows joined demographics for
# E592; SF has 4053 distinct draws), asked for the truth direct from raw SF.
#
# This endpoint queries GOLD.LOGISTICS.SPECIALIST_SCORECARD inline (no PG mat view
# dependency) so coverage matches Snowflake source-of-truth regardless of PG
# backfill state. Cached 1h in Redis so the per-page-load SF cost is amortised.

_AGE_MIX_CACHE_TTL = 3600  # 1 hour; cache key includes specialist_id + window


def _agemix_cache_key(specialist_id: int, window: str) -> str:
    return f"agemix:e{specialist_id}:{window}"


@router.get(
    "/v1/specialist/{specialist_id}/age-mix",
    summary="3-bucket patient age distribution (child<12 · adult 12-60 · senior>60)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_age_mix(
    specialist_id: int,
    window: str = Query(default="lifetime", pattern="^(lifetime|90d)$"),
    conn: Any = Depends(get_db),
) -> dict:
    """
    Return draws + NPS avg + VPP /1k orders for each of 3 patient-age buckets:
      child (<12), adult (12-60 inclusive), senior (>60).

    Source-of-truth: GOLD.LOGISTICS.SPECIALIST_SCORECARD (raw, distinct request_id)
    JOINed to GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES for NPS + painful count.
    The dedup CTE collapses multi-status scorecard rows to one per request, so
    "draws" matches the canonical distinct-request count.

    Output shape:
      {
        "specialist_id": 592, "window": "lifetime", "refreshed_at": "<iso>",
        "buckets": [
          {"bucket": "child",  "draws": 131,  "nps_avg": 5.00, "vpp_per_1k": 0.0},
          {"bucket": "adult",  "draws": 3343, "nps_avg": 4.93, "vpp_per_1k": 3.3},
          {"bucket": "senior", "draws": 579,  "nps_avg": 4.93, "vpp_per_1k": 5.2}
        ]
      }
    """
    # Person-link expansion (mig 107): roll up draws + VPP across rejoin siblings.
    # Pre-lookup PG sibling set, then substitute into SF query as SPECIALIST_ID IN (..).
    # Singleton specialist produce a 1-element set (no change in behavior).
    sib_rows = await conn.fetch(
        """
        SELECT specialist_id FROM specialist.person_link
         WHERE person_id = (SELECT person_id FROM specialist.person_link WHERE specialist_id = $1)
         ORDER BY specialist_id
        """,
        specialist_id,
    )
    specialist_id_list = [int(r["specialist_id"]) for r in sib_rows] or [int(specialist_id)]
    # Stable cache key: shared across all siblings of the same person.
    sib_key = "_".join(str(x) for x in specialist_id_list)
    cache_key = f"agemix:person:{sib_key}:{window}"
    cached = await get_cached(cache_key)
    if cached:
        return cached

    # SF client — instantiated per-request; auth via env (same pattern as workers).
    from src.lib.snowflake_client import SnowflakeClient

    sf = SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ["SNOWFLAKE_WAREHOUSE"],
        role=os.environ["SNOWFLAKE_ROLE"],
    )

    # Build SPECIALIST_ID list for SF. Pure-int parameter substitution; safe.
    em_in = ",".join(str(int(x)) for x in specialist_id_list)
    window_clause = "" if window == "lifetime" else ("AND s.CREATED_AT >= DATEADD(day, -90, CURRENT_TIMESTAMP())")

    sql = f"""
        WITH e_requests AS (
          -- 2026-05-17 v3 — Mohan: a request can have multiple ORDERS, and
          -- each order strictly maps to one patient and is one draw. So:
          --   draws = COUNT(*) on STAGING.PROD_ORDER_DB.ORDERS joined to the
          --   specialist's completed scorecard requests.
          -- Verified BLR1000101 (E1003): ORDERS has 4 rows (PatientA ×2
          -- + PatientB + PatientC) → 4 draws; previous patient-distinct logic
          -- collapsed to 3, scorecard-row count inflated to 6.
          --
          -- ORDERS.REQUEST_ID is numeric ('1000101'), scorecard prefixes
          -- with city ('BLR1000101'). Strip the prefix with REGEXP.
          SELECT DISTINCT REGEXP_REPLACE(REQUEST_ID, '^[A-Z]+', '') AS REQUEST_ID_NUM,
                          REQUEST_ID AS SCORECARD_REQUEST_ID
          FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
          WHERE SPECIALIST_ID IN ({em_in})
            AND TASK_STATUS = 3
            AND DELETED_AT IS NULL
            {window_clause.replace('s.', '')}
        ),
        base AS (
          -- One row per ORDERS row (=1 draw per Mohan's spec).
          -- Inner join naturally drops scorecard requests that have no
          -- completed-order entry in OMS.
          SELECT o.REQUEST_ID, o.PATIENT_AGE,
                 e.SCORECARD_REQUEST_ID,
            CASE
              WHEN o.PATIENT_AGE < 12 THEN 'child'
              WHEN o.PATIENT_AGE > 60 THEN 'senior'
              ELSE 'adult'
            END AS BUCKET
          FROM STAGING.PROD_ORDER_DB.ORDERS o
          JOIN e_requests e ON e.REQUEST_ID_NUM = o.REQUEST_ID
          WHERE o.STATUS = 6 AND o.PATIENT_AGE IS NOT NULL
        ),
        nps_per_req AS (
          SELECT REQUEST_ID,
                 AVG(SPECIALIST_NPS)::FLOAT AS NPS_AVG_REQ,
                 -- VPP = worst-3 Wong-Baker tiers ONLY (canonical, matches WBR +
                 -- src/lib/wbr_queries.PAINFUL_TIERS). The two milder tiers
                 -- (HurtsALittle/HurtsALittleMore) are NOT painful — including
                 -- them over-counted age-bucket VPP (fixed 2026-06-23).
                 MAX(CASE WHEN SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN
                        ('HurtsEvenMore','HurtsWholeLot','HurtsWorst')
                        THEN 1 ELSE 0 END) AS PAINFUL_FLAG
          FROM GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES
          WHERE SPECIALIST_ID IN ({em_in}) AND COMPLETED_AT IS NOT NULL
          GROUP BY REQUEST_ID
        )
        SELECT b.bucket,
               COUNT(*) AS DRAWS,
               AVG(n.nps_avg_req)::FLOAT AS NPS_AVG,
               SUM(COALESCE(n.painful_flag, 0)) AS PAINFUL_COUNT
        FROM base b
        LEFT JOIN nps_per_req n ON n.REQUEST_ID = b.SCORECARD_REQUEST_ID
        GROUP BY b.bucket
    """  # noqa: S608

    try:
        # C2: sync Snowflake query off the event loop (caught by async-blocking-io lint).
        result = await asyncio.to_thread(sf.query, sql, timeout_s=30)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"snowflake query failed: {e!s}") from e

    # Ensure all 3 buckets appear, even if SF returns 0 rows for one.
    buckets_map = {"child": None, "adult": None, "senior": None}
    total_painful = 0
    for row in result.rows:
        bucket, draws, nps, painful = row
        d = int(draws)
        total_painful += int(painful or 0)
        buckets_map[bucket] = {
            "bucket": bucket,
            "draws": d,
            "nps_avg": round(float(nps), 2) if nps not in (None, "") else None,
            "vpp_per_1k": round(1000.0 * int(painful) / d, 1) if d > 0 else None,
        }
    buckets = []
    for k in ("child", "adult", "senior"):
        buckets.append(buckets_map[k] or {"bucket": k, "draws": 0, "nps_avg": None, "vpp_per_1k": None})

    # 2026-05-17 — total_orders + vpp_per_1k at the top level. These are the
    # canonical "draws" and VPP/1k that the chip and frontend should consume,
    # replacing the journey-based (=per-request) counts which under-count
    # when a request has multiple ORDERS rows (multi-test family bookings).
    total_orders = sum(b["draws"] for b in buckets)
    top_vpp_per_1k = round(1000.0 * total_painful / total_orders, 1) if total_orders > 0 else None

    payload = {
        "specialist_id": specialist_id,
        "window": window,
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "total_orders": total_orders,
        "painful_count": total_painful,
        "vpp_per_1k_orders": top_vpp_per_1k,
        "buckets": buckets,
    }
    await set_cached(cache_key, payload, ttl_seconds=_AGE_MIX_CACHE_TTL)
    return payload


# --------------------------------------------------------------------------- #
# GET /v1/specialist/_bulk                                                          #
# --------------------------------------------------------------------------- #


@router.get(
    "/v1/specialist/_bulk",
    response_model=BulkProfileResponse,
    summary="Batch profile fan-in for leaderboard (max 100 IDs)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_bulk(
    ids: str = Query(description="Comma-separated specialist_ids, max 100"),
    conn: Any = Depends(get_db),
) -> BulkProfileResponse:
    """
    Return lightweight profiles for up to 100 FieldSpecialist IDs in a single query.

    Designed for hub leaderboard fan-in — avoids N+1 per plan §5.
    Returns only publicly safe fields (no PII).
    """
    id_strs = [s.strip() for s in ids.split(",") if s.strip()]
    if not id_strs:
        raise HTTPException(status_code=422, detail="No IDs provided.")
    if len(id_strs) > 100:
        raise HTTPException(status_code=422, detail="Max 100 IDs per bulk request.")

    try:
        id_list = [int(i) for i in id_strs]
    except ValueError:
        raise HTTPException(status_code=422, detail="All IDs must be integers.")

    rows = await conn.fetch(
        """
        SELECT m.specialist_id, m.name_canonical, m.hub_name, m.city_code,
               m.sub_function AS STRIPE_LEVEL, m.status, m.photo_url,
               d.total_draws_90d, d.ontime_pct, d.nps_p50
        FROM specialist.master m
        LEFT JOIN specialist.distribution_90d d ON d.specialist_id = m.specialist_id
        WHERE m.specialist_id = ANY($1)
          AND m.is_deleted = FALSE
        """,
        id_list,
    )

    return BulkProfileResponse(
        count=len(rows),
        results=[BulkProfileItem(**r) for r in await apply_photo_overrides(conn, rows)],
    )


# --------------------------------------------------------------------------- #
# GET /v2/specialist/{id}/profile_range                                             #
# --------------------------------------------------------------------------- #
# Mohan 2026-05-20 — "Need custom date option to track any medic's performance
# for a particular period. Total collections, VPPs, MP, NPS, customer feedbacks
# for that particular date range gets populated."
#
# Live aggregation (no mat-view fallback — custom ranges can't reuse 90d/lifetime
# pre-computes). Hard-capped at 365 days to prevent runaway scans on scorecard.
# Returns same metric shape as the 90d/lifetime panels on /v1/specialist/{id}, plus
# a feedback comments sample (top-10 most-recent non-null NPS comments in range).

_PROFILE_RANGE_MAX_DAYS = 365


@router.get(
    "/v2/specialist/{specialist_id}/profile_range",
    summary="Custom-date-range performance for one FieldSpecialist (collections/VPP/MP/NPS/feedback)",
    dependencies=[Depends(verify_internal_key)],
)
async def get_specialist_profile_range(
    specialist_id: int,
    from_date: str = Query(
        alias="from",
        description="Start of window, inclusive (YYYY-MM-DD).",
    ),
    to_date: str = Query(
        alias="to",
        description="End of window, inclusive (YYYY-MM-DD).",
    ),
    feedback_limit: int = Query(
        default=10,
        ge=0,
        le=50,
        description="How many most-recent NPS comments to return alongside aggregates.",
    ),
    conn: Any = Depends(get_db),
) -> dict:
    """
    Live-aggregate per-FieldSpecialist metrics for a caller-supplied date window.

    Returns one JSON document:
      {
        "specialist_id": ..., "from": "YYYY-MM-DD", "to": "YYYY-MM-DD",
        "days_in_window": ...,
        "identity": { emp_id, name, hub_name, city_code, status, doj },
        "metrics": {
            "collections": int,
            "vpp_painful_count": int,
            "vpp_per_1000": float | None,
            "mp_count": int,
            "mp_per_1000": float | None,
            "nps_surveys": int,
            "nps_avg": float | None,
            "voc_complaints_count": int
        },
        "feedback_comments": [
          {"completed_at": "...", "nps": 5, "comment": "..."}
        ]
      }

    Hard gate: (to - from) ≤ 365 days. > 365 → HTTP 400. Custom ranges hit
    scorecard.response + nps.response + voc_complaints.case live (no mat-view
    pre-compute). Index assumptions: scorecard(specialist_id, created_at_sf),
    nps.response(specialist_id, completed_at), voc_complaints.case(specialist_id).
    """
    # Parse + validate dates
    try:
        d_from = date.fromisoformat(from_date)
        d_to = date.fromisoformat(to_date)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"from/to must be YYYY-MM-DD ({exc})",
        ) from exc

    if d_to < d_from:
        raise HTTPException(status_code=400, detail="to must be >= from")
    span = (d_to - d_from).days
    if span > _PROFILE_RANGE_MAX_DAYS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"window {span}d exceeds max {_PROFILE_RANGE_MAX_DAYS}d. "
                f"Pick a narrower range or use /v1/specialist/{{id}} (90d/lifetime)."
            ),
        )

    # Identity gate (404 if unknown specialist)
    identity_raw = await _fetch_identity(conn, specialist_id)
    if identity_raw is None:
        raise HTTPException(status_code=404, detail=f"FieldSpecialist {specialist_id} not found.")

    # Use inclusive-end pattern: created_at_sf >= from AND created_at_sf < to+1
    # so a same-day from==to query catches that whole day's rows.
    # asyncpg accepts date objects directly.
    d_to_excl = d_to.fromordinal(d_to.toordinal() + 1)

    # ---- Aggregates — 4 parallel queries via gather not strictly needed
    # here (single conn), so run sequentially. Each query indexed on
    # (specialist_id, <date_col>) — should return in <100ms for 365d windows.

    # DISTINCT request_id: specialist.scorecard mirrors SPECIALIST_SCORECARD which has N
    # rows per request (one per test line). Per-row COUNT over-counts both the
    # denominator and painful. Distinct-request matches the canonical 90d/lifetime
    # grain so a custom 90d range agrees with the 90d chip (fixed 2026-06-23).
    collections_row = await conn.fetchrow(
        """
        SELECT COUNT(DISTINCT s.request_id) AS COLLECTIONS,
               COUNT(DISTINCT s.request_id) FILTER (WHERE s.vpp_pain_flag IS TRUE)
                   AS VPP_PAINFUL_COUNT
          FROM specialist.scorecard s
         WHERE s.specialist_id = $1
           AND s.task_status = 3
           AND s.deleted_at_sf IS NULL
           AND s.created_at_sf >= $2
           AND s.created_at_sf < $3
        """,
        specialist_id,
        d_from,
        d_to_excl,
    )
    collections = int(collections_row["collections"] or 0)
    vpp_painful_count = int(collections_row["vpp_painful_count"] or 0)
    vpp_per_1000 = round(1000.0 * vpp_painful_count / collections, 1) if collections > 0 else None

    # Per-metric gates: NPS surveys/avg window on completed_at + nps NOT NULL;
    # multi-prick windows on source_created_at (survey CREATED_AT) with no nps gate.
    nps_row = await conn.fetchrow(
        """
        SELECT COUNT(DISTINCT r.request_id) FILTER (
                 WHERE nps IS NOT NULL
                   AND r.completed_at >= $2 AND r.completed_at < $3
               ) AS NPS_SURVEYS,
               AVG(nps) FILTER (
                 WHERE nps IS NOT NULL
                   AND r.completed_at >= $2 AND r.completed_at < $3
               )::numeric(10,2) AS NPS_AVG,
               COUNT(DISTINCT r.request_id) FILTER (
                 WHERE is_multi_prick IS TRUE
                   AND r.source_created_at >= $2 AND r.source_created_at < $3
               ) AS MP_COUNT
          FROM nps.response_live r
         WHERE r.specialist_id = $1
           AND (
             (r.completed_at >= $2 AND r.completed_at < $3)
             OR (r.source_created_at >= $2 AND r.source_created_at < $3)
           )
        """,
        specialist_id,
        d_from,
        d_to_excl,
    )
    nps_surveys = int(nps_row["nps_surveys"] or 0)
    nps_avg_raw = nps_row["nps_avg"]
    nps_avg = float(nps_avg_raw) if nps_avg_raw is not None else None
    mp_count = int(nps_row["mp_count"] or 0)
    # MP /1000 uses collections (orders) as denominator — same convention as VPP.
    mp_per_1000 = round(1000.0 * mp_count / collections, 1) if collections > 0 else None

    voc_row = await conn.fetchrow(
        """
        SELECT COUNT(*) AS N
          FROM voc_complaints.case vc
         WHERE vc.specialist_id = $1
           AND vc.received_at >= $2
           AND vc.received_at < $3
        """,
        specialist_id,
        d_from,
        d_to_excl,
    )
    voc_complaints_count = int(voc_row["n"] or 0)

    feedback_rows: list[dict[str, Any]] = []
    if feedback_limit > 0:
        f_rows = await conn.fetch(
            """
            SELECT r.completed_at, r.nps, r.feedback_comments AS COMMENT_TEXT
              FROM nps.response_live r
             WHERE r.specialist_id = $1
               AND r.completed_at >= $2
               AND r.completed_at < $3
               AND r.has_comment = TRUE
             ORDER BY r.completed_at DESC
             LIMIT $4
            """,
            specialist_id,
            d_from,
            d_to_excl,
            feedback_limit,
        )
        feedback_rows = [
            {
                "completed_at": (row["completed_at"].isoformat() if row["completed_at"] else None),
                "nps": int(row["nps"]) if row["nps"] is not None else None,
                "comment": row["comment_text"],
            }
            for row in f_rows
        ]

    return {
        "specialist_id": specialist_id,
        "from": d_from.isoformat(),
        "to": d_to.isoformat(),
        "days_in_window": span + 1,  # inclusive both ends
        "identity": {
            "emp_id": identity_raw.get("emp_id"),
            "name": identity_raw.get("name_canonical"),
            "hub_name": identity_raw.get("hub_name"),
            "city_code": identity_raw.get("city_code"),
            "status": identity_raw.get("status"),
            "doj": (identity_raw["doj"].isoformat() if identity_raw.get("doj") else None),
        },
        "metrics": {
            "collections": collections,
            "vpp_painful_count": vpp_painful_count,
            "vpp_per_1000": vpp_per_1000,
            "mp_count": mp_count,
            "mp_per_1000": mp_per_1000,
            "nps_surveys": nps_surveys,
            "nps_avg": nps_avg,
            "voc_complaints_count": voc_complaints_count,
        },
        "feedback_comments": feedback_rows,
    }
