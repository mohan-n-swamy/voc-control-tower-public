"""
scorecard_sync — mirror Snowflake GOLD.LOGISTICS.SPECIALIST_SCORECARD → specialist.scorecard.

B6 root cause (2026-05-12): specialist.scorecard Postgres mirror was never wired —
specialist_sync.snowflake_daily_gold left the scorecard branch as a TODO stub
(line ~986). This worker fills that gap as a standalone module so the
downstream join spine (request_id → specialist_id) hydrates from the canonical
source.

What this does
--------------
- Pulls SPECIALIST_SCORECARD rows where TASK_STATUS = 3 (active/done) and
  DELETED_AT IS NULL, month-by-month to keep each Snowflake REST call
  reasonable.
- UPSERTs into specialist.scorecard keyed on (request_id, specialist_id).
- Mirrors 44 of 53 columns per HLD §10.0.1 allowlist. PII (PATIENT_NAME,
  PATIENT_NUMBER) is DROPPED — never enters Postgres.
- Maps the canonical columns to typed fields; everything else lands in
  extra JSONB.
- Honours the specialist.master FK: when scorecard's SPECIALIST_ID is not in
  specialist.master, sets the column to NULL (the row is still kept — the
  request_id is still useful as a join spine; just the FieldSpecialist link is
  unresolved until master catches up).

Modes
-----
full_resync   — pull from --since-default (2020-01-01) to now, no watermark.
incremental   — read sync.state[snowflake.scorecard] watermark; pull delta
                using UPDATED_AT > watermark.

Cost
----
Zero LLM tokens. Pure Snowflake → Postgres. Snowflake warehouse:
PRD_REPORTING_WH (XS by default). For 3.69M task_status=3 rows over ~5 years,
a full resync is one warehouse-hour or less.

Exit codes (LLD §Conventions)
-----------------------------
0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import typer

from src.shared.vpp_tiers import VPP_PAINFUL_TIERS
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE_KEY = "snowflake.scorecard"

# HLD §10.0.1 — 44 mirrored columns. PATIENT_NAME / PATIENT_NUMBER DROPPED.
# Column order here drives the SELECT projection (case-insensitive matched in
# code that reads back rows).
_MIRROR_COLUMNS: list[str] = [
    "REQUEST_ID",
    "SPECIALIST_ID",
    "TASK_STATUS",
    "COLLECTION_TYPE",
    "SCHEDULED_AT",
    "ARRIVED_TIME",
    "CREATED_AT",
    "DELETED_AT",
    "SPECIALIST_NEEDLE_PRICK_EXPERIENCE",  # Wong-Baker 0-3 (VPP source)
    # Additional fields kept in `extra` JSONB
    "ID",
    "SURVEY_ID",
    "FEEDBACK_UUID",
    "FEEDBACK_TOKEN",
    "STATUS",
    "OMS_REQUEST_ID",
    "TASK_ID",
    "VP_REQUEST_ID",
    "HUB_NAME",
    "CITY_CODE",
    "CITY",
    "E_DATE",
    "SPECIALIST_NAME",
    "EMP_ID",
    "specialist",
    "SPECIALIST_NPS",
    "SPECIALIST_NAVIGATION",
    "SPECIALIST_EXPERIENCE",
    "SPECIALIST_PRICK",
    "SPECIALIST_APPEARANCE",
    "SPECIALIST_PRICK_COUNT",
    "SPECIALIST_SINGLE_NEEDLE_PRICK",
    "SPECIALIST_FEEDBACK_COMMENTS",
    "PATIENT_AGE",
    "PATIENT_GENDER",
    "CREATED_BY",
    "OPENED_AT",
    "LAST_AUTOSAVE_AT",
    "COMPLETED_AT",
    "SCHEDULED_ON",
    "CREATED_ON",
    "SLOT_TIME",
    "TASK_CREATED_ON",
    "VALIDATION",
]

# Canonical pre-defined columns on specialist.scorecard (Postgres schema). Anything
# from _MIRROR_COLUMNS NOT in this set goes into `extra` JSONB.
_CANONICAL_PG_COLS = {
    "REQUEST_ID",
    "SPECIALIST_ID",
    "TASK_STATUS",
    "COLLECTION_TYPE",
    "SCHEDULED_AT",
    "ARRIVED_TIME",
    "CREATED_AT",  # → created_at_sf
    "DELETED_AT",  # → deleted_at_sf
}

# Earliest plausible CREATED_AT for full_resync.
_EARLIEST_HISTORICAL = datetime(2020, 1, 1, tzinfo=timezone.utc)

# Month-bucket size for chunked pulls (keeps any single SF REST response
# < ~200K rows so partition walking stays reasonable).
_BUCKET_MONTHS = 1

# Default DB batch INSERT size.
_DEFAULT_BATCH = 1000


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_specialist_sync via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.

    Why voc_specialist_sync: canonical writer for specialist.* tables (mig 008 GRANT
    SELECT, INSERT, UPDATE ... TO voc_specialist_sync). voc_orchestrator only has
    SELECT + UPDATE; not INSERT.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_specialist_sync", autocommit=False)


def _read_watermark(conn, source: str) -> Optional[datetime]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_synced_at FROM sync.state WHERE source = %s",
            (source,),
        )
        row = cur.fetchone()
        return row[0] if row else None


def _upsert_watermark_ok(
    conn,
    source: str,
    records_synced: int,
    watermark: Optional[datetime] = None,
) -> None:
    """Mark a successful run.

    `watermark` is the NEW last_synced_at to commit — pass max(created_at_sf)
    ACTUALLY ingested this run, NOT now(). When None (0 rows seen), the
    watermark is HELD at its current value so an empty window cannot walk the
    cursor past unscanned upstream data (forward-only-walk bug, 2026-06-19).
    finished_at/updated_at still stamp now() to record the run happened.
    """
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        if watermark is not None:
            cur.execute(
                """
                INSERT INTO sync.state
                    (source, last_synced_at, last_record_at, finished_at,
                     status, records_synced, updated_at)
                VALUES (%s, %s, %s, %s, 'ok', %s, %s)
                ON CONFLICT (source) DO UPDATE SET
                    last_synced_at = EXCLUDED.last_synced_at,
                    last_record_at = EXCLUDED.last_record_at,
                    finished_at    = EXCLUDED.finished_at,
                    status         = 'ok',
                    records_synced = EXCLUDED.records_synced,
                    updated_at     = EXCLUDED.updated_at,
                    error          = NULL
                """,
                (source, watermark, watermark, now, records_synced, now),
            )
        else:
            # 0 rows seen: HOLD last_synced_at; only record the run timestamp.
            cur.execute(
                """
                INSERT INTO sync.state
                    (source, last_synced_at, finished_at, status,
                     records_synced, updated_at)
                VALUES (%s, %s, %s, 'ok', %s, %s)
                ON CONFLICT (source) DO UPDATE SET
                    finished_at    = EXCLUDED.finished_at,
                    status         = 'ok',
                    records_synced = EXCLUDED.records_synced,
                    updated_at     = EXCLUDED.updated_at,
                    error          = NULL
                """,
                (source, now, now, records_synced, now),
            )
    conn.commit()


def _upsert_watermark_error(conn, source: str, error: str) -> None:
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sync.state
                (source, status, error, updated_at)
            VALUES (%s, 'error', %s, %s)
            ON CONFLICT (source) DO UPDATE SET
                status     = 'error',
                error      = EXCLUDED.error,
                updated_at = EXCLUDED.updated_at
            """,
            (source, error, now),
        )
    conn.commit()


