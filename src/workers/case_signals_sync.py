"""case_signals_sync — VOC case-page §7 milestone-signal backfill + hourly poll.

Pulls the canonical milestone map (sched + actual + delta + reschedule counts
+ UCID list + payment captured) from Snowflake per voc.complaint.request_id
and upserts into voc.case_signals.

Source-of-truth doc: docs/plans/case-failure-signals.md
Shared lib:          src/lib/case_signals.py
Migration:           db/migrations/114_voc_case_signals.sql

Invocation:
    # One-shot backfill across all voc.complaint with request_id
    python -m src.workers.case_signals_sync backfill --batch 1000

    # Hourly poll — incremental: new complaints (last 2h) + in-flight rows
    python -m src.workers.case_signals_sync poll

    # Tighter scope for testing
    python -m src.workers.case_signals_sync backfill --batch 100 --limit 200

Exit codes:
    0  ok
    1  Snowflake error
    2  Postgres error
    3  config error
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import timedelta, timezone

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("case_signals_sync")

IST = timezone(timedelta(hours=5, minutes=30))


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


def get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_aggregator")


def make_sf_client():
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH"),
        role=os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN"),
    )


# ---------------------------------------------------------------------------
# Candidate selection
# ---------------------------------------------------------------------------

_BACKFILL_CANDIDATES = """
-- Source-of-truth: voc_complaints.case (per PG audit 2026-05-18 — voc.complaint
-- is LEGACY from voc-dashboard era; voc_complaints.case is the M16 canonical spine).
SELECT DISTINCT c.request_id
FROM voc_complaints.case c
WHERE c.request_id IS NOT NULL
  AND c.request_id <> ''
  AND NOT EXISTS (
    SELECT 1 FROM voc.case_signals s WHERE s.request_id = c.request_id
  )
ORDER BY c.request_id DESC
LIMIT %s
"""

_POLL_CANDIDATES = """
-- Incremental: voc_complaints.case rows lacking signals OR in-flight (no final
-- report) AND signals stale > 1h.
SELECT c.request_id
FROM voc_complaints.case c
LEFT JOIN voc.case_signals s ON s.request_id = c.request_id
WHERE c.request_id IS NOT NULL
  AND c.request_id <> ''
  AND (
    s.request_id IS NULL
    OR (s.actual_final_report IS NULL AND s.synced_at < NOW() - INTERVAL '1 hour')
  )
GROUP BY c.request_id
ORDER BY MAX(c.received_at) DESC NULLS LAST
LIMIT %s
"""


def fetch_candidates(conn, mode: str, limit: int) -> list[str]:
    sql = _BACKFILL_CANDIDATES if mode == "backfill" else _POLL_CANDIDATES
    with conn.cursor() as cur:
        cur.execute(sql, (limit,))
        return [r[0] for r in cur.fetchall()]


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------

_UPSERT_SQL = """
INSERT INTO voc.case_signals (
    request_id, request_id_numeric, city, specialist_id, specialist_name, nps,
    sched_slot, sched_first_report, sched_final_report,
    actual_booked, actual_payment_captured, actual_arrival, actual_sample,
    actual_lab_received, actual_first_report, actual_final_report,
    delta_arrival_min, delta_sample_min, delta_first_report_min, delta_final_report_min,
    reschedules_internal, reschedules_customer,
    ucid_count, payment_captured,
    orders_count, tests_count, tests_status_6_count, lab_ids,
    ucids, reschedule_events_internal, reschedule_events_customer, meta,
    synced_at
) VALUES (
    %(request_id)s, %(request_id_numeric)s, %(city)s, %(specialist_id)s, %(specialist_name)s, %(nps)s,
    %(sched_slot)s, %(sched_first_report)s, %(sched_final_report)s,
    %(actual_booked)s, %(actual_payment_captured)s, %(actual_arrival)s, %(actual_sample)s,
    %(actual_lab_received)s, %(actual_first_report)s, %(actual_final_report)s,
    %(delta_arrival_min)s, %(delta_sample_min)s, %(delta_first_report_min)s, %(delta_final_report_min)s,
    %(reschedules_internal)s, %(reschedules_customer)s,
    %(ucid_count)s, %(payment_captured)s,
    %(orders_count)s, %(tests_count)s, %(tests_status_6_count)s, %(lab_ids)s,
    %(ucids)s::jsonb, %(reschedule_events_internal)s::jsonb,
    %(reschedule_events_customer)s::jsonb, %(meta)s::jsonb,
    NOW()
)
ON CONFLICT (request_id) DO UPDATE SET
    request_id_numeric      = EXCLUDED.request_id_numeric,
    city                    = EXCLUDED.city,
    specialist_id               = EXCLUDED.specialist_id,
    specialist_name             = EXCLUDED.specialist_name,
    nps                     = EXCLUDED.nps,
    sched_slot              = EXCLUDED.sched_slot,
    sched_first_report      = EXCLUDED.sched_first_report,
    sched_final_report      = EXCLUDED.sched_final_report,
    actual_booked           = EXCLUDED.actual_booked,
    actual_payment_captured = EXCLUDED.actual_payment_captured,
    actual_arrival          = EXCLUDED.actual_arrival,
    actual_sample           = EXCLUDED.actual_sample,
    actual_lab_received     = EXCLUDED.actual_lab_received,
    actual_first_report     = EXCLUDED.actual_first_report,
    actual_final_report     = EXCLUDED.actual_final_report,
    delta_arrival_min       = EXCLUDED.delta_arrival_min,
    delta_sample_min        = EXCLUDED.delta_sample_min,
    delta_first_report_min  = EXCLUDED.delta_first_report_min,
    delta_final_report_min  = EXCLUDED.delta_final_report_min,
    reschedules_internal      = EXCLUDED.reschedules_internal,
    reschedules_customer    = EXCLUDED.reschedules_customer,
    ucid_count              = EXCLUDED.ucid_count,
    payment_captured        = EXCLUDED.payment_captured,
    orders_count            = EXCLUDED.orders_count,
    tests_count             = EXCLUDED.tests_count,
    tests_status_6_count    = EXCLUDED.tests_status_6_count,
    lab_ids                 = EXCLUDED.lab_ids,
    ucids                       = EXCLUDED.ucids,
    reschedule_events_internal    = EXCLUDED.reschedule_events_internal,
    reschedule_events_customer  = EXCLUDED.reschedule_events_customer,
    meta                    = EXCLUDED.meta,
    synced_at               = NOW()
