"""
Search routes for specialist-360-api.

GET /v1/specialist/_search — auto-detect query type OR explicit field params.

Auto-detect dispatch table (plan §6):
  E<digits> | pure BIGINT → specialist_id exact
  EMP<digits>             → emp_id exact
  REQ<digits>             → request_id 2-hop join
  10-digit string         → mobile_number exact
  4-digit string          → mobile_number last-4
  2+ alpha chars          → name_canonical trigram + hub_name fuzzy

All routes protected by X-Internal-Key (machine + human UI both pass it).
"""

from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.deps import get_db
from src.services.specialist_360_api.models import SearchResponse, SearchResult
from src.services.specialist_360_api.photo_store import apply_photo_overrides

router = APIRouter(tags=["search"])

# ---------------------------------------------------------------------------
# Auto-detect patterns (per plan §6)
# ---------------------------------------------------------------------------
# 2026-05-17 E1-search v3 (Mohan: "you can't search using employee id or specialist
# id either"). Probe (2026-05-17): specialist_id max=3139; emp_id is bare numeric
# (e.g. 15, 71, 840, 2467) — no "EMP" prefix in DB. Both share digit space.
# Resolution: bare numeric runs a *multi-route fan-out* — try specialist_id ∪ emp_id;
# 4-digit also fans out to phone_last4. E-prefix (E592, E1003) pins to specialist_id;
# emp:<n> prefix pins to emp_id. OB[A-Z]<digits> pins to oms_order_id.
# - specialist_id range 1..~3500.
# - emp_id range 1..~99999 (bare numeric in DB).
# - oms_order_id 5+ digit BIGINT or OB[city]<digits>.
# - hub:<name> → hub-fuzzy.
_RE_SPECIALIST_ID = re.compile(r"^[Ee]\d{1,5}$")
_RE_EMP_PREFIX = re.compile(r"^emp:(.+)$", re.IGNORECASE)
_RE_EMP_CODE = re.compile(r"^[Ee][Mm][Pp]\d+$", re.IGNORECASE)
_RE_REQUEST_ID = re.compile(r"^[Rr][Ee][Qq]\d+$|^REQ-\d+$|^[A-Z]{2,4}\d{4,}$")
_RE_OMS_ORDER_ID = re.compile(r"^OB[A-Z]{0,4}\d{4,}$|^\d{5,}$", re.IGNORECASE)
_RE_HUB_PREFIX = re.compile(r"^hub:(.+)$", re.IGNORECASE)
_RE_MOBILE_FULL = re.compile(r"^\d{10}$")
_RE_MOBILE_LAST4 = re.compile(r"^\d{4}$")
_RE_BARE_NUMERIC = re.compile(r"^\d{1,5}$")
_PAGE_SIZE = 20

# Person-link surfacing (mig 107) — every search row carries person_id +
# rejoin_count so the UI can show "same human as N other specialist_ids".
# Default LEFT JOIN means singletons get pl.person_id = self (their own
# specialist_id, since mig 107 backfilled every specialist into person_link).
_PERSON_SELECT_COLS = (
    "pl.person_id, "
    "(SELECT COUNT(*) FROM specialist.person_link p2 WHERE p2.person_id = pl.person_id) AS REJOIN_COUNT, "
    # E1 search v3 enrichment pills (2026-05-17 — Mohan: image feedback,
    # row has unused whitespace; surface tenure/VPP/NPS/role per row).
    "(CASE WHEN doj IS NOT NULL THEN (COALESCE(leaver_date, CURRENT_DATE) - doj)::int END) AS TENURE_DAYS, "
    "(SELECT nps_p50 FROM specialist.distribution_lifetime WHERE specialist_id = specialist.master.specialist_id) AS NPS_P50, "
    "(SELECT vpp_per_1k FROM specialist.distribution_lifetime WHERE specialist_id = specialist.master.specialist_id) AS VPP_PER_1K_LIFETIME, "
    "(SELECT total_draws_lifetime FROM specialist.distribution_lifetime WHERE specialist_id = specialist.master.specialist_id) AS TOTAL_DRAWS_LIFETIME, "
    "EXISTS (SELECT 1 FROM hub_org.hub WHERE hmo_specialist_id = specialist.master.specialist_id) AS is_hmo"
)
_PERSON_JOIN = "LEFT JOIN specialist.person_link pl USING (specialist_id)"


