# guard:snowflake-alias ignore
# Justification: Snowflake query results consumed via POSITIONAL tuple
# indexing — row[0..5] mapped in main(); lowercase aliases document the
# Postgres column names used downstream in _upsert_rows.

"""
collection_type_sync — nightly per-FieldSpecialist collection-type split refresh.

Source:  Snowflake — transaction_logs (completed draws) → PROD_DISPATCH_API.TASKS
         (MAX(SPECIALIST_ID) per request, same link as wbr_queries.draws_by_specialist)
         → PROD_ORDER_DB.REQUESTS.collection_type.
Target:  Postgres specialist.collection_type_30d (mig 185).

collection_type integer map — LOCKED, docs/channel-source-classification.md:
    0 = At-Home · 1,2 = In-Clinic · 3 = Camps · 4 = ServiceHub

collection_type = mode with the max DISTINCT-request count; ties broken by
priority At-Home > ServiceHub > In-Clinic > Camps (At-Home is the default field
role; ServiceHub/eClinic assignment is the deliberate exception).

Consumers: academy_api learner profile + search (training assignment needs
"is this learner at-home / ServiceHub / eClinic"), specialist_360 profile.

Schedule: nightly 22:55 UTC (= 04:25 IST), after vpp sync (22:40), before
mat-view refresh (23:05). See ops/systemd/voc-ct-specialist-collection-type-sync.*.

Exit codes (per LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import logging
import os
import time

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import CollectionTypeSummary

_SOURCE = "snowflake:transaction_logs+PROD_DISPATCH_API.TASKS+PROD_ORDER_DB.REQUESTS"
_TARGET_TABLE = "specialist.collection_type_30d"
_WINDOW_DAYS = 30
_SF_TIMEOUT_S = 300

# Ordered by tie-break priority (first wins on equal counts). MUST stay in
# sync with the mig-185 CHECK enum — G-guard: enum-parity test in
# tests/workers/test_collection_type_sync.py.
COLLECTION_TYPES: tuple[str, ...] = ("At-Home", "ServiceHub", "In-Clinic", "Camps")

# Same test/dummy name patterns as vpp_painful_per_1000_sync (no is_test
# column on specialist.master).
_TEST_NAME_PATTERNS = ("%test%", "%dummy%", "%frontdesk%")

# One GROUP-BY scan. DISTINCT request counting per mode; the tl CTE window is
# half-open on completion_date (same hi-day lesson as wbr_queries PR #147).
# Probe run 2026-07-29: 888 FieldSpecialist, ~92k draws over 30d.
_SPLIT_SQL = """
WITH tl AS (
  SELECT DISTINCT oms_alnum_request_id AS req
  FROM staging.revenue_register.transaction_logs
  WHERE transaction_type != 'interlab_transfer'
    AND completion_date >= '{lo}'
    AND completion_date < DATEADD(day, 1, '{hi}'::TIMESTAMP)
),
t AS (
  SELECT OMS_REQUEST_ID, MAX(SPECIALIST_ID) AS specialist_id
  FROM STAGING.PROD_DISPATCH_API.TASKS GROUP BY 1
)
SELECT t.specialist_id,
  COUNT(DISTINCT CASE WHEN r.collection_type = 0 THEN tl.req END) AS at_home,
  COUNT(DISTINCT CASE WHEN r.collection_type IN (1, 2) THEN tl.req END) AS in_clinic,
  COUNT(DISTINCT CASE WHEN r.collection_type = 3 THEN tl.req END) AS camps,
  COUNT(DISTINCT CASE WHEN r.collection_type = 4 THEN tl.req END) AS occ,
  COUNT(DISTINCT tl.req) AS total
FROM tl
JOIN t ON t.OMS_REQUEST_ID = tl.req
JOIN staging.prod_order_db.requests r ON r.alnum_request_id = tl.req
WHERE t.specialist_id IS NOT NULL AND t.specialist_id != 0
GROUP BY 1
"""

app = typer.Typer(add_completion=False)


def derive_collection_type(at_home: int, occ: int, in_clinic: int, camps: int) -> str:
    """Max-count mode; ties broken by COLLECTION_TYPES order (At-Home first)."""
    counts = {"At-Home": at_home, "ServiceHub": occ, "In-Clinic": in_clinic, "Camps": camps}
    return max(COLLECTION_TYPES, key=lambda m: counts[m])


def _get_pg_conn():
    """psycopg conn as voc_orchestrator. Test monkey-patch target."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _build_snowflake_client():
    """SnowflakeClient from env. Raises ValueError on missing config."""
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH")
    role = os.environ.get("SNOWFLAKE_ROLE", "")

    missing = [
        k for k, v in [("SNOWFLAKE_ACCOUNT", account), ("SNOWFLAKE_PAT", pat), ("SNOWFLAKE_ROLE", role)] if not v
    ]
    if missing:
        raise ValueError(f"Missing Snowflake env vars: {', '.join(missing)}")
    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _fetch_test_specialist_ids(conn, log: logging.Logger) -> set[int]:
    """specialist_ids matching test/dummy name patterns. Empty set on error."""
    pattern_sql = " OR ".join("name_canonical ILIKE %s" for _ in _TEST_NAME_PATTERNS)
    sql = f"SELECT specialist_id FROM specialist.master WHERE {pattern_sql}"  # noqa: S608 — trusted constant
    try:
        with conn.cursor() as cur:
            cur.execute(sql, _TEST_NAME_PATTERNS)
            return {int(row[0]) for row in cur.fetchall()}
    except Exception as exc:
        log.warning("test_specialist_fetch_failed", extra={"reason": f"{type(exc).__name__}: {exc}"})
        return set()


