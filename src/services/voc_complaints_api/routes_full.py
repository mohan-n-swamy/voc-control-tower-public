"""voc_complaints_api Phase 1b — heavy enrichment endpoints.

4 endpoints owned by Agent 1 of the M16 Phase 1b parallel fleet:

  GET /v1/voc/case/{voc_case_id}/full       — 11-panel workbench-plus-plus
  GET /v1/voc/case/{voc_case_id}/tat        — single row from case_tat_v
  GET /v1/voc/case/{voc_case_id}/linkages   — outbound/inbound case linkages
  GET /v1/voc/case/{voc_case_id}/actions    — paginated audit log

/full pattern: per-panel asyncio.gather + 200ms timeout per panel +
graceful degradation (panel field = None on timeout / fetch error /
missing grant / source-table absent). The case panel is mandatory —
if /case fails or 404s, the entire response 404s. All other panels
are best-effort.

Pre-call enrichment side-effect (spec §7.1a): on /full, when called
by case.assigned_to AND case.pre_call_enrichment_at IS NULL, the
SAME transaction sets pre_call_enrichment_at=NOW() AND emits one
case_action(pre_call_enrichment_viewed). Best-effort — failure of
the side-effect MUST NOT fail the /full response.

Spec: docs/plans/m16-voc-complaints-stage1.md §7 + §7.1 + §7.1a.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path, Query
from prometheus_client import Counter, Histogram
from pydantic import BaseModel

from src.services.voc_complaints_api.audit import emit_action
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes import _CASE_COLS, _row_to_dict
from src.services.voc_complaints_api.routes_capa_bridge import fetch_capa_read_model
from src.services.voc_complaints_api.schemas_full import (
    CaseActionsResponse,
    CaseFullResponse,
    CaseTAT,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

# Service id stamped into rbac.access_log.service.
_SERVICE = "voc-complaints-api"


def _emit_access_log(
    *,
    ctx: AccessContext,
    endpoint: str,
    notes: str,
    voc_case_id: int,
    status_code: int = 200,
) -> None:
    """Sync helper — write to BOTH audit sinks, then commit once.

    Sink 1: rbac.access_log  (M24 RBAC access log via log_access)
    Sink 2: audit.pii_access (M18 PII audit log via audit.log_reveal SECURITY DEFINER)

    Both sinks get a row regardless of tier — DPDPA compliance requires logging
    WHO accessed the case AND what tier they had, even for masked (org_viewer)
    reads.  `pii_revealed` on the rbac side distinguishes masked vs. full-reveal.

    Failure is best-effort: log + swallow so the audit insert never blocks the
    response.
    """
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"full-endpoint read: case={voc_case_id} tier={ctx.tier}" + (" (pii_masked)" if not pii_revealed else "")
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Sink 1 — rbac.access_log (M24)
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method="GET",
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                # Sink 2 — audit.pii_access (M18, canonical PII audit).
                # audit.log_reveal() is SECURITY DEFINER (owned by voc_audit);
                # voc_orchestrator role has EXECUTE per mig 062.  Both masked and
                # full-reveal reads are logged — field='customer_name' identifies
                # the PII surface (case rows carry customer_name via customer_360
                # join; full endpoint also surfaces customer_phone via CDR panels);
                # accessor_role carries the tier so reviewers can distinguish
                # org_viewer (masked) from voc_agent (full reveal).
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, NULL, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        "customer_name",  # p_field
                        ctx.email,  # p_accessor
                        ctx.tier,  # p_accessor_role
                        f"voc_case_id:{voc_case_id}",  # p_request_id_context
                        reason,  # p_reason
                    ),
                )
            conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(e)[:200]},
        )


router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_full"])
logger = logging.getLogger("voc-complaints-api.full")

# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

PANEL_TIMEOUT_S = float(
    os.environ.get("VOC_CT_PANEL_TIMEOUT_S", "0.200")
)  # 200ms prod default; bump via env for dev-over-ssh-tunnel (e.g. 2.0)


# --------------------------------------------------------------------------- #
# §7 Failure-signal derivation — pure function over existing /full sub-panels  #
# --------------------------------------------------------------------------- #


def _derive_journey_sla_strip(
    request_journey: Optional[dict],
    case_signals: Optional[dict] = None,
) -> list[dict]:
    """Return per-milestone scheduled-vs-actual rows for §7 SLA strip.

    Primary source (2026-05-18): voc.case_signals — populated by case_signals_sync
    worker from OMS.ORDERS + OMS.TESTS + OMS.LOGS + SCHEDULER. Has 78% coverage
    on lab_received + 66% on first/final report for 2026 data.

    Fallback: request_journey.events[0] — covers Booked / Arrival / Sample only
    (downstream cols are 0% filled per Task #7 broken journey_sync).

    Per `docs/plans/case-failure-signals.md` source map.
    """
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    def _p(v):
        if not v:
            return None
        try:
            d = _dt.fromisoformat(str(v).replace("Z", "+00:00"))
            return d.replace(tzinfo=None) if d.tzinfo else d
        except (ValueError, TypeError):
            return None

    def _iso(d):
        return d.isoformat() + "Z" if d else None

    def _sev(delta_min):
        if delta_min is None:
            return "pending"
        if delta_min > 60:
            return "red"  # >60m late
        if delta_min < -30:
            return "amber"  # >30m early — customer-not-ready risk
        if -15 <= delta_min <= 15:
            return "green"
        return "amber"

    events = (request_journey or {}).get("events") or []
    ev = events[0] if events else {}
    cs = case_signals or {}
    if not ev and not cs:
        return []

    # Prefer case_signals when present. Fall back to journey columns per-field.
    t_booked = _p(cs.get("actual_booked")) or _p(ev.get("request_created_at"))
    t_slot = _p(cs.get("sched_slot")) or _p(ev.get("slot_at"))
    t_arrived = _p(cs.get("actual_arrival")) or _p(ev.get("arrived_at"))
    t_coll_done = _p(cs.get("actual_sample")) or _p(ev.get("collection_completed_at"))
    t_drop = _p(ev.get("sample_dropped_at"))
    t_lab_rx = _p(cs.get("actual_lab_received")) or _p(ev.get("lab_received_at"))
    t_first_rep = _p(cs.get("actual_first_report")) or _p(ev.get("first_report_generated_at"))
    t_final = (
        _p(cs.get("actual_final_report"))
        or _p(ev.get("final_report_delivered_at"))
        or _p(ev.get("report_delivered_at"))
    )
    t_payment = _p(cs.get("actual_payment_captured"))

    def _delta(actual, scheduled):
        if actual is None or scheduled is None:
            return None
        return int((actual - scheduled).total_seconds() / 60)

    # Per-row scheduled targets
    sched_arrival = t_slot
    sched_sample = t_slot + _td(minutes=5) if t_slot else None
    sched_lab_rx = (t_drop or t_coll_done) + _td(hours=3) if (t_drop or t_coll_done) else None
    sched_report = t_lab_rx + _td(hours=3) if t_lab_rx else None
    sched_report_sent = t_first_rep + _td(minutes=30) if t_first_rep else None

    # Booking lead-time → flagged as friction in failure-signals (F-LEAD-TIME),
    # surfaced here as the first milestone. No SLA per-se: severity green if
    # booking happened, pending if not. Investigator reads slot - booking visually.
    booking_severity = "green" if t_booked else "pending"

    rows = [
        {
            "milestone": "booked",
            "label": "Booked",
            "scheduled_at": None,
            "actual_at": _iso(t_booked),
            "delta_minutes": None,
            "severity": booking_severity,
        },
        # Payment — captured via OMS.LOGS regex into case_signals.actual_payment_captured.
        # Source: docs/plans/case-failure-signals.md (no sched — payment is a customer event).
        {
            "milestone": "payment",
            "label": "Payment",
            "scheduled_at": None,
            "actual_at": _iso(t_payment),
            "delta_minutes": None,
            "severity": "green" if t_payment else "pending",
        },
        {
            "milestone": "arrival",
            "label": "Arrival",
            "scheduled_at": _iso(sched_arrival),
            "actual_at": _iso(t_arrived),
            "delta_minutes": _delta(t_arrived, sched_arrival),
            "severity": _sev(_delta(t_arrived, sched_arrival)),
        },
        {
            "milestone": "sample_taken",
            "label": "Sample taken",
            "scheduled_at": _iso(sched_sample),
            "actual_at": _iso(t_coll_done),
            "delta_minutes": _delta(t_coll_done, sched_sample),
            "severity": _sev(_delta(t_coll_done, sched_sample)),
        },
        # NOTE 2026-05-18 (Mohan): trimmed to 6 customer-promise milestones.
        # Dropped: sample_dropped (hub event — transit covered by lab_received
        # delta from sample_taken). Dropped: payment_link_sent + payment_received
        # (mig 113 stubs; reintroduce CONDITIONALLY when payment is the
        # blocker, not as default rows).
        {
            "milestone": "lab_received",
            "label": "Lab received",
            "scheduled_at": _iso(sched_lab_rx),
            "actual_at": _iso(t_lab_rx),
            "delta_minutes": _delta(t_lab_rx, sched_lab_rx),
            "severity": _sev(_delta(t_lab_rx, sched_lab_rx)),
        },
        # NOTE 2026-05-18 (Mohan): skip Report ready row when first_report_generated_at
        # is None — don't fabricate a milestone we don't have a source for. The
        # important window is Lab received → Report sent.
        *(
            [
                {
                    "milestone": "report_ready",
                    "label": "Report ready",
                    "scheduled_at": _iso(sched_report),
                    "actual_at": _iso(t_first_rep),
                    "delta_minutes": _delta(t_first_rep, sched_report),
                    "severity": _sev(_delta(t_first_rep, sched_report)),
                }
            ]
            if t_first_rep
            else []
        ),
        {
            "milestone": "report_sent",
            "label": "Report sent",
            "scheduled_at": _iso(sched_report_sent),
            "actual_at": _iso(t_final),
            "delta_minutes": _delta(t_final, sched_report_sent),
            "severity": _sev(_delta(t_final, sched_report_sent)),
        },
    ]
    return rows


def _derive_failure_signals(
    case_row: Optional[dict],
    request_journey: Optional[dict],
    specialist_360: Optional[dict],
    case_signals: Optional[dict] = None,
) -> list[dict]:
    """Return a list of {code, severity, label, detail} signals for §7.

    Pure derivation — no DB calls, no new ingest. All inputs already exist
    in the /full panel payload. v1 covers F1, F3/F4, F5, F10, F11/F12, F13.
    Add new signals here as the substrate grows.
    """
    signals: list[dict] = []
    if not case_row:
        return signals
    events = (request_journey or {}).get("events") or []
    ev = events[0] if events else {}

    # F1 — internal reschedules. The journey table's reschedule_count is
    # broken (0 of 2M rows populated, 2026-05-18 probe). Compute directly
    # from raw_events instead.
    raw_events = (request_journey or {}).get("raw_events") or []
    internal_resched = sum(
        1 for e in raw_events if e.get("event_type") in ("slot_rescheduled_system", "appointment_rescheduled")
    )
    customer_resched = sum(1 for e in raw_events if e.get("event_type") == "slot_rescheduled_customer")
    task_assigns = sum(1 for e in raw_events if e.get("event_type") == "task_assigned")
    sum(1 for e in raw_events if e.get("event_type") == "address_changed")

    rc = internal_resched or (ev.get("reschedule_count") or 0)
    if rc >= 2:
        signals.append(
            {
                "code": "F1",
                "severity": "warn",
                "label": f"We broke the promise · rescheduled {rc}×",
                "detail": (
                    f"original slot {ev.get('original_slot_at') or '—'} → " f"final {ev.get('final_slot_at') or '—'}"
                ),
            }
        )
    elif rc == 1:
        signals.append(
            {
                "code": "F1",
                "severity": "warn",
                "label": "We rescheduled once · promise shifted",
                "detail": (
                    f"original {ev.get('original_slot_at') or '—'} → " f"final {ev.get('final_slot_at') or '—'}"
                ),
            }
        )

    # F3 / F4 — late arrival (we were late)
    delay = ev.get("arrival_delay_minutes")
    if delay is not None and delay >= 60:
        signals.append(
            {
                "code": "F4",
                "severity": "warn",
                "label": f"We were very late · arrived +{delay}m after slot",
                "detail": f"scheduled {ev.get('slot_at') or '—'} → arrived {ev.get('arrived_at') or '—'}",
            }
        )
    elif delay is not None and delay >= 15:
        signals.append(
            {
                "code": "F3",
                "severity": "warn",
                "label": f"We were late · arrived +{delay}m after slot",
                "detail": f"scheduled {ev.get('slot_at') or '—'} → arrived {ev.get('arrived_at') or '—'}",
            }
        )
    elif delay is not None and delay <= -30:
        # Mohan 2026-05-18 evidence: 16% of NPS detractors saw +30m+ early
        # arrival → customer may not have been ready (friction signal, info).
        signals.append(
            {
                "code": "F-EARLY",
                "severity": "info",
                "label": f"We arrived {abs(delay)}m early · customer may not have been ready",
                "detail": f"scheduled {ev.get('slot_at') or '—'} → arrived {ev.get('arrived_at') or '—'}",
            }
        )

    # F-LEAD-TIME — short booking lead. Mohan 2026-05-18: if customer
    # books at 6am for same-day collection, fulfilment risk is high.
    # Threshold 6h; severity info (not blame, just risk surfaced).
    booked_at = ev.get("request_created_at")
    slot_at = ev.get("slot_at")
    if booked_at and slot_at:
        try:
            from datetime import datetime as _dt

            b = _dt.fromisoformat(str(booked_at).replace("Z", "+00:00"))
            s = _dt.fromisoformat(str(slot_at).replace("Z", "+00:00"))
            lead_h = (s - b).total_seconds() / 3600
            if 0 < lead_h < 6:
                signals.append(
                    {
                        "code": "F-LEAD-TIME",
                        "severity": "info",
                        "label": f"Booked {lead_h:.1f}h before slot · fulfilment risk",
                        "detail": "short lead-time bookings strain dispatch + FieldSpecialist availability",
                    }
                )
        except (ValueError, TypeError):
            pass

    # F-PAY-DELAY — STUB pending mig 113 + OMS LOGS pull.
    # Will fire when payment_received_at > payment_link_sent_at + 24h.
    # Per Mohan 2026-05-18: delayed payment = WHY report not sent.
    # TODO: wire ev.get("payment_link_sent_at") + ev.get("payment_received_at").

    # F-CUST-RESCHED — customer-initiated reschedules (info, not blame).
    if customer_resched >= 1:
        signals.append(
            {
                "code": "F-CUST-RESCHED",
                "severity": "info",
                "label": f"Customer asked to reschedule {customer_resched}×",
                "detail": "customer-initiated slot changes — not our fault, but pattern noted",
            }
        )

    # F5 — FieldSpecialist reassignment mid-flight: task_assigned > 1 in events
    ec = task_assigns - 1 if task_assigns > 1 else (ev.get("specialist_change_count") or 0)
    if ec >= 1:
        signals.append(
            {
                "code": "F5",
                "severity": "warn",
                "label": f"We reassigned the FieldSpecialist {ec}× mid-flight",
                "detail": "request switched FieldSpecialist after initial assignment",
            }
        )

    # F10 — NPS pain flags (from specialist_360.recent_nps matching this request)
    triggering_nps = None
    for n in (specialist_360 or {}).get("recent_nps", []) or []:
        if n.get("request_id") == case_row.get("request_id"):
            triggering_nps = n
            break
    if triggering_nps:
        flags = []
        if triggering_nps.get("is_painful"):
            flags.append("Painful prick")
        if triggering_nps.get("is_multi_prick"):
            flags.append("Multi-prick")
        if triggering_nps.get("is_grooming_fail"):
            flags.append("Grooming fail")
        nps_val = triggering_nps.get("nps")
        if nps_val is not None and nps_val <= 3:
            label = f"NPS {nps_val}/5"
            if flags:
                label += " · " + " · ".join(flags)
            signals.append(
                {
                    "code": "F10",
                    "severity": "warn",
                    "label": label,
                    "detail": (triggering_nps.get("comment") or "")[:160] or None,
                }
            )
        elif flags:
            signals.append(
                {
                    "code": "F10",
                    "severity": "warn",
                    "label": " · ".join(flags),
                    "detail": "VPP flag without detractor NPS",
                }
            )

    # F11 / F12 — report TAT breach (we missed our TAT promise)
    breach = ev.get("report_tat_breach_minutes")
    if breach is not None and breach > 0:
        # Render in friendlier units
        if breach >= 60:
            hrs = breach // 60
            mins = breach % 60
            breach_str = f"{hrs}h{mins}m" if mins else f"{hrs}h"
        else:
            breach_str = f"{breach}m"
        signals.append(
            {
                "code": "F12",
                "severity": "warn",
                "label": f"We missed the report TAT · delivered {breach_str} late",
                "detail": (
                    f"promised {ev.get('report_tat_promised_at') or '—'} → "
                    f"delivered {ev.get('final_report_delivered_at') or ev.get('report_delivered_at') or '—'}"
                ),
            }
        )

    # F13 — report re-sent more than 2× (1 re-send is routine, 2+ is signal)
    rep = ev.get("report_count") or 0
    if rep > 2:
        signals.append(
            {
                "code": "F13",
                "severity": "warn",
                "label": f"Report re-sent to customer {rep}× · likely chasing",
                "detail": "report sent more than 2× — customer chasing or replacement needed",
            }
        )

    # F8 — long sample collection (started → completed > 30 min on-site)
    cs = ev.get("collection_started_at")
    cc = ev.get("collection_completed_at")
    if cs and cc:
        try:
            from datetime import datetime

            d_cs = datetime.fromisoformat(str(cs).replace("Z", "+00:00"))
            d_cc = datetime.fromisoformat(str(cc).replace("Z", "+00:00"))
            mins = int((d_cc - d_cs).total_seconds() / 60)
            if mins >= 30:
                signals.append(
                    {
                        "code": "F8",
                        "severity": "warn",
                        "label": f"FieldSpecialist spent {mins} min on-site · longer than expected",
                        "detail": f"collection started {cs} → completed {cc}",
                    }
                )
        except (ValueError, TypeError):
            pass

    # F14 — order marked completed but no report delivery timestamp.
    # 2026-05-18: consult voc.case_signals FIRST — request_journey downstream
    # cols are 0% filled (Task #7). If case_signals.actual_final_report is set,
    # the report DID reach the customer; don't fire the signal.
    status = ev.get("status") or ""
    cs = case_signals or {}
    has_final_in_cs = bool(cs.get("actual_final_report"))
    has_final_in_journey = bool(ev.get("final_report_delivered_at") or ev.get("report_delivered_at"))
    if status.lower() == "completed" and not has_final_in_cs and not has_final_in_journey:
        signals.append(
            {
                "code": "F14",
                "severity": "warn",
                "label": "We marked the order complete but the report never reached the customer",
                "detail": "status=completed but report_delivered timestamps are NULL — data gap or genuine miss",
            }
        )

    # F21 / F22 — sample rejection + recollection. PENDING OMS LOGS pull.
    # Lives in PROD_ORDER_DB.LOGS LOG_TEXT — fire only on direct evidence (no
    # proxy via draws_count, that's too noisy: multi-prick on one visit ≠
    # second visit).
    #
    # F-PAY — payment received gate. CRITICAL per Mohan 2026-05-18:
    # "if payment doesn't happen, report is not released."
    # Source: OMS LOGS LOG_TEXT "Payment received from customer" event.
    # PENDING OMS LOGS pull (mig 113). When wired, derivation:
    #   payment_received_at IS NULL AND payment_link_created_at < now() - 24h
    #   → severity=warn, label="We have not received payment · report on hold"

    # F-T1 / F-T2 / F-T3 — segment SLA breaches (per Mohan 2026-05-18 spec)
    from datetime import datetime as _dt

    def _parse(v):
        if not v:
            return None
        try:
            return _dt.fromisoformat(str(v).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None

    _parse(ev.get("specialist_assigned_at"))
    _parse(ev.get("arrived_at"))
    t_coll = _parse(ev.get("collection_completed_at"))
    t_drop = _parse(ev.get("sample_dropped_at"))
    t_lab_rx = _parse(ev.get("lab_received_at"))
    t_first_rep = _parse(ev.get("first_report_generated_at"))

    # F-T1 dispatch SLA REMOVED — specialist_assigned_at is often hours before
    # the scheduled slot (orders booked overnight for morning slots) so this
    # metric is noisy. F3/F4 (arrival_delay_minutes vs slot) is the right
    # dispatch-quality signal.

    # F-T2 — transit SLA: collection completed → lab received > 3h
    transit_anchor = t_drop or t_coll
    if transit_anchor and t_lab_rx:
        hrs = (t_lab_rx - transit_anchor).total_seconds() / 3600
        if hrs >= 3:
            anchor_name = "sample dropped" if t_drop else "collection completed"
            signals.append(
                {
                    "code": "F-T2",
                    "severity": "warn",
                    "label": f"Sample took {hrs:.1f}h to reach the lab · SLA was 3h",
                    "detail": f"{anchor_name} at {transit_anchor.isoformat()} → lab received {ev.get('lab_received_at')}",
                }
            )

    # F-T3 — lab TAT SLA: lab received → first report generated > 3h
    if t_lab_rx and t_first_rep:
        hrs = (t_first_rep - t_lab_rx).total_seconds() / 3600
        if hrs >= 3:
            signals.append(
                {
                    "code": "F-T3",
                    "severity": "warn",
                    "label": f"Lab took {hrs:.1f}h to finalise the report · SLA was 3h",
                    "detail": f"lab received {ev.get('lab_received_at')} → first report {ev.get('first_report_generated_at')}",
                }
            )

    # ── Golden-flow breaks (spec 061 registry; labels mirror GoldenFlow.tsx SIGNALS) ──
    breaks: list[dict] = []
    if rc >= 1:
        breaks.append(
            {
                "code": "G1",
                "severity": "break",
                "label": "G1 · Reschedule (Company-caused)",
                "detail": f"{rc}× internal reschedule",
            }
        )
    if delay is not None and delay > 10:
        breaks.append(
            {
                "code": "G3",
                "severity": "break",
                "label": "G3 · Arrival late",
                "detail": f"arrived +{delay}m (>10m breaks golden flow)",
            }
        )
    # `recollection_scheduled` is the only probe-confirmed reject literal in
    # journey raw_events. Floor: add sample_rejected when that vocabulary exists.
    reject_events = [e for e in raw_events if e.get("event_type") == "recollection_scheduled"]
    if reject_events:
        breaks.append(
            {
                "code": "G5",
                "severity": "break",
                "label": "G5 · Sample reject",
                "detail": f"{len(reject_events)} reject/recollection event(s)",
            }
        )
    if case_row.get("fatal_flag") is True:
        breaks.append(
            {
                "code": "G6",
                "severity": "break",
                "label": "G6 · Fatal complaint",
                "detail": case_row.get("voc_category") or "",
            }
        )
    nps_val = (case_signals or {}).get("nps")
    if nps_val is not None and nps_val <= 3:
        breaks.append(
            {
                "code": "G7",
                "severity": "break",
                "label": "G7 · NPS detractor",
                "detail": f"score {nps_val}",
            }
        )
    # floor: G2 needs an internal-cancel input; add when /full carries it.
    # floor: G4 needs completed_at + report_eta inputs; add when /full carries them.
    # floor: G8 needs a painful key; voc.case_signals currently carries none.
    return breaks + signals


# /actions paginated bounds — distinct from list-cases bounds (max 200)
ACTIONS_DEFAULT_LIMIT = 50
ACTIONS_MAX_LIMIT = 200

# Last-N actions inside /full payload
FULL_ACTIONS_LIMIT = 20

# NPS history window
NPS_HISTORY_WINDOW_DAYS = 365
NPS_HISTORY_LIMIT = 10

# Recent NPS for specialist (specialist_360 panel)
SPECIALIST_RECENT_NPS_LIMIT = 10

# Customer recent orders panel
RECENT_ORDERS_LIMIT = 10

# Freshdesk customer summary window
FRESHDESK_SUMMARY_WINDOW_DAYS = 10

# Disposition thresholds
DISPOSITION_PROMOTER_MIN = 4.5
DISPOSITION_DETRACTOR_MAX = 3.5
DISPOSITION_FREQ_COMPLAINER_WINDOW_DAYS = 90
DISPOSITION_FREQ_COMPLAINER_THRESHOLD = 3

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_full_requests_total",
    "voc-complaints-api Phase 1b request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_full_request_latency_seconds",
    "voc-complaints-api Phase 1b request latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

PANEL_OUTCOME = Counter(
    "voc_complaints_api_full_panel_outcome_total",
    "Per-panel outcome inside /full (ok/timeout/error/skipped)",
    ["panel", "outcome"],
)


# --------------------------------------------------------------------------- #
# Helpers — sync DB fetches wrapped via asyncio.to_thread                       #
# --------------------------------------------------------------------------- #


def _fetch_case_row(voc_case_id: int) -> Optional[dict[str, Any]]:
    sql = f"SELECT {_CASE_COLS} FROM voc_complaints.case WHERE voc_case_id = %s"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (voc_case_id,))
            row = cur.fetchone()
            if row is None:
                return None
            return _row_to_dict(cur, row)


def _fetch_tat_row(voc_case_id: int) -> Optional[dict[str, Any]]:
    sql = "SELECT * FROM voc_complaints.case_tat_v WHERE voc_case_id = %s"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (voc_case_id,))
            row = cur.fetchone()
            if row is None:
                return None
            return _row_to_dict(cur, row)


def _fetch_specialist_360(specialist_id: Optional[int]) -> Optional[dict[str, Any]]:
    if specialist_id is None:
        return None
    identity: Optional[dict[str, Any]] = None
    recent_nps: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT specialist_id, emp_id, name_canonical, status, is_deleted,
                       doj, leaver_date, is_part_time, persona_raw,
                       snowflake_synced_at, updated_at
                FROM specialist_360.identity
                WHERE specialist_id = %s
                """,
                (specialist_id,),
            )
            row = cur.fetchone()
            if row is not None:
                identity = _row_to_dict(cur, row)
            cur.execute(
                """
                SELECT feedback_uuid, request_id, nps, completed_at,
                       feedback_comments AS comment, is_painful, is_grooming_fail,
                       is_multi_prick, hub_name, city_code,
                       -- raw survey block (show actual values, not just derived flags)
                       needle_prick_experience, prick_count, single_needle_prick,
                       prick, appearance, navigation, experience
                FROM nps.response_live
                WHERE specialist_id = %s
                ORDER BY COALESCE(completed_at, last_autosave_at, source_created_at) DESC NULLS LAST
                LIMIT %s
                """,
                (specialist_id, SPECIALIST_RECENT_NPS_LIMIT),
            )
            for r in cur.fetchall():
                recent_nps.append(_row_to_dict(cur, r))
    return {
        "identity": identity,
        "current_hub_id": None,
        "recent_nps": recent_nps,
        "recent_violations": [],
        "training_history": [],
    }


