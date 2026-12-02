"""
specialist_wbr_fact_build — MEA-1: nightly build of the ONE order-grain fact table (spec 217, R7).

Source:  Postgres mirrors only — specialist.scorecard (spine), specialist.master, specialist.hubs,
         roster.daily, hub_org.hub, people.employee + people.hierarchy_v, nps.response,
         customer_360.order_patient, penalty.event, voc_complaints.case,
         request_journey.journey, specialist_wbr.cohort* (migration 200). No Snowflake here.
Target:  specialist_wbr.order_fact (migration 201) + specialist_wbr.build_run (migration 202) + sync.state.

Window:  nightly  = [max(2026-01-01, last succeeded window_end - 35 days), today IST]
         (surveys and complaints settle over ~30 days — FLOWS MEA-1 step 1; R6 provisional).
         backfill = [2026-01-01, today IST]. R5: nothing before 1 Jan 2026, ever.
Grain:   (request_id, specialist_id) — the registry's event uniqueness (build_wbr_definitions.py:98).
         denominator_specialist_id = MAX(specialist_id) per request (orders-specialist-link) is stamped in a
         post-pass, so per-FieldSpecialist denominators use the registry's attribution rule.
Bucket:  created_at (= SPECIALIST_SCORECARD.CREATED_AT); e_date = its IST calendar date.
R42:     test entities are excluded HERE, once. Rule = flag + name pattern when
         specialist.master.is_test exists, name pattern only otherwise; the rule used is recorded
         in build_run.reconciliation_result->>'test_rule' with the excluded counts.
Wires:   this build INSERTS hematoma and difficult-vein columns as NULL with
         *_wire_state = 'needs_live_wire' and never overwrites them on conflict — the
         MEA feeds own those columns. MEA-4 is wired: specialist_wbr_hematoma_wire stamps
         is_hematoma + 'live' nightly AFTER this build; specialist_wbr_dv_flag_wire does the
         same for is_dv_flagged (MEA-5, migration 222 split). is_dv_reschedule (MEA-6)
         stays NULL with dv_resch_wire_state = 'needs_live_wire' — its only reason-bearing
         source (SCHEDULER_EVENTS_FLATTENED) stopped updating 2026-08-11. Never 0.

Exit codes (src/workers/_cli.py): 0 ok | 1 upstream (a source relation is unreadable) |
2 data (request_id join resolution below floor) | 3 config (target tables absent / bad args).
A build killed mid-run leaves build_run.status = 'running' (state 3110); the DQ guard (S1c)
reports that as UNRUN/blind after 3 hours. A timeout never looks like a pass.

Invocation:
    python -m src.workers.specialist_wbr_fact_build [--mode nightly|backfill|dry_run] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import typer

from src.lib.sync_db import sync_conn
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SpecialistWbrFactBuildSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE = "postgres:specialist.scorecard+mirrors"
_SYNC_STATE_SOURCE = "specialist_wbr.order_fact"
_R5_FLOOR = date(2026, 1, 1)  # prd.md R5 — nothing earlier is in scope
_SETTLING_DAYS = 35  # ~30-day settling (R6) + margin
_PROVISIONAL_DAYS = 7  # registry §Provisional periods (routes_golden_flow.py:88-93)
_JOIN_RESOLUTION_FLOOR = 0.95  # share of completed rows that must resolve request_id_numeric (S1P0 P3)
_FIXED_RECONCILE_WEEK = "2026-W10"  # RCN-1/RCN-2 fixed known week (S1c); Monday 2026-03-02
_IST = "Asia/Kolkata"

# R42 interim rule — the same patterns concentration.py:_is_test and search.py base_active use today.
_NAME_PATTERN_SQL = (
    "m.name_canonical ILIKE '%%test%%' OR m.name_canonical ILIKE '%%dummy%%' "
    "OR m.name_canonical ILIKE '%%frontdesk%%' OR m.name_canonical ILIKE '%%front desk%%' "
    "OR COALESCE(m.hub_name,'') ILIKE '%%test%%' OR COALESCE(m.hub_name,'') ILIKE '%%sandbox_hub%%'"
)

_UPSERT_SQL = """
WITH win AS (SELECT %(since)s::date AS lo, %(until)s::date AS hi),
src AS (
  SELECT s.request_id, s.specialist_id, s.created_at_sf, s.task_status, s.collection_type,
         s.patient_number, s.vpp_pain_flag, s.extra,
         (s.created_at_sf AT TIME ZONE '{ist}')::date AS e_date
  FROM specialist.scorecard s
  JOIN win ON TRUE
  JOIN specialist.master m ON m.specialist_id = s.specialist_id
  LEFT JOIN specialist.hubs eh ON eh.hub_id = m.hub_id
  WHERE s.deleted_at_sf IS NULL
    AND s.task_status IN (3, 10)
    AND s.specialist_id IS NOT NULL AND s.specialist_id <> 0
    AND (s.created_at_sf AT TIME ZONE '{ist}')::date BETWEEN win.lo AND win.hi
    AND NOT (COALESCE(eh.is_test_hub, FALSE) OR {test_flag} OR {name_pattern})
)
INSERT INTO specialist_wbr.order_fact (
  request_id, specialist_id, alnum_request_id, request_id_numeric, created_at, completed_at, e_date,
  task_completed_on, task_status,
  emp_id, name, tenure_months, doj,
  hub_id, hub_name, city, channel, collection_type,
  hmo_specialist_id, hmo_name, hmo_emp_id, area_manager_name, area_manager_emp_id,
  nps, needle_prick_experience, prick_count, is_painful, is_mpp, nps_lte3,
  is_hematoma, hematoma_wire_state, feedback_comment,
  patient_age, age_segment, patient_age_min, patient_age_max,
  grooming_violation_count, penalty_issue_type,
  voc_case_id, case_status,
  cohort_id, cohort_name, wave_id, wave, trained_at, in_cohort_at_event_time,
  is_dv_flagged, is_dv_reschedule, dv_wire_state,
  patient_number_masked,
  state_code, built_run_id, built_at
)
SELECT
  s.request_id,
  s.specialist_id,
  s.request_id,
  COALESCE(j.request_id_numeric, NULLIF(regexp_replace(s.request_id, '^[A-Za-z]+', ''), '')::bigint),
  s.created_at_sf,
  op.order_completed_at,
  s.e_date,
  CASE WHEN (s.extra->>'E_DATE') ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN LEFT(s.extra->>'E_DATE', 10)::date END,
  s.task_status,
  m.emp_id,
  m.name_canonical,
  CASE WHEN m.doj IS NOT NULL
       THEN (EXTRACT(YEAR FROM age(s.e_date, m.doj)) * 12 + EXTRACT(MONTH FROM age(s.e_date, m.doj)))::int END,
  m.doj,
  COALESCE(r.hub_id, m.hub_id),
  COALESCE(h.hub_name, r.hub_name, m.hub_name),
  COALESCE(h.city_code, r.city_code, m.city_code),
  CASE h.channel WHEN 'at_home' THEN 'At-Home' WHEN 'occ' THEN 'ServiceHub' END,
  s.collection_type::text,
  h.hmo_specialist_id,
  COALESCE(hmo.name_canonical, m.hmo_name),
  COALESCE(hmo.emp_id, m.hmo_emp_id),
  hv.manager_resolved_name,
  hv.manager_darwinbox_id,
  n.nps,
  n.needle_prick_experience,
  n.prick_count,
  COALESCE(s.vpp_pain_flag, FALSE),
  COALESCE(n.prick_count = 'MoreThanTwo', FALSE),
  COALESCE(n.is_bad_nps, FALSE),
  NULL::boolean,                      -- is_hematoma: MEA-4 not wired
  'needs_live_wire',
  n.feedback_comments,
  op.patient_age_min,                 -- patient_age: the youngest, kept for the locked CSV contract
  -- age_segment is a LEGACY THREE-VALUE SUMMARY and is NOT the pediatric/geriatric
  -- authority. METRIC-REGISTRY:141 (locked by Mohan 2026-08-18) says a request is
  -- pediatric when ANY patient is under 12 and geriatric when ANY is 60 or over, and
  -- that "a family booking can be both". R-8 locks age_segment to three values, so it
  -- CANNOT express both and reports paediatric first -- which is exactly why the
  -- metrics must read is_paediatric / is_geriatric (migration 212) instead. Those are
  -- GENERATED columns over patient_age_min/max, independent of each other, so a
  -- child-and-elder order registers on both arms and neither draw is lost.
  CASE WHEN op.patient_age_min IS NULL AND op.patient_age_max IS NULL THEN NULL
       WHEN op.patient_age_min < 12 THEN 'paediatric'
       WHEN op.patient_age_max >= 60 THEN 'geriatric'
       ELSE 'neither' END,
  op.patient_age_min,
  op.patient_age_max,
  COALESCE(p.c, 0),
  p.t,
  c.voc_case_id,
  c.pipeline_status,
  ch.cohort_id,
  ch.cohort_name,
  ch.wave_id,
  ch.wave_no::text,
  ch.trained_on,
  (ch.cohort_id IS NOT NULL),
  NULL::boolean,                      -- is_dv_flagged: MEA-5 not wired
  NULL::boolean,                      -- is_dv_reschedule: MEA-6 not wired
  'needs_live_wire',
  CASE WHEN length(s.patient_number) >= 4 THEN '******' || right(s.patient_number, 4) END,
  CASE WHEN s.e_date > %(provisional_from)s::date THEN 3010 ELSE 3020 END,
  %(run_id)s,
  now()
