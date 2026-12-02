r"""M16 Phase 1c — reflector subroutines.

Mirrors 12 cross-module external events into `voc_complaints.case_action`
as idempotent reflector rows. One row per (voc_case_id, action_type,
external_event_id) via the partial UNIQUE index (mig 076 §case_action).

Spec: docs/plans/m16-voc-complaints-stage1.md §7.1b.

Source-grant reality (probed 2026-05-15):
  - voc_aggregator HAS SELECT on: TelephonyProvider.*, voc.complaint, customer_360.*,
    specialist_360.identity, nps.response, social.post, adhoc.complaint.
  - voc_aggregator likely LACKS SELECT on: penalty.*, training.*,
    freshdesk_recent.*, email.log (those are owned by M5/M6/M12/email-dispatch
    roles). Each event-type query is wrapped in a permission-denied catch →
    skip + counter increment + warning log. Mig-080 grant candidates documented.

Snowflake event types (refund / recollection / retest) are CURRENTLY DEFERRED
(2026-05-15): src.lib.snowflake_client exposes class-based `SnowflakeClient.query(sql)`
returning `QueryResult(columns, rows)` — not module-level `execute(sql, params)` as
this worker was originally written to call. Wiring the class instantiation +
named-param adaptation is M22-OMS scope. Until then all 3 Snowflake event types
skip with reason='upstream_lib_api_mismatch_pending_m22'.

hr_action event types (pip_issued / bip_issued / specialist_terminated) are also
DEFERRED: `penalty.hr_action` table does not exist in M16 substrate (probed
2026-05-15 via `\dt penalty.*`: only `event`, `enrich_unmatched`, `ingest_run`).
M22 capa module owns hr_action. Until then all 3 hr_action event types skip
with reason='upstream_table_missing_pending_m22'.

Cap: max 50 reflected actions per case per pass (defense against runaway
data); excess increments `voc_complaints_reflector_cap_hit_total`.

Author: Agent A — M16 Phase 1c fleet (2026-05-15).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]

from src.services.voc_complaints_api.audit import emit_action_idempotent

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Look-back window for "OPEN or RECENTLY-CLOSED" cases (spec §7.1b).
_REFLECTOR_CASE_WINDOW_DAYS = 14

# Per-case cap to bound runaway reflection (spec §7.1b).
_REFLECTOR_CASE_CAP = 50

# Reflector advisory-lock key — different from refresh(816), flush(818),
# sheet-gap(819) to allow refresh + reflect concurrency.
ADVISORY_LOCK_KEY_REFLECT = 817

# All event types this worker can produce.
ALL_EVENT_TYPES = (
    "penalty_imposed",
    "pip_issued",
    "bip_issued",
    "specialist_terminated",
    "deroster_triggered",
    "training_assigned",
    "refund_issued",
    "recollection_scheduled",
    "retest_offered",
    "freshdesk_status_changed",
    "external_email_dispatched",
    "escalated_to_supervisor",
)


# ---------------------------------------------------------------------------
# Prometheus counters
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_ACTIONS_EMITTED = Counter(
        "voc_complaints_reflector_actions_emitted_total",
        "Reflector case_action INSERTs by event_type",
        ["event_type"],
    )
    _M_ACTIONS_SKIPPED = Counter(
        "voc_complaints_reflector_actions_skipped_dup_total",
        "Reflector INSERTs swallowed by partial-unique ON CONFLICT",
        ["event_type"],
    )
    _M_SKIPPED = Counter(
        "voc_complaints_reflector_skipped_total",
        "Reflector event types skipped (permission_denied / lib_missing)",
        ["event_type", "reason"],
    )
    _M_CAP_HIT = Counter(
        "voc_complaints_reflector_cap_hit_total",
        "Cases where per-case 50-action cap was reached",
    )
    # M22-debt observability — increments once per deferred event type per run
    # when the reflector skips with `pending_m22` sentinel reasons (hr_action
    # missing OR snowflake_client API mismatch). Makes the silent skip-path
    # LOUD: dashboards now see exactly which event types are blocked + how
    # often the reflector tries to emit them. Pairs with the M22-INTENT-DEBT
    # invariant in ops/data-quality-check.sh (mig 090 days-open threshold).
    _M_PENDING_M22 = Counter(
        "voc_complaints_reflector_pending_m22_events_total",
        "Reflector event types deferred to M22 (silent-gap observability counter)",
        ["event_type"],
    )
else:  # pragma: no cover
    _M_ACTIONS_EMITTED = _M_ACTIONS_SKIPPED = None
    _M_SKIPPED = _M_CAP_HIT = None
    _M_PENDING_M22 = None


def _metric_inc(metric, n: int = 1, **labels) -> None:
    """Best-effort metric increment; never raises."""
    if metric is None or n == 0:
        return
    try:
        if labels:
            metric.labels(**labels).inc(n)
        else:
            metric.inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Case-window SELECT — load OPEN or RECENTLY-CLOSED cases
# ---------------------------------------------------------------------------

# Phase 1c reflects across all cases received in the last 14d (open + recently
# closed). Ordering by received_at DESC ensures recent cases reflect first.
_CASE_WINDOW_SQL = """
SELECT
    voc_case_id, request_id, customer_id, specialist_id, ticket_id, received_at
  FROM voc_complaints.case
 WHERE received_at >= NOW() - INTERVAL '%s days'
 ORDER BY received_at DESC
