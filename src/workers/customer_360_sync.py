"""customer_360_sync — M10 hourly customer + order_patient sync.

Pulls STAGING.PROD_ORDER_DB.ORDERS → customer_360.{customer, order_patient}.

Universe filter:
    STATUS = 6 (completed)
    COMPLETED_ON >= now - {days}
    PATIENT_NUMBER IS NOT NULL
    PATIENT_AGE IS NOT NULL
    REQUEST_ID IS NOT NULL

Cadence: hourly *:20 UTC (after nps-response-sync at *:15).
Cold start: --days 90 once (already done in Stage 5 backfill).

Single-pass design (post-stress-test iteration 2):
    Tier-1 + Tier-2 cols written same transaction. Audit gating is at READ
    time via reveal-only-via-function discipline, not at WRITE time.

Stage-5 age-semantics gate: PASSED 2026-05-13. See
.stress-test-temp/2026-05-13-customer-360/snowflake-survey-r2.log + final.md.

Invocation:
    python -m src.workers.customer_360_sync [--dry-run] [--days N] [--limit N]
Exit codes:
    0 — ok
    1 — Snowflake upstream error
    2 — Postgres error
    3 — config error
    4 — Stage-5 semantics gate failed (use --verify-only to run only the check)
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any, Optional

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("customer_360_sync")


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE = "snowflake:STAGING.PROD_ORDER_DB.ORDERS"
_DEFAULT_WINDOW_HOURLY = 1  # incremental: last hour (plus buffer)
_DEFAULT_WINDOW_DAILY = 7  # safety daily catch-up
_DEFAULT_WINDOW_FULL = 90  # cold-start

_SF_QUERY = """
SELECT
    ID,
    REQUEST_ID,
    CUSTOMER_ID,
    CUSTOMER_PATIENT_SAME,
    PATIENT_NAME,
    PATIENT_NUMBER,
    PATIENT_AGE,
    PATIENT_AGE_MONTHS,
    PATIENT_GENDER,
    CITY,
    CREATED_ON,
    COMPLETED_ON
FROM STAGING.PROD_ORDER_DB.ORDERS
WHERE STATUS = 6
  AND COMPLETED_ON >= DATEADD(day, -{days}, CURRENT_TIMESTAMP)
  AND PATIENT_AGE IS NOT NULL
  AND REQUEST_ID IS NOT NULL
  AND ID IS NOT NULL
ORDER BY COMPLETED_ON DESC
LIMIT {limit}
"""

# Mig 109 sentinel — orders with empty PATIENT_NUMBER route to a single
# "uncallable" customer row so PG retains 1:1 parity with SF ORDERS rows.
_SENTINEL_MOBILE_HASH = "__SENTINEL_UNCALLABLE__"
_sentinel_customer_id: int | None = None


def _get_sentinel_customer_id(conn) -> int:
    """Cached lookup. Fail-fast if mig 109 hasn't been applied."""
    global _sentinel_customer_id
    if _sentinel_customer_id is None:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT customer_id FROM customer_360.customer WHERE mobile_hash = %s",
                (_SENTINEL_MOBILE_HASH,),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("sentinel customer row not found — apply mig 109")
            _sentinel_customer_id = int(row[0])
    return _sentinel_customer_id


# 2026-05-20 (Ax2 P1-1): consolidated into src/lib/phone_e164.normalize_to_e164.
# Old `canonical_e164` was MORE permissive (stripped all non-digits, accepted
# >10-digit slicing) — that let free-text strings like "phone 9876543210"
# through, which is a data-quality risk we explicitly reject in the canonical
# normalizer. Inputs from PROD_ORDER_DB.ORDERS arrive as clean E.164 or 10-digit,
# both of which the canonical lib handles (verified by tests).
#
# Kept as `canonical_e164` alias so the call site at line 342 doesn't churn;
# new code should `from src.lib.phone_e164 import normalize_to_e164`.
from src.lib.phone_e164 import normalize_to_e164 as canonical_e164