FROM src s
JOIN specialist.master m ON m.specialist_id = s.specialist_id
LEFT JOIN roster.daily r ON r.specialist_id = s.specialist_id AND r.calendar_date = s.e_date
LEFT JOIN hub_org.hub h ON h.hub_id = COALESCE(r.hub_id, m.hub_id)
LEFT JOIN specialist.master hmo ON hmo.specialist_id = h.hmo_specialist_id
LEFT JOIN people.employee pe ON pe.specialist_id = h.hmo_specialist_id AND pe.status = 'active'
LEFT JOIN people.hierarchy_v hv ON hv.person_id = pe.person_id
LEFT JOIN request_journey.journey j ON j.request_id = s.request_id
-- AGGREGATE lateral, not a plain LEFT JOIN and not LIMIT 1.
--
-- customer_360.order_patient is one row PER PATIENT, not per order: 251,754 request_ids
-- have more than one row and one has 393 (measured on prod 2026-08-30). Migration 108
-- added a SURROGATE pk to it precisely because request_id is not unique. A plain join
-- multiplied the fact row and the upsert died with
-- "ON CONFLICT DO UPDATE command cannot affect row a second time".
--
-- An ungrouped aggregate returns exactly one row for any input, including none, so the
-- fan-out is impossible BY CONSTRUCTION here rather than merely bounded by a LIMIT.
--
-- Mohan, 2026-08-30: "we have to have both min and max". A single age forces a silent
-- choice on the 205,712 multi-patient orders whose patients differ in age, and loses
-- the other end whichever way it goes. Both ends are now carried (migration 211), and
-- age_segment is derived from the relevant end of the range: youngest for paediatric,
-- oldest for geriatric.
LEFT JOIN LATERAL (
  SELECT MIN(op2.patient_age)        AS patient_age_min,
         MAX(op2.patient_age)        AS patient_age_max,
         MIN(op2.order_completed_at) AS order_completed_at
    FROM customer_360.order_patient op2
   WHERE op2.request_id = COALESCE(j.request_id_numeric, NULLIF(regexp_replace(s.request_id, '^[A-Za-z]+', ''), '')::bigint)
) op ON TRUE
LEFT JOIN LATERAL (
  SELECT n.nps, n.needle_prick_experience, n.prick_count, n.feedback_comments, n.is_bad_nps
  FROM nps.response n
  WHERE n.request_id = s.request_id AND n.specialist_id = s.specialist_id AND n.source_deleted_at IS NULL
  ORDER BY n.source_created_at DESC NULLS LAST
  LIMIT 1
) n ON TRUE
LEFT JOIN LATERAL (
  SELECT COUNT(*) AS c, string_agg(DISTINCT p.issue_type, '|') AS t
  FROM penalty.event p
  WHERE p.specialist_id = s.specialist_id AND p.is_active AND p.category = 'grooming' AND p.penalty_date = s.e_date
) p ON TRUE
LEFT JOIN LATERAL (
  SELECT c.voc_case_id, c.pipeline_status
  FROM voc_complaints.case c
  WHERE c.request_id = s.request_id
  ORDER BY c.received_at DESC
  LIMIT 1
) c ON TRUE
LEFT JOIN LATERAL (
  SELECT cm.cohort_id, co.cohort_name, cm.wave_id, w.wave_no, w.trained_on
  FROM specialist_wbr.cohort_member cm
  JOIN specialist_wbr.cohort_wave w ON w.wave_id = cm.wave_id
  JOIN specialist_wbr.cohort co ON co.cohort_id = cm.cohort_id
  WHERE cm.specialist_id = s.specialist_id
    AND cm.state_code IN (2220, 2250)
    AND s.e_date >= cm.joined_at::date
    AND s.e_date <  COALESCE(cm.left_at::date, DATE '9999-12-31')
  ORDER BY cm.joined_at DESC
  LIMIT 1
) ch ON TRUE
ON CONFLICT (request_id, specialist_id) DO UPDATE SET
  alnum_request_id = EXCLUDED.alnum_request_id, request_id_numeric = EXCLUDED.request_id_numeric,
  created_at = EXCLUDED.created_at, completed_at = EXCLUDED.completed_at, e_date = EXCLUDED.e_date,
  task_completed_on = EXCLUDED.task_completed_on, task_status = EXCLUDED.task_status,
  emp_id = EXCLUDED.emp_id, name = EXCLUDED.name, tenure_months = EXCLUDED.tenure_months, doj = EXCLUDED.doj,
  hub_id = EXCLUDED.hub_id, hub_name = EXCLUDED.hub_name, city = EXCLUDED.city, channel = EXCLUDED.channel,
  collection_type = EXCLUDED.collection_type,
  hmo_specialist_id = EXCLUDED.hmo_specialist_id, hmo_name = EXCLUDED.hmo_name, hmo_emp_id = EXCLUDED.hmo_emp_id,
  area_manager_name = EXCLUDED.area_manager_name, area_manager_emp_id = EXCLUDED.area_manager_emp_id,
  nps = EXCLUDED.nps, needle_prick_experience = EXCLUDED.needle_prick_experience, prick_count = EXCLUDED.prick_count,
  is_painful = EXCLUDED.is_painful, is_mpp = EXCLUDED.is_mpp, nps_lte3 = EXCLUDED.nps_lte3,
  feedback_comment = EXCLUDED.feedback_comment,
  patient_age = EXCLUDED.patient_age,
  patient_age_min = EXCLUDED.patient_age_min, patient_age_max = EXCLUDED.patient_age_max, age_segment = EXCLUDED.age_segment,
  grooming_violation_count = EXCLUDED.grooming_violation_count, penalty_issue_type = EXCLUDED.penalty_issue_type,
  voc_case_id = EXCLUDED.voc_case_id, case_status = EXCLUDED.case_status,
  cohort_id = EXCLUDED.cohort_id, cohort_name = EXCLUDED.cohort_name, wave_id = EXCLUDED.wave_id, wave = EXCLUDED.wave,
  trained_at = EXCLUDED.trained_at, in_cohort_at_event_time = EXCLUDED.in_cohort_at_event_time,
  patient_number_masked = EXCLUDED.patient_number_masked,
  state_code = EXCLUDED.state_code, built_run_id = EXCLUDED.built_run_id, built_at = now()