def _auto_detect(q: str) -> str:
    """Return the detected query type for auto-detect routing.

    Order matters — most specific patterns first:
      hub:<x>       → hub-fuzzy (explicit prefix)
      emp:<n>       → employee_code (explicit prefix; pins to emp_id)
      EMP<digits>   → employee_code (legacy explicit)
      OB[city]<n>   → oms_order_id (SF SCHEME prefix)
      <city><n>     → request_id (city-prefix BIGINT — caught before mobile)
      REQ<n>        → request_id
      E<1-5 digit>  → specialist_id (E-prefix pins to specialist_id explicitly)
      <10 digits>   → phone
      <1-5 digits>  → numeric_fanout (try specialist_id ∪ emp_id ∪ phone_last4
                      ∪ oms_order_id; merge; see resolver below)
      else          → name_fuzzy
    """
    if _RE_HUB_PREFIX.match(q):
        return "hub_fuzzy"
    if _RE_EMP_PREFIX.match(q):
        return "employee_code"
    if _RE_EMP_CODE.match(q):
        return "employee_code"
    if q.upper().startswith("OB") and _RE_OMS_ORDER_ID.match(q):
        return "oms_order_id"
    if _RE_REQUEST_ID.match(q):
        return "request_id"
    if _RE_SPECIALIST_ID.match(q):
        return "specialist_id"
    if _RE_MOBILE_FULL.match(q):
        return "phone"
    if _RE_BARE_NUMERIC.match(q):
        return "numeric_fanout"
    if _RE_OMS_ORDER_ID.match(q):
        return "oms_order_id"
    if ("@" in q or "." in q) and re.match(r"^[A-Za-z0-9._-]+(?:@ops\.example\.org)?$", q, re.IGNORECASE):
        return "email_handle"
    if len(q) >= 2 and any(c.isalpha() for c in q):
        return "name_fuzzy"
    return "name_fuzzy"


# ---------------------------------------------------------------------------
# Active-filter helper
# ---------------------------------------------------------------------------
# Canonical active definition per memory `feedback_active_specialist_definition.md`:
#   status='active' AND is_deleted=FALSE.
# When `include_inactive=True`, search results MUST include resigned /
# terminated rows (e.g. for historical lookups), so we drop the status filter
# but always keep is_deleted=FALSE (tombstoned rows never surface).
def _active_filter_sql(include_inactive: bool, include_test_hubs: bool = False, *, alias: str = "") -> str:
    """Return the SQL fragment for the active-FieldSpecialist filter.

    Always includes `is_deleted = FALSE`; conditionally adds `status='active'`.
    Test-hub exclusion (hub_name ILIKE '%test%' or '%sandbox_hub%') is on by default;
    `include_test_hubs=True` drops the exclusion so FieldSpecialist legitimately
    assigned to hubs whose names contain "test" (e.g. "HYD - Test Hub" — a real
    operating hub with active FieldSpecialist like E1002 Specialist Beta) become
    visible. Mohan 2026-05-19: legacy hardcoded exclusion was over-broad —
    real hubs collide with the substring.
    Returned string is concatenated directly into the WHERE clause — never
    interpolates user input, so safe.
    """
    parts = ["is_deleted = FALSE"]
    if not include_test_hubs:
        parts.append(
            "(hub_name IS NULL OR (hub_name NOT ILIKE '%test%' "
            "                      AND hub_name NOT ILIKE '%sandbox_hub%'))"
        )
    # This switch includes test-named hubs, never synthetic test-named people.
    parts.append("name_canonical NOT ILIKE '%test%'")
    parts.append("name_canonical NOT ILIKE '%testing%'")
    parts.append("name_canonical NOT ILIKE '%(test)%'")
    base = " AND ".join(parts)
    if not include_inactive:
        base += " AND status = 'active'"
    if alias:
        base = re.sub(r"\b(is_deleted|hub_name|name_canonical|status)\b", lambda m: f"{alias}.{m[0]}", base)
    return base