def _upsert_rows(conn, rows: list[tuple], log: logging.Logger) -> tuple[int, int]:
    """Upsert per-FieldSpecialist mode counts. FK to specialist.master rejects unknown
    ids — counted as skipped, per-row commit keeps the batch idempotent
    (same isolation rationale as vpp_painful_per_1000_sync._upsert_rows).
    """
    upsert_sql = """
        INSERT INTO specialist.collection_type_30d
            (specialist_id, at_home, in_clinic, camps, occ, total, collection_type, refreshed_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
        ON CONFLICT (specialist_id) DO UPDATE
        SET at_home = EXCLUDED.at_home,
            in_clinic = EXCLUDED.in_clinic,
            camps = EXCLUDED.camps,
            occ = EXCLUDED.occ,
            total = EXCLUDED.total,
            collection_type = EXCLUDED.collection_type,
            refreshed_at = NOW()
    """
    upserted = skipped = 0
    with conn.cursor() as cur:
        for row in rows:
            try:
                cur.execute(upsert_sql, row)
                upserted += 1
            except Exception as exc:
                conn.rollback()
                log.warning(
                    "row_upsert_skipped",
                    extra={"specialist_id": row[0], "reason": f"{type(exc).__name__}: {exc}"},
                )
                skipped += 1
                continue
            else:
                conn.commit()
    return upserted, skipped


@app.command()
def main(
    mode: str = typer.Option("nightly", help="'nightly' (default) or 'dry_run' (compute + log, no DB writes)."),
) -> None:
    """collection_type_sync worker entry point."""
    log = setup_worker_logging("collection_type_sync")
    start = time.monotonic()

    if mode not in ("nightly", "dry_run"):
        log.error("invalid_mode", extra={"mode": mode})
        emit_summary(CollectionTypeSummary(mode=mode, status="error", error=f"unknown mode: {mode!r}"))
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        sf = _build_snowflake_client()
    except ValueError as exc:
        log.error("snowflake_config_missing", extra={"reason": str(exc)})
        emit_summary(CollectionTypeSummary(mode=mode, status="error", error=str(exc)))
        raise typer.Exit(code=ExitCode.CONFIG)

    # IST window, same convention as vpp_painful_per_1000_sync.
    from datetime import datetime, timedelta, timezone

    _ist = timezone(timedelta(hours=5, minutes=30))
    hi = datetime.now(_ist).date().isoformat()
    lo = (datetime.now(_ist).date() - timedelta(days=_WINDOW_DAYS)).isoformat()

    log.info("snowflake_query_start", extra={"lo": lo, "hi": hi, "mode": mode})
    try:
        result = sf.query(_SPLIT_SQL.format(lo=lo, hi=hi), timeout_s=_SF_TIMEOUT_S, nocache=True)
    except Exception as exc:
        log.error("snowflake_query_failed", extra={"reason": f"{type(exc).__name__}: {exc}"})
        emit_summary(CollectionTypeSummary(mode=mode, status="error", error=f"snowflake: {type(exc).__name__}: {exc}"))
        raise typer.Exit(code=ExitCode.UPSTREAM)

    rows: list[tuple] = []
    for r in result.rows:
        try:
            specialist_id = int(r[0])
            at_home, in_clinic, camps, occ, total = (int(r[i] or 0) for i in range(1, 6))
        except (TypeError, ValueError):
            continue
        dominant = derive_collection_type(at_home=at_home, occ=occ, in_clinic=in_clinic, camps=camps)
        rows.append((specialist_id, at_home, in_clinic, camps, occ, total, dominant))

    log.info("snowflake_query_done", extra={"rows_read": len(rows)})

    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)})
        emit_summary(
            CollectionTypeSummary(
                mode=mode, status="error", rows_read=len(rows), error=f"db connect: {type(exc).__name__}: {exc}"
            )
        )
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        test_ids = _fetch_test_specialist_ids(conn, log)
        before = len(rows)
        rows = [r for r in rows if r[0] not in test_ids]
        rows_excluded_tests = before - len(rows)

        if mode == "dry_run":
            log.info("dry_run_done", extra={"rows_would_upsert": len(rows)})
            emit_summary(
                CollectionTypeSummary(
                    mode=mode,
                    status="dry_run",
                    rows_read=before,
                    rows_excluded_tests=rows_excluded_tests,
                    duration_seconds=round(time.monotonic() - start, 2),
                )
            )
            return

        # Purge stale test rows (idempotent, own committed sub-tx).
        if test_ids:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM specialist.collection_type_30d WHERE specialist_id = ANY(%s)",
                        (list(test_ids),),
                    )
                conn.commit()
            except Exception as exc:
                conn.rollback()
                log.warning("stale_test_purge_failed", extra={"reason": str(exc)})

        upserted, skipped = _upsert_rows(conn, rows, log)
    finally:
        conn.close()

    # Skip-rate alarm (adversarial P2, 2026-07-29): mass FK rejections mean
    # specialist.master sync is broken upstream — surface loud, don't drown in
    # per-row warnings.
    if rows and skipped > 0.1 * len(rows):
        log.warning("high_skip_rate", extra={"skipped": skipped, "rows": len(rows)})
    status = "ok" if skipped == 0 else "partial"
    emit_summary(
        CollectionTypeSummary(
            mode=mode,
            status=status,
            rows_read=len(rows) + rows_excluded_tests,
            rows_upserted=upserted,
            rows_skipped=skipped,
            rows_excluded_tests=rows_excluded_tests,
            duration_seconds=round(time.monotonic() - start, 2),
        )
    )
    log.info("done", extra={"upserted": upserted, "skipped": skipped, "status": status})


if __name__ == "__main__":
    app()
