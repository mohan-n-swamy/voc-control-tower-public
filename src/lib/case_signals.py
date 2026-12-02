"""src/lib/case_signals.py — canonical milestone derivation lib.

Shared between:
  - tools/build_sf_journey_sample_v3.py  (exemplar fixture builder)
  - src/workers/case_signals_sync.py     (backfill + hourly poll worker)

Source map locked in docs/plans/case-failure-signals.md.
Pillar: truth (no fabricated timestamps).
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

RX_UCID = re.compile(r"number#(\d+) initiated\. CallAgent UCID:\s*(\d+)")
RX_PAYMENT_RECV = re.compile(r"Payment against link.*received from customer", re.IGNORECASE)
RX_REPORT_DELIVERED = re.compile(
    r"report.*has been delivered|report.*delivered to|Final report.*delivered",
    re.IGNORECASE,
)


# ----- timestamp parsers (all return ISO-with-offset IST string or None) -----


def epoch_to_ist(e: object) -> str | None:
    if e in (None, "", 0):
        return None
    try:
        s = float(str(e).split(".")[0])
        return datetime.fromtimestamp(s, tz=IST).strftime("%Y-%m-%dT%H:%M:%S+05:30")
    except (ValueError, OSError):
        return None


def iso_z_to_ist(s: object) -> str | None:
    if s in (None, "", 0):
        return None
    raw = str(s).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+\.?\d*", raw):
        return epoch_to_ist(raw)
    try:
        if raw.endswith("Z"):
            raw = raw.replace("Z", "+00:00")
        d = datetime.fromisoformat(raw)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S+05:30")
    except (ValueError, TypeError):
        return None


def utc_str_to_ist(s: object) -> str | None:
    if s in (None, "", 0):
        return None
    raw = str(s).strip()
    if not raw:
        return None
    try:
        d = datetime.fromisoformat(raw.replace("T", " "))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S+05:30")
    except (ValueError, TypeError):
        return None


def slot_str_to_ist(s: object) -> str | None:
    """scorecard.SLOT_TIME is IST wall-clock NTZ — just normalise."""
    if s in (None, "", 0):
        return None
    raw = str(s).strip()
    if not raw:
        return None
    try:
        d = datetime.fromisoformat(raw.replace("T", " "))
        if d.tzinfo is None:
            d = d.replace(tzinfo=IST)
        return d.strftime("%Y-%m-%dT%H:%M:%S+05:30")
    except (ValueError, TypeError):
        return None


def delta_min(actual_ist: str | None, sched_ist: str | None) -> int | None:
    if not actual_ist or not sched_ist:
        return None
    try:
        a = datetime.fromisoformat(actual_ist)
        s = datetime.fromisoformat(sched_ist)
        return int((a - s).total_seconds() // 60)
    except (ValueError, TypeError):
        return None


# ----- canonical order picker (BLR1000103 fix, 2026-05-19) -----
#
# A request_id can have MULTIPLE OMS.ORDERS rows when the customer rebooks.
# Picking ord_rows[0].sample_collected (arbitrary order) while reading
# min(sample_received) across all rows mixes orders → impossible timeline.
# BLR1000103 was the exemplar (Feb 2025 visit COMPLETED through lab + report
# while Aug 2025 rebooking had a stale TASK_COMPLETION → sample bogusly stamped
# Aug 29). Doctrine: take when joined (same as scorecard picker @ derive_batch
# lines 110-117) — one canonical order per request, derive ALL milestones from
# it.


def pick_canonical_order(ord_rows: list[dict]) -> dict | None:
    """Return the order_row that best represents this request's real visit.

    Priority (first non-empty bucket wins):
      1. Orders with sample_received non-null (lab actually got a sample).
         Tie-break: latest sample_received (multi-prick → last leg).
      2. Orders with ord_completed non-null. Tie-break: latest ord_completed.
      3. Orders with sample_collected non-null. Tie-break: earliest
         sample_collected (earliest real attempt).
      4. None — caller falls back to scheduler/scorecard.

    Returns the dict reference (not a copy) so callers can stamp meta.canonical_order_id.
    """
    if not ord_rows:
        return None
    with_received = [o for o in ord_rows if o.get("sample_received")]
    if with_received:
        return max(with_received, key=lambda o: o["sample_received"])
    with_completed = [o for o in ord_rows if o.get("ord_completed")]
    if with_completed:
        return max(with_completed, key=lambda o: o["ord_completed"])
    with_collected = [o for o in ord_rows if o.get("sample_collected")]
    if with_collected:
        return min(with_collected, key=lambda o: o["sample_collected"])
    return None


# ----- monotonic-timeline checker -----
#
# Real-world ordering invariant:
#   actual_arrival ≤ actual_sample ≤ actual_lab_received ≤ actual_first_report
#                                                       ≤ actual_final_report
# Missing milestones (None) are skipped — they don't break the check.

_MONOTONIC_PAIRS: tuple[tuple[str, str], ...] = (
    ("actual_arrival", "actual_sample"),
    ("actual_sample", "actual_lab_received"),
    ("actual_lab_received", "actual_first_report"),
    ("actual_first_report", "actual_final_report"),
)


def check_monotonic(row: dict) -> str | None:
    """Return name of first non-monotonic gap (e.g. 'arrival>sample'), or None."""
    for prev_k, next_k in _MONOTONIC_PAIRS:
        prev = row.get(prev_k)
        nxt = row.get(next_k)
        if prev and nxt and str(prev) > str(nxt):  # ISO-8601 IST → lexical compare is OK
            return f"{prev_k.replace('actual_', '')}>{next_k.replace('actual_', '')}"
    return None


# ----- SF queries — each builds + returns query string for caller to .query() -----


def sql_scorecard(alpha_in_clause: str) -> str:
    # SF SPECIALIST_SCORECARD has MULTIPLE rows per request_id when there were
    # multiple visit attempts (multi-prick split into two collections, NPS
    # resubmits, AND inconsistent tz storage across rows — some IST NTZ, some
    # UTC NTZ).
    #
    # 2026-05-18 MUM1000104 bug: picking one row by CREATED_ON DESC produced
    # a 5.5h "EARLY" Δ — exactly the IST offset of the wrong-tz variant.
    # Mohan's fix: "take when joined" — pick the row whose ARRIVED_TIME most
    # closely matches SCHEDULER TASK_ASSIGNEE_ARRIVAL (the canonical actual
    # arrival event). That row's SLOT_TIME is the tz-consistent slot.
    #
    # Strategy: return ALL rows; the Python merge step picks the row whose
    # ARRIVED_TIME is closest to TASK_ASSIGNEE_ARRIVAL (within ±6h tolerance).
    return f"""
      SELECT REQUEST_ID,
             TO_VARCHAR(SLOT_TIME, 'YYYY-MM-DD HH24:MI:SS') AS SLOT_IST,
             TO_VARCHAR(CREATED_ON, 'YYYY-MM-DD HH24:MI:SS') AS CREATED_IST,
             TO_VARCHAR(ARRIVED_TIME, 'YYYY-MM-DD HH24:MI:SS') AS ARRIVED_SC_IST,
             CITY_CODE,
             SPECIALIST_NPS, SPECIALIST_FEEDBACK_COMMENTS, SPECIALIST_APPEARANCE,
             SPECIALIST_NEEDLE_PRICK_EXPERIENCE, SPECIALIST_SINGLE_NEEDLE_PRICK,
             SPECIALIST_NAME, SPECIALIST_ID
      FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
      WHERE REQUEST_ID IN ({alpha_in_clause})
    """


def sql_scheduler(alpha_in_clause: str) -> str:
    return f"""
      SELECT REQUEST_ID, EVENT_TYPE,
             TO_VARCHAR(CONVERT_TIMEZONE('UTC','Asia/Kolkata', EVENT_TIMESTAMP),
                        'YYYY-MM-DD"T"HH24:MI:SS') AS TS_IST
      FROM STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED
      WHERE REQUEST_ID IN ({alpha_in_clause})
        AND EVENT_TYPE IN ('TASK_PLANNING','TASK_ASSIGNMENT','TASK_ASSIGNEE_ARRIVAL',
                           'TASK_COMPLETION')
      ORDER BY REQUEST_ID, EVENT_TIMESTAMP
    """


def sql_orders(num_in_clause: str) -> str:
    return f"""
      SELECT REQUEST_ID, ID, ALNUM_ORDER_ID,
             SAMPLE_COLLECTED_ON, SAMPLE_RECEIVED_ON, COMPLETED_ON, CREATED_ON
      FROM STAGING.PROD_ORDER_DB.ORDERS WHERE REQUEST_ID IN ({num_in_clause})
    """


def sql_tests(num_in_clause: str) -> str:
    return f"""
      SELECT REQUEST_ID, ID, STATUS, LAB_ID,
             REPORT_TAT, REPORT_RELEASED_AT, LAB_ETA, LAB_TAT
      FROM STAGING.PROD_ORDER_DB.TESTS WHERE REQUEST_ID IN ({num_in_clause})
    """


def sql_logs(num_in_clause: str) -> str:
    return f"""
      SELECT REQUEST_ID, CREATED_ON, KEY_NAME, LOG_TEXT
      FROM STAGING.PROD_ORDER_DB.LOGS WHERE REQUEST_ID IN ({num_in_clause})
        AND (LOG_TEXT ILIKE '%Payment against link%received from customer%'
             OR LOG_TEXT ILIKE 'Call to customer%CallAgent UCID%'
             OR LOG_TEXT ILIKE 'Request #%Created%'
             OR LOG_TEXT ILIKE '%has been delivered%'
             OR KEY_NAME IN ('rescheduled On','Customer requested for reschedule on','Scheduled On'))
      ORDER BY REQUEST_ID, CREATED_ON
    """


# ----- row ingestion — turns raw SF rows into per-request dict slices -----


def ingest_scorecard_row(r: list) -> dict[str, Any]:
    return {
        "sched_slot": slot_str_to_ist(r[1]),
        "booked_sc": slot_str_to_ist(r[2]),
        "arrived_sc": slot_str_to_ist(r[3]),
        "city": r[4],
        "nps": r[5],
        "feedback_comment": r[6],
        "grooming": r[7],
        "prick_experience": r[8],
        "single_needle_prick": r[9],
        "specialist_name": r[10],
        "specialist_id": r[11],
    }


def ingest_scheduler_row(r: list) -> tuple[str, str, str | None]:
    """Returns (request_id, event_type, ts_ist_or_None)."""
    return (str(r[0]), str(r[1]), slot_str_to_ist(r[2]))


def ingest_order_row(r: list) -> tuple[int | None, dict]:
    nrid = int(r[0]) if str(r[0]).isdigit() else None
    return nrid, {
        "order_id": r[1],
        "alnum": r[2],
        "sample_collected": utc_str_to_ist(r[3]),
        "sample_received": utc_str_to_ist(r[4]),
        "ord_completed": epoch_to_ist(r[5]),
        "ord_created": utc_str_to_ist(r[6]),
    }


def ingest_test_row(r: list) -> tuple[int | None, dict]:
    nrid = int(r[0]) if str(r[0]).isdigit() else None
    return nrid, {
        "test_id": r[1],
        "status": str(r[2]) if r[2] is not None else None,
        "lab_id": r[3],
        "tat": iso_z_to_ist(r[4]),
        "released": iso_z_to_ist(r[5]),
        "eta": iso_z_to_ist(r[6]),
        "lab_tat_hr": r[7],
    }


def ingest_log_row(r: list, dest: dict[int, dict]) -> None:
    nrid = int(r[0]) if str(r[0]).isdigit() else None
    if nrid is None or nrid not in dest:
        return
    ts = epoch_to_ist(r[1])
    key = r[2] or ""
    txt = r[3] or ""
    if RX_PAYMENT_RECV.search(txt):
        dest[nrid]["payments"].append({"at": ts, "snippet": txt[:120]})
    m = RX_UCID.search(txt)
    if m:
        dest[nrid]["ucids"].append(
            {
                "at": ts,
                "caller": m.group(1),
                "ucid": m.group(2),
            }
        )
    if "Request #" in txt and "Created" in txt:
        dest[nrid]["booking_log"].append({"at": ts})
    if RX_REPORT_DELIVERED.search(txt):
        dest[nrid]["report_delivered"].append({"at": ts, "snippet": txt[:120]})
    if key == "Customer requested for reschedule on":
        dest[nrid]["reschedules_customer"].append({"at": ts, "key": key})
    elif key in ("Scheduled On", "rescheduled On"):
        dest[nrid]["reschedules_internal"].append({"at": ts, "key": key})


def new_log_bucket() -> dict:
    return {
        "payments": [],
        "ucids": [],
        "reschedules_internal": [],
        "reschedules_customer": [],
        "booking_log": [],
        "report_delivered": [],
    }


# ----- merge — combines per-request slices into the final fixture row -----


def merge_one(
    alpha_id: str,
    num_rid: int,
    scorecard: dict,
    sched_ev: dict[str, str],
    ord_rows: list[dict],
    test_rows: list[dict],
    log_bucket: dict,
) -> dict[str, Any]:
    """Build one voc.case_signals row payload (dict). Caller maps to SQL UPSERT."""
    ord_rows = sorted(ord_rows, key=lambda o: o.get("order_id") or 0)

    # Sched
    slot = scorecard.get("sched_slot")
    tat_vals = [t["tat"] for t in test_rows if t["tat"]]
    sched_first_report = min(tat_vals) if tat_vals else None
    sched_final_report = max(tat_vals) if tat_vals else None

    # Actual
    booking_log = log_bucket.get("booking_log") or []
    actual_booked = (
        (booking_log[0].get("at") if booking_log else None)
        or (ord_rows[0].get("ord_created") if ord_rows else None)
        or scorecard.get("booked_sc")
    )
    payments = log_bucket.get("payments") or []
    actual_payment = payments[0].get("at") if payments else None

    # Canonical-order pick — single source for sample/lab/report milestones
    # so different orders never "win" different milestones (BLR1000103 fix,
    # 2026-05-19). Scheduler arrival is then sanity-bounded against the
    # canonical lab-received to drop future-dated rebookings.
    canonical = pick_canonical_order(ord_rows)
    actual_sample = (canonical.get("sample_collected") if canonical else None) or sched_ev.get("TASK_COMPLETION")
    actual_lab_recv = canonical.get("sample_received") if canonical else None

    # Intra-row sanity: a single OMS.ORDERS row can have sample_collected
    # overwritten by a later rebooking event while sample_received keeps
    # the original (verified 2026-05-19 on BLR1000103: collected 29Aug25,
    # received 28Feb25 on the same row). If collected > received, the
    # collected timestamp is corrupt — drop it (Truth pillar: don't
    # fabricate, per feedback_no_fabricated_timestamps). Try TASK_COMPLETION
    # as a secondary signal; if that's also corrupt, leave None.
    if actual_sample and actual_lab_recv and str(actual_sample) > str(actual_lab_recv):
        fallback = sched_ev.get("TASK_COMPLETION")
        if fallback and str(fallback) <= str(actual_lab_recv):
            actual_sample = fallback
        else:
            actual_sample = None

    sched_arrival = sched_ev.get("TASK_ASSIGNEE_ARRIVAL")
    # A real arrival cannot happen AFTER the sample reached the lab. If
    # scheduler's TASK_ASSIGNEE_ARRIVAL is from a future rebooking, drop it
    # and fall back to scorecard.arrived_sc (which the scorecard picker
    # already aligned to the canonical visit).
    if sched_arrival and actual_lab_recv and str(sched_arrival) > str(actual_lab_recv):
        sched_arrival = None
    scorecard_arrival = scorecard.get("arrived_sc")
    if scorecard_arrival and actual_lab_recv and str(scorecard_arrival) > str(actual_lab_recv):
        scorecard_arrival = None
    actual_arrival = sched_arrival or scorecard_arrival
    # Primary source: OMS.TESTS.REPORT_RELEASED_AT (sparse in 2026 data — often NULL even on status=6).
    # Fallback: OMS.LOGS "Final report for the order id #X has been delivered" narrative.
    rel_vals = [t["released"] for t in test_rows if t["released"] and t["status"] == "6"]
    delivered_log = log_bucket.get("report_delivered") or []
    log_ts = [e["at"] for e in delivered_log if e.get("at")]
    all_ts = rel_vals + log_ts
    actual_first_report = min(all_ts) if all_ts else None
    actual_final_report = max(all_ts) if all_ts else None
    lab_ids = sorted({str(t["lab_id"]) for t in test_rows if t["lab_id"]})

    row = {
        "request_id": alpha_id,
        "request_id_numeric": num_rid,
        "city": scorecard.get("city"),
        "specialist_id": scorecard.get("specialist_id"),
        "specialist_name": scorecard.get("specialist_name"),
        "nps": scorecard.get("nps"),
        "sched_slot": slot,
        "sched_first_report": sched_first_report,
        "sched_final_report": sched_final_report,
        "actual_booked": actual_booked,
        "actual_payment_captured": actual_payment,
        "actual_arrival": actual_arrival,
        "actual_sample": actual_sample,
        "actual_lab_received": actual_lab_recv,
        "actual_first_report": actual_first_report,
        "actual_final_report": actual_final_report,
        "delta_arrival_min": delta_min(actual_arrival, slot),
        "delta_sample_min": delta_min(actual_sample, slot),
        "delta_first_report_min": delta_min(actual_first_report, sched_first_report),
        "delta_final_report_min": delta_min(actual_final_report, sched_final_report),
        "reschedules_internal": len(log_bucket.get("reschedules_internal") or []),
        "reschedules_customer": len(log_bucket.get("reschedules_customer") or []),
        "ucid_count": len(log_bucket.get("ucids") or []),
        "payment_captured": bool(payments),
        "orders_count": len(ord_rows),
        "tests_count": len(test_rows),
        "tests_status_6_count": sum(1 for t in test_rows if t["status"] == "6"),
        "lab_ids": lab_ids or None,
        "ucids": log_bucket.get("ucids") or [],
        "reschedule_events_internal": log_bucket.get("reschedules_internal") or [],
        "reschedule_events_customer": log_bucket.get("reschedules_customer") or [],
        "meta": {
            "feedback_comment": scorecard.get("feedback_comment"),
            "grooming": scorecard.get("grooming"),
            "prick_experience": scorecard.get("prick_experience"),
            "single_needle_prick": scorecard.get("single_needle_prick"),
            "canonical_order_id": canonical.get("order_id") if canonical else None,
        },
    }
    violation = check_monotonic(row)
    if violation:
        row["meta"]["monotonic_violation"] = violation
    return row


# ----- full batch derivation — orchestrates the 5 SF queries + merge -----


def derive_batch(sf_client, alpha_ids: list[str]) -> dict[str, dict]:
    """Pull all 5 SF queries for a batch + return {alpha_id: signal_row_dict}.

    sf_client: object with .query(sql) → object with .rows attribute (list of lists).
    alpha_ids: list of REQUEST_IDs in alpha form (e.g. ['BLR1009915', ...]).
    """
    if not alpha_ids:
        return {}

    num_map: dict[str, int] = {}
    for a in alpha_ids:
        num_str = re.sub(r"^[A-Za-z]+", "", a)
        if num_str.isdigit():
            num_map[a] = int(num_str)
    if not num_map:
        return {}

    alpha_clause = ",".join(f"'{a}'" for a in num_map.keys())
    num_clause = ",".join(str(n) for n in num_map.values())

    # 1. scorecard — pull all rows; pick the one that JOINS to scheduler
    #    actual arrival (Mohan 2026-05-18). Strategy: build sched_ev first
    #    so we know each request's actual_arrival, THEN pick the scorecard
    #    row with the closest ARRIVED_TIME match.
    q1 = sf_client.query(sql_scorecard(alpha_clause))
    scorecard_all: dict[str, list[dict]] = defaultdict(list)
    for r in q1.rows:
        scorecard_all[str(r[0])].append(ingest_scorecard_row(r))

    # 2. scheduler
    q2 = sf_client.query(sql_scheduler(alpha_clause))
    sched_ev: dict[str, dict[str, str]] = defaultdict(dict)
    for r in q2.rows:
        rid, et, ts = ingest_scheduler_row(r)
        if et not in sched_ev[rid]:
            sched_ev[rid][et] = ts

    # Pick the scorecard row whose ARRIVED_TIME is closest to
    # SCHEDULER TASK_ASSIGNEE_ARRIVAL — the "joined" row. Falls back to the
    # most-recent CREATED_ON when no scheduler arrival is available.
    def _parse_ist_str(s: str | None) -> datetime | None:
        if not s:
            return None
        try:
            d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=IST)
            return d.astimezone(IST)
        except (ValueError, TypeError):
            return None

    scorecard: dict[str, dict] = {}
    for rid, rows in scorecard_all.items():
        if not rows:
            continue
        if len(rows) == 1:
            scorecard[rid] = rows[0]
            continue
        sched_arr_str = sched_ev.get(rid, {}).get("TASK_ASSIGNEE_ARRIVAL")
        sched_arr = _parse_ist_str(sched_arr_str)
        best, best_delta = None, None
        for row in rows:
            row_arr = _parse_ist_str(row.get("arrived_sc"))
            if sched_arr and row_arr:
                delta = abs((row_arr - sched_arr).total_seconds())
                if best_delta is None or delta < best_delta:
                    best_delta, best = delta, row
        if best is None:
            # No scheduler arrival to anchor against → fall back to the row
            # whose SLOT_TIME→ARRIVED delta is most plausible (smallest |slot-arr|).
            for row in rows:
                slot = _parse_ist_str(row.get("sched_slot"))
                arr = _parse_ist_str(row.get("arrived_sc"))
                if slot and arr:
                    delta = abs((arr - slot).total_seconds())
                    if best_delta is None or delta < best_delta:
                        best_delta, best = delta, row
        scorecard[rid] = best or rows[0]

    # 3. orders
    q3 = sf_client.query(sql_orders(num_clause))
    orders: dict[int, list[dict]] = defaultdict(list)
    for r in q3.rows:
        nrid, payload = ingest_order_row(r)
        if nrid is not None:
            orders[nrid].append(payload)

    # 4. tests
    q4 = sf_client.query(sql_tests(num_clause))
    tests: dict[int, list[dict]] = defaultdict(list)
    for r in q4.rows:
        nrid, payload = ingest_test_row(r)
        if nrid is not None:
            tests[nrid].append(payload)

    # 5. logs
    q5 = sf_client.query(sql_logs(num_clause))
    log_events: dict[int, dict] = {n: new_log_bucket() for n in num_map.values()}
    for r in q5.rows:
        ingest_log_row(r, log_events)

    # 6. merge
    out: dict[str, dict] = {}
    for alpha_id, num_rid in num_map.items():
        out[alpha_id] = merge_one(
            alpha_id,
            num_rid,
            scorecard.get(alpha_id, {}),
            sched_ev.get(alpha_id, {}),
            orders.get(num_rid, []),
            tests.get(num_rid, []),
            log_events.get(num_rid, new_log_bucket()),
        )
    return out