# ---------------------------------------------------------------------------
# Runner-filter helper
# ---------------------------------------------------------------------------
# 431 of 1,085 active FieldSpecialist (40%) are runners (hub_name ILIKE '%runner%').
# Patterns: "BLR - Runner D2C", "HYD - Runner B2C", etc. No dedicated
# is_runner column exists; sub_function is NULL across the board. The
# substring match on hub_name is the only data-driven signal available.
# Default exclude=True because Mohan's primary use case is "active collection
# FieldSpecialist" — runners are the exception case, surfaced via explicit toggle.
# Returned string is concatenated directly into the WHERE clause — no user
# input is ever interpolated, so safe.
def _runner_filter_sql(exclude_runners: bool) -> str:
    """Return the SQL fragment for the runner-exclusion filter.

    When exclude_runners=True: drops any row whose hub_name matches
    `%runner%` (case-insensitive). NULL hub_name passes through (kept).
    When False: no filter — runners appear in results.
    """
    if exclude_runners:
        return " AND (hub_name IS NULL OR hub_name NOT ILIKE '%runner%') "
    return ""


# Test rows live in hubs containing 'test' or 'sandbox_hub' (the legacy sentinel).
# 276 rows in 18 'test' hubs + 124 in 'sandbox_hub' hubs at audit time. Always
# excluded by default — test data should not surface in user-facing UI.
def _test_filter_sql() -> str:
    """SQL fragment dropping test-hub rows. Hardcoded on by design — there is
    no toggle. Test rows have no business in operator/agent search surfaces.
    """
    return (
        " AND (hub_name IS NULL OR (hub_name NOT ILIKE '%test%' "
        "                           AND hub_name NOT ILIKE '%sandbox_hub%')) "
        " AND name_canonical NOT ILIKE '%test%' "
        " AND name_canonical NOT ILIKE '%testing%' "
        " AND name_canonical NOT ILIKE '%(test)%' "
    )