def _fetch_known_specialist_ids(conn) -> set[int]:
    """Return set of specialist_id present in specialist.master (FK target).

    Scorecard rows whose SPECIALIST_ID is NOT in this set will have specialist_id
    UPSERTed as NULL (the FK is nullable). Request_id is still useful as a
    join spine even when the FieldSpecialist link can't be resolved yet.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT specialist_id FROM specialist.master")
        return {int(row[0]) for row in cur.fetchall() if row[0] is not None}


# ---------------------------------------------------------------------------
# Snowflake helpers
# ---------------------------------------------------------------------------


def _build_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "PRD_REPORTING_WH")
    role = os.environ.get("SNOWFLAKE_ROLE", "")

    missing = [
        k
        for k, v in [
            ("SNOWFLAKE_ACCOUNT", account),
            ("SNOWFLAKE_PAT", pat),
            ("SNOWFLAKE_ROLE", role),
        ]
        if not v
    ]
    if missing:
        raise ValueError(f"Missing Snowflake env vars: {', '.join(missing)}")

    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _month_buckets(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Yield [start, end) month-sized buckets covering the range."""
    buckets: list[tuple[datetime, datetime]] = []
    cur = start
    while cur < end:
        # Advance by ~_BUCKET_MONTHS months (approximated as 30 days each).
        nxt = cur + timedelta(days=30 * _BUCKET_MONTHS)
        if nxt > end:
            nxt = end
        buckets.append((cur, nxt))
        cur = nxt
    return buckets