"""


def row_to_params(row: dict) -> dict:
    """Convert merge_one() output dict → upsert params (jsonb fields → str)."""
    return {
        **row,
        "ucids": json.dumps(row.get("ucids") or []),
        "reschedule_events_internal": json.dumps(row.get("reschedule_events_internal") or []),
        "reschedule_events_customer": json.dumps(row.get("reschedule_events_customer") or []),
        "meta": json.dumps(row.get("meta") or {}),
    }


def upsert_batch(conn, rows: list[dict]) -> int:
    if not rows:
        return 0
    params = [row_to_params(r) for r in rows]
    with conn.cursor() as cur:
        cur.executemany(_UPSERT_SQL, params)
    conn.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def run_sync(
    mode: str,
    batch_size: int,
    limit: int,
    dry_run: bool,
    override_ids: list[str] | None = None,
) -> int:
    from src.lib.case_signals import derive_batch

    log.info(
        "mode=%s batch=%d limit=%d dry_run=%s override_ids=%s",
        mode,
        batch_size,
        limit,
        dry_run,
        len(override_ids) if override_ids else None,
    )

    try:
        sf = make_sf_client()
    except KeyError as exc:
        log.error("missing SF env var: %s", exc)
        return 3

    try:
        conn = get_pg_conn()
    except Exception as exc:
        log.error("PG connect failed: %s", exc)
        return 2

    # Targeted-rerun mode (e.g. monotonic-violation cleanup): caller supplies
    # the request_id list explicitly → bypass fetch_candidates, just chunk.
    override_queue: list[str] | None = list(override_ids) if override_ids else None

    total = 0
    upserted = 0
    try:
        while total < limit:
            remaining = limit - total
            page_size = min(batch_size, remaining)
            if override_queue is not None:
                ids = override_queue[:page_size]
                override_queue = override_queue[page_size:]
            else:
                ids = fetch_candidates(conn, mode, page_size)
            if not ids:
                log.info("no more candidates — done")
                break

            log.info("batch of %d candidates (total processed: %d)", len(ids), total)
            total += len(ids)

            try:
                signals = derive_batch(sf, ids)
            except Exception as exc:
                log.error("SF batch failed: %s — skipping", exc)
                # Mark these as attempted to avoid hot loop; upsert minimal stub
                continue

            if dry_run:
                log.info("dry-run: would upsert %d signal rows", len(signals))
                # Print first one for sanity
                if signals:
                    first = next(iter(signals.values()))
                    log.info(
                        "sample: %s", json.dumps({k: v for k, v in first.items() if k != "meta"}, default=str)[:400]
                    )
                continue

            try:
                n = upsert_batch(conn, list(signals.values()))
                upserted += n
                log.info("upserted %d (cumulative %d)", n, upserted)
            except Exception as exc:
                log.error("upsert batch failed: %s", exc)
                conn.rollback()
                return 2

            # Safety: if backfill mode and got fewer than requested, we're done.
            # Targeted-rerun mode: stop when override_queue is drained.
            if override_queue is not None and not override_queue:
                break
            if override_queue is None and mode == "backfill" and len(ids) < page_size:
                break
    finally:
        try:
            conn.close()
        except Exception:
            pass

    log.info("done — candidates=%d upserted=%d", total, upserted)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)

    p_bf = sub.add_parser("backfill", help="One-shot backfill of missing rows")
    p_bf.add_argument("--batch", type=int, default=1000, help="Candidates per batch (default 1000)")
    p_bf.add_argument("--limit", type=int, default=20000, help="Hard cap on candidates processed (default 20000)")
    p_bf.add_argument("--dry-run", action="store_true", help="Do not write to voc.case_signals")
    p_bf.add_argument(
        "--request-ids-from",
        metavar="FILE",
        help="Targeted rerun: process ONLY the request_ids in FILE "
        "(one per line). Bypasses fetch_candidates. Use for "
        "monotonic-violation cleanup or other surgical reruns.",
    )

    p_poll = sub.add_parser("poll", help="Hourly incremental poll")
    p_poll.add_argument("--batch", type=int, default=200, help="Candidates per batch (default 200)")
    p_poll.add_argument("--limit", type=int, default=2000, help="Hard cap on candidates processed (default 2000)")
    p_poll.add_argument("--dry-run", action="store_true", help="Do not write to voc.case_signals")

    args = parser.parse_args(argv)
    override_ids: list[str] | None = None
    rids_file = getattr(args, "request_ids_from", None)
    if rids_file:
        with open(rids_file, encoding="utf-8") as fh:
            override_ids = [ln.strip() for ln in fh if ln.strip()]
        log.info("loaded %d request_ids from %s", len(override_ids), rids_file)
    return run_sync(args.mode, args.batch, args.limit, args.dry_run, override_ids)


if __name__ == "__main__":
    sys.exit(main())