def mobile_hash(e164: str) -> str:
    return hashlib.sha256(e164.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


def get_pg_conn():
    """Open psycopg conn as voc_customer_360 via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_customer_360")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH"),
        role=os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN"),
    )


def _parse_completed_on(v: Any) -> Optional[datetime]:
    """COMPLETED_ON comes back as Unix-epoch float string e.g. '1778661360.000000000'."""
    if v is None or v == "":
        return None
    try:
        return datetime.fromtimestamp(float(v), tz=timezone.utc)
    except (ValueError, TypeError):
        return None


def _parse_created_on(v: Any) -> Optional[datetime]:
    """CREATED_ON is VARCHAR like '2026-05-12 07:44:01' — assume UTC."""
    if v is None or v == "":
        return None
    try:
        return datetime.strptime(v, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _normalize_gender(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip().upper()
    if s.startswith("M"):
        return "M"
    if s.startswith("F"):
        return "F"
    if s in {"O", "OTHER"}:
        return "O"
    if s == "":
        return None
    return "U"


# ---------------------------------------------------------------------------
# Snowflake pull (with manual pagination — _submit_sql bypasses allowlist)
# ---------------------------------------------------------------------------


def _pull_snowflake(sfc, days: int, limit: int) -> list[tuple]:
    sql = _SF_QUERY.format(days=days, limit=limit)
    log.info("Snowflake pull: days=%d limit=%d", days, limit)
    data = sfc._submit_sql(sql, timeout_s=300)  # noqa: SLF001
    rows = list(data.get("data", []))
    rs_meta = data.get("resultSetMetaData", {})
    partition_info = rs_meta.get("partitionInfo", [])
    statement_handle = data.get("statementHandle")
    if statement_handle and len(partition_info) > 1:
        for partition_idx in range(1, len(partition_info)):
            page = sfc._fetch_partition(statement_handle, partition_idx, timeout_s=300)  # noqa: SLF001
            rows.extend(page.get("data", []))
            if partition_idx % 5 == 0 or partition_idx == len(partition_info) - 1:
                log.info("Fetched partition %d/%d (%d rows)", partition_idx, len(partition_info) - 1, len(rows))
    return rows


# ---------------------------------------------------------------------------
# Stage-5 semantics gate (re-runnable weekly per G-guard #10)
# ---------------------------------------------------------------------------

_SEMANTICS_GATE_SQL = """
SELECT
    CASE WHEN PATIENT_AGE < 12 THEN '<12'
         WHEN PATIENT_AGE >= 60 THEN '>=60'
         ELSE '12-59' END AS BUCKET,
    CUSTOMER_PATIENT_SAME,
    COUNT(*) AS N
FROM STAGING.PROD_ORDER_DB.ORDERS
WHERE COMPLETED_ON >= DATEADD(day, -30, CURRENT_TIMESTAMP)
  AND PATIENT_AGE IS NOT NULL
GROUP BY 1, 2
"""


def run_semantics_gate(sfc) -> bool:
    """Return True iff PATIENT_AGE = patient (not booker).

    Heuristic: when CUSTOMER_PATIENT_SAME=0 (booker≠patient), expect a
    substantial under-12 cohort (≥100 rows in 30d). If the only <12 rows
    are CUSTOMER_PATIENT_SAME=1, semantics may be booker-age.
    """
    log.info("Running Stage-5 age-semantics gate (last 30d)")
    data = sfc._submit_sql(_SEMANTICS_GATE_SQL, timeout_s=120)  # noqa: SLF001
    rows = data.get("data", [])
    log.info("Gate raw results: %s", rows)
    under_12_diff_patient = 0
    for r in rows:
        bucket = str(r[0])
        same = str(r[1])
        n = int(r[2])
        if bucket == "<12" and same == "0":
            under_12_diff_patient += n
    ok = under_12_diff_patient >= 100
    if not ok:
        log.error(
            "SEMANTICS GATE FAIL: only %d under-12 orders where booker≠patient "
            "in last 30d. PATIENT_AGE may have flipped to booker-age semantics.",
            under_12_diff_patient,
        )
    else:
        log.info("Semantics gate PASS: %d under-12 orders with booker≠patient (≥100 threshold)", under_12_diff_patient)
    return ok


# ---------------------------------------------------------------------------
# Worker main loop
# ---------------------------------------------------------------------------


def run_sync(days: int, limit: int, dry_run: bool) -> int:
    log.info("M10 customer_360 sync — days=%d limit=%d dry_run=%s", days, limit, dry_run)

    try:
        sfc = _make_snowflake_client()
    except KeyError as e:
        log.error("Config error: missing env var %s", e)
        return 3

    # ALWAYS run the semantics gate first — if it fails, freeze the run (no writes).
    try:
        if not run_semantics_gate(sfc):
            log.error(
                "Stage-5 semantics gate FAILED — refusing to write. "
                "M9 pediatric/geriatric stats will go stale until source is fixed."
            )
            return 4
    except Exception as e:  # noqa: BLE001
        log.error("Semantics gate threw: %s", e)
        return 1

    try:
        rows = _pull_snowflake(sfc, days, limit)
    except Exception as e:  # noqa: BLE001
        log.error("Snowflake pull failed: %s", e)
        return 1
    log.info("Pulled %d rows from %s", len(rows), _SOURCE)

    if dry_run:
        for r in rows[:3]:
            log.info("Sample: %s", r)
        log.info("--dry-run: skipping Postgres writes")
        return 0

    try:
        pg = get_pg_conn()
    except Exception as e:  # noqa: BLE001
        log.error("Postgres connection failed: %s", e)
        return 2

    started_at = datetime.now(timezone.utc)
    run_id: Optional[int] = None
    with pg.cursor() as cur:
        cur.execute(
            """
            INSERT INTO customer_360.sync_run
                (started_at, mode, window_days, rows_processed)
            VALUES (%s, %s, %s, %s)
            RETURNING run_id
            """,
            (started_at, "incremental", days, len(rows)),
        )
        run_id = cur.fetchone()[0]
    pg.commit()
    log.info("sync_run started, run_id=%d", run_id)

    upserted_customers = 0
    inserted_orders = 0
    skipped_no_mobile = 0
    skipped_bad_age = 0

    BATCH = 500
    try:
        for batch_start in range(0, len(rows), BATCH):
            batch = rows[batch_start : batch_start + BATCH]
            with pg.cursor() as cur:
                sentinel_cid = _get_sentinel_customer_id(pg)
                for row in batch:
                    (
                        sf_id,
                        sf_request_id,
                        sf_customer_id,
                        sf_cust_patient_same,
                        sf_patient_name,
                        sf_patient_number,
                        sf_patient_age,
                        sf_patient_age_months,
                        sf_patient_gender,
                        sf_city,
                        sf_created_on,
                        sf_completed_on,
                    ) = row
                    try:
                        oms_order_id = int(sf_id)
                    except (TypeError, ValueError):
                        continue

                    e164 = canonical_e164(sf_patient_number)
                    uncallable = e164 is None
                    if uncallable:
                        skipped_no_mobile += 1  # stat = uncallable count
                    m_hash = mobile_hash(e164) if e164 else None

                    try:
                        age_int = int(float(sf_patient_age))
                    except (TypeError, ValueError):
                        skipped_bad_age += 1
                        continue
                    if age_int < 0 or age_int > 150:
                        skipped_bad_age += 1
                        continue

                    age_months = None
                    if sf_patient_age_months not in (None, "", "0"):
                        try:
                            age_months = int(sf_patient_age_months)
                        except (TypeError, ValueError):
                            age_months = None

                    cust_name_for_upsert = (sf_patient_name or "").strip() or None

                    if uncallable:
                        # Mig 109 sentinel — order_patient still lands, but
                        # we skip the customer upsert (sentinel row exists).
                        customer_id = sentinel_cid
                    else:
                        cur.execute(
                            """
                            INSERT INTO customer_360.customer
                                (mobile_hash, customer_name, customer_mobile_e164,
                                 total_orders_seen, last_seen_at, snowflake_synced_at)
                            VALUES (%s, %s, %s, 1, NOW(), NOW())
                            ON CONFLICT (mobile_hash) DO UPDATE SET
                                customer_name        = COALESCE(customer_360.customer.customer_name, EXCLUDED.customer_name),
                                customer_mobile_e164 = COALESCE(customer_360.customer.customer_mobile_e164, EXCLUDED.customer_mobile_e164),
                                total_orders_seen    = customer_360.customer.total_orders_seen + 1,
                                last_seen_at         = NOW(),
                                distinct_name_count  = CASE
                                    WHEN EXCLUDED.customer_name IS NOT NULL
                                     AND customer_360.customer.customer_name IS NOT NULL
                                     AND lower(customer_360.customer.customer_name) <> lower(EXCLUDED.customer_name)
                                    THEN customer_360.customer.distinct_name_count + 1
                                    ELSE customer_360.customer.distinct_name_count
                                END,
                                is_shared_mobile_flag = (customer_360.customer.distinct_name_count + 1 >= 5),
                                snowflake_synced_at  = NOW(),
                                updated_at           = NOW()
                            RETURNING customer_id, (xmax = 0) AS INSERTED
                            """,
                            (m_hash, cust_name_for_upsert, e164),
                        )
                        customer_id, inserted = cur.fetchone()
                        if inserted:
                            upserted_customers += 1

                    try:
                        rid = int(sf_request_id)
                    except (TypeError, ValueError):
                        continue
                    completed_on = _parse_completed_on(sf_completed_on)
                    created_on = _parse_created_on(sf_created_on)

                    cur.execute(
                        """
                        INSERT INTO customer_360.order_patient
                            (oms_order_id, request_id, customer_id,
                             patient_name, patient_age, patient_age_months, patient_gender, patient_mobile_e164,
                             city_code,
                             order_created_at, order_completed_at, snowflake_synced_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (oms_order_id) DO UPDATE SET
                            request_id           = EXCLUDED.request_id,
                            customer_id          = EXCLUDED.customer_id,
                            patient_name         = COALESCE(EXCLUDED.patient_name, customer_360.order_patient.patient_name),
                            patient_age          = COALESCE(EXCLUDED.patient_age, customer_360.order_patient.patient_age),
                            patient_age_months   = COALESCE(EXCLUDED.patient_age_months, customer_360.order_patient.patient_age_months),
                            patient_gender       = COALESCE(EXCLUDED.patient_gender, customer_360.order_patient.patient_gender),
                            patient_mobile_e164  = COALESCE(EXCLUDED.patient_mobile_e164, customer_360.order_patient.patient_mobile_e164),
                            city_code            = COALESCE(EXCLUDED.city_code, customer_360.order_patient.city_code),
                            order_completed_at   = COALESCE(EXCLUDED.order_completed_at, customer_360.order_patient.order_completed_at),
                            snowflake_synced_at  = NOW(),
                            updated_at           = NOW()
                        """,
                        (
                            oms_order_id,
                            rid,
                            customer_id,
                            (sf_patient_name or "").strip() or None,
                            age_int,
                            age_months,
                            _normalize_gender(sf_patient_gender),
                            e164,
                            (sf_city or "").strip() or None,
                            created_on,
                            completed_on,
                        ),
                    )
                    inserted_orders += 1
            pg.commit()

            # Resolve request_journey.journey.customer_id from the order_patient
            # rows we just upserted. No other worker populates journey.customer_id
            # (request_journey_sync + this worker both historically skipped it), so
            # it sat NULL for all new rows — June was 100% NULL while 98.8% were
            # resolvable (spec 057 #9, 2026-06-21). order_patient.request_id is
            # BIGINT, journey keys on request_id (text) + request_id_numeric
            # (bigint) — join on the numeric key. Idempotent: only fills NULLs.
            resolved_journey = 0
            with pg.cursor() as cur:
                cur.execute(
                    """
                    UPDATE request_journey.journey j
                       SET customer_id = op.customer_id,
                           updated_at  = NOW()
                      FROM customer_360.order_patient op
                     WHERE op.request_id = j.request_id_numeric
                       AND j.customer_id IS NULL
                       AND op.customer_id IS NOT NULL
                    """
                )
                resolved_journey = cur.rowcount
            pg.commit()
            if resolved_journey:
                log.info("resolved %d journey.customer_id rows", resolved_journey)
    except Exception as e:  # noqa: BLE001
        log.exception("Postgres write failed: %s", e)
        pg.rollback()
        with pg.cursor() as cur:
            cur.execute(
                "UPDATE customer_360.sync_run SET ended_at = NOW(), exit_code = 2, error_message = %s WHERE run_id = %s",
                (str(e)[:500], run_id),
            )
        pg.commit()
        pg.close()
        return 2

    ended_at = datetime.now(timezone.utc)
    with pg.cursor() as cur:
        cur.execute(
            """
            UPDATE customer_360.sync_run
               SET ended_at = %s, rows_processed = %s, rows_succeeded = %s, exit_code = 0
             WHERE run_id = %s
            """,
            (ended_at, len(rows), inserted_orders, run_id),
        )
    pg.commit()
    pg.close()

    log.info(
        "DONE. pulled=%d customers_new=%d orders=%d skipped_mobile=%d skipped_age=%d elapsed=%s",
        len(rows),
        upserted_customers,
        inserted_orders,
        skipped_no_mobile,
        skipped_bad_age,
        ended_at - started_at,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="M10 customer_360 sync")
    parser.add_argument(
        "--days",
        type=int,
        default=_DEFAULT_WINDOW_DAILY,
        help=f"Days of completed orders to pull (default {_DEFAULT_WINDOW_DAILY})",
    )
    parser.add_argument("--limit", type=int, default=500_000, help="Hard row cap per run")
    parser.add_argument("--dry-run", action="store_true", help="Skip Postgres writes")
    parser.add_argument("--verify-only", action="store_true", help="Run Stage-5 semantics gate only; no data sync")
    args = parser.parse_args()

    if args.verify_only:
        try:
            sfc = _make_snowflake_client()
            ok = run_semantics_gate(sfc)
            return 0 if ok else 4
        except Exception as e:  # noqa: BLE001
            log.error("Verify-only failed: %s", e)
            return 1

    return run_sync(args.days, args.limit, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