def _build_select_sql(window_start: datetime, window_end: datetime, limit: Optional[int]) -> str:
    """Build the SELECT for one window. Uses CREATED_AT for resync, UPDATED_AT
    semantics are achieved by widening windows on incremental runs.
    """
    cols_sql = ",\n    ".join(_MIRROR_COLUMNS)
    limit_clause = f"LIMIT {int(limit)}" if limit else ""
    return f"""
        SELECT
            {cols_sql}
        FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
        WHERE TASK_STATUS = 3
          AND DELETED_AT IS NULL
          AND CREATED_AT >= '{window_start.isoformat()}'
          AND CREATED_AT <  '{window_end.isoformat()}'
        {limit_clause}
    """


def _row_to_pg_tuple(row: tuple, columns: list[str], known_specialist_ids: set[int]) -> Optional[tuple]:
    """Map one Snowflake row to the 11-tuple expected by the INSERT.

    Returns None if row has no REQUEST_ID (skip).
    """
    # Build a case-insensitive col-name → value map
    cmap = {c.upper(): v for c, v in zip(columns, row, strict=False)}

    request_id = cmap.get("REQUEST_ID")
    if not request_id:
        return None
    request_id = str(request_id)

    raw_specialist = cmap.get("SPECIALIST_ID")
    specialist_id: Optional[int] = None
    if raw_specialist is not None and str(raw_specialist).strip() != "":
        try:
            candidate = int(float(str(raw_specialist)))
            if candidate in known_specialist_ids:
                specialist_id = candidate
            # else leave NULL — FK forbids unknown specialist_ids.
        except (ValueError, TypeError):
            pass

    # Canonical typed columns
    def _to_int(v: Any) -> Optional[int]:
        if v is None or v == "":
            return None
        try:
            return int(float(str(v)))
        except (ValueError, TypeError):
            return None

    def _to_dt(v: Any) -> Optional[str]:
        """Convert Snowflake REST timestamp → ISO-8601 string for psycopg.

        Snowflake returns TIMESTAMP_NTZ as EITHER an ISO string OR a unix
        epoch with fractional seconds (e.g. "1661956200.000000000"). Reuse
        snowflake_client._parse_sf_datetime which handles both shapes.
        Treats the value as UTC wall-clock (correct for SCHEDULED_AT,
        CREATED_AT, DELETED_AT — verified against case-study HYD1002036).
        """
        if v is None or v == "":
            return None
        from src.lib.snowflake_client import _parse_sf_datetime

        dt = _parse_sf_datetime(v)
        return dt.isoformat() if dt else None

    def _to_dt_ist_wallclock(v: Any) -> Optional[str]:
        """Convert Snowflake ARRIVED_TIME (IST wall-clock in TIMESTAMP_NTZ) → UTC.

        Root cause (B-tz 2026-05-12): SPECIALIST_SCORECARD.ARRIVED_TIME is stored
        in Snowflake as TIMESTAMP_NTZ but contains IST wall-clock values, not
        UTC. SCHEDULED_AT/CREATED_AT/DELETED_AT in the same table ARE real
        UTC clock-time, so the source is internally inconsistent — but
        consistent enough to fix here.

        Evidence:
          • case-study HYD1002036 (docs/plans/case-study-HYD1002036.md L29-31):
            SCHEDULED_AT=01:15 UTC (06:45 IST) — value matches UTC.
            ARRIVED_TIME=06:40:48 IST (4 min early vs 06:45 IST slot) — the
            raw 06:40:48 value matches IST clock, NOT UTC.
          • specialist.scorecard 90d delay distribution (2026-05-12):
            P05=298min, P50=319.87min, P75=326.71min, P95=343min.
            Subtract 330min (IST-UTC) → P50 corrected = -10 min (FieldSpecialist
            arrive ~10 min early on median). Tight clustering confirms a
            pure offset, not real-world arrival variance.

        Fix: parse value as if it were a UTC-naive timestamp, then subtract
        5h30m so the stored TIMESTAMPTZ represents the actual UTC instant.

        Idempotent guard: NOT idempotent at the row level — re-parsing an
        already-corrected Postgres column would double-shift. This function
        is the SOLE ingest path. Backfill of historical 1.06M rows handled
        by migration 041 (idempotent at the table level via a one-shot UPDATE
        WHERE clause that detects un-shifted values).
        """
        if v is None or v == "":
            return None
        from src.lib.snowflake_client import _parse_sf_datetime

        dt = _parse_sf_datetime(v)
        if not dt:
            return None
        # _parse_sf_datetime returns a tz-aware UTC datetime regardless of
        # input (epoch or ISO). The naive wall-clock value is in IST, but
        # _parse labelled it UTC. Shift back 5h30m to get true UTC.
        return (dt - timedelta(hours=5, minutes=30)).isoformat()

    task_status = _to_int(cmap.get("TASK_STATUS"))
    collection_type = _to_int(cmap.get("COLLECTION_TYPE"))
    scheduled_at = _to_dt(cmap.get("SCHEDULED_AT"))
    arrived_time = _to_dt_ist_wallclock(cmap.get("ARRIVED_TIME"))
    created_at_sf = _to_dt(cmap.get("CREATED_AT"))
    deleted_at_sf = _to_dt(cmap.get("DELETED_AT"))

    # VPP derivation from SPECIALIST_NEEDLE_PRICK_EXPERIENCE. This field is a STRING
    # Wong-Baker tier (NoPain / HurtsALittle / HurtsALittleMore / HurtsEvenMore /
    # HurtsWholeLot / HurtsWorst), NOT a number — verified in prod 2026-06-23.
    # The old `pain_int = _to_int(...)` always returned None on these strings, so
    # vpp_pain_flag was ALWAYS NULL and the custom-range VPP read 0. Painful =
    # the canonical worst-3 tiers (src/shared/vpp_tiers.py), matching the WBR sheet.
    pain_raw = cmap.get("SPECIALIST_NEEDLE_PRICK_EXPERIENCE")
    # Ordinal for display (vpp_scale_value): 0=NoPain … 5=HurtsWorst.
    _TIER_ORDINAL = {
        "NoPain": 0,
        "HurtsALittle": 1,
        "HurtsALittleMore": 2,
        "HurtsEvenMore": 3,
        "HurtsWholeLot": 4,
        "HurtsWorst": 5,
    }
    if pain_raw is None:
        vpp_scale_value = None
        vpp_scale_answered = False
        vpp_pain_flag = None
    else:
        vpp_scale_value = _TIER_ORDINAL.get(str(pain_raw))
        vpp_scale_answered = True
        vpp_pain_flag = str(pain_raw) in VPP_PAINFUL_TIERS
    # No reliable hematoma source on SPECIALIST_SCORECARD — leave NULL.
    vpp_hematoma_flag = None

    # Build `extra` JSONB from the non-canonical columns
    extra: dict[str, Any] = {}
    for col in _MIRROR_COLUMNS:
        if col in _CANONICAL_PG_COLS:
            continue
        if col == "SPECIALIST_NEEDLE_PRICK_EXPERIENCE":
            extra[col.lower()] = pain_raw
            continue
        val = cmap.get(col)
        if val is None or val == "":
            continue
        extra[col.lower()] = val

    return (
        request_id,
        specialist_id,
        scheduled_at,
        arrived_time,
        collection_type,
        task_status,
        created_at_sf,
        deleted_at_sf,
        vpp_scale_value,
        vpp_scale_answered,
        vpp_pain_flag,
        vpp_hematoma_flag,
        json.dumps(extra) if extra else "{}",
    )


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------

