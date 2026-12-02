"""partition_maintainer — ensure 6 months of forward partitions on
request_journey.event.

Cadence: monthly 1st @ 03:00 UTC.

For each of the next 6 months from current month, creates a monthly partition
if missing. Idempotent — existing partitions are no-ops.

Invocation:
    python -m src.workers.partition_maintainer [--months N] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone


def get_pg_conn():
    """Open psycopg conn as voc_request_journey via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_request_journey")


def month_bounds(year: int, month: int) -> tuple[str, str]:
    """Return ('YYYY-MM-01 00:00:00+00', '<next-month>-01 00:00:00+00')."""
    if month == 12:
        ny, nm = year + 1, 1
    else:
        ny, nm = year, month + 1
    return (
        f"{year:04d}-{month:02d}-01 00:00:00+00",
        f"{ny:04d}-{nm:02d}-01 00:00:00+00",
    )


def partition_name(year: int, month: int) -> str:
    return f"event_y{year:04d}m{month:02d}"


def existing_partitions(conn) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT inhrelid::regclass::text
            FROM pg_inherits
            WHERE inhparent = 'request_journey.event'::regclass
            """
        )
        return {row[0].split(".", 1)[-1] for row in cur.fetchall()}


def create_partition(conn, year: int, month: int, dry_run: bool = False) -> bool:
    name = partition_name(year, month)
    lo, hi = month_bounds(year, month)
    sql = (
        f"CREATE TABLE request_journey.{name} PARTITION OF request_journey.event "
        f"FOR VALUES FROM ('{lo}') TO ('{hi}')"
    )
    if dry_run:
        print(f"[partition_maintainer] DRY-RUN would create: {name}  ({lo} → {hi})")
        return False
    with conn.cursor() as cur:
        cur.execute(sql)
    print(f"[partition_maintainer] CREATED: {name}  ({lo} → {hi})")
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=6, help="how many forward months to ensure (default 6)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    now = datetime.now(timezone.utc)
    months_to_check: list[tuple[int, int]] = []
    y, m = now.year, now.month
    for _ in range(args.months + 1):  # current + N forward
        months_to_check.append((y, m))
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1

    with get_pg_conn() as conn:
        existing = existing_partitions(conn)
        created = 0
        for y, m in months_to_check:
            if partition_name(y, m) in existing:
                continue
            try:
                create_partition(conn, y, m, dry_run=args.dry_run)
                if not args.dry_run:
                    created += 1
            except Exception as e:  # noqa: BLE001
                print(f"[partition_maintainer] ERROR creating {partition_name(y, m)}: {e}", file=sys.stderr)
                if not args.dry_run:
                    return 1
        if not args.dry_run:
            conn.commit()
        print(f"[partition_maintainer] DONE  existing={len(existing)} created={created}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
