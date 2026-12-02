"""golden_flow_sync — Golden Flow v2 weekly/monthly rollup worker (spec 061).

Pulls per-order signal flags from Snowflake (src/workers/sql/golden_flow_order_grain.sql),
joins the Postgres fatal-complaint set (G6 = fatal-47 + ADD-list, any VOC medium),
computes per-order golden, aggregates week (ISO Mon, IST) / month x
overall/city/channel, UPSERTs golden_flow.rollup (mig 140).

Denominator (spec 063, 2026-07-28, supersedes 062): every order whose REPORT WAS SENT
(status=6 AND report_sent IS NOT NULL), bucketed by REPORT-SENT week/month (IST). Channel = WBR
5-bucket (Camp/ServiceHub/Partner/D2C/eClinic).

  WHY: spec 062 used status=6 / COMPLETED_ON. A probe of week 2026-07-20 found 364 of 23,921
  status=6 orders had NO report timestamp — in the denominator, unable to be golden, and drained
  at no stage. That made golden_staged exceed golden_count by 376, and the UI rendered BOTH
  (78.9% header vs 80.5% Sankey) in one card. Requiring report-sent removes the class entirely.

  COST (accepted, Mohan 2026-07-28): breaks the spec-062 WBR reconciliation. 750 orders report in
  an earlier week than they completed and 25 in a later one (~3.3% weekly drift) vs WBR's ~2-order
  match on COMPLETED_ON. The WBR sheet is unchanged; only Golden Flow re-buckets.

Golden (spec 063): order is golden iff it fired ZERO defects —
  NOT(G1 reschedule | G2 cancel | G3 arrival-late | G4 report-late | G5 sample-reject)
  AND NOT fatal complaint (G6)
  AND NOT(G7 nps<=3 | G8 painful/multi-prick)   # observed-only; ~9% response rate
The milestone gate is GONE: report-sent (enforced in the SQL spine) subsumes booked/arrival/
sample/lab/payment. All five were data-capture gaps, not customer-experience failures — see the
ALL_MILESTONES comment in golden_flow_order_grain.sql for the per-milestone evidence.
golden_count == golden_staged by construction; an AssertionError in _aggregate enforces it.
All signals expressed as per_1000 = count / orders-completed × 1000 (Mohan 2026-07-07).
G7/G8 read small (survey coverage ~9%); nps_responses/g8_responses give that context.

Cadence: daily 02:30 UTC (08:00 IST) via voc-ct-golden-flow.timer; recomputes trailing
8 ISO weeks + trailing 2 months (late reports/complaints/surveys settle ~30d).
Backfill floor 2026-01-05 / 2026-01 (Mohan 2026-07-07: "start from jan 2026, not before").

Exit codes (src.workers._cli.ExitCode): 0 ok | 1 upstream | 2 data | 3 config.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

import typer

from src.lib.golden_flow_evidence import ACCESSION_DEPT_FROM_IST, CONNECTOR_DROP_FROM_IST
from src.lib.golden_flow_evidence import VERSION as EVIDENCE_VERSION
from src.lib.golden_flow_evidence import capture_evidence
from src.shared.voc_taxonomy import VOC_FATAL_FAILURES
from src.workers._cli import ExitCode, setup_worker_logging

_SOURCE = "snowflake:golden_flow_order_grain + pg:voc_complaints"
_ADVISORY_LOCK_KEY = 826  # 824=m28, 825=orders_count — distinct, may run concurrently
_OVERALL_SENTINEL = "_overall_"
# Collection-type scope (mig 189, Mohan 2026-07-31). Every dimension slice is computed once
# per scope: '_all_' (no filter — pre-189 semantics) plus each COLLECTION_TYPE present in the
# period. G3 arrival-late is only meaningful for At-Home; the UI defaults to that scope.
_ALL_COLLECTION_SENTINEL = "_all_"
_BACKFILL_FLOOR_WEEK = date(2026, 1, 5)  # first full ISO week of 2026
_BACKFILL_FLOOR_MONTH = date(2026, 1, 1)

# G6 elevations beyond the fatal-47 (spec 061 ADD-list, Mohan 2026-07-07)
_ADD_LIST: frozenset[tuple[str, str]] = frozenset(
    {
        ("Sample Collection", "Painful prick/ Multiple pricks"),
        ("Lab Excellence", "Repeat Sample / Sample Reject"),
    }
)

_SQL_PATH = "src/workers/sql/golden_flow_order_grain.sql"


# Fatal request_ids across BOTH complaint stores. Columns probe-verified 2026-07-07:
#   voc_complaints."case"   — voc_category, voc_subcategory, fatal_flag (BOOLEAN, curated).
#   analysis.historical_complaints — voc_category, voc_subcategory (its `fatal` TEXT col is
#     spreadsheet-corrupt '#REF!' for ~38% of rows → NOT used as a signal).
# Fatal = pair-match (voc_category, voc_subcategory) IN the fatal-47 + ADD-list, in EITHER
# store, PLUS any case row explicitly flagged fatal_flag IS TRUE.
# Fatal-pair IN-list is built with explicit row-constructor placeholders
# ((%s,%s),(%s,%s),…) rather than a single %(pairs)s: psycopg3 adapts a bare
# tuple-of-tuples as ONE composite value → "IN $1" server syntax error, not a
# row-value list. `_fatal_ids_sql(n)` emits n row constructors; params are the
# flattened pairs, passed twice (once per UNION arm).
def _fatal_ids_sql(n_pairs: int) -> str:
    rows = ", ".join(["(%s, %s)"] * n_pairs)
    return (
        "SELECT DISTINCT c.request_id::text AS request_id "
        'FROM voc_complaints."case" c '
        "WHERE c.request_id IS NOT NULL "
        f"  AND (c.fatal_flag IS TRUE OR (c.voc_category, c.voc_subcategory) IN ({rows})) "
        "UNION "
        "SELECT DISTINCT h.request_id::text "
        "FROM analysis.historical_complaints h "
        "WHERE h.request_id IS NOT NULL "
        f"  AND (h.voc_category, h.voc_subcategory) IN ({rows})"
    )


# Every request_id that has ANY complaint row in either store (fatal + non-fatal).
# nonfatal set is derived in Python as (all - fatal) to avoid re-scanning.
_ALL_IDS_SQL = (
    'SELECT DISTINCT request_id::text FROM voc_complaints."case" WHERE request_id IS NOT NULL '
    "UNION "
    "SELECT DISTINCT request_id::text FROM analysis.historical_complaints WHERE request_id IS NOT NULL"
)

_UPSERT_SQL = """
INSERT INTO golden_flow.rollup (
    period_type, period_start, collection_scope, dimension, dimension_value, metric_key,
    metric_value, sample_size, computed_at
)
VALUES (%s, %s::date, %s, %s, %s, %s, %s::numeric, %s::int, NOW())
ON CONFLICT (period_type, period_start, collection_scope, dimension, dimension_value, metric_key)
DO UPDATE SET metric_value = EXCLUDED.metric_value,
              sample_size  = EXCLUDED.sample_size,
              computed_at  = NOW()
