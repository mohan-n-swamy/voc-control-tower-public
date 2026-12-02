# guard:snowflake-alias ignore
# Justification: every Snowflake result row in this module is consumed via
# POSITIONAL tuple-unpacking (e.g. `for eid, pf, dr in rows`) or `row[N]`, never
# by lowercase dict key. The lowercase aliases (AS req / draws / painful_count /
# orders_completed / specialist_id / tenure_months) are documentation + drive the
# CTE/JOIN references; quoting them would force quoting every downstream
# reference and break the query. Same rationale as src/lib/snowflake_client.py.
"""Canonical WBR (Weekly Business Review) per-FieldSpecialist query logic — SINGLE SOURCE OF TRUTH.

> **Why this file exists (locked 2026-06-23):** VPP was independently re-derived in
> 4 places (WBR sheet builder, vpp_painful_per_1000 mat-view worker, age-mix endpoint,
> per-survey stats) and every copy except the WBR sheet builder got it wrong — three
> live surfaces showed three different VPP/1000 for the same FieldSpecialist, none matching the
> canonical WBR sheet. See `memory/feedback_specialist360_vpp_must_match_wbr.md`.
>
> The fix is DRY: every consumer of "FieldSpecialist VPP / draws / painful / NPS for a window"
> imports these functions. Edits here flow to ALL surfaces. Never re-derive the query
> elsewhere — import from here.

CANONICAL DEFINITIONS (do NOT change without updating `docs/wbr-metric-definitions.md`):
  - **draws** (denominator) = completed orders served by the FieldSpecialist in the window,
    resolved via `transaction_logs` (DISTINCT oms_alnum_request_id, excluding
    inter-lab transfers) JOINed to `TASKS` (MAX(SPECIALIST_ID) per OMS_REQUEST_ID).
    99.8% resolution. NOT SCORECARD row count, NOT PROD_ORDER_DB.ORDERS.
  - **painful** (numerator) = worst-3 Wong-Baker tiers
    (HurtsEvenMore / HurtsWholeLot / HurtsWorst) from `SPECIALIST_SCORECARD`,
    distinct per (specialist, CREATED_AT window), valid survey filter. NOT all 5 tiers.
  - **VPP / 1000** = painful / draws * 1000.
  - Window bucket column: **CREATED_AT** (survey-creation time), NOT E_DATE
    (task-completion date). Central Ops' own FieldSpecialist-feedback dashboard buckets
    by CREATED_AT on SPECIALIST_FEEDBACK_RESPONSES — confirmed live 2026-07-01 that
    matching this column gives an exact request_id-level match against that
    dashboard (0 mismatches for a sample week), where E_DATE bucketing did not.
  - Valid survey filter, PER METRIC (not one blanket filter):
    - `painful` / `mpp`: TASK_STATUS=3 AND DELETED_AT IS NULL AND the metric's
      OWN question answered (SPECIALIST_NEEDLE_PRICK_EXPERIENCE / SPECIALIST_PRICK_COUNT
      IS NOT NULL). Do NOT additionally require SPECIALIST_NPS IS NOT NULL — a
      survey can be 'autosaved' (prick question answered, NPS left blank) and
      still carries real pain data. Confirmed live 2026-07-01: 2 real rows
      (Patient Alpha/BLR1000001, Patient Beta/DEL1000002) were silently
      dropped by the old blanket SPECIALIST_NPS IS NOT NULL gate.
    - `surveys` / `avg_nps` / `nps_det`: TASK_STATUS=3 AND DELETED_AT IS NULL
      AND SPECIALIST_NPS IS NOT NULL (can't average or bucket a NULL NPS).
  - Dates: `lo`/`hi` are inclusive ISO date strings (caller buckets in IST).
    Both numerator AND denominator windows are half-open on hi+1day —
    `completion_date`/`CREATED_AT` are TIMESTAMPs, so `BETWEEN lo AND hi`
    would truncate hi to midnight and silently drop the hi-day (PR #73 class;
    G-guard: ops/lint-sf-timestamp-window.sh).

Live-verified 2026-06-23: specialist 3005 (Gaurav) 90d → painful=12, draws=392,
rate=30.61 (== WBR sheet 30.69 within 1-day window drift). Query <2s per window.
Bucket-column + per-metric-filter fix live-verified 2026-07-01 (see
memory/feedback_wbr_created_at_bucket_and_nps_null_gate.md).

Lifted verbatim from `scripts/build_wbr_specialist_periods.py`; that script now imports
from here (proves the two never drift).
"""