"""
# NOTE: is_hematoma / hematoma_wire_state / is_dv_* / dv_wire_state are deliberately NOT in the
# ON CONFLICT SET list — the MEA-4/5/6 feeds own those columns once they land; this build must
# never overwrite a wired value with NULL.

_DENOMINATOR_SQL = """
UPDATE specialist_wbr.order_fact f
   SET denominator_specialist_id = x.max_e,
       multi_specialist_on_request = (x.n > 1)
  FROM (SELECT request_id, MAX(specialist_id) AS max_e, COUNT(DISTINCT specialist_id) AS n
          FROM specialist_wbr.order_fact
         WHERE e_date BETWEEN %(since)s::date AND %(until)s::date
         GROUP BY request_id) x
 WHERE f.request_id = x.request_id
   AND f.e_date BETWEEN %(since)s::date AND %(until)s::date
"""

_EXCLUDED_SQL = """
SELECT COUNT(DISTINCT s.specialist_id) FILTER (WHERE {test_flag} OR {name_pattern}) AS test_specialists,
       COUNT(DISTINCT m.hub_id)    FILTER (WHERE COALESCE(eh.is_test_hub, FALSE)
                                             OR COALESCE(m.hub_name,'') ILIKE '%%test%%'
                                             OR COALESCE(m.hub_name,'') ILIKE '%%sandbox_hub%%') AS test_hubs,
       COUNT(*) AS rows_seen