"""


@dataclass
class _CaseRow:
    voc_case_id: int
    request_id: Optional[str]
    customer_id: Optional[int]
    specialist_id: Optional[int]
    ticket_id: Optional[str]
    received_at: Optional[datetime]


def _load_case_window(conn) -> list[_CaseRow]:
    """Fetch all cases received in the last _REFLECTOR_CASE_WINDOW_DAYS."""
    with conn.cursor() as cur:
        cur.execute(_CASE_WINDOW_SQL % _REFLECTOR_CASE_WINDOW_DAYS)
        rows = cur.fetchall()
    return [
        _CaseRow(
            voc_case_id=int(r[0]),
            request_id=r[1],
            customer_id=int(r[2]) if r[2] is not None else None,
            specialist_id=int(r[3]) if r[3] is not None else None,
            ticket_id=r[4],
            received_at=r[5],
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Per-event-type queries
# ---------------------------------------------------------------------------

# Each query returns rows shape: (external_event_id, event_at, source_table,
# notes_jsonb_extras). Skip if voc_aggregator lacks SELECT on the surface.

# All queries are gated on the per-case (specialist_id / request_id / ticket_id /
# customer_id) and time window relative to case.received_at.

# Spec §7.1b — penalty_imposed: penalty.event joined by specialist_id + optional
# request_id within 24h-before / 14d-after case.received_at.
# Schema verified 2026-05-15 via `\d penalty.event` on VPS:
#   penalty_event_id BIGINT PK · specialist_id BIGINT · request_id TEXT ·
#   category TEXT · issue_type TEXT · reason TEXT · points INT · penalty_rs INT ·
#   inserted_at TIMESTAMPTZ.
# Earlier draft assumed `penalty.penalty_event` + `created_at` / `category_raw` /
# `penalty_amount` — none of those exist. This is the corrected query.
_Q_PENALTY_IMPOSED = """
SELECT
    pe.penalty_event_id::text AS EXTERNAL_EVENT_ID,
    pe.inserted_at AS EVENT_AT,
    'penalty.event' AS SOURCE_TABLE,
    jsonb_build_object(
        'penalty_event_id', pe.penalty_event_id,
        'request_id', pe.request_id,
        'category', pe.category,
        'issue_type', pe.issue_type,
        'reason', pe.reason,
        'penalty_rs', pe.penalty_rs,
        'points', pe.points
    ) AS NOTES_JSONB
  FROM penalty.event pe
 WHERE pe.specialist_id = %s
   AND (%s::text IS NULL OR pe.request_id = %s)
   AND pe.inserted_at >= %s::timestamptz - INTERVAL '24 hours'
   AND pe.inserted_at <= %s::timestamptz + INTERVAL '%s days'
"""

# pip_issued / bip_issued / specialist_terminated are DEFERRED (2026-05-15):
# penalty.hr_action table does not exist in M16 substrate. M22 capa module
# owns hr_action. _Q_HR_ACTION query removed; reflector now skips these 3
# event types with reason='upstream_table_missing_pending_m22' on first pass.

# deroster_triggered / training_assigned hit training.event.
# Schema verified 2026-05-15 via `\d training.event` on VPS:
#   training_event_id BIGINT PK · specialist_id BIGINT · course_id TEXT · course_name TEXT ·
#   course_kind TEXT · assigned_at TIMESTAMPTZ · started_at · completed_at ·
#   status TEXT · raw_payload JSONB · inserted_at TIMESTAMPTZ.
# Earlier draft assumed `event_id` + `event_at` + `event_type` — none exist.
# Map: external_event_id <- training_event_id; event_at <- assigned_at (fallback
# to inserted_at when assigned_at is NULL); event_type filter <- course_kind.
_Q_TRAINING_EVENT = """
SELECT
    te.training_event_id::text AS EXTERNAL_EVENT_ID,
    COALESCE(te.assigned_at, te.inserted_at) AS EVENT_AT,
    'training.event' AS SOURCE_TABLE,
    jsonb_build_object(
        'training_event_id', te.training_event_id,
        'course_id', te.course_id,
        'course_name', te.course_name,
        'course_kind', te.course_kind,
        'status', te.status
    ) AS NOTES_JSONB
  FROM training.event te
 WHERE te.specialist_id = %s
   AND te.course_kind = ANY(%s)
   AND COALESCE(te.assigned_at, te.inserted_at) >= %s::timestamptz - INTERVAL '1 day'
   AND COALESCE(te.assigned_at, te.inserted_at) <= %s::timestamptz + INTERVAL '%s days'