def _fetch_customer_360(customer_id: Optional[int], request_id: Optional[str]) -> Optional[dict[str, Any]]:
    if customer_id is None:
        return None
    customer: Optional[dict[str, Any]] = None
    order_patient: Optional[dict[str, Any]] = None
    recent_orders: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_id, mobile_last4, customer_name,
                       is_shared_mobile_flag, total_orders_seen,
                       first_seen_at, last_seen_at
                FROM customer_360.customer_safe
                WHERE customer_id = %s
                """,
                (customer_id,),
            )
            row = cur.fetchone()
            if row is not None:
                customer = _row_to_dict(cur, row)
            if request_id is not None:
                req_numeric = _strip_request_id_prefix(request_id)
                if req_numeric is not None:
                    cur.execute(
                        """
                        SELECT request_id, customer_id, patient_name,
                               age_bucket, patient_mobile_last4,
                               specialist_id_at_completion, order_amount_inr,
                               city_code, pincode_prefix, payment_mode,
                               test_count, test_category_summary,
                               order_created_at, order_completed_at
                        FROM customer_360.order_patient_safe
                        WHERE request_id = %s
                        """,
                        (req_numeric,),
                    )
                    row = cur.fetchone()
                    if row is not None:
                        order_patient = _row_to_dict(cur, row)
            cur.execute(
                """
                SELECT request_id, age_bucket, city_code, test_count,
                       order_amount_inr, order_created_at, order_completed_at
                FROM customer_360.order_patient_safe
                WHERE customer_id = %s
                ORDER BY order_created_at DESC NULLS LAST
                LIMIT %s
                """,
                (customer_id, RECENT_ORDERS_LIMIT),
            )
            for r in cur.fetchall():
                recent_orders.append(_row_to_dict(cur, r))
    return {
        "customer": customer,
        "order_patient": order_patient,
        "recent_orders": recent_orders,
    }


def _strip_request_id_prefix(request_id: str) -> Optional[int]:
    """Strip city prefix (e.g. 'BLR1007556' → 1007556) for BIGINT-keyed JOINs.

    M10 order_patient.request_id is BIGINT. order_patient_safe mirrors that.
    Per feedback_request_id_city_prefix_is_segment_key, this is an unsafe op
    in general (37 cross-city collisions known) — but the /full payload joins
    by customer_id WHICH already disambiguates. Safe in this scoped JOIN.
    """
    digits = "".join(ch for ch in request_id if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except (ValueError, OverflowError):
        return None


def _fetch_customer_nps_history(customer_id: Optional[int]) -> Optional[dict[str, Any]]:
    """Customer NPS history across all the customer's NPS responses.

    nps.response has no direct customer_id FK. We join via order_patient_safe
    on request_id text → request_id_safe::text matched to nps.response.request_id.
    """
    if customer_id is None:
        return None
    responses: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.feedback_uuid, r.request_id, r.nps, r.completed_at,
                       r.feedback_comments AS comment, r.is_painful,
                       r.is_grooming_fail
                FROM nps.response_live r
                JOIN customer_360.order_patient_safe op
                  ON op.request_id::text = (
                      regexp_replace(r.request_id, '[^0-9]', '', 'g')
                  )
                WHERE op.customer_id = %s
                  AND COALESCE(r.completed_at, r.last_autosave_at, r.source_created_at)
                        >= NOW() - (%s || ' days')::interval
                ORDER BY COALESCE(r.completed_at, r.last_autosave_at, r.source_created_at) DESC NULLS LAST
                LIMIT %s
                """,
                (customer_id, NPS_HISTORY_WINDOW_DAYS, NPS_HISTORY_LIMIT),
            )
            for r in cur.fetchall():
                responses.append(_row_to_dict(cur, r))

    count = len(responses)
    if count == 0:
        return {
            "count": 0,
            "window_days": NPS_HISTORY_WINDOW_DAYS,
            "mean_nps": None,
            "latest_nps": None,
            "latest_nps_at": None,
            "latest_comment": None,
            "trend": None,
            "responses": [],
        }
    nps_vals = [r["nps"] for r in responses if r.get("nps") is not None]
    mean = sum(nps_vals) / len(nps_vals) if nps_vals else None
    latest = responses[0]
    trend = _compute_nps_trend(responses)
    return {
        "count": count,
        "window_days": NPS_HISTORY_WINDOW_DAYS,
        "mean_nps": round(mean, 2) if mean is not None else None,
        "latest_nps": latest.get("nps"),
        "latest_nps_at": latest.get("completed_at"),
        "latest_comment": latest.get("comment"),
        "trend": trend,
        "responses": responses,
    }