from __future__ import annotations

from typing import Any

from src.shared.vpp_tiers import VPP_PAINFUL_TIERS

# DEL is reported as a distinct city in some sources; canonical WBR folds it into GGN.
CITY_SQL = "CASE WHEN {col}='DEL' THEN 'GGN' ELSE {col} END"

# Worst-3 Wong-Baker tiers = "painful" (VPP). The two milder tiers
# (HurtsALittle / HurtsALittleMore) are NOT painful — a frequent re-derivation bug.
# Sourced from the canonical set in src/shared/vpp_tiers.py (DRY — one definition).
PAINFUL_TIERS = tuple(VPP_PAINFUL_TIERS)
_PAINFUL_SQL_LIST = ", ".join(f"'{t}'" for t in PAINFUL_TIERS)


def draws_by_specialist(c: Any, lo: str, hi: str) -> dict[str, int]:
    """{specialist_id(str): draws} — completed orders served, via transaction_logs→TASKS link.

    `c` is a SnowflakeClient (or anything with `.query(sql, timeout_s, nocache).rows`).
    """
    rows = c.query(
        f"""
      WITH tl AS (
        SELECT DISTINCT oms_alnum_request_id AS req
        FROM staging.revenue_register.transaction_logs
        WHERE transaction_type != 'interlab_transfer'
          -- half-open: completion_date is TIMESTAMP_NTZ; `BETWEEN lo AND hi`
          -- truncates hi to midnight and drops the ENTIRE hi-day of draws while
          -- the painful CTE (DATEADD) keeps it — VPP inflated ~15-19% on any
          -- window ending on a past day. Same bug PR #73 fixed in the
          -- build_wbr_*.py builders; the sweep missed this lib. Fixed 2026-07-21.
          AND completion_date >= '{lo}'
          AND completion_date < DATEADD(day, 1, '{hi}'::TIMESTAMP)
      ),
      t AS (
        SELECT OMS_REQUEST_ID, MAX(SPECIALIST_ID) AS specialist_id
        FROM STAGING.PROD_DISPATCH_API.TASKS GROUP BY 1
      )
      SELECT t.specialist_id, COUNT(*) draws
      FROM tl JOIN t ON t.OMS_REQUEST_ID = tl.req
      WHERE t.specialist_id IS NOT NULL
      GROUP BY 1""",
        timeout_s=300,
        nocache=True,
    ).rows
    return {str(eid): int(d) for eid, d in rows}