async def _search_by_specialist_id(
    conn: Any,
    specialist_id: int,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Exact lookup by specialist.master PK."""
    active_sql = _active_filter_sql(include_inactive, include_test_hubs)
    runner_sql = _runner_filter_sql(exclude_runners)
    rows = await conn.fetch(
        f"""
        SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
               sub_function AS STRIPE_LEVEL, status, photo_url,
               {_PERSON_SELECT_COLS}
        FROM specialist.master
        {_PERSON_JOIN}
        WHERE specialist_id = $1
          AND {active_sql}
          {runner_sql}
        """,
        specialist_id,
    )
    return [dict(r) for r in rows]


async def _search_by_emp_id(
    conn: Any,
    emp_id: str,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Exact lookup by employee code (emp_id).

    Real `emp_id` values in `specialist.master` are bare numeric strings (e.g. '15',
    '71', '840', '2467') — no "EMP" prefix. So the caller can pass either:
      - "EMP12345"   → stripped to "12345"
      - "emp:840"    → stripped to "840"
      - "840"        → used as-is
    We match `emp_id` literal (no UPPER) since the DB stores bare digits.
    """
    # Strip EMP[<digits>] / emp:<digits> prefixes if present.
    m_emp = _RE_EMP_PREFIX.match(emp_id)
    if m_emp:
        emp_id = m_emp.group(1).strip()
    elif _RE_EMP_CODE.match(emp_id):
        emp_id = re.sub(r"^[Ee][Mm][Pp]", "", emp_id)
    active_sql = _active_filter_sql(include_inactive, include_test_hubs)
    runner_sql = _runner_filter_sql(exclude_runners)
    rows = await conn.fetch(
        f"""
        SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
               sub_function AS STRIPE_LEVEL, status, photo_url,
               {_PERSON_SELECT_COLS}
        FROM specialist.master
        {_PERSON_JOIN}
        WHERE emp_id = $1
          AND {active_sql}
          {runner_sql}
        """,
        emp_id,
    )
    return [dict(r) for r in rows]


async def _search_by_request_id(
    conn: Any,
    request_id: str,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """
    2-hop join: request_id → specialist.scorecard → specialist.master.

    Returns all FieldSpecialist who served this request_id (reassignments appear as
    multiple rows, ordered chronologically per plan §6).
    """
    # Qualify the active-filter columns to the aliased master row.
    # F-test-hubs 2026-05-19: test-hub exclusion now conditional on
    # include_test_hubs (mirrors _active_filter_sql doctrine).
    base_active_parts = ["e.is_deleted = FALSE"]
    if not include_test_hubs:
        base_active_parts.extend(
            [
                "(e.hub_name IS NULL OR (e.hub_name NOT ILIKE '%test%' "
                "                        AND e.hub_name NOT ILIKE '%sandbox_hub%'))",
                "e.name_canonical NOT ILIKE '%test%'",
                "e.name_canonical NOT ILIKE '%testing%'",
                "e.name_canonical NOT ILIKE '%(test)%'",
            ]
        )
    base_active = " AND ".join(base_active_parts)
    active_sql = base_active if include_inactive else f"{base_active} AND e.status = 'active'"
    # Runner filter applies to the specialist.master side (e.hub_name), not scorecard.
    runner_sql = " AND (e.hub_name IS NULL OR e.hub_name NOT ILIKE '%runner%') " if exclude_runners else ""
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT e.specialist_id, e.name_canonical, e.emp_id, e.hub_name,
               e.city_code, e.sub_function AS STRIPE_LEVEL, e.status, e.photo_url,
               s.created_at_sf,
               pl.person_id,
               (SELECT COUNT(*) FROM specialist.person_link p2 WHERE p2.person_id = pl.person_id) AS REJOIN_COUNT,
               (CASE WHEN e.doj IS NOT NULL THEN (COALESCE(e.leaver_date, CURRENT_DATE) - e.doj)::int END) AS TENURE_DAYS,
               (SELECT nps_p50 FROM specialist.distribution_lifetime WHERE specialist_id = e.specialist_id) AS NPS_P50,
               (SELECT vpp_per_1k FROM specialist.distribution_lifetime WHERE specialist_id = e.specialist_id) AS VPP_PER_1K_LIFETIME,
               (SELECT total_draws_lifetime FROM specialist.distribution_lifetime WHERE specialist_id = e.specialist_id) AS TOTAL_DRAWS_LIFETIME,
               EXISTS (SELECT 1 FROM hub_org.hub WHERE hmo_specialist_id = e.specialist_id) AS IS_HMO
        FROM specialist.master e
        JOIN specialist.scorecard s ON s.specialist_id = e.specialist_id
        LEFT JOIN specialist.person_link pl ON pl.specialist_id = e.specialist_id
        WHERE s.request_id = $1
          AND s.task_status = 3
          AND s.deleted_at_sf IS NULL
          AND {active_sql}
          {runner_sql}
        ORDER BY s.created_at_sf ASC
        """,
        request_id,
    )
    return [dict(r) for r in rows]


async def _search_by_phone(
    conn: Any,
    phone: str,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Exact mobile_number lookup."""
    active_sql = _active_filter_sql(include_inactive, include_test_hubs)
    runner_sql = _runner_filter_sql(exclude_runners)
    rows = await conn.fetch(
        f"""
        SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
               sub_function AS STRIPE_LEVEL, status, photo_url,
               {_PERSON_SELECT_COLS}
        FROM specialist.master
        {_PERSON_JOIN}
        WHERE mobile_number = $1
          AND {active_sql}
          {runner_sql}
        """,
        phone,
    )
    return [dict(r) for r in rows]


async def _search_by_phone_last4(
    conn: Any,
    last4: str,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Last-4-digits partial phone lookup using idx_master_mobile_last4."""
    active_sql = _active_filter_sql(include_inactive, include_test_hubs)
    runner_sql = _runner_filter_sql(exclude_runners)
    rows = await conn.fetch(
        f"""
        SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
               sub_function AS STRIPE_LEVEL, status, photo_url,
               {_PERSON_SELECT_COLS}
        FROM specialist.master
        {_PERSON_JOIN}
        WHERE right(mobile_number, 4) = $1
          AND {active_sql}
          {runner_sql}
        """,
        last4,
    )
    return [dict(r) for r in rows]


async def _search_by_name_fuzzy(
    conn: Any,
    name: str,
    hub: str | None,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """
    Trigram similarity search on name_canonical.  If hub is provided, filter
    to that hub first.  Scores are returned as match_score for client ranking.
    """
    active_sql = _active_filter_sql(include_inactive, include_test_hubs)
    runner_sql = _runner_filter_sql(exclude_runners)
    if hub:
        rows = await conn.fetch(
            f"""
            SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
                   sub_function AS STRIPE_LEVEL, status, photo_url,
                   similarity(name_canonical, $1) AS MATCH_SCORE,
                   {_PERSON_SELECT_COLS}
            FROM specialist.master
            {_PERSON_JOIN}
            WHERE similarity(name_canonical, $1) > 0.15
              AND {active_sql}
              {runner_sql}
              AND (hub_name ILIKE $2 OR city_code ILIKE $2)
            ORDER BY match_score DESC, specialist_id ASC
            """,
            name,
            f"%{hub}%",
        )
    else:
        rows = await conn.fetch(
            f"""
            SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
                   sub_function AS STRIPE_LEVEL, status, photo_url,
                   similarity(name_canonical, $1) AS MATCH_SCORE,
                   {_PERSON_SELECT_COLS}
            FROM specialist.master
            {_PERSON_JOIN}
            WHERE similarity(name_canonical, $1) > 0.15
              AND {active_sql}
              {runner_sql}
            ORDER BY match_score DESC, specialist_id ASC
            """,
            name,
        )
    return [dict(r) for r in rows]


async def _search_by_email_handle(
    conn: Any,
    handle: str,
    hub: str | None,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Exact company-email local-part lookup through people.employee."""
    local = handle.strip().lower().split("@", 1)[0]
    if not local:
        return []
    active_sql = _active_filter_sql(include_inactive, include_test_hubs, alias="m")
    runner_sql = " AND (m.hub_name IS NULL OR m.hub_name NOT ILIKE '%runner%') " if exclude_runners else ""
    rows = await conn.fetch(
        f"""
        SELECT m.specialist_id, m.name_canonical, m.emp_id, m.hub_name, m.city_code,
               m.sub_function AS STRIPE_LEVEL, m.status, m.photo_url,
               pl.person_id,
               (SELECT COUNT(*) FROM specialist.person_link p2 WHERE p2.person_id = pl.person_id) AS REJOIN_COUNT,
               (CASE WHEN m.doj IS NOT NULL THEN (COALESCE(m.leaver_date, CURRENT_DATE) - m.doj)::int END) AS TENURE_DAYS,
               (SELECT nps_p50 FROM specialist.distribution_lifetime WHERE specialist_id = m.specialist_id) AS NPS_P50,
               (SELECT vpp_per_1k FROM specialist.distribution_lifetime WHERE specialist_id = m.specialist_id) AS VPP_PER_1K_LIFETIME,
               (SELECT total_draws_lifetime FROM specialist.distribution_lifetime WHERE specialist_id = m.specialist_id) AS TOTAL_DRAWS_LIFETIME,
               EXISTS (SELECT 1 FROM hub_org.hub WHERE hmo_specialist_id = m.specialist_id) AS IS_HMO
          FROM people.employee pe
          JOIN specialist.master m ON m.specialist_id = pe.specialist_id
          LEFT JOIN specialist.person_link pl ON pl.specialist_id = m.specialist_id
         WHERE lower(pe.company_email) = $1
           AND ($2::text IS NULL OR m.hub_name ILIKE $2 OR m.city_code ILIKE $2)
           AND {active_sql}
           {runner_sql}
        """,
        f"{local}@ops.example.org",
        f"%{hub}%" if hub else None,
    )
    return [dict(r) for r in rows]


async def _search_by_oms_order_id(
    conn: Any,
    oms_order_id: int,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Lookup the FieldSpecialist who served a specific SF.STAGING.PROD_ORDER_DB.ORDERS row.

    Chain: customer_360.order_patient.oms_order_id → op.request_id → specialist.scorecard
    (where TASK_STATUS=3) → specialist.master. Returns 0-1 row(s); >1 when the same
    request_id has multiple completed-specialist events on scorecard (rare). Honors
    the same active/runner filters as other helpers.
    """
    active_sql = _active_filter_sql(include_inactive, include_test_hubs, alias="m")
    runner_sql = " AND (m.hub_name IS NULL OR m.hub_name NOT ILIKE '%runner%') " if exclude_runners else ""
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT m.specialist_id, m.name_canonical, m.emp_id, m.hub_name,
               m.city_code, m.sub_function AS STRIPE_LEVEL, m.status, m.photo_url,
               pl.person_id,
               (SELECT COUNT(*) FROM specialist.person_link p2 WHERE p2.person_id = pl.person_id) AS REJOIN_COUNT,
               (CASE WHEN m.doj IS NOT NULL THEN (COALESCE(m.leaver_date, CURRENT_DATE) - m.doj)::int END) AS TENURE_DAYS,
               (SELECT nps_p50 FROM specialist.distribution_lifetime WHERE specialist_id = m.specialist_id) AS NPS_P50,
               (SELECT vpp_per_1k FROM specialist.distribution_lifetime WHERE specialist_id = m.specialist_id) AS VPP_PER_1K_LIFETIME,
               (SELECT total_draws_lifetime FROM specialist.distribution_lifetime WHERE specialist_id = m.specialist_id) AS TOTAL_DRAWS_LIFETIME,
               EXISTS (SELECT 1 FROM hub_org.hub WHERE hmo_specialist_id = m.specialist_id) AS IS_HMO
        FROM customer_360.order_patient op
        JOIN specialist.scorecard s
          ON REGEXP_REPLACE(s.request_id, '^[A-Z]+', '') = op.request_id::text
        JOIN specialist.master m ON m.specialist_id = s.specialist_id
        LEFT JOIN specialist.person_link pl ON pl.specialist_id = m.specialist_id
        WHERE op.oms_order_id = $1
          AND s.task_status = 3
          AND s.deleted_at_sf IS NULL
          AND {active_sql}
          {runner_sql}
        """,
        oms_order_id,
    )
    return [dict(r) for r in rows]


async def _search_by_hub(
    conn: Any,
    hub: str,
    *,
    include_inactive: bool = False,
    exclude_runners: bool = True,
    include_test_hubs: bool = False,
) -> list[dict]:
    """Return active FieldSpecialist in a hub (fuzzy hub_name match).

    Triggered by `hub:<query>` prefix. Returns up to 50 rows. Trigram similarity
    on hub_name + city_code ILIKE fallback. Useful for "who's at BLR-SouthHub"
    or roster pulls.
    """
    active_sql = _active_filter_sql(include_inactive, include_test_hubs)
    runner_sql = _runner_filter_sql(exclude_runners)
    rows = await conn.fetch(
        f"""
        SELECT specialist_id, name_canonical, emp_id, hub_name, city_code,
               sub_function AS STRIPE_LEVEL, status, photo_url,
               similarity(COALESCE(hub_name, ''), $1) AS MATCH_SCORE,
               {_PERSON_SELECT_COLS}
        FROM specialist.master
        {_PERSON_JOIN}
        WHERE (hub_name ILIKE $2 OR similarity(hub_name, $1) > 0.20 OR city_code ILIKE $2)
          AND {active_sql}
          {runner_sql}
        ORDER BY match_score DESC NULLS LAST, name_canonical ASC, specialist_id ASC
        """,
        hub,
        f"%{hub}%",
    )
    return [dict(r) for r in rows]


async def _to_search_results(conn: Any, rows: list[dict], matched_via: str) -> SearchResponse:
    """Convert raw row dicts to SearchResponse."""
    rows = await apply_photo_overrides(conn, rows)
    results = [
        SearchResult(
            specialist_id=r["specialist_id"],
            name=r.get("name_canonical", ""),
            emp_id=r.get("emp_id"),
            hub_name=r.get("hub_name"),
            city_code=r.get("city_code"),
            stripe_level=r.get("stripe_level"),
            status=r.get("status"),
            photo_url=r.get("photo_url"),
            match_score=r.get("match_score"),
            person_id=r.get("person_id"),
            rejoin_count=r.get("rejoin_count"),
            tenure_days=r.get("tenure_days"),
            nps_p50=float(r["nps_p50"]) if r.get("nps_p50") is not None else None,
            vpp_per_1k_lifetime=float(r["vpp_per_1k_lifetime"]) if r.get("vpp_per_1k_lifetime") is not None else None,
            total_draws_lifetime=r.get("total_draws_lifetime"),
            is_hmo=r.get("is_hmo"),
        )
        for r in rows
    ]
    return SearchResponse(
        query=None,
        matched_via=matched_via,
        count=len(results),
        results=results,
    )


@router.get(
    "/v1/specialist/_search",
    response_model=SearchResponse,
    summary="Search FieldSpecialist — auto-detect or explicit field params",
    dependencies=[Depends(verify_internal_key)],
)
async def search_specialists(
    q: Optional[str] = Query(default=None, description="Auto-detect query"),
    name: Optional[str] = Query(default=None),
    hub: Optional[str] = Query(default=None),
    phone: Optional[str] = Query(default=None),
    phone_last4: Optional[str] = Query(default=None),
    request_id: Optional[str] = Query(default=None),
    specialist_id: Optional[int] = Query(default=None),
    employee_code: Optional[str] = Query(default=None),
    oms_order_id: Optional[int] = Query(
        default=None,
        description="SF.STAGING.PROD_ORDER_DB.ORDERS.ID — returns the FieldSpecialist who served that ORDERS row.",
    ),
    include_inactive: bool = Query(
        default=False,
        description=(
            "Include resigned / terminated FieldSpecialist in results. Default False "
            "applies the canonical active filter (status='active' AND "
            "is_deleted=FALSE) — see feedback_active_specialist_definition.md."
        ),
    ),
    exclude_runners: bool = Query(
        default=True,
        description=(
            "Exclude runners (hub_name ILIKE '%runner%') from results. Default "
            "True keeps the result list focused on collection FieldSpecialist — runners "
            "are 40% of the active workforce but a distinct sub-function. "
            "Set False to include runners (e.g. when investigating a runner "
            "complaint or pulling a full hub roster)."
        ),
    ),
    include_test_hubs: bool = Query(
        default=False,
        description=(
            "Include FieldSpecialist in hubs whose name contains 'test' or 'sandbox_hub'. "
            "Default False excludes them — historical doctrine treated such "
            "hubs as test fixtures. 2026-05-19: real hubs like 'HYD - Test Hub' "
            "collide with the substring; set True to surface their FieldSpecialist."
        ),
    ),
    city_codes: list[str] = Query(default=[]),
    hub_ids: list[int] = Query(default=[]),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=50),
    conn: Any = Depends(get_db),
) -> SearchResponse:
    """
    Search FieldSpecialist by auto-detecting query type or explicit field params.

    Auto-detect (q=) dispatch: specialist_id / emp_id / request_id / phone
    / phone_last4 / name_fuzzy based on regex rules in plan §6.
    Explicit params override auto-detect and can be combined (name + hub).

    `include_inactive` toggles the canonical active filter (default False
    drops resigned/terminated FieldSpecialist). Always preserves is_deleted=FALSE
    (tombstones never surface regardless of flag).

    `exclude_runners` (default True) drops hub_name matches on '%runner%'.
    Runners are tagged via hub_name substring (no dedicated column). Set
    False to include them in results.
    """

    async def finish(rows: list[dict], matched_via: str) -> SearchResponse:
        # ponytail: directory-sized results; push pagination into each resolver if this outgrows memory.
        if city_codes or hub_ids:
            allowed = await conn.fetch(
                "SELECT specialist_id FROM specialist.master WHERE specialist_id = ANY($1::bigint[]) "
                "AND (cardinality($2::text[]) = 0 OR UPPER(city_code) = ANY($2::text[])) "
                "AND (cardinality($3::bigint[]) = 0 OR hub_id = ANY($3::bigint[]))",
                [r["specialist_id"] for r in rows],
                [c.upper() for c in city_codes],
                hub_ids,
            )
            ids = {r["specialist_id"] for r in allowed}
            rows = [r for r in rows if r["specialist_id"] in ids]
        total = len(rows)
        response = await _to_search_results(conn, rows[(page - 1) * page_size : page * page_size], matched_via)
        response.total, response.page, response.page_size = total, page, page_size
        return response

    # --- Explicit params take priority over auto-detect ---
    if specialist_id is not None:
        rows = await _search_by_specialist_id(
            conn,
            specialist_id,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        return await finish(rows, "specialist_id_exact")

    if employee_code is not None:
        rows = await _search_by_emp_id(
            conn,
            employee_code,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        return await finish(rows, "employee_code_exact")

    if oms_order_id is not None:
        rows = await _search_by_oms_order_id(
            conn,
            oms_order_id,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        return await finish(rows, "oms_order_id_exact")

    if request_id is not None:
        rows = await _search_by_request_id(
            conn,
            request_id,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        return await finish(rows, "request_id_2hop")

    if phone is not None:
        rows = await _search_by_phone(
            conn,
            phone,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        return await finish(rows, "phone_exact")

    if phone_last4 is not None:
        rows = await _search_by_phone_last4(
            conn,
            phone_last4,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        return await finish(rows, "phone_last4")

    if name is not None:
        rows = await _search_by_name_fuzzy(
            conn,
            name,
            hub,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        resp = await finish(rows, "name_fuzzy")
        resp.query = name
        return resp

    # --- Auto-detect mode ---
    if q is None:
        return SearchResponse(
            query=None,
            matched_via="none",
            count=0,
            results=[],
        )

    mode = _auto_detect(q.strip())
    rows: list[dict] = []

    if mode == "specialist_id":
        # Strip leading 'E' if present
        numeric = re.sub(r"^[Ee]", "", q)
        try:
            rows = await _search_by_specialist_id(
                conn,
                int(numeric),
                include_inactive=include_inactive,
                exclude_runners=exclude_runners,
                include_test_hubs=include_test_hubs,
            )
        except ValueError:
            pass
    elif mode == "numeric_fanout":
        # Bare numeric (1-5 digits). specialist_id and emp_id share digit-space;
        # also try phone_last4 (4-digit) + oms_order_id (5-digit) for coverage.
        # Merge results, dedupe by specialist_id, preserve probe order.
        seen: set[int] = set()
        merged: list[dict] = []
        # Probe 1: specialist_id (PK lookup, exact, fast).
        try:
            r1 = await _search_by_specialist_id(
                conn,
                int(q),
                include_inactive=include_inactive,
                exclude_runners=exclude_runners,
                include_test_hubs=include_test_hubs,
            )
            for row in r1:
                eid = row.get("specialist_id")
                if eid is not None and eid not in seen:
                    seen.add(eid)
                    merged.append(row)
        except ValueError:
            pass
        # Probe 2: emp_id (numeric string, separate column).
        r2 = await _search_by_emp_id(
            conn,
            q,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
        for row in r2:
            eid = row.get("specialist_id")
            if eid is not None and eid not in seen:
                seen.add(eid)
                merged.append(row)
        # Probe 3: phone_last4 (only if 4 digits).
        if len(q) == 4:
            r3 = await _search_by_phone_last4(
                conn,
                q,
                include_inactive=include_inactive,
                exclude_runners=exclude_runners,
                include_test_hubs=include_test_hubs,
            )
            for row in r3:
                eid = row.get("specialist_id")
                if eid is not None and eid not in seen:
                    seen.add(eid)
                    merged.append(row)
        # Probe 4: oms_order_id (only if 5 digits; OB-prefix path handled separately).
        if len(q) == 5:
            try:
                r4 = await _search_by_oms_order_id(
                    conn,
                    int(q),
                    include_inactive=include_inactive,
                    exclude_runners=exclude_runners,
                    include_test_hubs=include_test_hubs,
                )
                for row in r4:
                    eid = row.get("specialist_id")
                    if eid is not None and eid not in seen:
                        seen.add(eid)
                        merged.append(row)
            except ValueError:
                pass
        rows = merged
    elif mode == "employee_code":
        rows = await _search_by_emp_id(
            conn,
            q,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
    elif mode == "request_id":
        rows = await _search_by_request_id(
            conn,
            q.upper(),
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
    elif mode == "phone":
        rows = await _search_by_phone(
            conn,
            q,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
    elif mode == "phone_last4":
        rows = await _search_by_phone_last4(
            conn,
            q,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
    elif mode == "email_handle":
        rows = await _search_by_email_handle(
            conn,
            q,
            hub,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
    elif mode == "oms_order_id":
        # Strip OB[A-Z]* prefix if present; rest is BIGINT.
        numeric = re.sub(r"^OB[A-Z]*", "", q, flags=re.IGNORECASE)
        try:
            rows = await _search_by_oms_order_id(
                conn,
                int(numeric),
                include_inactive=include_inactive,
                exclude_runners=exclude_runners,
                include_test_hubs=include_test_hubs,
            )
        except ValueError:
            rows = []
        # Fallback: BIGINT might also be a numeric request_id (no city prefix).
        # If oms_order_id returned no results, try request_id with each
        # common city prefix to capture "1000101" → "BLR1000101"-style hits.
        if not rows:
            try:
                req_id_num = int(numeric)
                for prefix in ("BLR", "DEL", "MUM", "HYD", "NOA", "PUN", "CCU", "MAA"):
                    rows = await _search_by_request_id(
                        conn,
                        f"{prefix}{req_id_num}",
                        include_inactive=include_inactive,
                        exclude_runners=exclude_runners,
                        include_test_hubs=include_test_hubs,
                    )
                    if rows:
                        break
            except ValueError:
                pass
    elif mode == "hub_fuzzy":
        m_hub = _RE_HUB_PREFIX.match(q)
        hub_q = m_hub.group(1).strip() if m_hub else q
        rows = await _search_by_hub(
            conn,
            hub_q,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )
    else:
        rows = await _search_by_name_fuzzy(
            conn,
            q,
            None,
            include_inactive=include_inactive,
            exclude_runners=exclude_runners,
            include_test_hubs=include_test_hubs,
        )

    resp = await finish(rows, mode)
    resp.query = q
    return resp