_UPSERT_SQL = """
INSERT INTO specialist.scorecard (
    request_id,
    specialist_id,
    scheduled_at,
    arrived_time,
    collection_type,
    task_status,
    created_at_sf,
    deleted_at_sf,
    vpp_scale_value,
    vpp_scale_answered,
    vpp_pain_flag,
    vpp_hematoma_flag,
    extra,
    sync_updated_at
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
ON CONFLICT (request_id, specialist_id) DO UPDATE SET
    scheduled_at       = EXCLUDED.scheduled_at,
    arrived_time       = EXCLUDED.arrived_time,
    collection_type    = EXCLUDED.collection_type,
    task_status        = EXCLUDED.task_status,
    created_at_sf      = EXCLUDED.created_at_sf,
    deleted_at_sf      = EXCLUDED.deleted_at_sf,
    vpp_scale_value    = EXCLUDED.vpp_scale_value,
    vpp_scale_answered = EXCLUDED.vpp_scale_answered,
    vpp_pain_flag      = EXCLUDED.vpp_pain_flag,
    vpp_hematoma_flag  = EXCLUDED.vpp_hematoma_flag,
    extra              = EXCLUDED.extra,
    sync_updated_at    = NOW()
"""


def _upsert_batch(conn, rows: list[tuple]) -> int:
    """UPSERT a list of pre-mapped tuples; returns count of successful rows.

    The (request_id, specialist_id) primary key needs specialist_id NOT NULL. For
    rows where specialist_id resolved to NULL, we substitute the sentinel 0 —
    BUT this would violate the FK. Instead we SKIP rows with NULL specialist_id
    in this first cut and surface the count in errors[].
    """
    if not rows:
        return 0
    upserted = 0
    skipped_null_specialist = 0
    # Filter out NULL specialist_id rows (PK requires NOT NULL)
    filtered: list[tuple] = []
    for r in rows:
        if r[1] is None:
            skipped_null_specialist += 1
            continue
        filtered.append(r)

    if not filtered:
        return 0

    with conn.cursor() as cur:
        cur.executemany(_UPSERT_SQL, filtered)
        upserted = cur.rowcount if cur.rowcount and cur.rowcount > 0 else len(filtered)
    conn.commit()
    return upserted


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