def scorecard_by_specialist(c: Any, lo: str, hi: str) -> dict[str, dict]:
    """{specialist_id(str): {name,emp,hub,city,surveys,avg_nps,painful,mpp,nps_det}}.

    Survey-sourced numerators (painful worst-3, MPP MoreThanTwo, NPS avg/detractors)
    + identity (name/hub/city). Same valid-survey filter as the WBR sheet.
    """
    rows = c.query(
        f"""
      WITH base AS (
        SELECT * FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
        WHERE CREATED_AT >= '{lo}'::TIMESTAMP
          AND CREATED_AT < DATEADD(day, 1, '{hi}'::TIMESTAMP)
          AND TASK_STATUS=3 AND DELETED_AT IS NULL AND SPECIALIST_ID IS NOT NULL
      )
      SELECT s.SPECIALIST_ID,
             MAX(s.SPECIALIST_NAME) nm, MAX(s.EMP_ID) emp, MAX(s.HUB_NAME) hub,
             MAX({CITY_SQL.format(col="s.CITY")}) city,
             -- surveys/avg_nps/nps_det need SPECIALIST_NPS IS NOT NULL (can't
             -- average/bucket a NULL NPS) — gated inline via CASE, not WHERE,
             -- so painful/mpp below can use a wider (non-NPS-gated) population.
             COUNT(DISTINCT CASE WHEN s.SPECIALIST_NPS IS NOT NULL
                                 THEN s.SPECIALIST_ID||'|'||s.REQUEST_ID END) surveys,
             AVG(CASE WHEN s.SPECIALIST_NPS IS NOT NULL THEN s.SPECIALIST_NPS END) avg_nps,
             -- DISTINCT (specialist,request): SPECIALIST_SCORECARD has MULTIPLE rows per
             -- request (one per test/sample line, or a re-fired autosave — e.g.
             -- MUM1000105 = 12 rows; SPECIALIST_ID=1004/BLR1000106 = 4 rows). Counting
             -- per-row over-counts painful ~1.3x network / up-to-12x per FieldSpecialist.
             -- Canonical WBR = distinct (specialist,request) (wbr-metric-definitions §28/§48).
             -- Fixed 2026-06-23 (request_id dedup) + 2026-07-01 (specialist+request key,
             -- NOT gated on SPECIALIST_NPS IS NOT NULL — a survey can be 'autosaved' with
             -- the prick question answered and NPS left blank; that's still real pain
             -- data and must count. See memory/feedback_wbr_created_at_bucket_and_nps_null_gate.md).
             COUNT(DISTINCT CASE WHEN s.SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ({_PAINFUL_SQL_LIST})
                                 THEN s.SPECIALIST_ID||'|'||s.REQUEST_ID END) painful,
             COUNT(DISTINCT CASE WHEN s.SPECIALIST_PRICK_COUNT='MoreThanTwo'
                                 THEN s.SPECIALIST_ID||'|'||s.REQUEST_ID END) mpp,
             COUNT(DISTINCT CASE WHEN s.SPECIALIST_NPS <= 3
                                 THEN s.SPECIALIST_ID||'|'||s.REQUEST_ID END) nps_det
      FROM base s
      GROUP BY 1""",
        timeout_s=300,
        nocache=True,
    ).rows
    out: dict[str, dict] = {}
    for eid, nm, emp, hub, city, sv, nps, pf, mp, nd in rows:
        out[str(eid)] = {
            "name": nm or "",
            "emp": emp or "",
            "hub": hub or "",
            "city": city or "",
            "surveys": int(sv),
            "avg_nps": float(nps) if nps is not None else None,
            "painful": int(pf),
            "mpp": int(mp),
            "nps_det": int(nd),
        }
    return out