FROM specialist.scorecard s
JOIN specialist.master m ON m.specialist_id = s.specialist_id
LEFT JOIN specialist.hubs eh ON eh.hub_id = m.hub_id
WHERE s.deleted_at_sf IS NULL AND s.task_status IN (3, 10) AND s.specialist_id IS NOT NULL AND s.specialist_id <> 0
  AND (s.created_at_sf AT TIME ZONE '{ist}')::date BETWEEN %(since)s::date AND %(until)s::date
"""

_RESOLUTION_SQL = """
SELECT COUNT(*) FILTER (WHERE task_status = 3) AS completed,
       COUNT(*) FILTER (WHERE task_status = 3 AND request_id_numeric IS NOT NULL) AS resolved
FROM specialist_wbr.order_fact
WHERE e_date BETWEEN %(since)s::date AND %(until)s::date
"""


def _today_ist() -> date:
    # IST = UTC+05:30, no DST — a fixed offset is exact here.
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def compute_window(
    mode: str, since: Optional[date], until: Optional[date], last_window_end: Optional[date]
) -> tuple[date, date]:
    """Pure: the [lo, hi] date window a run covers. R5 floor is absolute."""
    hi = until or _today_ist()
    if mode == "backfill":
        lo = _R5_FLOOR
    elif since is not None:
        lo = since
    elif last_window_end is not None:
        lo = last_window_end - timedelta(days=_SETTLING_DAYS)
    else:
        lo = _R5_FLOOR
    lo = max(lo, _R5_FLOOR)
    if hi < lo:
        raise ValueError(f"window end {hi} before start {lo}")
    return lo, hi


def render_sql(template: str, has_is_test: bool) -> str:
    """Pure: bind the R42 rule into a SQL template. Flag + name pattern when the column exists."""
    test_flag = "COALESCE(m.is_test, FALSE)" if has_is_test else "FALSE"
    return template.format(ist=_IST, test_flag=test_flag, name_pattern=_NAME_PATTERN_SQL)


def rule_name(has_is_test: bool) -> str:
    return "flag+name_pattern" if has_is_test else "name_pattern_interim"


def _has_column(cur: Any, schema: str, table: str, column: str) -> bool:
    cur.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema=%s AND table_name=%s AND column_name=%s",
        (schema, table, column),
    )
    return cur.fetchone() is not None


def _regclass(cur: Any, name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (name,))
    return bool(cur.fetchone()[0])


def _reconcile_fixed_week(conn=None) -> dict[str, Any]:
    """RCN-1/RCN-2 for the fixed known week — implemented by S1c's module; absent → not-computed."""
    try:
        from scripts.reconcile_wbr_week import reconcile  # type: ignore[import]
    except Exception as exc:  # ImportError, or Snowflake creds absent in this process
        return {"status": "not-computed", "reason": f"reconcile module unavailable: {exc}"}
    try:
        return reconcile(_FIXED_RECONCILE_WEEK, conn=conn)
    except Exception as exc:
        return {"status": "not-computed", "reason": f"reconcile failed: {exc}"}


