"""request_journey_sync — M3 Phase 1A journey state snapshot sync.

Pulls from Snowflake GOLD.LOGISTICS.SPECIALIST_SCORECARD (filtered to active
completed/in-flight: TASK_STATUS=3 AND DELETED_AT IS NULL) and UPSERTs
into request_journey.journey.

Phase 1A scope: state snapshot ONLY. Event log + reschedule_count detail
from full OMS LOGS / SCHEDULER_EVENTS comes in Phase 1B (next session).

Cadence: hourly (paired with voc-ct-request-journey-sync.timer).

Invocation:
    python -m src.workers.request_journey_sync [--dry-run] [--limit N]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from typing import Any


def get_pg_conn():
    """Open psycopg conn as voc_request_journey via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_request_journey")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "")
    role = os.environ.get("SNOWFLAKE_ROLE", "")
    missing = [
        k
        for k, v in [
            ("SNOWFLAKE_ACCOUNT", account),
            ("SNOWFLAKE_PAT", pat),
            ("SNOWFLAKE_WAREHOUSE", warehouse),
            ("SNOWFLAKE_ROLE", role),
        ]
        if not v
    ]
    if missing:
        raise RuntimeError(f"missing snowflake env vars: {missing}")
    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _qr_to_dicts(qr) -> list[dict[str, Any]]:
    """Convert QueryResult to dicts; parse known datetime columns Snowflake-style.

    Per mig 041 (B-tz fix): Snowflake SPECIALIST_SCORECARD.ARRIVED_TIME is stored
    as TIMESTAMP_NTZ but contains IST wall-clock values, NOT UTC. SCHEDULED_AT
    + CREATED_AT + DELETED_AT in the same table ARE real UTC. Apply -5h30m
    correction to arrived_at to align with the other timestamps.
    """
    from datetime import timedelta  # noqa: PLC0415

    from src.lib.snowflake_client import _parse_sf_datetime  # noqa: PLC0415

    cols = [c.lower() for c in qr.columns]
    utc_cols = {"slot_at", "sf_created_at", "sf_deleted_at"}
    ist_to_utc_cols = {"arrived_at"}  # mig 041 B-tz workaround
    ist_offset = timedelta(hours=5, minutes=30)

    out: list[dict[str, Any]] = []
    for row in qr.rows:
        d = dict(zip(cols, row, strict=False))
        for k in utc_cols:
            if k in d:
                d[k] = _parse_sf_datetime(d[k])
        for k in ist_to_utc_cols:
            if k in d:
                parsed = _parse_sf_datetime(d[k])
                d[k] = (parsed - ist_offset) if parsed is not None else None
        # task_status + collection_type sometimes come as strings; normalize to int
        for k in ("task_status", "collection_type"):
            v = d.get(k)
            if isinstance(v, str) and v.isdigit():
                d[k] = int(v)
        out.append(d)
    return out


_RE_NUM_FROM_ALPHA = re.compile(r"^[A-Z]+", re.IGNORECASE)


def request_id_numeric(req_id: str) -> int | None:
    """Strip city prefix from request_id (HYD1002036 → 1002036)."""
    if not req_id:
        return None
    try:
        return int(_RE_NUM_FROM_ALPHA.sub("", req_id))
    except ValueError:
        return None