def painful_draws_by_specialist(c: Any, lo: str, hi: str) -> dict[str, dict]:
    """{specialist_id(str): {painful,draws}} — the canonical VPP pair in ONE query.

    Combined FULL OUTER JOIN of draws (transaction_logs→TASKS) and painful worst-3
    (SCORECARD). Use this when you only need the VPP numerator+denominator (e.g.
    the vpp_painful_per_1000 sync worker). For identity/NPS too, call
    `scorecard_by_specialist` + `draws_by_specialist` separately.

    Atomic single-snapshot read — numerator and denominator from the same query
    avoids client-side merge drift. Excludes the Snowflake sentinel specialist_id=0.
    """
    rows = c.query(
        f"""
      WITH tl AS (
        SELECT DISTINCT oms_alnum_request_id AS req
        FROM staging.revenue_register.transaction_logs
        WHERE transaction_type != 'interlab_transfer'
          -- half-open (see draws_by_specialist): BETWEEN drops the hi-day of draws
          -- while pain (DATEADD below) keeps it — asymmetric window inflates VPP.
          AND completion_date >= '{lo}'
          AND completion_date < DATEADD(day, 1, '{hi}'::TIMESTAMP)
      ),
      t AS (
        SELECT OMS_REQUEST_ID, MAX(SPECIALIST_ID) AS specialist_id
        FROM STAGING.PROD_DISPATCH_API.TASKS GROUP BY 1
      ),
      draws AS (
        SELECT t.specialist_id, COUNT(*) AS orders_completed
        FROM tl JOIN t ON t.OMS_REQUEST_ID = tl.req
        WHERE t.specialist_id IS NOT NULL GROUP BY 1
      ),
      pain AS (
        -- DISTINCT request_id: SCORECARD has N rows/request (one per test line,
        -- or a re-fired autosave); per-row COUNT_IF over-counts painful (e.g.
        -- MUM1000105 = 12 rows -> 12 "events" for 1 painful request). Canonical
        -- WBR = distinct request, bucketed by CREATED_AT (survey-creation time,
        -- matches Central Ops' own dashboard), NOT gated on SPECIALIST_NPS IS NOT
        -- NULL — a survey can be 'autosaved' with the prick question answered
        -- and NPS left blank; that's still real pain data. Fixed 2026-06-23
        -- (request dedup) + 2026-07-01 (CREATED_AT bucket, drop NPS-null gate;
        -- see memory/feedback_wbr_created_at_bucket_and_nps_null_gate.md).
        SELECT SPECIALIST_ID,
               COUNT(DISTINCT CASE WHEN SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ({_PAINFUL_SQL_LIST})
                                   THEN REQUEST_ID END) AS painful_count
        FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
        WHERE TASK_STATUS=3 AND DELETED_AT IS NULL
          AND CREATED_AT >= '{lo}'::TIMESTAMP
          AND CREATED_AT < DATEADD(day, 1, '{hi}'::TIMESTAMP)
          AND SPECIALIST_ID IS NOT NULL
        GROUP BY 1
      )
      SELECT COALESCE(d.specialist_id, p.SPECIALIST_ID) AS specialist_id,
             COALESCE(p.painful_count, 0) AS painful_count,
             COALESCE(d.orders_completed, 0) AS orders_completed
      FROM draws d FULL OUTER JOIN pain p ON d.specialist_id = p.SPECIALIST_ID
      WHERE COALESCE(d.specialist_id, p.SPECIALIST_ID) IS NOT NULL
        AND COALESCE(d.specialist_id, p.SPECIALIST_ID) != 0""",
        timeout_s=300,
        nocache=True,
    ).rows
    return {str(eid): {"painful": int(pf or 0), "draws": int(dr or 0)} for eid, pf, dr in rows}


def tenure_by_specialist(c: Any, ref: str) -> dict[str, int]:
    """{specialist_id(str): tenure_months} at reference date `ref` (period end)."""
    rows = c.query(
        f"""
      SELECT ID, DATEDIFF('month', TO_TIMESTAMP(CREATED_AT), '{ref}') AS tenure_months
      FROM STAGING.PROD_DISPATCH_API.specialist
      WHERE CREATED_AT IS NOT NULL""",
        timeout_s=120,
        nocache=True,
    ).rows
    return {str(eid): int(tm) for eid, tm in rows if tm is not None}


def tenure_label(tm: int | None) -> str:
    """Bucket tenure-months into the canonical WBR label."""
    if tm is None:
        return "unknown"
    if tm < 1:
        return "<1m"
    if tm < 3:
        return "1-3m"
    if tm < 6:
        return "3-6m"
    if tm < 12:
        return "6-12m"
    if tm < 24:
        return "1-2y"
    return "2y+"


def vpp_per_1000(painful: int, draws: int) -> float | None:
    """Canonical rate. NULL when no draws (cannot divide — not 'perfectly safe')."""
    return round(painful / draws * 1000, 2) if draws else None