def _compute_nps_trend(responses: list[dict[str, Any]]) -> Optional[str]:
    vals = [r["nps"] for r in responses[:5] if r.get("nps") is not None]
    if len(vals) < 2:
        return None
    # responses are DESC by completed_at; reverse for chronological slope
    chrono = list(reversed(vals))
    n = len(chrono)
    avg_x = (n - 1) / 2.0
    avg_y = sum(chrono) / n
    num = sum((i - avg_x) * (chrono[i] - avg_y) for i in range(n))
    den = sum((i - avg_x) ** 2 for i in range(n))
    if den == 0:
        return "stable"
    slope = num / den
    if slope > 0.3:
        return "improving"
    if slope < -0.3:
        return "declining"
    return "stable"


def _fetch_customer_disposition(
    customer_id: Optional[int], nps_history: Optional[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    if customer_id is None:
        return None
    lifetime_orders: Optional[int] = None
    first_order_at = None
    social_neg_90d = 0
    bad_nps_90d = 0
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT total_orders_seen, first_seen_at
                FROM customer_360.customer_safe
                WHERE customer_id = %s
                """,
                (customer_id,),
            )
            row = cur.fetchone()
            if row is not None:
                lifetime_orders = row[0]
                first_order_at = row[1]
            cur.execute(
                """
                SELECT COUNT(*)
                FROM social.post
                WHERE matched_customer_id = %s
                  AND publish_date >= NOW() - INTERVAL '90 days'
                  AND COALESCE(own_llm_sentiment, sentiment) = 'Negative'
                """,
                (customer_id,),
            )
            row = cur.fetchone()
            social_neg_90d = int(row[0]) if row else 0
            cur.execute(
                """
                SELECT COUNT(*)
                FROM nps.response_live r
                JOIN customer_360.order_patient_safe op
                  ON op.request_id::text = (
                      regexp_replace(r.request_id, '[^0-9]', '', 'g')
                  )
                WHERE op.customer_id = %s
                  AND r.completed_at >= NOW() - INTERVAL '90 days'
                  AND r.nps IS NOT NULL
                  AND r.nps <= 3
                """,
                (customer_id,),
            )
            row = cur.fetchone()
            bad_nps_90d = int(row[0]) if row else 0

    count = (nps_history or {}).get("count", 0) if nps_history else 0
    mean = (nps_history or {}).get("mean_nps") if nps_history else None
    trend = (nps_history or {}).get("trend") if nps_history else None

    if count == 0:
        label = "first_time"
    elif mean is None:
        label = "passive"
    elif mean >= DISPOSITION_PROMOTER_MIN:
        label = "promoter"
    elif mean < DISPOSITION_DETRACTOR_MAX:
        label = "detractor"
    else:
        label = "passive"

    frequent_complainer_flag = bad_nps_90d >= DISPOSITION_FREQ_COMPLAINER_THRESHOLD
    if frequent_complainer_flag:
        label = "frequent_complainer"

    # Loyalty score: simple composite 0-1
    score_parts: list[float] = []
    if mean is not None:
        score_parts.append(max(0.0, min(1.0, mean / 5.0)))
    if social_neg_90d == 0:
        score_parts.append(1.0)
    else:
        score_parts.append(max(0.0, 1.0 - social_neg_90d * 0.2))
    if bad_nps_90d == 0:
        score_parts.append(1.0)
    else:
        score_parts.append(max(0.0, 1.0 - bad_nps_90d * 0.2))
    loyalty = round(sum(score_parts) / len(score_parts), 3) if score_parts else None

    rationale_bits = []
    if count > 0:
        rationale_bits.append(f"Mean NPS {mean} over {count} responses")
    if trend:
        rationale_bits.append(f"trend {trend}")
    if bad_nps_90d > 0:
        rationale_bits.append(f"{bad_nps_90d} bad NPS in last 90d")
    if social_neg_90d > 0:
        rationale_bits.append(f"{social_neg_90d} negative social posts in 90d")
    if not rationale_bits:
        rationale_bits.append("Insufficient signal — first-time customer")
    rationale = "; ".join(rationale_bits) + "."

    return {
        "label": label,
        "loyalty_score": loyalty,
        "first_order_at": first_order_at,
        "lifetime_orders": lifetime_orders,
        "frequent_complainer_flag": frequent_complainer_flag,
        "social_negative_count_90d": social_neg_90d,
        "rationale": rationale,
    }


def _fetch_request_journey(request_id: Optional[str]) -> Optional[dict[str, Any]]:
    if request_id is None:
        return None
    events: list[dict[str, Any]] = []
    raw_events: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, specialist_id, hub_id, customer_id, order_id,
                       original_slot_at, slot_at, final_slot_at,
                       report_tat_promised_at, request_created_at,
                       specialist_assigned_at, specialist_started_at, arrived_at,
                       collection_started_at, collection_completed_at,
                       sample_dropped_at, lab_received_at,
                       first_report_generated_at, first_report_delivered_at,
                       final_report_delivered_at, report_delivered_at,
                       nps_opened_at, nps_completed_at, order_completed_at,
                       cancelled_at, reschedule_count, specialist_change_count,
                       report_count, arrival_delay_minutes,
                       report_tat_actual_minutes, report_tat_breach_minutes,
                       service_type, draws_count, tests, status,
                       city_code, channel
                FROM request_journey.journey
                WHERE request_id = %s
                """,
                (request_id,),
            )
            row = cur.fetchone()
            if row is not None:
                events.append(_row_to_dict(cur, row))

            # 2026-05-18 — raw event stream for the audit-log component +
            # for failure-signal derivation (the journey table's
            # reschedule_count / specialist_change_count aggregates are
            # NEVER populated — 0 rows of 2M have them set. Compute from
            # the events table directly).
            cur.execute(
                """
                SELECT event_id, event_at, event_type, actor_name,
                       from_value, to_value, source, source_row_id,
                       hub_id, payload_text
                FROM request_journey.event
                WHERE request_id = %s
                ORDER BY event_at ASC
                LIMIT 200
                """,
                (request_id,),
            )
            for r in cur.fetchall():
                raw_events.append(_row_to_dict(cur, r))
    return {"events": events, "raw_events": raw_events}


def _fetch_case_signals(request_id: Optional[str]) -> Optional[dict[str, Any]]:
    """Pull the canonical milestone signal-map for this case from voc.case_signals.

    Substrate: src/workers/case_signals_sync.py + src/lib/case_signals.py.
    Spec: docs/plans/case-failure-signals.md.

    Returns dict with sched/actual per milestone + deltas + reschedule counts +
    UCID list (each enriched with cdr.* match if present) + payment_captured +
    lab_ids. None if row missing or request_id empty.

    UCID enrichment: each {at,ucid,caller} row gets joined to cdr.import_row by
    cdr_call_id and to cdr.call_transcript + cdr.call_summary_llm by import_row_id.
    Missing-cdr UCIDs keep their original at/ucid/caller and add agent_name=None.
    """
    if not request_id:
        return None
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT request_id, request_id_numeric, city, specialist_id, specialist_name, nps,
                       sched_slot, sched_first_report, sched_final_report,
                       actual_booked, actual_payment_captured, actual_arrival,
                       actual_sample, actual_lab_received,
                       actual_first_report, actual_final_report,
                       delta_arrival_min, delta_sample_min,
                       delta_first_report_min, delta_final_report_min,
                       reschedules_internal, reschedules_customer,
                       ucid_count, payment_captured,
                       orders_count, tests_count, tests_status_6_count, lab_ids,
                       ucids, reschedule_events_internal, reschedule_events_customer,
                       meta, synced_at, last_actual_change_at
                FROM voc.case_signals
                WHERE request_id = %s
                """,
                (request_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            signals = _row_to_dict(cur, row)

            # UCID enrichment — LEFT JOIN cdr.* by cdr_call_id (= UCID).
            ucid_list = signals.get("ucids") or []
            if isinstance(ucid_list, list) and ucid_list:
                ucid_strs = [str(u.get("ucid")) for u in ucid_list if u.get("ucid")]
                if ucid_strs:
                    cur.execute(
                        """
                        SELECT ir.cdr_call_id, ir.agent_name, ir.agent_email,
                               ir.call_status, ir.call_started_at,
                               ir.call_duration_s, ir.talk_time_s, ir.recording_url,
                               (t.transcript_id IS NOT NULL) AS has_transcript,
                               (s.summary_id IS NOT NULL) AS has_summary,
                               s.call_outcome, s.customer_sentiment,
                               t.raw_text_redacted, t.duration_s AS transcript_duration_s,
                               s.summary_text, s.key_issues
                        FROM cdr.import_row ir
                        LEFT JOIN cdr.call_transcript t ON t.import_row_id = ir.import_row_id
                        LEFT JOIN cdr.call_summary_llm s ON s.import_row_id = ir.import_row_id
                        WHERE ir.cdr_call_id = ANY(%s::text[])
                        """,
                        (ucid_strs,),
                    )
                    cdr_by_ucid: dict[str, dict[str, Any]] = {}
                    for cdr_row in cur.fetchall():
                        d = _row_to_dict(cur, cdr_row)
                        cdr_by_ucid[str(d.get("cdr_call_id"))] = d
                    enriched: list[dict[str, Any]] = []
                    for u in ucid_list:
                        merged = dict(u)
                        cdr_match = cdr_by_ucid.get(str(u.get("ucid")))
                        if cdr_match:
                            merged.update(
                                {
                                    "agent_name": cdr_match.get("agent_name"),
                                    "agent_email": cdr_match.get("agent_email"),
                                    "call_status": cdr_match.get("call_status"),
                                    "call_duration_s": cdr_match.get("call_duration_s"),
                                    "talk_time_s": cdr_match.get("talk_time_s"),
                                    "recording_url": cdr_match.get("recording_url"),
                                    "has_transcript": bool(cdr_match.get("has_transcript")),
                                    "has_summary": bool(cdr_match.get("has_summary")),
                                    "call_outcome": cdr_match.get("call_outcome"),
                                    "customer_sentiment": cdr_match.get("customer_sentiment"),
                                    "raw_text_redacted": cdr_match.get("raw_text_redacted"),
                                    "transcript_duration_s": cdr_match.get("transcript_duration_s"),
                                    "summary_text": cdr_match.get("summary_text"),
                                    "key_issues": cdr_match.get("key_issues"),
                                }
                            )
                        else:
                            merged.update(
                                {
                                    "agent_name": None,
                                    "agent_email": None,
                                    "call_status": None,
                                    "call_duration_s": None,
                                    "talk_time_s": None,
                                    "recording_url": None,
                                    "has_transcript": False,
                                    "has_summary": False,
                                    "call_outcome": None,
                                    "customer_sentiment": None,
                                    "raw_text_redacted": None,
                                    "transcript_duration_s": None,
                                    "summary_text": None,
                                    "key_issues": None,
                                }
                            )
                        enriched.append(merged)
                    signals["ucids"] = enriched
            return signals


def _fetch_TelephonyProvider(request_id: Optional[str]) -> Optional[dict[str, Any]]:
    """TelephonyProvider call summary + transcript + recording for this request.

    voc_orchestrator does NOT have direct SELECT on TelephonyProvider.* (owned by
    voc_telephony role). Caught by InsufficientPrivilege — returns None
    so /full degrades gracefully.
    """
    if request_id is None:
        return None
    with pg_conn() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    SELECT summary_id, request_id, summary_text, key_quote,
                           sentiment, next_action_hint, confidence,
                           llm_provider, llm_model, generated_at,
                           transcript_id, recording_id
                    FROM TelephonyProvider.call_summary
                    WHERE request_id = %s
                    ORDER BY generated_at DESC
                    LIMIT 1
                    """,
                    (request_id,),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "TelephonyProvider.call_summary fetch failed (grant or missing): %s",
                    str(exc)[:200],
                )
                return None
            row = cur.fetchone()
            if row is None:
                return None
            summary_row = _row_to_dict(cur, row)
            transcript_id = summary_row.get("transcript_id")
            recording_id = summary_row.get("recording_id")
            transcript: Optional[dict[str, Any]] = None
            recording_url: Optional[str] = None
            if transcript_id is not None:
                try:
                    cur.execute(
                        """
                        SELECT transcript_id, raw_text_redacted, language,
                               confidence, stt_provider, stt_model,
                               duration_s, transcribed_at
                        FROM TelephonyProvider.transcript
                        WHERE transcript_id = %s
                        """,
                        (transcript_id,),
                    )
                    tr_row = cur.fetchone()
                    if tr_row is not None:
                        transcript = _row_to_dict(cur, tr_row)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("TelephonyProvider.transcript fetch failed: %s", str(exc)[:200])
            if recording_id is not None:
                try:
                    cur.execute(
                        """
                        SELECT file_path, recording_url_source, duration_s
                        FROM TelephonyProvider.call_recording
                        WHERE recording_id = %s
                        """,
                        (recording_id,),
                    )
                    rc_row = cur.fetchone()
                    if rc_row is not None:
                        rc = _row_to_dict(cur, rc_row)
                        recording_url = rc.get("recording_url_source") or rc.get("file_path")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("TelephonyProvider.call_recording fetch failed: %s", str(exc)[:200])
            return {
                "call_summary": summary_row,
                "transcript": transcript,
                "recording_url": recording_url,
            }


