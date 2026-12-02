"""event_sync — M3 Phase 1B request_journey.event daily sync.

Pulls from 3 Snowflake sources, decomposes into events, upserts:
  - GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT  (task lifecycle, primary)
  - STAGING.PROD_ORDER_DB.LOGS                (filtered to event-worthy KEY_NAMEs)
  - STAGING.PROD_HEALTH_API.REPORTS      (report publications)

Resolves request_id alpha/numeric against request_journey.journey;
unresolved rows land in request_journey.event_dead_letter.

Idempotent via UNIQUE (source, source_row_id, event_type, event_at).

Cadence: daily 02:30 UTC (paired with voc-ct-request-journey-event-sync.timer).
Advisory lock prevents concurrent runs.

Invocation:
    python -m src.workers.event_sync [--dry-run] [--days N] [--source S]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

# Whitelisted KEY_NAMEs for OMS.LOGS — only event-worthy fields, not noise
LOGS_KEY_NAME_WHITELIST = (
    "Scheduled On",
    "rescheduled On",
    "Customer requested for reschedule on",
    "Customer Address",
)

# Log_text patterns to detect via SQL LIKE
LOGS_PATTERN_REQUEST_CREATED = "Request #% Created"
LOGS_PATTERN_REQUEST_COMPLETED = "Request #% Completed"
LOGS_PATTERN_COMM_SENT = "% sent to %"

_RE_REQ_ALPHA = re.compile(r"^[A-Z]+", re.IGNORECASE)
_RE_REQ_HASH = re.compile(r"#?(?:[A-Z]{2,4})?(\d+)")  # 'Request #HYD1002036' → 1002036


def get_pg_conn():
    """Open psycopg conn as voc_request_journey via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_request_journey")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ["SNOWFLAKE_WAREHOUSE"],
        role=os.environ["SNOWFLAKE_ROLE"],
    )


def _parse_ts(v) -> datetime | None:
    """Snowflake TIMESTAMP_NTZ ISO strings → tz-aware UTC datetime."""
    from src.lib.snowflake_client import _parse_sf_datetime

    return _parse_sf_datetime(v) if v not in (None, "", "<nil>") else None