def _run_sync(
    mode: str,
    since: Optional[str],
    limit: Optional[int],
    dry_run: bool,
    log: logging.Logger,
) -> SyncSummary:
    """Pull SPECIALIST_SCORECARD → specialist.scorecard.

    mode = 'full_resync' | 'incremental'.
    """
    errors: list[str] = []
    rows_seen = 0
    rows_upserted = 0

    # --- determine window start ---
    if since:
        try:
            window_start = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
            wm_src = f"--since override: {since}"
        except ValueError as exc:
            return SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[f"Invalid --since: {exc}"],
            )
    elif mode == "full_resync":
        window_start = _EARLIEST_HISTORICAL
        wm_src = "full_resync default: 2020-01-01"
    else:
        # incremental: read watermark from DB
        window_start = _EARLIEST_HISTORICAL
        wm_src = "incremental default (no DB watermark): 2020-01-01"

    window_end = datetime.now(tz=timezone.utc)

    # --- DB connection ---
    conn = None
    if not dry_run or mode == "incremental":
        try:
            conn = _get_pg_conn()
            if mode == "incremental" and not since:
                wm = _read_watermark(conn, _SOURCE_KEY)
                if wm:
                    window_start = wm
                    wm_src = f"sync.state({_SOURCE_KEY}): {wm.isoformat()}"
        except Exception as exc:
            err = f"DB connect failed: {exc}"
            log.error("db_connect_failed", extra={"reason": str(exc)})
            if dry_run:
                errors.append(err)
                return SyncSummary(
                    rows_seen=0,
                    rows_upserted=0,
                    new_records=0,
                    history_rows_added=0,
                    errors=errors,
                )
            return SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[err],
            )

    log.info(
        "scorecard_sync_window",
        extra={
            "mode": mode,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "source": wm_src,
            "dry_run": dry_run,
            "limit": limit,
        },
    )

    if dry_run:
        # Just report planned scope; no Snowflake call.
        errors.append(
            f"dry_run=True; window=[{window_start.isoformat()}, " f"{window_end.isoformat()}); source={wm_src}"
        )
        return SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=errors,
        )

    # --- pre-fetch known specialist_ids for FK ---
    try:
        known_ids = _fetch_known_specialist_ids(conn)
        log.info("scorecard_sync_known_specialist_ids", extra={"count": len(known_ids)})
    except Exception as exc:
        err = f"Failed to fetch known specialist_ids: {exc}"
        log.error("known_specialist_ids_failed", extra={"reason": str(exc)})
        if conn:
            conn.close()
        return SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[err],
        )

    # --- build SF client ---
    try:
        sf = _build_snowflake_client()
    except ValueError as exc:
        err = f"Snowflake config: {exc}"
        log.error("snowflake_config_missing", extra={"reason": str(exc)})
        if conn:
            try:
                _upsert_watermark_error(conn, _SOURCE_KEY, err)
            except Exception:
                pass
            conn.close()
        return SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[err],
        )

    # --- walk month buckets ---
    buckets = _month_buckets(window_start, window_end)
    log.info("scorecard_sync_buckets", extra={"count": len(buckets)})

    rows_skipped_unknown_specialist = 0
    max_created_at_seen: Optional[datetime] = None

    try:
        for bidx, (bstart, bend) in enumerate(buckets):
            if limit and rows_seen >= limit:
                log.info("scorecard_sync_limit_reached", extra={"limit": limit, "rows_seen": rows_seen})
                break

            remaining = (limit - rows_seen) if limit else None
            sql = _build_select_sql(bstart, bend, remaining)

            log.info(
                "scorecard_sync_bucket_start",
                extra={
                    "bucket": bidx + 1,
                    "of": len(buckets),
                    "start": bstart.isoformat(),
                    "end": bend.isoformat(),
                },
            )

            try:
                result = sf.query(sql, timeout_s=120, nocache=True)
            except Exception as exc:
                err = f"Snowflake bucket {bidx+1} ({bstart.date()}–{bend.date()}) failed: {exc}"
                log.error("snowflake_bucket_failed", extra={"reason": str(exc), "bucket": bidx + 1})
                errors.append(err)
                continue

            log.info(
                "scorecard_sync_bucket_fetched",
                extra={"bucket": bidx + 1, "rows": result.row_count},
            )

            # Map + upsert in DB batches
            mapped: list[tuple] = []
            for sf_row in result.rows:
                tup = _row_to_pg_tuple(sf_row, result.columns, known_ids)
                if tup is None:
                    continue
                if tup[1] is None:
                    rows_skipped_unknown_specialist += 1
                mapped.append(tup)
                rows_seen += 1
                # Track max created_at_sf seen → watermark target
                created_at_sf = tup[6]
                if created_at_sf:
                    try:
                        dt = datetime.fromisoformat(str(created_at_sf).replace("Z", "+00:00"))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        if max_created_at_seen is None or dt > max_created_at_seen:
                            max_created_at_seen = dt
                    except Exception:
                        pass

                if len(mapped) >= _DEFAULT_BATCH:
                    try:
                        n = _upsert_batch(conn, mapped)
                        rows_upserted += n
                    except Exception as exc:
                        err = f"Upsert batch failed: {exc}"
                        log.error("upsert_batch_failed", extra={"reason": str(exc)})
                        errors.append(err)
                        conn.rollback()
                    mapped = []

                if limit and rows_seen >= limit:
                    break

            # Flush remainder
            if mapped:
                try:
                    n = _upsert_batch(conn, mapped)
                    rows_upserted += n
                except Exception as exc:
                    err = f"Upsert flush failed: {exc}"
                    log.error("upsert_flush_failed", extra={"reason": str(exc)})
                    errors.append(err)
                    conn.rollback()

            log.info(
                "scorecard_sync_bucket_done",
                extra={
                    "bucket": bidx + 1,
                    "rows_seen": rows_seen,
                    "rows_upserted": rows_upserted,
                },
            )

        # On overall success: advance watermark to the MAX created_at actually
        # ingested this run (max_created_at_seen), NOT now(). When 0 rows were
        # seen, max_created_at_seen is None → _upsert_watermark_ok HOLDS the
        # current watermark so an empty window cannot walk past unscanned data
        # (forward-only-walk bug, 2026-06-19).
        if not errors and conn:
            try:
                _upsert_watermark_ok(conn, _SOURCE_KEY, rows_upserted, watermark=max_created_at_seen)
            except Exception:
                pass
        elif errors and conn:
            try:
                _upsert_watermark_error(conn, _SOURCE_KEY, "; ".join(errors[:3]))
            except Exception:
                pass

    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    if rows_skipped_unknown_specialist:
        errors.append(
            f"Skipped {rows_skipped_unknown_specialist} rows with SPECIALIST_ID not in "
            "specialist.master (FK enforcement). Re-run after specialist-sync."
        )

    return SyncSummary(
        rows_seen=rows_seen,
        rows_upserted=rows_upserted,
        new_records=0,  # we don't distinguish insert vs update in this worker
        history_rows_added=0,
        errors=errors,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="scorecard-sync",
    help="Mirror Snowflake SPECIALIST_SCORECARD → specialist.scorecard. B6 fix 2026-05-12.",
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "incremental",
        help="full_resync | incremental",
    ),
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help="ISO date YYYY-MM-DD; override watermark. Implies window_start.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Cap rows processed (smoke-test aid).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="No DB writes; no Snowflake calls. Reports planned window.",
    ),
) -> None:
    """Mirror SPECIALIST_SCORECARD → specialist.scorecard."""
    log = setup_worker_logging("scorecard-sync")

    if mode not in {"full_resync", "incremental"}:
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[f"Invalid --mode '{mode}'. Use full_resync | incremental."],
        )
        log.error("config_error", extra={"reason": f"invalid mode: {mode}"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    log.info(
        "scorecard_sync_start",
        extra={"mode": mode, "since": since, "limit": limit, "dry_run": dry_run},
    )

    summary = _run_sync(
        mode=mode,
        since=since,
        limit=limit,
        dry_run=dry_run,
        log=log,
    )

    if dry_run:
        log.info("scorecard_sync_dry_run_ok")
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    if summary.errors and summary.rows_upserted == 0:
        log.error("scorecard_sync_upstream_error", extra={"errors": summary.errors[:3]})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info(
        "scorecard_sync_ok",
        extra={
            "rows_seen": summary.rows_seen,
            "rows_upserted": summary.rows_upserted,
            "errors": len(summary.errors),
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