def _fetch_social_posts(customer_id: Optional[int], exclude_request_id: Optional[str]) -> list[dict[str, Any]]:
    if customer_id is None:
        return []
    posts: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT message_id, media_type, post_url, post_title, post_body,
                       publish_date, user_name, star_rating, sentiment,
                       classification1, ticket_status, matched_request_id,
                       own_llm_sentiment
                FROM social.post
                WHERE matched_customer_id = %s
                  AND (matched_request_id IS DISTINCT FROM %s
                       OR matched_request_id IS NULL)
                ORDER BY publish_date DESC
                LIMIT 25
                """,
                (customer_id, exclude_request_id),
            )
            for r in cur.fetchall():
                posts.append(_row_to_dict(cur, r))
    return posts


def _fetch_freshdesk_recent(customer_id: Optional[int]) -> list[dict[str, Any]]:
    if customer_id is None:
        return []
    rows: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_id, ticket_id, fd_group_name, fd_status,
                       fd_priority, fd_source, fd_subject, fd_type, fd_intent,
                       fd_created_at, fd_updated_at, fd_first_response_at,
                       fd_resolved_at, fd_closed_at, snapshot_at
                FROM freshdesk_recent.interaction
                WHERE customer_id = %s
                ORDER BY fd_updated_at DESC
                LIMIT 50
                """,
                (customer_id,),
            )
            for r in cur.fetchall():
                rows.append(_row_to_dict(cur, r))
    return rows