"""

# freshdesk_status_changed — freshdesk_recent.interaction joined by
# customer_id (M12 substrate). status_changed_at > case.received_at.
_Q_FRESHDESK_STATUS = """
SELECT
    fi.interaction_id::text AS EXTERNAL_EVENT_ID,
    fi.status_changed_at AS EVENT_AT,
    'freshdesk_recent.interaction' AS SOURCE_TABLE,
    jsonb_build_object(
        'interaction_id', fi.interaction_id,
        'status', fi.status,
        'ticket_id', fi.ticket_id
    ) AS NOTES_JSONB
  FROM freshdesk_recent.interaction fi
 WHERE fi.customer_id = %s
   AND fi.status_changed_at IS NOT NULL
   AND fi.status_changed_at > %s::timestamptz
   AND fi.status_changed_at <= %s::timestamptz + INTERVAL '%s days'
"""

# external_email_dispatched — DEFERRED (2026-05-15, Pass-2 Axis-5 P0).
# Schema verified 2026-05-15 via `\d email.log` on VPS:
#   log_id BIGINT PK · case_seed_id TEXT · rule_id TEXT · to_addrs text[] ·
#   subject TEXT · sent BOOL · sent_at TIMESTAMPTZ · gmail_message_id TEXT.
# Probe (Pass-2 8-axis Axis-5 P0, 2026-05-15) confirmed email.log has NO
# `ticket_id` column. e52cc3f (`to_addrs[1]` fix) addressed an earlier
# `to_email` typo but left `el.ticket_id = %s` in the WHERE clause +
# JSONB projection, producing live error `column el.ticket_id does not
# exist` on every 15-min run. The only candidate join column is
# `case_seed_id` (TEXT) — a pre-M16 aggregator-stage identifier with no
# defined mapping to `voc_complaints.case.voc_case_id`. Only 3 smoke
# rows in prod; semantic unconfirmed.
#
# Per probe-real-data tenet: surface should be PROBED not assumed. Without
# a confirmed join key, the right call is defer (Option C), not
# patch-forward. Defer with reason
# 'upstream_join_key_missing_pending_m16_phase1d' — same shape as the 6
# already-deferred event types (3 hr_action + 3 snowflake). M16 Phase 1d
# will either (a) add ticket_id to email.log via the email-dispatch
# producer, or (b) define + document case_seed_id ↔ voc_case_id mapping.
#
# PII guard: by deferring at code level, `to_addrs[1]` (which may be
# customer email per feedback_hmo_email_not_pii) is never projected. No
# customer PII enters the reflector audit trail. Safer than fixing
# forward.
#
# _Q_EMAIL_LOG constant intentionally removed; reflector skips this event
# type once per run (not per case) at the call site.

# escalated_to_supervisor — existing case_action rows with notes LIKE 'escalate%'.
# This is reflexive (case_action → case_action) so the natural key is the
# upstream action_id::text.
_Q_ESCALATION_INLINE = """
SELECT
    ca.action_id::text AS EXTERNAL_EVENT_ID,
    ca.action_at AS EVENT_AT,
    'voc_complaints.case_action' AS SOURCE_TABLE,
    jsonb_build_object(
        'action_id', ca.action_id,
        'inline_action_type', ca.action_type,
        'notes', ca.notes
    ) AS NOTES_JSONB
  FROM voc_complaints.case_action ca
 WHERE ca.voc_case_id = %s
   AND ca.action_type = 'external_custom'
   AND ca.notes ILIKE 'escalate%%'
   AND ca.action_at >= %s::timestamptz - INTERVAL '1 day'