app = typer.Typer(add_completion=False, help=__doc__)


@app.command()
def main(
    mode: str = typer.Option(
        "nightly", help="'nightly' (default) | 'backfill' (from 2026-01-01) | 'dry_run' (rollback, no writes)."
    ),
    since: Optional[str] = typer.Option(None, help="Override window start YYYY-MM-DD (floored at 2026-01-01)."),
    until: Optional[str] = typer.Option(None, help="Override window end YYYY-MM-DD (default today IST)."),
) -> None:
    log = setup_worker_logging("specialist_wbr_fact_build")
    start = time.monotonic()
    summary = SpecialistWbrFactBuildSummary(mode=mode, status="running")

    if mode not in ("nightly", "backfill", "dry_run"):
        summary.status, summary.error = "error", f"unknown mode: {mode!r}"
        log.error("invalid_mode", extra={"mode": mode})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    since_d = date.fromisoformat(since) if since else None
    until_d = date.fromisoformat(until) if until else None

    with sync_conn("voc_orchestrator", autocommit=False) as conn:
        with conn.cursor() as cur:
            for rel in ("specialist_wbr.order_fact", "specialist_wbr.build_run", "specialist_wbr.cohort_member"):
                if not _regclass(cur, rel):
                    summary.status, summary.error = (
                        "error",
                        f"target relation absent: {rel} (apply migrations 200/201/202 first)",
                    )
                    log.error("target_missing", extra={"relation": rel})
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.CONFIG)
            cur.execute("SELECT MAX(window_end) FROM specialist_wbr.build_run WHERE status = 'succeeded'")
            row = cur.fetchone()
            last_end = row[0] if row else None
            lo, hi = compute_window(mode, since_d, until_d, last_end)
            has_is_test = _has_column(cur, "specialist", "master", "is_test")
            rule = rule_name(has_is_test)
            summary.window_start, summary.window_end, summary.test_rule = lo.isoformat(), hi.isoformat(), rule

            cur.execute(
                "INSERT INTO specialist_wbr.build_run (started_at, mode, window_start, window_end, status, state_code) "
                "VALUES (now(), %s, %s, %s, 'running', 3110) RETURNING run_id",
                ("backfill" if mode == "backfill" else "nightly", lo, hi),
            )
            run_id = cur.fetchone()[0]
            summary.run_id = run_id
            conn.commit()  # the 'running' row is visible even if the build dies — a timeout never looks like a pass

        try:
            with conn.cursor() as cur:
                params = {
                    "since": lo,
                    "until": hi,
                    "run_id": run_id,
                    "provisional_from": hi - timedelta(days=_PROVISIONAL_DAYS),
                }
                cur.execute(render_sql(_UPSERT_SQL, has_is_test), params)
                summary.rows_upserted = cur.rowcount

                # ANALYZE before the self-join below, and it is not optional.
                #
                # The upsert has just written ~615k rows inside this transaction, but the
                # planner's statistics still describe the table as it was BEFORE it --
                # reltuples 0, last_analyze NEVER on a first build. _DENOMINATOR_SQL then
                # self-joins order_fact against itself, so the planner sizes a 615k x 615k
                # join as 0 x 0 and picks a nested loop. Measured on the first production
                # backfill: that single UPDATE ran 34 minutes and was still going, against
                # 124 seconds for the whole dry run that never reached it. Nine indexes on
                # the table make every updated row expensive on top.
                #
                # ANALYZE inside the transaction sees the uncommitted rows and costs
                # seconds. The nightly job would otherwise hit this EVERY run.
                cur.execute("ANALYZE specialist_wbr.order_fact")

                cur.execute(_DENOMINATOR_SQL, params)
                cur.execute(render_sql(_EXCLUDED_SQL, has_is_test), params)
                test_specialists, test_hubs, rows_seen = cur.fetchone()
                summary.rows_read = int(rows_seen)
                summary.test_excluded_specialists, summary.test_excluded_hubs = int(test_specialists), int(test_hubs)
                cur.execute(_RESOLUTION_SQL, params)
                completed, resolved = cur.fetchone()
                summary.rows_unresolved = int(completed) - int(resolved)
                resolution = (int(resolved) / int(completed)) if completed else 1.0
                summary.join_resolution = round(resolution, 4)

                reconciliation = _reconcile_fixed_week(conn=conn)
                # Wire states are DERIVED from the columns the MEA-4/5/6 feeds own, never
                # hardcoded: specialist_wbr_hematoma_wire (MEA-4) stamps hematoma_wire_state='live'
                # after this build, and this run's reconciliation_result must not deny it.
                # reschedule_reason reads dv_resch_wire_state (migration 222 split; MEA-6 dead source).
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM specialist_wbr.order_fact WHERE hematoma_wire_state = 'live'), "
                    "EXISTS (SELECT 1 FROM specialist_wbr.order_fact WHERE dv_wire_state = 'live')"
                )
                hema_live, dv_live = cur.fetchone()
                # dv_resch_wire_state arrives with migration 222; before it the reschedule
                # side is by definition unwired, and this build must not error on a dev DB.
                resch_live = False
                if _has_column(cur, "specialist_wbr", "order_fact", "dv_resch_wire_state"):
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM specialist_wbr.order_fact WHERE dv_resch_wire_state = 'live')"
                    )
                    resch_live = bool(cur.fetchone()[0])
                result = {
                    "test_rule": rule,
                    "test_excluded": {"specialist": int(test_specialists), "hubs": int(test_hubs)},
                    "wire_state": {
                        "hematoma": "live" if hema_live else "needs_live_wire",
                        "difficult_vein": "live" if dv_live else "needs_live_wire",
                        "reschedule_reason": "live" if resch_live else "needs_live_wire",
                    },
                    "denominator_basis": "scorecard (registry §C6 — TRANSACTION_LOGS ingest is a named follow-up)",
                    "join_resolution": summary.join_resolution,
                    "fixed_week": _FIXED_RECONCILE_WEEK,
                    "reconciliation": reconciliation,
                    "app_vs_sheet": reconciliation.get("app_vs_sheet", "not-computed"),
                    "live_vs_bucketed": reconciliation.get("live_vs_bucketed", "not-computed"),
                    "test_entity_guard": reconciliation.get("test_entity_guard", "not-computed"),
                    "active_definition_guard": reconciliation.get("active_definition_guard", "not-computed"),
                }

                if mode == "dry_run":
                    conn.rollback()
                    # The 'running' row was COMMITTED before the work started (so a timeout
                    # can never look like a pass), which means the rollback above does not
                    # remove it. Close it explicitly, or every dry run leaves a permanent
                    # 'running' row and the DQ guard "build_run running >3h" is red forever.
                    # 'unrun' is the right terminal state: nothing was written, and 202's
                    # own comment reserves it for exactly this -- never a pass.
                    cur.execute(
                        "UPDATE specialist_wbr.build_run SET ended_at = now(), status = 'unrun', "
                        "exit_code = 0, state_code = 3120, rows_read = %s, rows_upserted = 0 "
                        "WHERE run_id = %s",
                        (summary.rows_read, run_id),
                    )
                    conn.commit()
                    summary.status = "dry_run"
                    log.info("dry_run_rolled_back", extra={"rows": summary.rows_upserted})
                else:
                    if resolution < _JOIN_RESOLUTION_FLOOR:
                        raise RuntimeError(
                            f"request_id join resolution {resolution:.4f} below floor {_JOIN_RESOLUTION_FLOOR}"
                        )
                    cur.execute(
                        "UPDATE specialist_wbr.build_run SET ended_at = now(), status = 'succeeded', exit_code = 0, state_code = 3120, "
                        "rows_read = %s, rows_upserted = %s, rows_skipped = %s, rows_unresolved = %s, reconciliation_result = %s::jsonb "
                        "WHERE run_id = %s",
                        (
                            summary.rows_read,
                            summary.rows_upserted,
                            int(test_specialists),
                            summary.rows_unresolved,
                            json.dumps(result),
                            run_id,
                        ),
                    )
                    cur.execute(
                        "INSERT INTO sync.state (source, last_synced_at, last_record_at, finished_at, status, records_synced) "
                        "VALUES (%s, now(), %s, now(), 'ok', %s) "
                        "ON CONFLICT (source) DO UPDATE SET last_synced_at = EXCLUDED.last_synced_at, last_record_at = EXCLUDED.last_record_at, "
                        "finished_at = EXCLUDED.finished_at, status = 'ok', error = NULL, records_synced = EXCLUDED.records_synced, updated_at = now()",
                        (
                            _SYNC_STATE_SOURCE,
                            datetime.combine(hi, datetime.min.time(), tzinfo=timezone.utc),
                            summary.rows_upserted,
                        ),
                    )
                    conn.commit()
                    summary.status = "ok"
        except Exception as exc:
            conn.rollback()
            code = ExitCode.DATA if "join resolution" in str(exc) else ExitCode.UPSTREAM
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE specialist_wbr.build_run SET ended_at = now(), status = 'failed', exit_code = %s, state_code = 3140, error = %s WHERE run_id = %s",
                    (int(code), str(exc)[:2000], run_id),
                )
                cur.execute(
                    "INSERT INTO sync.state (source, status, error) VALUES (%s, 'error', %s) "
                    "ON CONFLICT (source) DO UPDATE SET status = 'error', error = EXCLUDED.error, updated_at = now()",
                    (_SYNC_STATE_SOURCE, str(exc)[:2000]),
                )
                conn.commit()
            summary.status, summary.error = "error", str(exc)[:2000]
            summary.duration_seconds = round(time.monotonic() - start, 2)
            log.error("fact_build_failed", extra={"run_id": run_id, "error": str(exc)[:500]})
            emit_summary(summary)
            raise typer.Exit(code=code)

    summary.duration_seconds = round(time.monotonic() - start, 2)
    log.info(
        "fact_build_done",
        extra={"run_id": summary.run_id, "rows": summary.rows_upserted, "window": [lo.isoformat(), hi.isoformat()]},
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