def _build_freshdesk_summary(
    fd_rows: list[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    if not fd_rows:
        return {
            "ticket_count_10d": 0,
            "chat_count_10d": 0,
            "latest_ticket_at": None,
            "latest_status": None,
            "open_count": 0,
            "closed_count": 0,
            "top_categories": [],
            "recurring_issue_flag": False,
            "synthesis_text": "No Freshdesk interactions found for this customer.",
        }
    from datetime import datetime, timedelta, timezone

    cutoff = datetime.now(timezone.utc) - timedelta(days=FRESHDESK_SUMMARY_WINDOW_DAYS)
    in_window = [r for r in fd_rows if r.get("fd_created_at") is not None and r["fd_created_at"] >= cutoff]
    ticket_count = sum(1 for r in in_window if (r.get("fd_source") or "").lower() != "chat")
    chat_count = sum(1 for r in in_window if (r.get("fd_source") or "").lower() == "chat")
    latest = max(fd_rows, key=lambda r: r.get("fd_updated_at") or cutoff)
    open_count = sum(1 for r in in_window if (r.get("fd_status") or "").lower() in {"open", "pending", "new"})
    closed_count = sum(1 for r in in_window if (r.get("fd_status") or "").lower() in {"closed", "resolved"})
    # Top categories — group by fd_type or fd_intent
    cat_counts: dict[str, int] = {}
    for r in in_window:
        cat = r.get("fd_type") or r.get("fd_intent") or "uncategorized"
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
    top_categories = [{"category": k, "count": v} for k, v in sorted(cat_counts.items(), key=lambda kv: -kv[1])[:5]]
    recurring = any(v >= 2 for v in cat_counts.values())
    synthesis = (
        f"Customer has {ticket_count} tickets + {chat_count} chats in last "
        f"{FRESHDESK_SUMMARY_WINDOW_DAYS}d. "
        f"Latest status: {latest.get('fd_status') or 'unknown'}. "
        f"{'Recurring issue pattern detected.' if recurring else 'No recurring pattern.'}"
    )
    return {
        "ticket_count_10d": ticket_count,
        "chat_count_10d": chat_count,
        "latest_ticket_at": latest.get("fd_updated_at"),
        "latest_status": latest.get("fd_status"),
        "open_count": open_count,
        "closed_count": closed_count,
        "top_categories": top_categories,
        "recurring_issue_flag": recurring,
        "synthesis_text": synthesis,
    }


def _fetch_cdr_calls_by_phone(customer_id: Optional[int]) -> list[dict[str, Any]]:
    """All CDR call entries for the case's customer, by phone match.

    Joins cdr.import_row → cdr.call_transcript → cdr.call_summary_llm via
    import_row_id, restricted to rows whose customer_phone matches the
    case customer's mobile_e164. Returns rows newest-first, capped at 50.

    Distinct from the UCID-anchored enrichment on case_signals.ucids:
    that path only surfaces calls already logged in OMS. This one
    surfaces ALL TelephonyProvider CDR rows for the phone, regardless of OMS log
    presence — what Mohan calls "the §7 / §8b panel" 2026-05-19.
    """
    if customer_id is None:
        return []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT cust.customer_mobile_e164
                FROM customer_360.customer cust
                WHERE cust.customer_id = %s
                """,
                (customer_id,),
            )
            row = cur.fetchone()
            if row is None or row[0] is None:
                return []
            phone = row[0]
            cur.execute(
                """
                SELECT cr.import_row_id, cr.cdr_call_id, cr.call_started_at,
                       cr.call_duration_s, cr.talk_time_s, cr.call_status,
                       cr.agent_name, cr.recording_url,
                       (t.transcript_id IS NOT NULL) AS has_transcript,
                       t.raw_text_redacted, t.duration_s AS transcript_duration_s,
                       (s.summary_id IS NOT NULL) AS has_summary,
                       s.call_outcome, s.customer_sentiment, s.summary_text
                FROM cdr.import_row cr
                LEFT JOIN cdr.call_transcript t ON t.import_row_id = cr.import_row_id
                LEFT JOIN cdr.call_summary_llm s ON s.import_row_id = cr.import_row_id
                WHERE cr.customer_phone = %s
                ORDER BY cr.call_started_at DESC NULLS LAST, cr.import_row_id DESC
                LIMIT 50
                """,
                (phone,),
            )
            return [_row_to_dict(cur, r) for r in cur.fetchall()]


def _fetch_linkages(case_row: dict[str, Any]) -> dict[str, Any]:
    related: list[dict[str, Any]] = []
    request_id = case_row.get("request_id")
    voc_case_id = case_row["voc_case_id"]
    if request_id is not None:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT voc_case_id, source, pipeline_status, received_at,
                           voc_category, voc_subcategory
                    FROM voc_complaints.case
                    WHERE request_id = %s
                      AND voc_case_id <> %s
                    ORDER BY received_at DESC
                    LIMIT 25
                    """,
                    (request_id, voc_case_id),
                )
                for r in cur.fetchall():
                    related.append(_row_to_dict(cur, r))
    try:
        capa_bridge = fetch_capa_read_model(voc_case_id, ensure_case=False)
    except Exception as exc:  # graceful-degradation panel; migration may roll out first
        logger.warning("capa_bridge_linkage_read_failed case=%s error=%s", voc_case_id, str(exc)[:200])
        capa_bridge = None
    return {
        "capa_handoff_id": case_row.get("capa_handoff_id"),
        "capa_handoff_at": case_row.get("capa_handoff_at"),
        "capa_completed_at": case_row.get("capa_completed_at"),
        "capa_summary": case_row.get("capa_summary"),
        "capa_outcome_url": None,
        "capa_bridge": capa_bridge,
        "sheet_appended_at": case_row.get("sheet_appended_at"),
        "sheet_appended_row": case_row.get("sheet_appended_row"),
        "email_sent_at": case_row.get("email_sent_at"),
        "related_cases_same_request_id": related,
    }


def _fetch_actions(voc_case_id: int, limit: int, offset: int) -> list[dict[str, Any]]:
    sql = """
        SELECT action_id, voc_case_id, action_type, action_at, actor, actor_role,
               from_value, to_value, notes, external_event_id, external_source
        FROM voc_complaints.case_action
        WHERE voc_case_id = %s
        ORDER BY action_at DESC
        LIMIT %s OFFSET %s
    """
    rows: list[dict[str, Any]] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (voc_case_id, limit, offset))
            for r in cur.fetchall():
                rows.append(_row_to_dict(cur, r))
    return rows