""".strip()

_LAB_SIGNALS = ['late_arrival_lab', 'lab_delay', 'delivery_delay', 'saved_by_lab', 'timing_unknown', 'mixed_delay']

_G_ORDER_DETAIL_COLS = [
    "request_id",
    "alnum_request_id",
    "period_type",
    "period_start",
    "completed_ist",
    "city",
    "channel",
    "all_milestones",
    "g1",
    "g2",
    "g3",
    "g4",
    "g5",
    "g6",
    "g7",
    "g8",
    "fail_reasons",
    # Spec 063b (mig 184) — drilldown context for the failed-cases export.
    "collection_type",
    "has_inhouse",
    "has_national_referral",
    "has_outsourced",
    *_LAB_SIGNALS,
    "evidence",
]

_ORDER_DETAIL_INSERT_SQL = f"""
INSERT INTO golden_flow.order_detail (
    {", ".join(_G_ORDER_DETAIL_COLS)}, computed_at
)
VALUES ({", ".join("%s::jsonb" if col == "evidence" else "%s" for col in _G_ORDER_DETAIL_COLS)}, NOW())
ON CONFLICT (period_type, period_start, request_id)
DO UPDATE SET alnum_request_id = EXCLUDED.alnum_request_id,
              completed_ist    = EXCLUDED.completed_ist,
              city             = EXCLUDED.city,
              channel          = EXCLUDED.channel,
              all_milestones   = EXCLUDED.all_milestones,
              g1               = EXCLUDED.g1,
              g2               = EXCLUDED.g2,
              g3               = EXCLUDED.g3,
              g4               = EXCLUDED.g4,
              g5               = EXCLUDED.g5,
              g6               = EXCLUDED.g6,
              g7               = EXCLUDED.g7,
              g8               = EXCLUDED.g8,
              fail_reasons     = EXCLUDED.fail_reasons,
              collection_type       = EXCLUDED.collection_type,
              has_inhouse           = EXCLUDED.has_inhouse,
              has_national_referral = EXCLUDED.has_national_referral,
              has_outsourced        = EXCLUDED.has_outsourced,
              late_arrival_lab = EXCLUDED.late_arrival_lab,
              lab_delay = EXCLUDED.lab_delay,
              delivery_delay = EXCLUDED.delivery_delay,
              saved_by_lab = EXCLUDED.saved_by_lab,
              timing_unknown = EXCLUDED.timing_unknown,
              mixed_delay = EXCLUDED.mixed_delay,
              evidence = EXCLUDED.evidence,
              computed_at      = NOW()