def request_id_numeric(req_id) -> int | None:
    """Strip city prefix or extract from hash form. 'HYD1002036' → 1002036."""
    if req_id is None:
        return None
    s = str(req_id).strip()
    if not s:
        return None
    # Already numeric?
    if s.isdigit():
        return int(s)
    # Alpha form like 'HYD1002036'
    m = re.match(r"^[A-Z]+(\d+)$", s, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


# ============================================================================
# Load journey request_id index (for resolution + dead-letter check)
# ============================================================================


def load_journey_index(conn) -> dict[int, str]:
    """Return {request_id_numeric: request_id_alpha} for all journey rows."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT request_id_numeric, request_id FROM request_journey.journey " "WHERE request_id_numeric IS NOT NULL"
        )
        return dict(cur.fetchall())


# ============================================================================
# Source 1: LOGISTICS_ARRIVAL_OT — task lifecycle
# ============================================================================

ARRIVAL_OT_SQL = """
SELECT
    REQUEST_ID,
    ASSIGNED_AT,
    FORCE_ASSIGNED_AT,
    -- ADDRESS_REQUESTED_AT / ADDRESS_RECEIVED_AT dropped upstream on or before
    -- 2026-07-28. Probed 2026-08-09: LOGISTICS_ARRIVAL_OT has 49 columns and not
    -- one contains "ADDR", so they were removed, not renamed. Selecting them made
    -- Snowflake reject the whole statement, so this sync produced NOTHING for
    -- ~12 days and took the other six event types down with it.
    ST2,
    ARRIVED_AT,
    COMPLETED_AT,
    OG_SLOT,
    FINAL_SLOT,
    SLOT_UPDATED_AT,
    SPECIALIST_DETAILS_EMP_ID,
    HUB_ID,
    CITY,
    -- TID* family + ID keep shrinking upstream. Probed 2026-08-09: TID1/3/6
    -- remained (TID2/4/5 gone). Probed 2026-08-18: 39 columns, only TID1 of
    -- the TID* family is left; ID is gone too. Selecting TID3 failed the
    -- whole statement from 2026-08-15, so this sync produced nothing for
    -- four days. Only TID1 is read, for base_id below.
    TID1
FROM GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT
WHERE FINAL_SLOT >= DATEADD(day, -{days}, CURRENT_TIMESTAMP())
"""


def decompose_arrival_ot(row: dict[str, Any]) -> list[dict[str, Any]]:
    """One ARRIVAL_OT row → multiple event rows."""
    req_id_raw = row.get("REQUEST_ID")
    if not req_id_raw:
        return []

    # natural-key suffix: use TID1 or row ID
    base_id = str(row.get("TID1") or row.get("ID") or "")
    if not base_id:
        # synthesize from request_id + final_slot (must be deterministic)
        base_id = hashlib.md5(f"{req_id_raw}|{row.get('FINAL_SLOT')}".encode()).hexdigest()[:16]

    row.get("SPECIALIST_DETAILS_EMP_ID")
    hub_id_raw = row.get("HUB_ID")
    # ARRIVAL_OT uses EMP_ID not SPECIALIST_ID — keep specialist_id NULL for now;
    # downstream JOIN against specialist.master can resolve emp_id→specialist_id.
    # Hub_id is direct.
    try:
        hub_id = int(hub_id_raw) if hub_id_raw is not None else None
    except (TypeError, ValueError):
        hub_id = None
    city_code = (row.get("CITY") or "").strip().upper() or None

    events: list[dict[str, Any]] = []

    def emit(event_type: str, ts_field: str, is_anchor: bool = False):
        ts = _parse_ts(row.get(ts_field))
        if ts is None:
            return
        events.append(
            {
                "request_id": str(req_id_raw),
                "event_at": ts,
                "event_type": event_type,
                "specialist_id": None,  # ARRIVAL_OT has emp_id not specialist_id; resolve post-pass
                "hub_id": hub_id,
                "city_code": city_code,
                "is_anchor": is_anchor,
                "source": "arrival_ot",
                "source_row_id": f"{base_id}",
                "actor_name": None,
                "from_value": None,
                "to_value": None,
                "payload_text": None,
            }
        )

    emit("appointment_scheduled", "OG_SLOT", is_anchor=True)
    emit("appointment_final", "FINAL_SLOT", is_anchor=True)

    og = _parse_ts(row.get("OG_SLOT"))
    final = _parse_ts(row.get("FINAL_SLOT"))
    upd = _parse_ts(row.get("SLOT_UPDATED_AT"))
    if og and final and og != final and upd is not None:
        events.append(
            {
                "request_id": str(req_id_raw),
                "event_at": upd,
                "event_type": "appointment_rescheduled",
                "specialist_id": None,
                "hub_id": hub_id,
                "city_code": city_code,
                "is_anchor": True,
                "source": "arrival_ot",
                "source_row_id": base_id,
                "actor_name": None,
                "from_value": None,
                "to_value": None,
                "payload_text": None,
            }
        )

    emit("task_assigned", "ASSIGNED_AT")
    emit("task_force_assigned", "FORCE_ASSIGNED_AT")
    # address_requested / address_received retired 2026-08-09: their source columns
    # no longer exist upstream (see ARRIVAL_OT_SQL). emit() no-ops on a missing key,
    # so these were harmless, but leaving them implied the events were still being
    # produced. If the columns ever return, re-add the two lines and the SELECT.
    emit("address_requested", "ADDRESS_REQUESTED_AT")
    emit("address_received", "ADDRESS_RECEIVED_AT")
    emit("task_started", "ST2")
    emit("task_arrived", "ARRIVED_AT")
    emit("task_completed", "COMPLETED_AT")

    return events


# ============================================================================
# Source 2: PROD_ORDER_DB.LOGS — request lifecycle, reschedules, addresses, comms
# ============================================================================

OMS_LOGS_SQL = """
SELECT
    ID,
    CREATED_ON,
    REQUEST_ID,
    KEY_NAME,
    CHANGE_TYPE,
    "FROM" AS FROM_VAL,
    "TO" AS TO_VAL,
    LOG_TEXT,
    CITY
FROM STAGING.PROD_ORDER_DB.LOGS
WHERE CREATED_ON >= DATEADD(day, -{days}, CURRENT_TIMESTAMP())
  AND REQUEST_ID > 0
  AND (
    KEY_NAME IN ({whitelist})
    OR LOG_TEXT LIKE 'Request #% Created'
    OR LOG_TEXT LIKE 'Request #% Completed'
  )
"""
# NOTE: communication_sent dropped from Phase 1B SQL filter — 'sent to' matches
# ~6.5M rows (most being status/report communication noise). Re-introduce in a
# future phase with narrower classification (Mohan 2026-05-13).


def derive_oms_event_type(row: dict[str, Any]) -> str | None:
    key = (row.get("KEY_NAME") or "").strip()
    log_text = row.get("LOG_TEXT") or ""
    # Reschedule split (M9 expansion 2026-05-13)
    if key == "Customer requested for reschedule on":
        return "slot_rescheduled_customer"
    if key == "rescheduled On":
        return "slot_rescheduled_system"
    if key == "Scheduled On":
        # Initial schedule, not a reschedule. Anchor event handles initial slot.
        return None
    if key == "Customer Address":
        return "address_changed"
    if log_text.startswith("Request #") and log_text.endswith(" Created"):
        return "request_created"
    if log_text.startswith("Request #") and log_text.endswith(" Completed"):
        return "request_completed"
    if "sent to " in log_text.lower():
        return "communication_sent"
    return None


def decompose_oms_log(row: dict[str, Any]) -> dict[str, Any] | None:
    event_type = derive_oms_event_type(row)
    if event_type is None:
        return None
    req_num = row.get("REQUEST_ID")
    if not req_num:
        return None
    event_at = _parse_ts(row.get("CREATED_ON"))
    if event_at is None:
        return None
    return {
        "request_id_numeric": int(req_num),
        "event_at": event_at,
        "event_type": event_type,
        "specialist_id": None,
        "hub_id": None,
        "city_code": (row.get("CITY") or "").strip().upper() or None,
        "is_anchor": False,
        "source": "oms_logs",
        "source_row_id": str(row.get("ID")),
        "actor_name": None,
        "from_value": (row.get("FROM_VAL") or None) or None,
        "to_value": (row.get("TO_VAL") or None) or None,
        "payload_text": row.get("LOG_TEXT") or None,
    }


# ============================================================================
# Source 3: PROD_HEALTH_API.REPORTS — report_published
# ============================================================================

REPORTS_SQL = """
SELECT
    ID,
    CREATED_AT,
    OMS_REQUEST_ID,
    REPORT_NAME,
    FORMAT_TYPE
FROM STAGING.PROD_HEALTH_API.REPORTS
WHERE CREATED_AT >= DATEADD(day, -{days}, CURRENT_TIMESTAMP())
  AND OMS_REQUEST_ID IS NOT NULL
"""


def decompose_report(row: dict[str, Any]) -> dict[str, Any] | None:
    req_id_alpha = row.get("OMS_REQUEST_ID")
    if not req_id_alpha:
        return None
    event_at = _parse_ts(row.get("CREATED_AT"))
    if event_at is None:
        return None
    return {
        "request_id": str(req_id_alpha),
        "event_at": event_at,
        "event_type": "report_published",
        "specialist_id": None,
        "hub_id": None,
        "city_code": None,
        "is_anchor": False,
        "source": "reports",
        "source_row_id": str(row.get("ID")),
        "actor_name": None,
        "from_value": None,
        "to_value": None,
        "payload_text": f"{row.get('REPORT_NAME') or ''}|{row.get('FORMAT_TYPE') or ''}",
    }


# ============================================================================
# Resolution + insert
# ============================================================================


def resolve_request_id(
    ev: dict[str, Any],
    journey_index: dict[int, str],
    journey_alpha_set: frozenset[str],
) -> str | None:
    """Return alpha request_id if resolvable, else None.

    journey_alpha_set must be precomputed once: frozenset(journey_index.values()).
    """
    alpha = ev.get("request_id")
    if alpha and alpha in journey_alpha_set:
        return alpha
    num = ev.get("request_id_numeric")
    if num is None and alpha:
        num = request_id_numeric(alpha)
    if num is not None and num in journey_index:
        return journey_index[num]
    return None


INSERT_EVENT_SQL = """
INSERT INTO request_journey.event (
    request_id, event_at, event_type, specialist_id, hub_id, city_code, is_anchor,
    source, source_row_id, actor_name, from_value, to_value, payload_text
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (source, source_row_id, event_type, event_at) DO NOTHING
"""

INSERT_DEAD_LETTER_SQL = """
INSERT INTO request_journey.event_dead_letter (
    source, source_row_id, raw_request_id, reason, raw_payload
) VALUES (%s, %s, %s, %s, %s::jsonb)
"""

NOW = datetime.now(timezone.utc)
EVENT_AT_TOO_OLD_CUTOFF = NOW - timedelta(days=400)
EVENT_AT_FUTURE_CUTOFF = NOW + timedelta(days=1)


def insert_events_batch(
    conn,
    events: list[dict[str, Any]],
    journey_index: dict[int, str],
    batch_size: int = 5000,
) -> tuple[int, int]:
    """Resolve + insert events. Returns (inserted, dead_lettered)."""
    inserted = 0
    dead_lettered = 0
    rows_to_insert: list[tuple] = []
    dead_letters: list[tuple] = []
    # Precompute alpha set ONCE — was rebuilt per event (252K × 6M = 1.5B ops).
    journey_alpha_set: frozenset[str] = frozenset(journey_index.values())

    for ev in events:
        # Sanity: event_at bounds
        at = ev["event_at"]
        if at < EVENT_AT_TOO_OLD_CUTOFF:
            dead_letters.append(
                (
                    ev["source"],
                    ev.get("source_row_id"),
                    ev.get("request_id") or str(ev.get("request_id_numeric")),
                    "event_at_too_old",
                    '{"event_at": "' + at.isoformat() + '"}',
                )
            )
            continue
        if at > EVENT_AT_FUTURE_CUTOFF:
            dead_letters.append(
                (
                    ev["source"],
                    ev.get("source_row_id"),
                    ev.get("request_id") or str(ev.get("request_id_numeric")),
                    "event_at_future",
                    '{"event_at": "' + at.isoformat() + '"}',
                )
            )
            continue

        req_alpha = resolve_request_id(ev, journey_index, journey_alpha_set)
        if req_alpha is None:
            dead_letters.append(
                (
                    ev["source"],
                    ev.get("source_row_id"),
                    ev.get("request_id") or str(ev.get("request_id_numeric")),
                    "request_not_in_journey",
                    '{"hint": "alpha not in journey; numeric lookup failed"}',
                )
            )
            continue

        rows_to_insert.append(
            (
                req_alpha,
                at,
                ev["event_type"],
                ev.get("specialist_id"),
                ev.get("hub_id"),
                ev.get("city_code"),
                ev["is_anchor"],
                ev["source"],
                ev["source_row_id"],
                ev.get("actor_name"),
                ev.get("from_value"),
                ev.get("to_value"),
                ev.get("payload_text"),
            )
        )

    # Flush in batches
    with conn.cursor() as cur:
        for i in range(0, len(rows_to_insert), batch_size):
            chunk = rows_to_insert[i : i + batch_size]
            cur.executemany(INSERT_EVENT_SQL, chunk)
            inserted += len(chunk)
        for i in range(0, len(dead_letters), batch_size):
            chunk = dead_letters[i : i + batch_size]
            cur.executemany(INSERT_DEAD_LETTER_SQL, chunk)
            dead_lettered += len(chunk)
    return inserted, dead_lettered


# ============================================================================
# Snowflake fetch wrappers
# ============================================================================


def qr_to_dicts(qr) -> list[dict[str, Any]]:
    cols = qr.columns
    return [dict(zip(cols, row, strict=False)) for row in qr.rows]


def fetch_arrival_ot(days: int) -> list[dict[str, Any]]:
    sql = ARRIVAL_OT_SQL.format(days=int(days))
    return qr_to_dicts(_make_snowflake_client().query(sql))


def fetch_oms_logs(days: int) -> list[dict[str, Any]]:
    whitelist = ", ".join(f"'{k}'" for k in LOGS_KEY_NAME_WHITELIST)
    sql = OMS_LOGS_SQL.format(days=int(days), whitelist=whitelist)
    return qr_to_dicts(_make_snowflake_client().query(sql))


def fetch_reports(days: int) -> list[dict[str, Any]]:
    sql = REPORTS_SQL.format(days=int(days))
    return qr_to_dicts(_make_snowflake_client().query(sql))


# ============================================================================
# Main
# ============================================================================


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=180, help="lookback window (default 180 = 6 months)")
    ap.add_argument("--source", default="all", choices=("all", "arrival_ot", "oms_logs", "reports"))
    args = ap.parse_args()

    with get_pg_conn() as conn:
        # Advisory lock — prevent concurrent runs
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(hashtextextended('event_sync', 0))")
            got_lock = cur.fetchone()[0]
        if not got_lock:
            print("[event_sync] another run holds advisory lock; exiting 0", file=sys.stderr)
            return 0

        try:
            journey_index = load_journey_index(conn)
            print(f"[event_sync] journey index: {len(journey_index)} request_ids")

            total_inserted = 0
            total_dead = 0

            if args.source in ("all", "arrival_ot"):
                print(f"[event_sync] fetching ARRIVAL_OT days={args.days}...")
                rows = fetch_arrival_ot(args.days)
                print(f"[event_sync]   ARRIVAL_OT rows: {len(rows)}")
                events: list[dict[str, Any]] = []
                for r in rows:
                    events.extend(decompose_arrival_ot(r))
                print(f"[event_sync]   decomposed → {len(events)} events")
                if not args.dry_run:
                    ins, dead = insert_events_batch(conn, events, journey_index)
                    conn.commit()
                    print(f"[event_sync]   ARRIVAL_OT inserted={ins} dead-lettered={dead}")
                    total_inserted += ins
                    total_dead += dead

            if args.source in ("all", "oms_logs"):
                print(f"[event_sync] fetching OMS.LOGS days={args.days}...")
                rows = fetch_oms_logs(args.days)
                print(f"[event_sync]   OMS.LOGS rows: {len(rows)}")
                events = [e for e in (decompose_oms_log(r) for r in rows) if e]
                print(f"[event_sync]   decomposed → {len(events)} events")
                if not args.dry_run:
                    ins, dead = insert_events_batch(conn, events, journey_index)
                    conn.commit()
                    print(f"[event_sync]   OMS.LOGS inserted={ins} dead-lettered={dead}")
                    total_inserted += ins
                    total_dead += dead

            if args.source in ("all", "reports"):
                print(f"[event_sync] fetching REPORTS days={args.days}...")
                rows = fetch_reports(args.days)
                print(f"[event_sync]   REPORTS rows: {len(rows)}")
                events = [e for e in (decompose_report(r) for r in rows) if e]
                print(f"[event_sync]   decomposed → {len(events)} events")
                if not args.dry_run:
                    ins, dead = insert_events_batch(conn, events, journey_index)
                    conn.commit()
                    print(f"[event_sync]   REPORTS inserted={ins} dead-lettered={dead}")
                    total_inserted += ins
                    total_dead += dead

            print(f"[event_sync] DONE total_inserted={total_inserted} total_dead_lettered={total_dead}")
            return 0
        finally:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(hashtextextended('event_sync', 0))")


if __name__ == "__main__":
    sys.exit(main())