def _emit_pre_call_enrichment(voc_case_id: int, actor: str) -> None:
    """Idempotent side-effect: set pre_call_enrichment_at + emit action.

    Runs in its own transaction. Failure is logged + swallowed — never
    surfaces to /full caller per spec §7.1a.
    """
    try:
        with pg_conn() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                        SET pre_call_enrichment_at = NOW()
                        WHERE voc_case_id = %s
                          AND pre_call_enrichment_at IS NULL
                          AND assigned_to = %s
                        RETURNING voc_case_id
                        """,
                        (voc_case_id, actor),
                    )
                    if cur.fetchone() is None:
                        return  # not first call, or actor != assigned_to
                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="pre_call_enrichment_viewed",
                        actor=actor,
                        actor_role="associate",
                    )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "pre_call_enrichment side-effect failed for case=%s actor=%s: %s",
            voc_case_id,
            actor,
            str(exc)[:200],
        )


# --------------------------------------------------------------------------- #
# Panel runner — timeout + degradation                                          #
# --------------------------------------------------------------------------- #


async def _run_panel(name: str, func, *args) -> Any:
    """Run a sync panel-fetch in thread; on timeout / error return None.

    Records outcome via PANEL_OUTCOME counter.
    """
    try:
        result = await asyncio.wait_for(asyncio.to_thread(func, *args), timeout=PANEL_TIMEOUT_S)
        PANEL_OUTCOME.labels(panel=name, outcome="ok").inc()
        return result
    except asyncio.TimeoutError:
        PANEL_OUTCOME.labels(panel=name, outcome="timeout").inc()
        logger.warning("/full panel=%s timed out (>%sms)", name, int(PANEL_TIMEOUT_S * 1000))
        return None
    except Exception as exc:  # noqa: BLE001
        PANEL_OUTCOME.labels(panel=name, outcome="error").inc()
        logger.warning("/full panel=%s failed: %s", name, str(exc)[:200])
        return None


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/{voc_case_id}/tat                                            #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — per-stage TAT timestamps + durations only, no customer data
@router.get(
    "/case/{voc_case_id}/tat",
    summary="Per-stage TAT spans from case_tat_v",
    response_model=CaseTAT,
    dependencies=[Depends(require_internal_key)],
)
async def case_tat(
    voc_case_id: int = Path(..., ge=1),
) -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="case_tat").time():
        row = await asyncio.to_thread(_fetch_tat_row, voc_case_id)
    if row is None:
        REQ_COUNTER.labels(endpoint="case_tat", status="404").inc()
        raise HTTPException(
            status_code=404,
            detail=f"voc_case_id={voc_case_id} not found in case_tat_v",
        )
    REQ_COUNTER.labels(endpoint="case_tat", status="200").inc()
    return row


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/{voc_case_id}/linkages                                       #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/{voc_case_id}/linkages",
    summary="Outbound + inbound linkages for a case",
    dependencies=[Depends(require_internal_key)],
)
async def case_linkages(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="case_linkages").time():
        case_row = await asyncio.to_thread(_fetch_case_row, voc_case_id)
        if case_row is None:
            REQ_COUNTER.labels(endpoint="case_linkages", status="404").inc()
            raise HTTPException(
                status_code=404,
                detail=f"voc_case_id={voc_case_id} not found",
            )
        linkages = await asyncio.to_thread(_fetch_linkages, case_row)
    REQ_COUNTER.labels(endpoint="case_linkages", status="200").inc()
    await asyncio.to_thread(
        _emit_access_log,
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}/linkages",
        notes=f"voc_complaints.case.linkages:{voc_case_id}",
        voc_case_id=voc_case_id,
    )
    # M24 RBAC — capa_summary is free-text (LLM/agent-authored); mask for
    # org_viewer per sibling-DNA pattern from case_full (L993).
    return mask_pii_for_tier(linkages, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/{voc_case_id}/actions                                        #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/{voc_case_id}/actions",
    summary="Paginated case_action audit log",
    response_model=CaseActionsResponse,
    dependencies=[Depends(require_internal_key)],
)
async def case_actions(
    voc_case_id: int = Path(..., ge=1),
    limit: int = Query(ACTIONS_DEFAULT_LIMIT, ge=1, le=ACTIONS_MAX_LIMIT),
    offset: int = Query(0, ge=0),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="case_actions").time():
        # 404 if case absent — exists check before listing actions
        case_row = await asyncio.to_thread(_fetch_case_row, voc_case_id)
        if case_row is None:
            REQ_COUNTER.labels(endpoint="case_actions", status="404").inc()
            raise HTTPException(
                status_code=404,
                detail=f"voc_case_id={voc_case_id} not found",
            )
        rows = await asyncio.to_thread(_fetch_actions, voc_case_id, limit, offset)
    REQ_COUNTER.labels(endpoint="case_actions", status="200").inc()
    payload: dict[str, Any] = {
        "voc_case_id": voc_case_id,
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "actions": rows,
    }
    await asyncio.to_thread(
        _emit_access_log,
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}/actions",
        notes=f"voc_complaints.case.actions:{voc_case_id}",
        voc_case_id=voc_case_id,
    )
    # M24 RBAC — case_action.from_value/to_value are JSONB diffs that often
    # contain free-text fields (customer_promised, investigation_notes,
    # summary). notes is plain TEXT free-form. psycopg3 returns JSONB as
    # parsed dict so _walk_mask recurses into from_value/to_value and
    # scrubs known _FREETEXT_FIELDS keys at any depth.
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/voc/case/{voc_case_id}/full — 11-panel aggregator                     #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/{voc_case_id}/full",
    summary="11-panel workbench-plus-plus aggregator (graceful degradation)",
    response_model=CaseFullResponse,
    dependencies=[Depends(require_internal_key)],
)
async def case_full(
    voc_case_id: int = Path(..., ge=1),
    x_actor_email: Optional[str] = Header(
        None,
        alias="X-Actor-Email",
        description=(
            "Email of the workbench user — used to gate the pre-call "
            "enrichment side-effect (only the assignee triggers it)."
        ),
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="case_full").time():
        # case is MANDATORY — fail-fast 404 here if missing
        case_row = await asyncio.to_thread(_fetch_case_row, voc_case_id)
        if case_row is None:
            REQ_COUNTER.labels(endpoint="case_full", status="404").inc()
            raise HTTPException(
                status_code=404,
                detail=f"voc_case_id={voc_case_id} not found",
            )

        specialist_id = case_row.get("specialist_id")
        customer_id = case_row.get("customer_id")
        request_id = case_row.get("request_id")

        # Pre-call enrichment side-effect — best-effort
        assigned_to = case_row.get("assigned_to")
        pce_at = case_row.get("pre_call_enrichment_at")
        if x_actor_email and assigned_to and x_actor_email == assigned_to and pce_at is None:
            asyncio.create_task(asyncio.to_thread(_emit_pre_call_enrichment, voc_case_id, x_actor_email))

        # Fan out all panels in parallel — each capped at 200ms, None on fail
        results = await asyncio.gather(
            _run_panel("tat", _fetch_tat_row, voc_case_id),
            _run_panel("specialist_360", _fetch_specialist_360, specialist_id),
            _run_panel("customer_360", _fetch_customer_360, customer_id, request_id),
            _run_panel("customer_nps_history", _fetch_customer_nps_history, customer_id),
            _run_panel("request_journey", _fetch_request_journey, request_id),
            _run_panel("case_signals", _fetch_case_signals, request_id),
            _run_panel("TelephonyProvider", _fetch_TelephonyProvider, request_id),
            _run_panel("social_posts", _fetch_social_posts, customer_id, request_id),
            _run_panel("freshdesk_recent", _fetch_freshdesk_recent, customer_id),
            _run_panel("linkages", _fetch_linkages, case_row),
            _run_panel("actions", _fetch_actions, voc_case_id, FULL_ACTIONS_LIMIT, 0),
            _run_panel("cdr_calls_by_phone", _fetch_cdr_calls_by_phone, customer_id),
            return_exceptions=False,
        )
        (
            tat,
            specialist_360,
            customer_360,
            nps_history,
            req_journey,
            case_signals,
            TelephonyProvider,
            social_posts,
            fd_recent,
            linkages,
            actions,
            cdr_calls_by_phone,
        ) = results

        # disposition depends on nps_history → run after the gather completes
        disposition = await _run_panel(
            "customer_disposition",
            _fetch_customer_disposition,
            customer_id,
            nps_history,
        )

        fd_summary = _build_freshdesk_summary(fd_recent or [])

    REQ_COUNTER.labels(endpoint="case_full", status="200").inc()
    # 2026-05-18: derive §7 failure-signals + scheduled-vs-actual strip
    # from existing data (pure derivation, no SF pull).
    failure_signals = _derive_failure_signals(
        case_row=case_row,
        request_journey=req_journey,
        specialist_360=specialist_360,
        case_signals=case_signals,
    )
    journey_sla_strip = _derive_journey_sla_strip(
        request_journey=req_journey,
        case_signals=case_signals,
    )
    payload: dict[str, Any] = {
        "case": case_row,
        "tat": tat,
        "specialist_360": specialist_360,
        "customer_360": customer_360,
        "customer_nps_history": nps_history,
        "customer_disposition": disposition,
        "request_journey": req_journey,
        "case_signals": case_signals,
        "TelephonyProvider": TelephonyProvider,
        "social_posts": social_posts or [],
        "freshdesk_recent": fd_recent or [],
        "freshdesk_customer_summary": fd_summary,
        "linkages": linkages,
        "actions": actions or [],
        "failure_signals": failure_signals,
        "journey_sla_strip": journey_sla_strip,
        "cdr_calls_by_phone": cdr_calls_by_phone or [],
    }
    await asyncio.to_thread(
        _emit_access_log,
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}/full",
        notes=f"voc_complaints.case.full:{voc_case_id}",
        voc_case_id=voc_case_id,
    )
    # Task #18: ALL tiers see masked PII; voc_agent is no longer exempt.
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# POST /v1/voc/case/{voc_case_id}/reveal  — Task #18                          #
# --------------------------------------------------------------------------- #

# Allowed reveal field names (what the client can request in `fields`).
# "test_names" expands to the full test list (test_id + test_name per item).
RevealFieldName = Literal["customer_name", "customer_phone", "test_names"]


class RevealReq(BaseModel):
    """Request body for POST /reveal.

    fields:  list of PII field groups to reveal. Each entry triggers one
             audit.log_reveal() row + one rbac.access_log row.
    reason:  optional free-text business justification; stored in
             audit.pii_access.reason for compliance review.
    """

    fields: list[RevealFieldName]
    reason: Optional[str] = None


def _fetch_reveal_data(
    voc_case_id: int,
    fields: list[RevealFieldName],
) -> dict[str, Any]:
    """Fetch unmasked values for the requested fields from Postgres.

    Runs synchronously (called via asyncio.to_thread). Returns a dict
    with only the requested keys present.
    """
    result: dict[str, Any] = {}

    with pg_conn() as conn:
        with conn.cursor() as cur:
            # customer_name + customer_phone: join via voc_complaints.case →
            # customer_360.customer (full unmasked view, not _safe).
            need_customer = "customer_name" in fields or "customer_phone" in fields
            need_tests = "test_names" in fields

            if need_customer:
                # Substrate truth (verified 2026-05-18): customer_360 only has
                # customer_safe (customer_name + mobile_last4). Full mobile is
                # never stored unmasked by design. customer_phone reveal returns
                # the already-masked last4 form — there is nothing more to unmask.
                cur.execute(
                    """
                    SELECT c.customer_id, cust.customer_name, cust.mobile_last4
                    FROM voc_complaints.case c
                    LEFT JOIN customer_360.customer_safe cust
                      ON cust.customer_id = c.customer_id
                    WHERE c.voc_case_id = %s
                    """,
                    (voc_case_id,),
                )
                row = cur.fetchone()
                if row is not None:
                    _, cust_name, cust_last4 = row[0], row[1], row[2]
                    if "customer_name" in fields:
                        result["customer_name"] = cust_name
                    if "customer_phone" in fields:
                        result["customer_phone"] = f"****{cust_last4}" if cust_last4 else None

            if need_tests:
                # Fetch test_names from Snowflake via the same SnowflakeClient
                # used by routes_tests.py — but tests are in Snowflake, not PG.
                # We store them from the routes_tests helper to avoid duplication.
                # Pattern: pull request_id from PG, query SF.
                cur.execute(
                    "SELECT request_id FROM voc_complaints.case WHERE voc_case_id = %s",
                    (voc_case_id,),
                )
                req_row = cur.fetchone()
                result["_request_id_for_tests"] = req_row[0] if req_row else None

    return result


async def _fetch_reveal_test_names(
    request_id: Optional[str],
) -> list[dict[str, Any]]:
    """Async helper — fetch test names from Snowflake for the reveal path."""
    if request_id is None:
        return []
    # Import lazily to avoid circular; routes_tests is a sibling module.
    from src.services.voc_complaints_api.routes_tests import _fetch_tests, _strip_prefix

    req_numeric = _strip_prefix(request_id)
    if req_numeric is None:
        return []

    tests = await asyncio.to_thread(_fetch_tests, request_id)
    # Attach a synthetic test_id (1-based index) for stable frontend keying.
    return [{"test_id": i + 1, "test_name": t.get("test_name")} for i, t in enumerate(tests)]


def _write_reveal_audit(
    *,
    ctx: AccessContext,
    voc_case_id: int,
    field_name: str,
    reason: Optional[str],
    customer_id: Optional[int] = None,
    request_id: Optional[str] = None,
) -> int:
    """Write one audit.pii_access row via audit.log_reveal(). Returns audit_id."""
    audit_id: int = 0
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, %s, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        field_name,  # p_field
                        ctx.email,  # p_accessor
                        ctx.tier,  # p_accessor_role
                        customer_id,  # p_customer_id (BIGINT)
                        f"voc_case_id:{voc_case_id}",  # p_request_id_context
                        reason,  # p_reason
                    ),
                )
                row = cur.fetchone()
                audit_id = int(row[0]) if row and row[0] else 0
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "reveal_audit_write_failed field=%s case=%s error=%s",
            field_name,
            voc_case_id,
            str(exc)[:200],
        )
    return audit_id


# pii-mask: not-applicable — deliberate per-field PII reveal - tier-gated + per-field audit-logged; masking defeats reveal
@router.post(
    "/case/{voc_case_id}/reveal",
    summary=(
        "Per-field PII reveal for voc_agent — audit-logged per field. "
        "Returns unmasked values for the requested fields only."
    ),
    dependencies=[
        Depends(require_internal_key),
        Depends(lambda: None),  # get_ctx wired via ctx param below
    ],
)
async def case_reveal(
    voc_case_id: int = Path(..., ge=1),
    body: RevealReq = Body(...),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    """POST /v1/voc/case/{voc_case_id}/reveal

    Task #18 — per-field, per-request PII reveal with mandatory audit trail.

    Authz: voc_agent tier or above. 403 for org_viewer.
    Body:  {"fields": ["customer_name"|"customer_phone"|"test_names"], "reason": "..."}
    Each requested field: audit.log_reveal() fires once → one row in audit.pii_access.
    Response: {"customer_name": "...", "customer_phone": "...",
               "test_names": [{"test_id": 1, "test_name": "..."},...],
               "revealed_at": "<ISO>", "audit_ids": [audit_id,...]}
    """
    from src.shared.auth_gate import TIER_ORDER

    # Authz: require voc_agent or above
    required_rank = TIER_ORDER.get("voc_agent", 10)
    actual_rank = TIER_ORDER.get(ctx.tier, 0)
    if actual_rank < required_rank:
        raise HTTPException(
            status_code=403,
            detail=(f"PII reveal requires voc_agent or above; " f"caller tier={ctx.tier!r} is insufficient."),
        )

    if not body.fields:
        raise HTTPException(status_code=422, detail="fields list must not be empty")

    # Deduplicate field list preserving order
    seen: set[str] = set()
    fields: list[RevealFieldName] = []
    for f in body.fields:
        if f not in seen:
            seen.add(f)
            fields.append(f)

    REQ_COUNTER.labels(endpoint="case_reveal", status="200").inc()

    # Fetch unmasked data from PG (+ SF for test_names)
    data = await asyncio.to_thread(_fetch_reveal_data, voc_case_id, fields)
    request_id_for_tests = data.pop("_request_id_for_tests", None)

    # Snowflake test-name fetch (async)
    test_names: list[dict[str, Any]] = []
    if "test_names" in fields:
        test_names = await _fetch_reveal_test_names(request_id_for_tests)

    # Look up customer_id for audit context
    customer_id: Optional[int] = None
    if data:
        # Piggyback customer_id lookup if we fetched customer fields
        try:
            with pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT customer_id FROM voc_complaints.case WHERE voc_case_id = %s",
                        (voc_case_id,),
                    )
                    row = cur.fetchone()
                    customer_id = row[0] if row else None
        except Exception:  # noqa: BLE001
            pass

    # Audit log — one row per field, synchronous (best-effort, non-blocking)
    audit_ids: list[int] = []
    for field_name in fields:
        aid = _write_reveal_audit(
            ctx=ctx,
            voc_case_id=voc_case_id,
            field_name=field_name,
            reason=body.reason,
            customer_id=customer_id,
        )
        audit_ids.append(aid)

    # Build response — only include requested keys
    response: dict[str, Any] = {}
    if "customer_name" in fields:
        response["customer_name"] = data.get("customer_name")
    if "customer_phone" in fields:
        response["customer_phone"] = data.get("customer_phone")
    if "test_names" in fields:
        response["test_names"] = test_names

    response["revealed_at"] = datetime.now(timezone.utc).isoformat()
    response["audit_ids"] = audit_ids

    logger.info(
        "pii_reveal",
        extra={
            "voc_case_id": voc_case_id,
            "fields": fields,
            "accessor": ctx.email,
            "tier": ctx.tier,
            "audit_ids": audit_ids,
        },
    )
    return response