def _minutes_diff(end, start) -> int | None:
    if end is None or start is None:
        return None
    delta = end - start
    return int(delta.total_seconds() // 60)


def fetch_scorecard_from_snowflake(limit: int | None = None, days: int = 90) -> list[dict[str, Any]]:
    """Pull Phase 1A scorecard fields, windowed to last N days. NO PII."""
    # SPECIALIST_SCORECARD has no HUB_ID or CITY_CODE directly; resolve later by
    # joining specialist.master in a post-pass UPDATE (Phase 1A scope keeps it simple).
    # Window: last `days` (default 90) of CREATED_AT to keep initial backfill tractable;
    # full historical backfill is a Phase 1B follow-up.
    sql = f"""
        SELECT
            REQUEST_ID                                      AS REQUEST_ID,
            SPECIALIST_ID                                       AS SPECIALIST_ID,
            SCHEDULED_AT                                    AS SLOT_AT,
            ARRIVED_TIME                                    AS ARRIVED_AT,
            CREATED_AT                                      AS SF_CREATED_AT,
            DELETED_AT                                      AS SF_DELETED_AT,
            COLLECTION_TYPE                                 AS COLLECTION_TYPE,
            TASK_STATUS                                     AS TASK_STATUS
        FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
        WHERE TASK_STATUS = 3
          AND DELETED_AT IS NULL
          AND CREATED_AT >= DATEADD(day, -{int(days)}, CURRENT_TIMESTAMP())
        ORDER BY CREATED_AT DESC
    """
    if limit:
        sql += f"\nLIMIT {int(limit)}"
    return _qr_to_dicts(_make_snowflake_client().query(sql))


def derive_service_type(collection_type) -> str:
    # 1=at_home, 2=occ per HLD
    if collection_type == 1:
        return "at_home"
    if collection_type == 2:
        return "occ"
    return "at_home"


def derive_status(task_status, sf_deleted_at, arrived_at, completed_at) -> str:
    if sf_deleted_at is not None:
        return "cancelled"
    if task_status == 10:
        return "cancelled"
    # task_status=3 covers completed AND in-flight. Use completed_at as the discriminator.
    if completed_at:
        return "completed"
    if arrived_at:
        return "in_progress"
    return "active"


def upsert_journey(conn, rows: list[dict[str, Any]]) -> int:
    n = 0
    with conn.cursor() as cur:
        for r in rows:
            req_id = r["request_id"]
            if not req_id:
                continue
            slot_at = r.get("slot_at")
            arrived_at = r.get("arrived_at")
            # Phase 1A: completion proxy = sf_created_at (created_at_sf on local mirror)
            # Phase 1B will refine using OMS "specialist Task Completed Time" event
            completed_at = r.get("sf_created_at")  # rough proxy until Phase 1B
            service_type = derive_service_type(r.get("collection_type"))
            status = derive_status(
                r.get("task_status"),
                r.get("sf_deleted_at"),
                arrived_at,
                completed_at,
            )
            arr_delay = _minutes_diff(arrived_at, slot_at)
            req_num = request_id_numeric(req_id)
            cur.execute(
                """
                INSERT INTO request_journey.journey (
                    request_id, request_id_numeric, specialist_id, hub_id,
                    original_slot_at, slot_at, final_slot_at,
                    request_created_at,
                    arrived_at, collection_completed_at,
                    arrival_delay_minutes, arrival_delay_vs_original,
                    service_type, status, city_code,
                    sf_created_at, sf_deleted_at,
                    synced_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    COALESCE(%s, NOW()),
                    %s, %s,
                    %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    NOW(), NOW()
                )
                ON CONFLICT (request_id) DO UPDATE SET
                    specialist_id           = EXCLUDED.specialist_id,
                    hub_id              = EXCLUDED.hub_id,
                    slot_at             = EXCLUDED.slot_at,
                    final_slot_at       = EXCLUDED.final_slot_at,
                    arrived_at          = EXCLUDED.arrived_at,
                    collection_completed_at = EXCLUDED.collection_completed_at,
                    arrival_delay_minutes      = EXCLUDED.arrival_delay_minutes,
                    arrival_delay_vs_original  = EXCLUDED.arrival_delay_vs_original,
                    service_type        = EXCLUDED.service_type,
                    status              = EXCLUDED.status,
                    city_code           = EXCLUDED.city_code,
                    sf_created_at       = EXCLUDED.sf_created_at,
                    sf_deleted_at       = EXCLUDED.sf_deleted_at,
                    synced_at           = NOW(),
                    updated_at          = NOW()
                """,
                (
                    req_id,
                    req_num,
                    r.get("specialist_id"),
                    None,  # hub_id resolved post-load
                    slot_at,
                    slot_at,
                    slot_at,  # original/current/final = slot_at in Phase 1A
                    r.get("sf_created_at"),
                    arrived_at,
                    completed_at,
                    arr_delay,
                    arr_delay,  # vs_original = same as vs_slot in Phase 1A
                    service_type,
                    status,
                    None,  # city_code resolved post-load
                    r.get("sf_created_at"),
                    r.get("sf_deleted_at"),
                ),
            )
            n += 1
    return n


def resolve_hub_city_from_specialist_master(conn) -> tuple[int, int]:
    """Post-pass: fill journey.hub_id + city_code by joining specialist.master.

    voc_request_journey role needs SELECT on specialist.master — granted by future
    migration if needed. For Phase 1A we accept partial: UPDATEs where the join
    succeeds and leave NULL otherwise.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE request_journey.journey j
               SET hub_id    = m.hub_id,
                   city_code = m.city_code,
                   channel   = h.channel,
                   updated_at = NOW()
              FROM specialist.master m
              LEFT JOIN hub_org.hub h ON h.hub_id = m.hub_id
             WHERE m.specialist_id = j.specialist_id
               AND j.specialist_id IS NOT NULL
               AND (j.hub_id IS NULL OR j.hub_id IS DISTINCT FROM m.hub_id
                    OR j.city_code IS NULL OR j.city_code IS DISTINCT FROM m.city_code)
            """
        )
        updated = cur.rowcount
    return updated, 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="cap scorecard pull")
    ap.add_argument("--days", type=int, default=90, help="lookback window in days (default 90)")
    args = ap.parse_args()

    try:
        rows = fetch_scorecard_from_snowflake(limit=args.limit, days=args.days)
    except Exception as e:
        print(f"ERROR snowflake: {e}", file=sys.stderr)
        return 1

    print(f"[request_journey_sync] snowflake fetched: rows={len(rows)}")

    if args.dry_run:
        print("[request_journey_sync] DRY-RUN — no DB writes")
        return 0

    try:
        with get_pg_conn() as conn:
            n = upsert_journey(conn, rows)
            conn.commit()
            try:
                hub_updated, _ = resolve_hub_city_from_specialist_master(conn)
                conn.commit()
                print(f"[request_journey_sync] hub/city post-pass updated={hub_updated}")
            except Exception as e:
                # Non-fatal — hub/city resolution needs SELECT grant on specialist.master
                print(f"WARN hub/city resolve skipped: {e}", file=sys.stderr)
    except Exception as e:
        print(f"ERROR pg: {e}", file=sys.stderr)
        return 2

    print(f"[request_journey_sync] APPLIED upserted={n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