""".strip()

_G_ORDER_COLS = [  # column order of the GF1 SELECT (REST rows are positional lists)
    # MUST match the final SELECT alias order 1:1 (GF V-16, feedback_positional_zip_needs_alias_guard).
    # Spec 062: BOOKED_IST→COMPLETED_IST; ALL_MILESTONES added after IS_DENOMINATOR.
    "REQUEST_ID",
    "ALNUM_REQUEST_ID",
    "COMPLETED_IST",
    "CITY",
    "CHANNEL",
    "IS_DENOMINATOR",
    "ALL_MILESTONES",
    "G1_RESCHEDULE",
    "G2_CANCEL",
    "G3_ARRIVAL_LATE",
    "G4_REPORT_LATE",
    "G5_SAMPLE_REJECT",
    "G7_NPS_DETRACTOR",
    "G8_PAINFUL_PRICK",
    "NPS_RESPONDED",
    "G8_RESPONDED",
    "D1_TRANSPORT_LATE",
    "D2_ACCESSION_WAIT",
    "D3_LAB_TO_REPORT",
    # Spec 063b (2026-07-28) — appended LAST to preserve the positional zip (GF V-16).
    # COLLECTION_TYPE is TEXT ('At-Home'|'In-Clinic'|'Camps'|'ServiceHub'|None); the three HAS_* are
    # tri-state booleans (True/False/None) where None == "no lab data for this order".
    "COLLECTION_TYPE",
    "HAS_INHOUSE",
    "HAS_NATIONAL_REFERRAL",
    "HAS_OUTSOURCED",
    *(key.upper() for key in _LAB_SIGNALS),
]

# Explicit column classification for _pull_orders parsing (spec 063b). Replaces the old
# `_G_ORDER_COLS[5:]` slice, which assumed "every column after CHANNEL is a boolean" — an
# assumption that silently broke the moment a TEXT or tri-state column was appended.
# A new column MUST be added to exactly one of these lists (or deliberately to neither, like
# COLLECTION_TYPE, which stays a raw string); the alias-order test enforces the roster.
_G_BOOL_COLS = [
    "IS_DENOMINATOR",
    "ALL_MILESTONES",
    "G1_RESCHEDULE",
    "G2_CANCEL",
    "G3_ARRIVAL_LATE",
    "G4_REPORT_LATE",
    "G5_SAMPLE_REJECT",
    "G7_NPS_DETRACTOR",
    "G8_PAINFUL_PRICK",
    "NPS_RESPONDED",
    "G8_RESPONDED",
    "D1_TRANSPORT_LATE",
    "D2_ACCESSION_WAIT",
    "D3_LAB_TO_REPORT",
]

# None-preserving booleans: None == "no transaction_logs row for this order" (no lab data),
# which is NOT the same as False ("this lab type was not involved").
_G_TRISTATE_BOOL_COLS = [
    "HAS_INHOUSE",
    "HAS_NATIONAL_REFERRAL",
    "HAS_OUTSOURCED",
    *(key.upper() for key in _LAB_SIGNALS),
]

log = logging.getLogger("golden_flow_sync")
app = typer.Typer(add_completion=False)


# --------------------------------------------------------------------------
# period math (ISO Monday, IST dates — reuse of build_wbr_city._iso_monday)
# --------------------------------------------------------------------------


def _iso_monday(d: date) -> date:
    return d - timedelta(days=d.isoweekday() - 1)


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _weeks_to_compute(mode: str, weeks_back: int, start: date, today: date) -> list[date]:
    if mode == "backfill":
        first = _iso_monday(max(start, _BACKFILL_FLOOR_WEEK))
    else:
        first = _iso_monday(today) - timedelta(weeks=weeks_back)
        first = max(first, _BACKFILL_FLOOR_WEEK)
    last = _iso_monday(today)
    out, cur = [], first
    while cur <= last:
        out.append(cur)
        cur += timedelta(weeks=1)
    return out


def _months_to_compute(mode: str, today: date) -> list[date]:
    if mode == "backfill":
        first = _BACKFILL_FLOOR_MONTH
    else:
        prev = _month_start(today) - timedelta(days=1)
        first = max(_month_start(prev), _BACKFILL_FLOOR_MONTH)
    out, cur = [], first
    while cur <= _month_start(today):
        out.append(cur)
        cur = _month_start(cur + timedelta(days=32))
    return out


# --------------------------------------------------------------------------
# connections (mirror voc_metrics_orders_count_sync patterns)
# --------------------------------------------------------------------------


def _get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_metrics_writer", autocommit=False)


def _build_snowflake_client():
    import os

    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    if not account or not pat:
        raise ValueError("Missing SNOWFLAKE_ACCOUNT / SNOWFLAKE_PAT")
    return SnowflakeClient(
        account=account,
        pat=pat,
        warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH"),
        role=os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN"),
    )


# --------------------------------------------------------------------------
# parsing (Snowflake REST returns every cell as a string)
# --------------------------------------------------------------------------


def _parse_bool(v) -> bool:
    return str(v).strip().lower() == "true"


def _parse_date(v) -> Optional[date]:
    # REST path can serialize DATE as epoch-day-int-string ("20508") — same
    # gotcha as roster_sync.py:86-88 / voc_metrics_orders_count_sync.
    if isinstance(v, date):
        return v
    s = str(v).strip()
    try:
        return date.fromisoformat(s)
    except (ValueError, TypeError):
        try:
            return date(1970, 1, 1) + timedelta(days=int(s))
        except (ValueError, TypeError):
            return None


def _pull_orders(sfc, start: date, end: date, as_of_ist: datetime) -> list[dict]:
    sql_template = open(_SQL_PATH).read()
    sql = sql_template.format(
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        as_of_ist=as_of_ist.strftime("%Y-%m-%d %H:%M:%S"),
        connector_drop_from=CONNECTOR_DROP_FROM_IST,
        accession_dept_from=ACCESSION_DEPT_FROM_IST,
    )
    result = sfc.query(sql, timeout_s=300, nocache=True)
    rows = []
    for raw in result.rows:
        rec = dict(zip(_G_ORDER_COLS, raw, strict=False))
        completed = _parse_date(rec["COMPLETED_IST"])
        if completed is None:
            log.warning("bad_completed_ist_dropped", extra={"raw": str(rec["COMPLETED_IST"])[:40]})
            continue
        rec["COMPLETED_IST"] = completed
        # Spec 063b: parse ONLY the known-boolean columns. This was `_G_ORDER_COLS[5:]` — an
        # open-ended slice that meant "everything after CHANNEL is a bool". Appending
        # COLLECTION_TYPE (TEXT) and the tri-state HAS_* flags broke that assumption: the slice
        # would have coerced the collection label to a bool and flattened None → False, erasing
        # the "no lab data" state. An explicit list fails visibly if a column is added without
        # classifying it, instead of silently mangling the value.
        for col in _G_BOOL_COLS:
            rec[col] = _parse_bool(rec[col])
        # Tri-state: None must survive as None ("no transaction_logs row"), NOT collapse to False
        # ("no in-house lab involved"). Those are different facts and the export shows both.
        for col in _G_TRISTATE_BOOL_COLS:
            rec[col] = None if rec.get(col) is None else _parse_bool(rec[col])
        rows.append(rec)
    return rows


# Spec 063: orders that COMPLETED (status=6) in the window but have NO report-sent timestamp.
# The spine excludes them from the denominator, so _pull_orders never returns them — this counts
# them separately so the UI footnote can name what was left out instead of silently dropping it
# (Mohan 2026-07-28: "call out the flows which have missing timestamps and which timestamps").
#
# Lives in a .sql file, NOT inline here, for the same reason golden_flow_order_grain.sql does:
# inlining Snowflake DDL in this module makes ops/lint-snowflake-aliases.sh treat the whole file
# as Snowflake-using, which then false-positives on _fatal_ids_sql's POSTGRES lowercase aliases
# (voc_complaints."case" — lowercase is correct there). Keeping SF SQL in .sql files preserves
# the guard where it applies and keeps it off the Postgres helpers.
_EXCLUDED_SQL_PATH = "src/workers/sql/golden_flow_excluded_no_report.sql"


def _count_excluded_no_report(sfc, start: date, end: date, as_of_ist: datetime) -> int:
    """Orders completed in-window whose report was never sent (excluded from the denominator).

    Returns 0 and logs on failure — the footnote degrades to "not available" rather than
    failing the whole rollup for a diagnostic count.
    """
    sql = (
        open(_EXCLUDED_SQL_PATH)
        .read()
        .format(
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            as_of_ist=as_of_ist.strftime("%Y-%m-%d %H:%M:%S"),
        )
    )
    try:
        result = sfc.query(sql, timeout_s=300, nocache=True)
    except Exception as exc:  # noqa: BLE001 — diagnostic only, must not fail the rollup
        log.warning("excluded_no_report_query_failed", extra={"err": str(exc)[:200]})
        return 0
    return len(result.rows)


# --------------------------------------------------------------------------
# G6 — fatal complaint set (Postgres, both stores, taxonomy fatal-47 + ADD)
# --------------------------------------------------------------------------


def _fatal_pairs() -> list[tuple[str, str]]:
    return sorted(set(VOC_FATAL_FAILURES) | _ADD_LIST)


def _load_complaint_sets(conn) -> tuple[set[str], set[str]]:
    """Returns (fatal_request_ids, nonfatal_request_ids), normalized as stripped strings.

    Fatal pairs are bound via explicit ((%s,%s),…) row constructors — see
    `_fatal_ids_sql`. Params = the flattened pairs, repeated once per UNION arm.
    """
    pairs = _fatal_pairs()
    flat = [v for pair in pairs for v in pair]
    with conn.cursor() as cur:
        cur.execute(_fatal_ids_sql(len(pairs)), flat + flat)
        fatal = {str(r[0]).strip() for r in cur.fetchall()}
        cur.execute(_ALL_IDS_SQL)
        all_ids = {str(r[0]).strip() for r in cur.fetchall()}
    nonfatal = all_ids - fatal
    return fatal, nonfatal


def _order_matches(rec: dict, id_set: set[str]) -> bool:
    return str(rec["REQUEST_ID"]).strip() in id_set or str(rec["ALNUM_REQUEST_ID"]).strip() in id_set


# --------------------------------------------------------------------------
# aggregation
# --------------------------------------------------------------------------

_G_KEYS = ["g1", "g2", "g3", "g4", "g5", "g6", "g7", "g8"]
# Spec 219: per-period count of non-golden orders by EXACT defect combination, overall dimension
# only, e.g. combo_g3+g4 = orders that fired G3 and G4 and nothing else. Sparse (only combinations
# that occurred); golden = denominator - sum(combo_*). The path-to-91 view needs the overlap,
# which the per-signal counts lose.
_COMBO_PREFIX = "combo_"
_G_FLAG_COLS = {
    "g1": "G1_RESCHEDULE",
    "g2": "G2_CANCEL",
    "g3": "G3_ARRIVAL_LATE",
    "g4": "G4_REPORT_LATE",
    "g5": "G5_SAMPLE_REJECT",
    "g7": "G7_NPS_DETRACTOR",
    "g8": "G8_PAINFUL_PRICK",
}

_G_SIGNAL_LABELS = {
    "g1": "G1 reschedule",
    "g2": "G2 cancel",
    "g3": "G3 arrival-late",
    "g4": "G4 report-late",
    "g5": "G5 sample-reject",
    "g6": "G6 fatal complaint",
    "g7": "G7 NPS detractor",
    "g8": "G8 painful/multiple pricks",
}

# ── Staged flare-out Sankey (Mohan 2026-07-24) ──────────────────────────────
# Each broken order drains at the FIRST stage where any of its defects fired.
# The drain PRIORITY ORDER within/across stages is locked: g1<g2<g3<g8<g5<g4<g6<g7.
# So the 8 defects are attributed to exactly ONE stage each (counted once —
# fixes the overlap problem where a plain g*_count double-counts multi-defect
# orders). Sum of stageN_drain == broken == denominator - golden_staged.
#
# _STAGE_DEFECTS maps stage index (1..5) -> defect keys drained there, in
# priority order. _DEFECT_PRIORITY is the flat earliest-first scan order.
_STAGE_DEFECTS: dict[int, list[str]] = {
    1: ["g1", "g2"],  # Booking & pre-collection
    2: ["g3", "g8"],  # Collection
    3: ["g5"],  # Processing
    4: ["g4", "g6"],  # Reporting
    5: ["g7"],  # Complaints post-facto
}
_DEFECT_PRIORITY: list[str] = ["g1", "g2", "g3", "g8", "g5", "g4", "g6", "g7"]
_DEFECT_STAGE: dict[str, int] = {k: s for s, ks in _STAGE_DEFECTS.items() for k in ks}

# ── Import-time roster parity guard (spec 063, added after adversarial verify) ──────────────
# _aggregate asserts golden_staged == golden_count. That invariant holds ONLY while every signal
# in _G_KEYS is drainable via _DEFECT_PRIORITY: a defect that fires but matches no priority entry
# makes an order `broken` yet drains at NO stage, so golden_staged exceeds golden_count and the
# assertion raises.
#
# BLAST RADIUS (measured, not assumed): _aggregate runs inside the per-slice loop with no
# try/except, so ONE drifted signal aborts the ENTIRE nightly rollup — every period, every
# dimension — and the dashboard silently freezes on stale data. Reproduced by adding a 9th key
# to _G_KEYS alone: "AssertionError: golden_staged (1) != golden_count (0)".
#
# Failing HERE, at import, converts that 02:30-UTC prod outage into an immediately-obvious
# ImportError in CI and in any test that imports this module. The two lists must move together.
_UNDRAINABLE_SIGNALS = set(_G_KEYS) - set(_DEFECT_PRIORITY)
if _UNDRAINABLE_SIGNALS:
    raise AssertionError(
        f"signals in _G_KEYS but not drainable via _DEFECT_PRIORITY: {sorted(_UNDRAINABLE_SIGNALS)}. "
        "Every g-key MUST appear in _DEFECT_PRIORITY (and in _STAGE_DEFECTS) or _aggregate's "
        "golden_staged == golden_count assertion will abort the whole rollup at runtime."
    )
_UNSTAGED_SIGNALS = set(_DEFECT_PRIORITY) - set(_DEFECT_STAGE)
if _UNSTAGED_SIGNALS:
    raise AssertionError(
        f"defects in _DEFECT_PRIORITY but assigned to no stage in _STAGE_DEFECTS: "
        f"{sorted(_UNSTAGED_SIGNALS)}. stage<N>_drain would silently omit them."
    )


def _lab_flags(rec: dict, flags: dict) -> dict:
    """Stage-scoped diagnostics: information never changes the golden partition."""
    eligible = not any(flags[k] for k in ("g1", "g2", "g3", "g8"))
    report_drain = eligible and not flags["g5"] and flags["g4"]
    out = {key: rec.get(key.upper()) for key in _LAB_SIGNALS}
    out["late_arrival_lab"] = out["late_arrival_lab"] if eligible else False
    out["saved_by_lab"] = out["saved_by_lab"] if eligible and not flags["g5"] else False
    for key in ("lab_delay", "delivery_delay", "timing_unknown", "mixed_delay"):
        out[key] = out[key] if report_drain else False
    return out


def _aggregate(orders: Iterable[dict], fatal_ids: set[str], nonfatal_ids: set[str]) -> dict[str, float]:
    """One dimension-slice of orders -> {metric_key: value} + special _samples."""
    total = denom = golden = nps_resp = g8_resp = 0
    g = {k: 0 for k in _G_KEYS}
    d1 = d2 = d3 = nonfatal = diag_any = 0
    # Staged attribution: each broken order counted ONCE at its earliest-priority
    # defect's stage. stage_drain_by_defect[k] = orders whose EARLIEST defect is k.
    stage_drain_by_defect = {k: 0 for k in _DEFECT_PRIORITY}
    lab_counts = {key: 0 for key in _LAB_SIGNALS}
    lab_available = True
    combos: dict[str, int] = {}
    for rec in orders:
        total += 1
        if not rec["IS_DENOMINATOR"]:
            continue
        denom += 1
        is_fatal = _order_matches(rec, fatal_ids)
        is_nonfatal = _order_matches(rec, nonfatal_ids)
        if rec["NPS_RESPONDED"]:
            nps_resp += 1
        # g8 (painful prick) has its own survey question / responder base — NOT
        # the NPS base (Codex adversarial 2026-07-07). See G8_RESPONDED in the SQL.
        if rec.get("G8_RESPONDED"):
            g8_resp += 1
        flags = {k: rec[col] for k, col in _G_FLAG_COLS.items()}
        flags["g6"] = is_fatal
        lab = _lab_flags(rec, flags)
        lab_available = lab_available and "LAB_DELAY" in rec
        for key, value in lab.items():
            lab_counts[key] += int(value is True)
        for k in _G_KEYS:
            g[k] += int(flags[k])
        # Spec 063 (2026-07-28): golden iff the order fired ZERO defects. The milestone gate is
        # gone — the SQL spine now requires report-sent for denominator membership, so every order
        # here provably finished its journey (ALL_MILESTONES is TRUE by construction upstream).
        #
        # WHY THIS CHANGED — the bug it fixes: under spec 062 an order could be non-golden via
        # ALL_MILESTONES=False while firing zero defect flags. Such an order took the `else` branch,
        # scanned _DEFECT_PRIORITY, matched nothing, and drained at NO stage. It vanished from both
        # sides: not in golden_count, not in any stage_drain. golden_staged (= denom - total_drained)
        # therefore EXCEEDED golden_count by exactly that population — 376 orders in the 2026-07-20
        # probe — and the UI rendered both (78.9% header vs 80.5% Sankey) in the same card.
        #
        # The partition is now EXHAUSTIVE by construction: an order is either defect-free (golden)
        # or has ≥1 defect flag (drains at exactly one stage). No third bucket exists, so
        # golden_staged == golden_count identically. The `for` loop below cannot fall through:
        # `broken` is True iff some flag in _DEFECT_PRIORITY is set. Asserted by the invariant
        # check after the loop — a silent recurrence of this class would fail loudly.
        broken = any(flags.values())
        if not broken:
            golden += 1
        else:
            combo = _COMBO_PREFIX + "+".join(k for k in _G_KEYS if flags[k])
            combos[combo] = combos.get(combo, 0) + 1
            # Attribute a broken order to its EARLIEST fired defect (locked priority scan
            # g1<g2<g3<g8<g5<g4<g6<g7), counted ONCE — fixes the double-count a plain g*_count
            # produces for multi-defect orders.
            for k in _DEFECT_PRIORITY:
                if flags[k]:
                    stage_drain_by_defect[k] += 1
                    break
        d1 += int(rec["D1_TRANSPORT_LATE"])
        d2 += int(rec["D2_ACCESSION_WAIT"])
        d3 += int(rec["D3_LAB_TO_REPORT"])
        nonfatal += int(is_nonfatal)
        diag_any += int(rec["D1_TRANSPORT_LATE"] or rec["D2_ACCESSION_WAIT"] or rec["D3_LAB_TO_REPORT"] or is_nonfatal)

    # One consistent unit: defects per 1000 orders COMPLETED (Mohan 2026-07-07).
    # DPMO/86-opportunities dropped — per_1000 is interpretable and comparable.
    def per_1000(count: int) -> Optional[float]:
        return round(count / denom * 1000, 2) if denom else None

    m: dict[str, Optional[float]] = {
        "total_requests": total,
        "denominator": denom,
        "golden_count": golden,
        "golden_pct": round(golden / denom * 100, 2) if denom else None,
        "nps_responses": nps_resp,
        "g8_responses": g8_resp,
        "response_rate_pct": round(nps_resp / denom * 100, 2) if denom else None,
        # New keys (2026-10-17): D1/D2 now mean transport and accession wait on the RL chain. Old
        # periods keep d1_count/d2_count (sample->hub, hub->lab) and show "—" for these keys.
        "d1_transport_late_count": d1,
        "d2_accession_wait_count": d2,
        "d3_count": d3,
        "nonfatal_complaint_count": nonfatal,
        "diagnostic_any_count": diag_any,
    }
    for k in _G_KEYS:
        m[f"{k}_count"] = g[k]
        # per-1000 base is ALWAYS denominator (orders completed) — every signal,
        # incl. g7/g8. G7/G8 read small (survey coverage) — intended. Coverage
        # visible via nps_responses / g8_responses / response_rate_pct.
        m[f"per_1000_{k}"] = per_1000(g[k])

    # ── Staged flare-out metric_keys (Mohan 2026-07-24) ──────────────────────
    # stage_drain_<k> = orders whose EARLIEST-priority defect is <k> (counted once).
    # stage<N>_drain  = sum of that stage's defects' drains.
    # stage<N>_entered = orders reaching stage N = denom minus everything drained
    #   by earlier stages (survivor count flowing INTO the stage).
    # golden_staged = orders surviving all 5 stages' defect drains (== denom - total
    #   defect-drained). Spec 063: this is now IDENTICAL to golden_count by construction —
    #   the golden/broken partition is exhaustive (see _aggregate's main loop), so there is no
    #   third population to diverge. Retained as a separate key because the rollup schema, the
    #   API contract, and the Sankey all read it; the G-guard below enforces the equality.
    for k in _DEFECT_PRIORITY:
        m[f"stage_drain_{k}"] = stage_drain_by_defect[k]
    for key, count in lab_counts.items():
        metric = f"{key}_count" if key in ("late_arrival_lab", "saved_by_lab") else f"stage_drain_{key}"
        m[metric] = count if lab_available else None
    if lab_available and sum(lab_counts[key] for key in ("lab_delay", "delivery_delay", "timing_unknown")) != stage_drain_by_defect["g4"]:
        raise AssertionError("Lab delay attribution must partition the report-late first-defect drain")
    total_drained = sum(stage_drain_by_defect.values())
    entered = denom
    for stage in range(1, 6):
        m[f"stage{stage}_entered"] = entered
        stage_drain = sum(stage_drain_by_defect[k] for k in _STAGE_DEFECTS[stage])
        m[f"stage{stage}_drain"] = stage_drain
        entered -= stage_drain
    m["golden_staged"] = denom - total_drained  # survivors of all stages (defect-only)

    # ── G-guard (spec 063) ───────────────────────────────────────────────────
    # The 78.9%-vs-80.5% bug was SILENT: two definitions of "golden" diverged by 376 orders and
    # both rendered in the same card. This invariant makes a recurrence LOUD at compute time,
    # before anything is persisted. It holds by construction — if it ever fails, either the
    # partition in the main loop stopped being exhaustive or the SQL spine stopped guaranteeing
    # report-sent, and the numbers on the dashboard are lying again.
    if m["golden_staged"] != golden:
        raise AssertionError(
            f"golden_staged ({m['golden_staged']}) != golden_count ({golden}); "
            f"denom={denom} total_drained={total_drained}. The golden/broken partition is no "
            "longer exhaustive — orders are draining at no stage (spec 063 regression)."
        )
    m["_denom"] = denom  # sample_size carriers, not persisted as keys
    m["_nps_resp"] = nps_resp
    m["_g8_resp"] = g8_resp
    m["_combos"] = combos
    return m


# sample_size = denominator (orders completed) for EVERY metric_key — per_1000 base is
# always orders completed (Mohan 2026-07-07). nps_responses / g8_responses carry the
# responder COUNT as their metric_value (survey-coverage context), sample_size=denom.


def _rows_for_period(
    period_type: str, period_start: date, orders: list[dict], fatal_ids: set[str], nonfatal_ids: set[str]
) -> list[tuple]:
    slices: list[tuple[str, str, list[dict]]] = [("overall", _OVERALL_SENTINEL, orders)]
    for dim, col in (("city", "CITY"), ("channel", "CHANNEL")):
        vals = sorted({rec[col] for rec in orders})
        for v in vals:
            slices.append((dim, v, [rec for rec in orders if rec[col] == v]))
    out: list[tuple] = []
    for dim, dim_val, subset in slices:
        m = _aggregate(subset, fatal_ids, nonfatal_ids)
        denom = m.pop("_denom")
        m.pop("_nps_resp")
        m.pop("_g8_resp")
        combos = m.pop("_combos")
        if dim == "overall":
            m.update(combos)
        # sample_size = denominator for EVERY key — all metrics are a % of orders
        # completed (Mohan 2026-07-07); G7/G8 will read small, which is intended.
        for key, val in m.items():
            out.append((period_type, period_start.isoformat(), dim, dim_val, key, val, denom))
    return out


def _scoped_rows_for_period(
    period_type: str, period_start: date, orders: list[dict], fatal_ids: set[str], nonfatal_ids: set[str]
) -> list[tuple]:
    """Rollup rows with the collection_scope column (mig 189).

    Wraps _rows_for_period once per collection scope: '_all_' (every order) plus each
    non-null COLLECTION_TYPE present in the period. Row shape matches _UPSERT_SQL:
    (period_type, period_start, collection_scope, dimension, dimension_value, key, value, denom).
    Orders with COLLECTION_TYPE None (no transaction_logs row) count only in '_all_'.
    """
    scopes: list[tuple[str, list[dict]]] = [(_ALL_COLLECTION_SENTINEL, orders)]
    for ct in sorted({rec.get("COLLECTION_TYPE") for rec in orders} - {None}):
        scopes.append((ct, [rec for rec in orders if rec.get("COLLECTION_TYPE") == ct]))
    out: list[tuple] = []
    for scope, subset in scopes:
        for pt, ps, dim, dim_val, key, val, denom in _rows_for_period(
            period_type, period_start, subset, fatal_ids, nonfatal_ids
        ):
            out.append((pt, ps, scope, dim, dim_val, key, val, denom))
    return out


def _failed_rows_for_period(
    period_type: str, period_start: date, orders: list[dict], fatal_ids: set[str], nonfatal_ids: set[str]
) -> list[tuple]:
    """Failed orders plus stage-eligible information figures (including golden saves)."""
    del nonfatal_ids  # kept for signature symmetry with _rows_for_period
    out: list[tuple] = []
    for rec in orders:
        if not rec["IS_DENOMINATOR"]:
            continue
        flags = {k: rec[col] for k, col in _G_FLAG_COLS.items()}
        flags["g6"] = _order_matches(rec, fatal_ids)
        broken = any(flags.values())
        # Spec 063: golden iff zero defects — MUST mirror _aggregate's partition exactly. The old
        # `and rec["ALL_MILESTONES"]` term is gone (report-sent is enforced in the SQL spine), and
        # with it the "milestone-missing" reason: an order can no longer be non-golden without a
        # defect flag, so that reason string is unreachable by construction. If these two functions
        # ever disagree, order_detail rows stop matching the rollup counts.
        lab = _lab_flags(rec, flags)
        if not broken and not any(value is True for value in lab.values()):
            continue
        reasons = [_G_SIGNAL_LABELS[k] for k in _G_KEYS if flags[k]]
        out.append(
            (
                str(rec["REQUEST_ID"]).strip(),
                str(rec["ALNUM_REQUEST_ID"]).strip() if rec.get("ALNUM_REQUEST_ID") else None,
                period_type,
                period_start.isoformat(),
                rec["COMPLETED_IST"].isoformat(),
                rec["CITY"],
                rec["CHANNEL"],
                bool(rec["ALL_MILESTONES"]),
                *(bool(flags[k]) for k in _G_KEYS),
                "; ".join(reasons),
                # Spec 063b — order MUST match _G_ORDER_DETAIL_COLS exactly (positional INSERT).
                # No bool() coercion on the HAS_* flags: None means "no lab data for this order"
                # and must reach Postgres as NULL, not FALSE.
                rec.get("COLLECTION_TYPE"),
                rec.get("HAS_INHOUSE"),
                rec.get("HAS_NATIONAL_REFERRAL"),
                rec.get("HAS_OUTSOURCED"),
                *(lab[key] for key in _LAB_SIGNALS),
                json.dumps(rec["EVIDENCE"], ensure_ascii=False) if rec.get("EVIDENCE") else None,
            )
        )
    return out


def _write_failed_evidence(sfc, conn, period_type, period_start, orders, fatal_ids, nonfatal_ids, as_of):
    """Same transaction as the rollup; bounded source batches avoid multi-GB snapshots.

    Returns (failed_row_count, quarantined_request_ids). Quarantined ids disagreed between
    grain flags and evidence recompute; they are omitted from order_detail and should be
    dropped from the rollup denominator (QualityLead option 2, 2026-11-30).
    """
    count = 0
    quarantined: set[str] = set()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM golden_flow.order_detail WHERE period_type = %s AND period_start = %s::date",
                    (period_type, period_start.isoformat()))
        for batch in capture_evidence(sfc, conn, orders, fatal_ids, _fatal_pairs(), as_of, quarantined):
            details = _failed_rows_for_period(period_type, period_start, batch, fatal_ids, nonfatal_ids)
            cur.executemany(_ORDER_DETAIL_INSERT_SQL, details)
            count += len(details)
    return count, quarantined


def _period_has_current_evidence(conn, period_type, period_start):
    """Resume only complete, internally reconciled snapshots of the current rules."""
    lab_metrics = [f"{key}_count" if key in ("late_arrival_lab", "saved_by_lab") else f"stage_drain_{key}"
                   for key in _LAB_SIGNALS]
    wanted = ["denominator", "golden_count", *lab_metrics]
    broken = "(g1 OR g2 OR g3 OR g4 OR g5 OR g6 OR g7 OR g8)"
    member = " OR ".join([broken, *_LAB_SIGNALS])
    counts = ", ".join(f"COUNT(*) FILTER (WHERE {key} IS TRUE)" for key in _LAB_SIGNALS)
    with conn.cursor() as cur:
        cur.execute("""
            SELECT jsonb_object_agg(metric_key, metric_value), COUNT(DISTINCT computed_at), MIN(computed_at)
            FROM golden_flow.rollup
            WHERE period_type = %s AND period_start = %s AND collection_scope = '_all_'
              AND dimension = 'overall' AND dimension_value = '_overall_' AND metric_key = ANY(%s)
        """, (period_type, period_start, wanted))
        metrics, stamps, computed_at = cur.fetchone()
        if stamps != 1 or not metrics or any(metrics.get(key) is None for key in wanted):
            return False
        # Spec 219: a period stored before combo_* rows existed is not current — without this,
        # backfill would skip it and the Path view would show "—" for that month forever.
        cur.execute("""
            SELECT COALESCE(SUM(metric_value), 0) FROM golden_flow.rollup
            WHERE period_type = %s AND period_start = %s AND collection_scope = '_all_'
              AND dimension = 'overall' AND left(metric_key, %s) = %s
        """, (period_type, period_start, len(_COMBO_PREFIX), _COMBO_PREFIX))
        (combo_sum,) = cur.fetchone()
        if int(combo_sum) != int(metrics["denominator"]) - int(metrics["golden_count"]):
            return False
        cur.execute(f"""
            SELECT COUNT(*), COUNT(*) FILTER (WHERE {member}), COUNT(*) FILTER (WHERE {broken}),
                   {counts},
                   COUNT(*) FILTER (WHERE evidence->>'version' IS DISTINCT FROM %s
                     OR CASE WHEN jsonb_typeof(evidence->'rows') = 'array'
                        THEN jsonb_array_length(evidence->'rows') = 0 ELSE TRUE END),
                   COUNT(DISTINCT computed_at), MIN(computed_at)
            FROM golden_flow.order_detail WHERE period_type = %s AND period_start = %s
        """, (EVIDENCE_VERSION, period_type, period_start))
        total, members, broken_count, *rest = cur.fetchone()
    *lab_counts, invalid, detail_stamps, detail_computed = rest
    # Empty periods have no evidence version to authenticate: safely recompute them.
    return (total > 0 and total == members and invalid == 0 and detail_stamps == 1
            and detail_computed == computed_at and broken_count == metrics["denominator"] - metrics["golden_count"]
            and all(count == metrics[key] for count, key in zip(lab_counts, lab_metrics, strict=True)))


def _write_rollups(conn, rows):
    with conn.cursor() as cur:
        # UPSERT FIRST, then self-healing prune — both in ONE transaction (atomic; a mid-batch
        # failure rolls back both). Upserting first means the prune runs on the post-upsert
        # state, so it can only remove channel rows that this run did NOT re-emit — a channel
        # that vanished from a period (or a stale pre-062 bucket) can't linger past a recompute.
        for r in rows:
            cur.execute(_UPSERT_SQL, r)
        # Init an entry for EVERY (period_type, period_start) recomputed — not only those with
        # channel rows — so a period that returned 0 orders (empty channel set) still prunes its
        # stale channel rows (adversary #2). Without this a zeroed period keeps last run's rows.
        emitted_channels: dict[tuple[str, str, str], set[str]] = {}
        emitted_scopes: dict[tuple[str, str], set[str]] = {}
        emitted_combos: dict[tuple[str, str, str], set[str]] = {}
        for pt, ps, scope, dim, dim_val, key, *_ in rows:
            emitted_scopes.setdefault((pt, ps), set()).add(scope)
            emitted_channels.setdefault((pt, ps, scope), set())
            emitted_combos.setdefault((pt, ps, scope), set())
            if dim == "channel":
                emitted_channels[(pt, ps, scope)].add(dim_val)
            if key.startswith(_COMBO_PREFIX):
                emitted_combos[(pt, ps, scope)].add(key)
        for (pt, ps, scope), keep in emitted_channels.items():
            # dimension='channel' is the NON-NEGOTIABLE structural guard — it MUST NOT be removed
            # (it is the only thing keeping this DELETE off overall/city rows). %s::text[] casts
            # the array so an EMPTY keep ([] → '{}'::text[]) is well-typed; `<> ALL('{}')` is
            # vacuously TRUE → deletes all channel rows for a zero-order period (intended).
            cur.execute(
                "DELETE FROM golden_flow.rollup "
                "WHERE period_type = %s AND period_start = %s::date AND collection_scope = %s "
                "AND dimension = 'channel' AND dimension_value <> ALL(%s::text[])",
                (pt, ps, scope, list(keep)),
            )
        # Spec 219: combo_* rows are sparse, so a combination that no longer occurs in a
        # recomputed period must go, or its old count lingers and the path-to-91 view sums it.
        for (pt, ps, scope), keep in emitted_combos.items():
            cur.execute(
                "DELETE FROM golden_flow.rollup "
                "WHERE period_type = %s AND period_start = %s::date AND collection_scope = %s "
                "AND dimension = 'overall' AND left(metric_key, %s) = %s "
                "AND metric_key <> ALL(%s::text[])",
                (pt, ps, scope, len(_COMBO_PREFIX), _COMBO_PREFIX, list(keep)),
            )
        # Mig 189 analogue of the channel prune: a collection scope this run did NOT re-emit
        # for a recomputed period (e.g. no Camps orders that week) must not linger from a
        # prior run. Scoped to the recomputed periods only; '_all_' is always emitted.
        for (pt, ps), scopes in emitted_scopes.items():
            cur.execute(
                "DELETE FROM golden_flow.rollup "
                "WHERE period_type = %s AND period_start = %s::date "
                "AND collection_scope <> ALL(%s::text[])",
                (pt, ps, list(scopes)),
            )


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


@app.command()
def run(
    mode: str = typer.Option("weekly", help="weekly | backfill (resumes complete current-version closed periods)"),
    weeks_back: int = typer.Option(8, help="trailing ISO weeks to recompute (weekly mode)"),
    start: str = typer.Option("2026-01-05", help="backfill start (ISO date, floor 2026-01-05)"),
) -> None:
    setup_worker_logging("golden_flow_sync")
    if mode not in ("weekly", "backfill"):
        log.error("bad_mode", extra={"mode": mode})
        raise typer.Exit(int(ExitCode.CONFIG))

    as_of_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(microsecond=0)
    today = as_of_ist.date()
    weeks = _weeks_to_compute(mode, weeks_back, date.fromisoformat(start), today)
    months = _months_to_compute(mode, today)
    log.info(
        "plan",
        extra={"weeks": len(weeks), "months": len(months), "mode": mode, "as_of_ist": as_of_ist.isoformat()},
    )

    try:
        sfc = _build_snowflake_client()
    except ValueError as exc:
        log.error("config_error", extra={"err": str(exc)})
        raise typer.Exit(int(ExitCode.CONFIG))

    conn = _get_pg_conn()
    try:
        from psycopg import IsolationLevel

        # Complaint sets and their later evidence reads must share one snapshot.
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        if not _try_advisory_lock(conn):
            log.warning("advisory_lock_busy_skip")
            raise typer.Exit(int(ExitCode.OK))
        if mode != "backfill":
            fatal_ids, nonfatal_ids = _load_complaint_sets(conn)
            log.info("complaint_sets", extra={"fatal": len(fatal_ids), "nonfatal": len(nonfatal_ids)})

        rows: list[tuple] = []
        failed_count = row_count = 0
        week_periods = [("week", wk, wk + timedelta(days=7)) for wk in weeks]
        month_periods = [("month", mo, _month_start(mo + timedelta(days=32))) for mo in months]
        periods = month_periods + week_periods if mode == "backfill" else week_periods + month_periods
        for period_type, period_start, period_end in periods:
            if mode == "backfill" and period_end <= today and _period_has_current_evidence(conn, period_type, period_start):
                conn.commit()  # End the read transaction; session advisory lock remains held.
                log.info("period_skipped", extra={"period_type": period_type, "period_start": period_start.isoformat()})
                continue
            if mode == "backfill":
                fatal_ids, nonfatal_ids = _load_complaint_sets(conn)
                log.info("complaint_sets", extra={"fatal": len(fatal_ids), "nonfatal": len(nonfatal_ids)})
            period_as_of = datetime.now(ZoneInfo("Asia/Kolkata")).replace(microsecond=0) if mode == "backfill" else as_of_ist
            orders = _pull_orders(sfc, period_start, period_end, period_as_of)
            # Evidence first: quarantine mismatched request_ids before rollup so they leave the denom.
            written, quarantined = _write_failed_evidence(
                sfc, conn, period_type, period_start, orders, fatal_ids, nonfatal_ids, period_as_of)
            failed_count += written
            if quarantined:
                before = len(orders)
                orders = [o for o in orders if str(o["REQUEST_ID"]).strip() not in quarantined]
                log.warning(
                    "evidence_mismatch_quarantined_period",
                    extra={
                        "period_type": period_type,
                        "period_start": period_start.isoformat(),
                        "quarantined": len(quarantined),
                        "sample_ids": sorted(quarantined)[:20],
                        "orders_before": before,
                        "orders_after": len(orders),
                    },
                )
            period_rows = _scoped_rows_for_period(period_type, period_start, orders, fatal_ids, nonfatal_ids)
            excluded = _count_excluded_no_report(sfc, period_start, period_end, period_as_of)
            period_rows.append(
                (period_type, period_start.isoformat(), _ALL_COLLECTION_SENTINEL, "overall", _OVERALL_SENTINEL,
                 "excluded_no_report", excluded, len(orders))
            )
            if mode == "backfill":
                _write_rollups(conn, period_rows)
                conn.commit()  # Evidence, rollups and pruning become visible together for this period.
            else:
                rows.extend(period_rows)
            row_count += len(period_rows)
            log.info(f"{period_type}_done", extra={period_type: period_start.isoformat(), "orders": len(orders), "excluded": excluded})
        if mode != "backfill":
            _write_rollups(conn, rows)
            conn.commit()
        log.info("upsert_done", extra={"rows": row_count, "failed_rows": failed_count})
    except typer.Exit:
        # Clean OK-skip (advisory-lock busy) or any deliberate exit — do not
        # rollback-and-reclassify as an upstream error.
        raise
    except Exception as exc:  # noqa: BLE001 — worker boundary; exit-coded below
        conn.rollback()
        log.error("run_failed", extra={"err": str(exc)[:400]})
        raise typer.Exit(int(ExitCode.UPSTREAM))
    finally:
        _release_advisory_lock(conn)
        conn.close()


def _try_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except Exception:  # pragma: no cover
        pass


if __name__ == "__main__":
    app()
