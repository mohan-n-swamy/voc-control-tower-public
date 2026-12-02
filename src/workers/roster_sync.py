"""roster_sync — M7 daily roster sync.

Pulls GOLD.LOGISTICS.DAILY_SPECIALIST_DATA → roster.daily (UPSERT).

Cadence: daily 03:30 UTC (incremental, --days 7).
Cold start: --days 180 once.

Idempotent via PRIMARY KEY (calendar_date, specialist_id) + ON CONFLICT UPDATE.

Invocation:
    python -m src.workers.roster_sync [--dry-run] [--days N]
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any


def get_pg_conn():
    """Open psycopg conn as voc_roster via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_roster")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ["SNOWFLAKE_WAREHOUSE"],
        role=os.environ["SNOWFLAKE_ROLE"],
    )


DAILY_SQL = """
SELECT
    CALENDAR_DATE                                   AS CALENDAR_DATE,
    SPECIALIST_ID                                       AS SPECIALIST_ID,
    COALESCE(IS_OFF, FALSE)                         AS IS_OFF,
    HUB_ID                                          AS HUB_ID,
    HUB_NAME                                        AS HUB_NAME,
    CITY_CODE                                       AS CITY_CODE,
    SHIFT_TAGS                                      AS SHIFT_TAGS,
    COALESCE(TASK_PER_DAY_PER_MEDIC, 0)             AS TASK_COUNT,
    IS_PTE                                          AS IS_PTE
FROM GOLD.LOGISTICS.DAILY_SPECIALIST_DATA
WHERE CALENDAR_DATE >= CURRENT_DATE - {days}
  AND IS_DELETED = FALSE
  AND SPECIALIST_ID IS NOT NULL
"""


def _normalize(row: dict[str, Any]) -> dict[str, Any]:
    """Snowflake REST → typed values."""
    from datetime import date, timedelta

    out = dict(row)
    # Booleans come as 'true'/'false' strings
    for k in ("is_off", "is_pte"):
        v = out.get(k)
        if v in ("true", True):
            out[k] = True
        elif v in ("false", False):
            out[k] = False
        else:
            out[k] = None if k == "is_pte" else False
    # Numbers
    for k in ("specialist_id", "hub_id", "task_count"):
        v = out.get(k)
        if v is not None and v != "":
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                out[k] = None
    # calendar_date — Snowflake REST returns DATE as int-string = days since
    # 1970-01-01 epoch. Parse to Python date.
    cd = out.get("calendar_date")
    if isinstance(cd, str):
        try:
            out["calendar_date"] = date(1970, 1, 1) + timedelta(days=int(cd))
        except (TypeError, ValueError):
            out["calendar_date"] = None
    return out


def fetch_daily(days: int) -> list[dict[str, Any]]:
    sql = DAILY_SQL.format(days=int(days))
    qr = _make_snowflake_client().query(sql)
    cols = [c.lower() for c in qr.columns]
    return [_normalize(dict(zip(cols, row, strict=False))) for row in qr.rows]


UPSERT_SQL = """
INSERT INTO roster.daily (
    calendar_date, specialist_id, is_off, hub_id, hub_name, city_code,
    shift_tags, task_count, is_pte, synced_at
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
ON CONFLICT (calendar_date, specialist_id) DO UPDATE SET
    is_off      = EXCLUDED.is_off,
    hub_id      = EXCLUDED.hub_id,
    hub_name    = EXCLUDED.hub_name,
    city_code   = EXCLUDED.city_code,
    shift_tags  = EXCLUDED.shift_tags,
    task_count  = EXCLUDED.task_count,
    is_pte      = EXCLUDED.is_pte,
    synced_at   = NOW()
"""


def upsert(conn, rows: list[dict[str, Any]], batch_size: int = 5000) -> int:
    inserted = 0
    chunk: list[tuple] = []
    with conn.cursor() as cur:
        for r in rows:
            if r.get("specialist_id") is None or r.get("calendar_date") is None:
                continue
            chunk.append(
                (
                    r["calendar_date"],
                    r["specialist_id"],
                    r.get("is_off", False),
                    r.get("hub_id"),
                    r.get("hub_name"),
                    r.get("city_code"),
                    r.get("shift_tags"),
                    r.get("task_count", 0),
                    r.get("is_pte"),
                )
            )
            if len(chunk) >= batch_size:
                cur.executemany(UPSERT_SQL, chunk)
                inserted += len(chunk)
                chunk = []
        if chunk:
            cur.executemany(UPSERT_SQL, chunk)
            inserted += len(chunk)
    return inserted


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=7, help="lookback (default 7 incremental; use 180 for cold start)")
    args = ap.parse_args()

    print(f"[roster_sync] fetching DAILY_SPECIALIST_DATA days={args.days}...")
    try:
        rows = fetch_daily(args.days)
    except Exception as e:
        print(f"ERROR snowflake: {e}", file=sys.stderr)
        return 1
    print(f"[roster_sync] fetched: rows={len(rows)}")

    if args.dry_run:
        print("[roster_sync] DRY-RUN — no DB writes")
        return 0

    try:
        with get_pg_conn() as conn:
            n = upsert(conn, rows)
            conn.commit()
    except Exception as e:
        print(f"ERROR pg: {e}", file=sys.stderr)
        return 2

    print(f"[roster_sync] DONE upserted={n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