"""


# ---------------------------------------------------------------------------
# Result accumulator
# ---------------------------------------------------------------------------


@dataclass
class _ReflectResult:
    cases_scanned: int = 0
    actions_emitted: int = 0
    actions_skipped_dup: int = 0
    cap_hit_cases: int = 0
    skipped_event_types: set[str] = field(default_factory=set)
    per_event_type: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _bump_event_counter(
    result: _ReflectResult,
    event_type: str,
    emitted: int = 0,
    skipped_dup: int = 0,
    permission_denied: bool = False,
    error: Optional[str] = None,
) -> None:
    """Initialize-then-bump per_event_type bucket."""
    bucket = result.per_event_type.setdefault(
        event_type,
        {
            "actions_emitted": 0,
            "actions_skipped_dup": 0,
            "permission_denied": False,
            "error": None,
        },
    )
    bucket["actions_emitted"] += emitted
    bucket["actions_skipped_dup"] += skipped_dup
    if permission_denied:
        bucket["permission_denied"] = True
    if error is not None:
        bucket["error"] = error[:200]


def _is_permission_denied(exc: Exception) -> bool:
    """Detect Postgres 'permission denied' / 'does not exist' errors."""
    text = str(exc).lower()
    return (
        "permission denied" in text
        or "must be owner" in text
        or "does not exist" in text  # schema/table missing entirely
        or "no such table" in text
    )


# ---------------------------------------------------------------------------
# Per-case reflection pass
# ---------------------------------------------------------------------------


def _reflect_single_event(
    conn,
    case: _CaseRow,
    event_type: str,
    sql: str,
    params: tuple,
    action_type: str,
    external_source: str,
    actor: str,
    result: _ReflectResult,
    case_action_count: dict[int, int],
    log: logging.Logger,
) -> int:
    """Run one event query for one case; INSERT idempotent case_action rows.

    Returns count of rows emitted. Catches permission-denied → returns 0 +
    marks event type as skipped (subsequent cases stop trying this type).
    """
    # Cap check — if this case already hit the 50-action cap, skip silently.
    if case_action_count.get(case.voc_case_id, 0) >= _REFLECTOR_CASE_CAP:
        return 0

    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        # Roll back the bad query — psycopg requires this before next stmt.
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        if _is_permission_denied(exc):
            if event_type not in result.skipped_event_types:
                log.warning(
                    "reflector_event_skipped_permission",
                    extra={"event_type": event_type, "reason": str(exc)[:160]},
                )
                _metric_inc(_M_SKIPPED, event_type=event_type, reason="permission_denied")
            result.skipped_event_types.add(event_type)
            _bump_event_counter(result, event_type, permission_denied=True)
            return 0
        # Non-permission error → log + record + continue.
        log.warning(
            "reflector_event_query_error",
            extra={
                "event_type": event_type,
                "voc_case_id": case.voc_case_id,
                "reason": str(exc)[:200],
            },
        )
        _bump_event_counter(result, event_type, error=str(exc))
        return 0

    if not rows:
        return 0

    emitted = 0
    for row in rows:
        # Cap check inside the loop too — a single case with many penalty
        # events should stop at 50 reflected actions total.
        if case_action_count.get(case.voc_case_id, 0) >= _REFLECTOR_CASE_CAP:
            result.cap_hit_cases += 1
            _metric_inc(_M_CAP_HIT)
            log.warning(
                "reflector_cap_hit",
                extra={
                    "voc_case_id": case.voc_case_id,
                    "event_type": event_type,
                    "cap": _REFLECTOR_CASE_CAP,
                },
            )
            break

        external_event_id, event_at, source_table, notes_jsonb = row

        # notes_jsonb comes back as a Python dict/list (psycopg JSONB adapter).
        # Augment with source_table + event_at for traceability.
        notes_payload: dict[str, Any] = {}
        if isinstance(notes_jsonb, dict):
            notes_payload.update(notes_jsonb)
        notes_payload["source_table"] = source_table
        if event_at is not None:
            try:
                notes_payload["event_at"] = event_at.isoformat()
            except Exception:  # pragma: no cover
                notes_payload["event_at"] = str(event_at)

        try:
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT refl_sp")
                action_id = emit_action_idempotent(
                    cur,
                    voc_case_id=case.voc_case_id,
                    action_type=action_type,
                    actor=actor,
                    actor_role="reflector",
                    external_event_id=str(external_event_id),
                    external_source=external_source,
                    notes=json.dumps(notes_payload, default=str)[:8000],
                )
                cur.execute("RELEASE SAVEPOINT refl_sp")
        except Exception as exc:  # noqa: BLE001
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT refl_sp")
                    cur_rb.execute("RELEASE SAVEPOINT refl_sp")
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            log.warning(
                "reflector_insert_failed",
                extra={
                    "voc_case_id": case.voc_case_id,
                    "event_type": event_type,
                    "external_event_id": str(external_event_id)[:60],
                    "reason": str(exc)[:200],
                },
            )
            _bump_event_counter(result, event_type, error=str(exc))
            continue

        if action_id is None:
            # ON CONFLICT swallowed the INSERT — already reflected.
            result.actions_skipped_dup += 1
            _bump_event_counter(result, event_type, skipped_dup=1)
            _metric_inc(_M_ACTIONS_SKIPPED, event_type=event_type)
        else:
            result.actions_emitted += 1
            emitted += 1
            case_action_count[case.voc_case_id] = case_action_count.get(case.voc_case_id, 0) + 1
            _bump_event_counter(result, event_type, emitted=1)
            _metric_inc(_M_ACTIONS_EMITTED, event_type=event_type)

    return emitted


def _reflect_case(
    conn,
    case: _CaseRow,
    result: _ReflectResult,
    case_action_count: dict[int, int],
    log: logging.Logger,
    has_snowflake_lib: bool,
) -> None:
    """Run all 12 event-type queries for one case (skipping types already
    marked as no-grant)."""
    received_at = case.received_at
    if received_at is None:
        return

    # Penalty surfaces (require specialist_id).
    if case.specialist_id is not None and "penalty_imposed" not in result.skipped_event_types:
        _reflect_single_event(
            conn,
            case,
            "penalty_imposed",
            _Q_PENALTY_IMPOSED,
            (
                case.specialist_id,
                case.request_id,
                case.request_id,
                received_at,
                received_at,
                _REFLECTOR_CASE_WINDOW_DAYS,
            ),
            "penalty_imposed",
            "penalty",
            "reflector:penalty",
            result,
            case_action_count,
            log,
        )

    # hr_action — DEFERRED (2026-05-15). penalty.hr_action table does not
    # exist in M16 substrate. M22 capa module owns hr_action. Mark all 3
    # event types skipped exactly once per run (not per case) with explicit
    # reason; downstream summary surfaces this in sync_state.last_error.
    for ev_type in ("pip_issued", "bip_issued", "specialist_terminated"):
        if ev_type not in result.skipped_event_types:
            result.skipped_event_types.add(ev_type)
            _bump_event_counter(
                result,
                ev_type,
                permission_denied=False,
                error="upstream_table_missing_pending_m22",
            )
            _metric_inc(
                _M_SKIPPED,
                event_type=ev_type,
                reason="upstream_table_missing_pending_m22",
            )
            # M22-debt observability: one bump per deferred event type per run.
            _metric_inc(_M_PENDING_M22, event_type=ev_type)
            log.info(
                "reflector_event_deferred",
                extra={
                    "event_type": ev_type,
                    "reason": "upstream_table_missing_pending_m22",
                    "note": "penalty.hr_action not in M16 substrate; M22 capa owns it",
                },
            )

    # Training events (deroster + assigned). Filter list applies to
    # training.event.course_kind (probed 2026-05-15 — actual column name).
    if case.specialist_id is not None:
        for ev_filter_list, action_type, ev_type in (
            (["deroster"], "deroster_triggered", "deroster_triggered"),
            (
                ["refresher", "recertification", "deroster_training"],
                "training_assigned",
                "training_assigned",
            ),
        ):
            if ev_type in result.skipped_event_types:
                continue
            _reflect_single_event(
                conn,
                case,
                ev_type,
                _Q_TRAINING_EVENT,
                (
                    case.specialist_id,
                    ev_filter_list,
                    received_at,
                    received_at,
                    _REFLECTOR_CASE_WINDOW_DAYS,
                ),
                action_type,
                "training",
                "reflector:training",
                result,
                case_action_count,
                log,
            )

    # Freshdesk status change (requires customer_id).
    if case.customer_id is not None and "freshdesk_status_changed" not in result.skipped_event_types:
        _reflect_single_event(
            conn,
            case,
            "freshdesk_status_changed",
            _Q_FRESHDESK_STATUS,
            (
                case.customer_id,
                received_at,
                received_at,
                _REFLECTOR_CASE_WINDOW_DAYS,
            ),
            "freshdesk_status_changed",
            "freshdesk_recent",
            "reflector:freshdesk_recent",
            result,
            case_action_count,
            log,
        )

    # external_email_dispatched — DEFERRED (2026-05-15, Pass-2 Axis-5 P0).
    # email.log has no `ticket_id` column; only candidate join key
    # `case_seed_id` has no documented mapping to voc_case_id. Defer with
    # explicit sentinel — same shape as 3 hr_action + 3 snowflake event
    # types. M16 Phase 1d (TBD) will resolve join semantics.
    # PII guard: deferring at code level keeps customer email (to_addrs[1])
    # out of the reflector audit trail entirely.
    if "external_email_dispatched" not in result.skipped_event_types:
        result.skipped_event_types.add("external_email_dispatched")
        _bump_event_counter(
            result,
            "external_email_dispatched",
            permission_denied=False,
            error="upstream_join_key_missing_pending_m16_phase1d",
        )
        _metric_inc(
            _M_SKIPPED,
            event_type="external_email_dispatched",
            reason="upstream_join_key_missing_pending_m16_phase1d",
        )
        log.info(
            "reflector_event_deferred",
            extra={
                "event_type": "external_email_dispatched",
                "reason": "upstream_join_key_missing_pending_m16_phase1d",
                "note": "email.log has no ticket_id column; case_seed_id mapping undefined; M16 Phase 1d owns",
            },
        )

    # Inline escalation (case_action with notes LIKE 'escalate%').
    # voc_aggregator HAS SELECT on case_action by virtue of schema ownership.
    if "escalated_to_supervisor" not in result.skipped_event_types:
        _reflect_single_event(
            conn,
            case,
            "escalated_to_supervisor",
            _Q_ESCALATION_INLINE,
            (case.voc_case_id, received_at),
            "escalated_to_supervisor",
            "workbench",
            "reflector:workbench",
            result,
            case_action_count,
            log,
        )

    # Snowflake event types — DEFERRED (2026-05-15). snowflake_client exposes
    # `SnowflakeClient.query(sql) -> QueryResult(columns, rows)` (class-based,
    # raw SQL only, no named-param adapter). The reflector was originally
    # written against a module-level `execute(sql, params)` API that does not
    # exist. Wiring class instantiation + DSN-style param adaptation is M22-OMS
    # scope. Mark all 3 event types skipped exactly once per run.
    # NB: has_snowflake_lib is ignored — the lib presence isn't the gating
    # factor; the API-shape mismatch is.
    _ = has_snowflake_lib  # silence unused param
    for ev_type in ("refund_issued", "recollection_scheduled", "retest_offered"):
        if ev_type not in result.skipped_event_types:
            result.skipped_event_types.add(ev_type)
            _bump_event_counter(
                result,
                ev_type,
                permission_denied=False,
                error="upstream_lib_api_mismatch_pending_m22",
            )
            _metric_inc(
                _M_SKIPPED,
                event_type=ev_type,
                reason="upstream_lib_api_mismatch_pending_m22",
            )
            # M22-debt observability: one bump per deferred event type per run.
            _metric_inc(_M_PENDING_M22, event_type=ev_type)
            log.info(
                "reflector_event_deferred",
                extra={
                    "event_type": ev_type,
                    "reason": "upstream_lib_api_mismatch_pending_m22",
                    "note": "snowflake_client.query() is class-based + raw-SQL only; M22-OMS will wire client init + param adapter",
                },
            )


# ---------------------------------------------------------------------------
# Snowflake OMS event types (refund / recollection / retest)
# ---------------------------------------------------------------------------


def _has_snowflake_lib() -> bool:
    """True if src.lib.snowflake_client imports AND has OMS creds wired."""
    try:
        from src.lib import snowflake_client  # type: ignore[import]  # noqa: F401
    except ImportError:
        return False
    # Cred presence — same env probe pattern as orders_sync.
    needed = ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_PAT")
    return all(os.environ.get(k, "").strip() for k in needed)


def _reflect_snowflake_events(
    conn,
    case: _CaseRow,
    result: _ReflectResult,
    case_action_count: dict[int, int],
    log: logging.Logger,
) -> None:
    """Pull refund / recollection / retest from Snowflake OMS for this case.

    Best-effort: any failure marks the event type skipped + logs but does not
    abort the reflector pass. Snowflake querying is rate-bounded — one query
    per case per event type, no pagination.
    """
    try:
        from src.lib import snowflake_client  # type: ignore[import]
    except ImportError:
        return

    # refund_issued
    if "refund_issued" not in result.skipped_event_types:
        try:
            rows = (
                snowflake_client.execute(
                    """
                SELECT ID, CREATED_AT, STATUS, AMOUNT
                  FROM STAGING.PROD_ORDER_DB.REFUNDS
                 WHERE REQUEST_ID = %(req)s
                   AND STATUS = 'processed'
                 LIMIT 50
                """,
                    {"req": case.request_id},
                )
                or []
            )
            for r in rows:
                ext_id = str(r.get("ID") or r.get("id") or "")
                if not ext_id or case_action_count.get(case.voc_case_id, 0) >= _REFLECTOR_CASE_CAP:
                    continue
                _emit_snowflake_reflected(
                    conn,
                    case,
                    "refund_issued",
                    "oms_refund",
                    ext_id,
                    {
                        "id": ext_id,
                        "created_at": str(r.get("CREATED_AT") or r.get("created_at") or ""),
                        "amount": r.get("AMOUNT") or r.get("amount"),
                    },
                    result,
                    case_action_count,
                    log,
                )
        except Exception as exc:  # noqa: BLE001
            result.skipped_event_types.add("refund_issued")
            _bump_event_counter(result, "refund_issued", error=str(exc))
            _metric_inc(_M_SKIPPED, event_type="refund_issued", reason="snowflake_error")
            log.warning(
                "reflector_snowflake_error",
                extra={"event_type": "refund_issued", "reason": str(exc)[:200]},
            )

    # recollection_scheduled — child order with parent_request_id pointing here.
    if "recollection_scheduled" not in result.skipped_event_types:
        try:
            rows = (
                snowflake_client.execute(
                    """
                SELECT REQUEST_ID, CREATED_AT
                  FROM STAGING.PROD_ORDER_DB.ORDERS
                 WHERE PARENT_REQUEST_ID = %(req)s
                 LIMIT 50
                """,
                    {"req": case.request_id},
                )
                or []
            )
            for r in rows:
                ext_id = str(r.get("REQUEST_ID") or r.get("request_id") or "")
                if not ext_id or case_action_count.get(case.voc_case_id, 0) >= _REFLECTOR_CASE_CAP:
                    continue
                _emit_snowflake_reflected(
                    conn,
                    case,
                    "recollection_scheduled",
                    "oms_recollection",
                    ext_id,
                    {
                        "child_request_id": ext_id,
                        "created_at": str(r.get("CREATED_AT") or r.get("created_at") or ""),
                    },
                    result,
                    case_action_count,
                    log,
                )
        except Exception as exc:  # noqa: BLE001
            result.skipped_event_types.add("recollection_scheduled")
            _bump_event_counter(result, "recollection_scheduled", error=str(exc))
            _metric_inc(_M_SKIPPED, event_type="recollection_scheduled", reason="snowflake_error")

    # retest_offered — best-effort; column may not exist in OMS yet.
    if "retest_offered" not in result.skipped_event_types:
        try:
            rows = (
                snowflake_client.execute(
                    """
                SELECT REQUEST_ID, CREATED_AT
                  FROM STAGING.PROD_ORDER_DB.RETEST_OFFERS
                 WHERE REQUEST_ID = %(req)s
                 LIMIT 50
                """,
                    {"req": case.request_id},
                )
                or []
            )
            for r in rows:
                ext_id = str(r.get("REQUEST_ID") or r.get("request_id") or "")
                if not ext_id or case_action_count.get(case.voc_case_id, 0) >= _REFLECTOR_CASE_CAP:
                    continue
                _emit_snowflake_reflected(
                    conn,
                    case,
                    "retest_offered",
                    "oms_retest",
                    ext_id,
                    {
                        "request_id": ext_id,
                        "created_at": str(r.get("CREATED_AT") or r.get("created_at") or ""),
                    },
                    result,
                    case_action_count,
                    log,
                )
        except Exception as exc:  # noqa: BLE001
            # Most likely cause: table doesn't exist in OMS yet. Mark skipped
            # silently — Mig 080 candidate.
            result.skipped_event_types.add("retest_offered")
            _bump_event_counter(result, "retest_offered", error=str(exc))
            _metric_inc(_M_SKIPPED, event_type="retest_offered", reason="snowflake_error")


def _emit_snowflake_reflected(
    conn,
    case: _CaseRow,
    action_type: str,
    external_source: str,
    external_event_id: str,
    notes_payload: dict[str, Any],
    result: _ReflectResult,
    case_action_count: dict[int, int],
    log: logging.Logger,
) -> None:
    """Idempotent emit for Snowflake-derived events. Mirrors the same
    SAVEPOINT pattern as _reflect_single_event."""
    actor = f"reflector:{external_source}"
    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT refl_sf")
            action_id = emit_action_idempotent(
                cur,
                voc_case_id=case.voc_case_id,
                action_type=action_type,
                actor=actor,
                actor_role="reflector",
                external_event_id=external_event_id,
                external_source=external_source,
                notes=json.dumps(notes_payload, default=str)[:8000],
            )
            cur.execute("RELEASE SAVEPOINT refl_sf")
    except Exception as exc:  # noqa: BLE001
        try:
            with conn.cursor() as cur_rb:
                cur_rb.execute("ROLLBACK TO SAVEPOINT refl_sf")
                cur_rb.execute("RELEASE SAVEPOINT refl_sf")
        except Exception:  # pragma: no cover
            try:
                conn.rollback()
            except Exception:
                pass
        log.warning(
            "reflector_sf_insert_failed",
            extra={
                "voc_case_id": case.voc_case_id,
                "action_type": action_type,
                "reason": str(exc)[:200],
            },
        )
        _bump_event_counter(result, action_type, error=str(exc))
        return

    if action_id is None:
        result.actions_skipped_dup += 1
        _bump_event_counter(result, action_type, skipped_dup=1)
        _metric_inc(_M_ACTIONS_SKIPPED, event_type=action_type)
    else:
        result.actions_emitted += 1
        case_action_count[case.voc_case_id] = case_action_count.get(case.voc_case_id, 0) + 1
        _bump_event_counter(result, action_type, emitted=1)
        _metric_inc(_M_ACTIONS_EMITTED, event_type=action_type)


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------


def run_reflect(
    conn,
    dry_run: bool,
    log: logging.Logger,
) -> _ReflectResult:
    """Reflector main loop — load 14d case window, for each case run 12
    event-type queries, emit_action_idempotent rows.

    dry_run=True: load case window + log expected query count; emit NOTHING.
    """
    result = _ReflectResult()
    has_sf_lib = _has_snowflake_lib()

    try:
        cases = _load_case_window(conn)
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        result.errors.append(f"case_window_select_failed: {str(exc)[:200]}")
        log.error(
            "reflector_case_window_select_failed",
            extra={"reason": str(exc)[:200]},
        )
        return result

    result.cases_scanned = len(cases)
    log.info(
        "reflector_case_window_loaded",
        extra={
            "cases": len(cases),
            "window_days": _REFLECTOR_CASE_WINDOW_DAYS,
            "has_snowflake_lib": has_sf_lib,
        },
    )

    if dry_run:
        log.info(
            "reflector_dry_run",
            extra={
                "cases": len(cases),
                "would_query_event_types": list(ALL_EVENT_TYPES),
            },
        )
        return result

    case_action_count: dict[int, int] = {}

    for case in cases:
        try:
            _reflect_case(conn, case, result, case_action_count, log, has_sf_lib)
            # Commit per-case so partial progress is durable across the loop.
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            result.errors.append(f"case={case.voc_case_id} unhandled: {str(exc)[:200]}")
            log.warning(
                "reflector_case_unhandled",
                extra={
                    "voc_case_id": case.voc_case_id,
                    "reason": str(exc)[:200],
                },
            )

    # Surface skipped event types into sync_state row 'reflector' (created lazily).
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO voc_complaints.sync_state
                    (source, last_run_at, last_run_rows_inserted, last_run_status, last_error)
                VALUES ('reflector', NOW(), %s, %s, %s)
                ON CONFLICT (source) DO UPDATE SET
                    last_run_at = NOW(),
                    last_run_rows_inserted = EXCLUDED.last_run_rows_inserted,
                    last_run_status = EXCLUDED.last_run_status,
                    last_error = EXCLUDED.last_error
                """,
                (
                    result.actions_emitted,
                    "partial" if result.skipped_event_types else "ok",
                    (
                        f"skipped_event_types={sorted(result.skipped_event_types)}"
                        if result.skipped_event_types
                        else None
                    ),
                ),
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        log.warning(
            "reflector_sync_state_update_failed",
            extra={"reason": str(exc)[:200]},
        )

    return result


__all__ = [
    "ADVISORY_LOCK_KEY_REFLECT",
    "ALL_EVENT_TYPES",
    "run_reflect",
    "_REFLECTOR_CASE_CAP",
    "_REFLECTOR_CASE_WINDOW_DAYS",
    "_ReflectResult",
    "_CaseRow",
    "_load_case_window",
    "_has_snowflake_lib",
    "_M_PENDING_M22",
]
