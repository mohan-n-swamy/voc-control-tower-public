"""
penalty-sync-scheduler worker — plan §18.7.1

Nightly ingest of STAGING.PROD_DISPATCH_API.SPECIALIST_PENALTY into penalty.event.

Two modes:
  nightly (default) — incremental: WHERE INSERT_TIMESTAMP > watermark - 1h safety lap
  full_resync       — ops rebuild: no watermark filter; wipes nothing, upserts everything

Watermark: SELECT MAX(updated_at) FROM penalty.event WHERE source='scheduler:SPECIALIST_PENALTY'.
If NULL or full_resync → full pull.

Schedule: nightly 04:15 IST (after specialist_sync 04:00, before mat-view refresh 04:30).

Source join (verified probe 2026-05-12):
  SPECIALIST_PENALTY ⋈ PENALTY_TYPE ⋈ PENALTY_CATEGORY ⋈ PENALTY_ISSUE_TYPE
  8,036 rows / 6,441 active / 590 distinct FieldSpecialist

REMARKS parse contract:
  Snowflake returns REMARKS as a JSON-escaped string — literal backslash-n (\\n), NOT newline.
  Regex must match the escaped form.  On success fills shift_code, shift_observed_at, extra_remark.
  On failure stores raw REMARKS in extra_remark, NULLs the parsed fields, emits WARN log.

Category mapping:
  'Grooming Violation'         → 'grooming'
  'Collection SOP Violation'   → 'collection_sop'
  'Behavioural Violation'      → 'behavioural'
  Unknown                      → rows_skipped++, WARN log, continue

Issue-type mapping (Snowflake UPPERCASE → YAML TitleCase → ₹/points):
  FATAL       → Fatal      → rs=500,  pts=5
  NON_FATAL   → Non-Fatal  → rs=100,  pts=1
  ATTITUDE    → Attitude   → rs=1000, pts=10
  INTEGRITY   → Integrity  → rs=None, pts=None

Exit codes (per LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import typer
import yaml

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import PenaltySyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SOURCE = "scheduler:SPECIALIST_PENALTY"

# Canonical schedule time annotation (not enforced here — plist handles it)
_SCHEDULE_IST = "04:15"

_COC_RULES_PATH = Path(__file__).parent.parent.parent / "rules" / "coc_rules.specialist.yaml"

# Category name → canonical lowercase slug
_CATEGORY_MAP: dict[str, str] = {
    "Grooming Violation": "grooming",
    "Collection SOP Violation": "collection_sop",
    "Behavioural Violation": "behavioural",
    # Future: "Inventory Violation" → "inventory", "Store Handling Violation" → "store_handling"
}

# Snowflake PENALTY_ISSUE_TYPE.NAME (UPPERCASE) → YAML type_of_issue key (TitleCase)
_ISSUE_TYPE_SF_TO_YAML: dict[str, str] = {
    "FATAL": "Fatal",
    "NON_FATAL": "Non-Fatal",
    "ATTITUDE": "Attitude",
    "INTEGRITY": "Integrity",
}

# REMARKS regex — Snowflake stores literal \n (backslash-n, not real newline).
# Named groups: shift, date, time, extra.
# The blank line separator between time + extra is two \\n in the escaped form.
_REMARKS_RE = re.compile(
    r'^"?Shift:\s*(?P<shift>S\d+)\\nDate:\s*(?P<date>.+?)\\nTime:\s*(?P<time>[\d:.apmAPM\s]+?)'
    r'(?:\\n\\n(?P<extra>.+?))?(?:\\n)?"?$',
    re.DOTALL,
)

# IST timezone offset (+05:30)
_IST = timezone(timedelta(hours=5, minutes=30))

# Snowflake query template — incremental watermark clause appended at runtime.
# NOTE: lowercase aliases MUST be quoted ("reason" / "category_raw" / "issue_type_raw").
# Snowflake auto-uppercases unquoted identifiers → worker's row_dict.get("category_raw")
# would return None → all rows skipped as category_unmapped. (See B1 bug, 2026-05-12.)
_PENALTY_SQL_BASE = """
SELECT
    ep.ID,
    ep.SPECIALIST_ID,
    ep.PENALTY_DATE,
    ep.REMARKS,
    ep.CREATED_BY_ID,
    ep.IS_DELETED,
    ep.IS_ACTIVE,
    pt.NAME AS "reason",
    pc.NAME AS "category_raw",
    pit.NAME AS "issue_type_raw",
    ep.INSERT_TIMESTAMP,
    ep.UPDATED_AT
FROM STAGING.PROD_DISPATCH_API.SPECIALIST_PENALTY ep
JOIN STAGING.PROD_DISPATCH_API.PENALTY_TYPE pt
    ON pt.ID = ep.PENALTY_TYPE_ID
JOIN STAGING.PROD_DISPATCH_API.PENALTY_CATEGORY pc
    ON pc.ID = pt.PENALTY_CATEGORY_ID
LEFT JOIN STAGING.PROD_DISPATCH_API.PENALTY_ISSUE_TYPE pit
    ON pit.ID = pt.ISSUE_TYPE_ID
"""

_PENALTY_SQL_INCREMENTAL_SUFFIX = """
WHERE TO_TIMESTAMP_NTZ(ep.INSERT_TIMESTAMP) > TO_TIMESTAMP_NTZ({watermark_epoch})
"""

# ---------------------------------------------------------------------------
# YAML loader — ₹/points map
# ---------------------------------------------------------------------------


@dataclass
class _IssueTypeRule:
    penalty_rs: Optional[int]
    penalty_points: Optional[int]


def _load_coc_rules(path: Path = _COC_RULES_PATH) -> dict[str, _IssueTypeRule]:
    """Load coc_rules.specialist.yaml and return {yaml_key → _IssueTypeRule}.

    Reads type_of_issue section. Never hardcodes ₹/points — always from YAML.
    """
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    rules: dict[str, _IssueTypeRule] = {}
    for key, entry in data.get("type_of_issue", {}).items():
        rules[key] = _IssueTypeRule(
            penalty_rs=entry.get("penalty_rs"),
            penalty_points=entry.get("penalty_points"),
        )
    return rules


# ---------------------------------------------------------------------------
# REMARKS parser
# ---------------------------------------------------------------------------


def _parse_remarks(
    raw: Optional[str],
) -> tuple[Optional[str], Optional[datetime], Optional[str], Optional[str]]:
    """Parse REMARKS string from Snowflake into (shift_code, shift_observed_at, extra_remark, parse_error).

    Returns:
        (shift_code, shift_observed_at [IST], extra_remark, parse_error_msg)
        On success: parse_error_msg is None.
        On failure: first 3 are None, parse_error_msg is a string.

    Snowflake stores REMARKS as JSON-escaped: literal \\n characters (2 chars),
    NOT real newlines.  This is verified from the sample in plan §18.4.
    """
    if not raw:
        return None, None, None, "empty REMARKS"

    m = _REMARKS_RE.match(raw.strip())
    if not m:
        return None, None, None, f"regex no-match: {raw[:120]!r}"

    shift_code = m.group("shift")
    date_str = (m.group("date") or "").strip()
    time_str = (m.group("time") or "").strip()
    extra = (m.group("extra") or "").strip() or None

    shift_observed_at = _parse_shift_datetime(date_str, time_str)
    if shift_observed_at is None:
        return shift_code, None, extra, f"date/time parse failed: date={date_str!r} time={time_str!r}"

    return shift_code, shift_observed_at, extra, None


def _parse_shift_datetime(date_str: str, time_str: str) -> Optional[datetime]:
    """Convert 'DD Mon YYYY' + '7.14 am' / '7:14 am' → IST datetime.

    Date format: '11 May 2026'
    Time format: '7.14 am', '7:14 am', '14.30 pm' etc.
    Returns IST-aware datetime or None on failure.
    """
    # Parse date: '11 May 2026' (full) or '01 Jan 2026' (abbreviated)
    d = None
    for date_fmt in ("%d %B %Y", "%d %b %Y"):
        try:
            d = datetime.strptime(date_str.strip(), date_fmt).date()
            break
        except ValueError:
            continue
    if d is None:
        return None

    # Normalise time: replace dot separator with colon before parsing
    # '7.14 am' → '7:14 am'; '14.30' → '14:30'
    norm_time = re.sub(r"(\d+)\.(\d+)", r"\1:\2", time_str.strip())

    # Try 12-hour with AM/PM
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M"):
        try:
            t = datetime.strptime(norm_time, fmt).time()
            return datetime(d.year, d.month, d.day, t.hour, t.minute, t.second, tzinfo=_IST)
        except ValueError:
            continue

    return None


# ---------------------------------------------------------------------------
# DB helpers (psycopg sync — mirrors specialist_sync.py pattern)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_penalty via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_penalty", autocommit=False)


def _read_watermark(conn) -> Optional[datetime]:
    """SELECT MAX(updated_at) FROM penalty.event WHERE source='{_SOURCE}'.

    Returns None on first run or full_resync mode.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT MAX(updated_at) FROM penalty.event WHERE source = %s",
            (_SOURCE,),
        )
        row = cur.fetchone()
        return row[0] if row and row[0] else None


def _insert_run(conn, mode: str) -> int:
    """INSERT a new penalty.ingest_run row; return run_id."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO penalty.ingest_run (source, mode, started_at, status)
            VALUES (%s, %s, %s, 'running')
            RETURNING run_id
            """,
            (_SOURCE, mode, now),
        )
        run_id: int = cur.fetchone()[0]
    conn.commit()
    return run_id


def _finalize_run(
    conn,
    run_id: int,
    status: str,
    rows_read: int,
    rows_upserted: int,
    rows_skipped: int,
    rows_unresolved: int,
    error: Optional[str] = None,
) -> None:
    """UPDATE penalty.ingest_run to final state."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE penalty.ingest_run
               SET finished_at     = %s,
                   status          = %s,
                   rows_read       = %s,
                   rows_upserted   = %s,
                   rows_skipped    = %s,
                   rows_unresolved = %s,
                   error           = %s
             WHERE run_id = %s
            """,
            (now, status, rows_read, rows_upserted, rows_skipped, rows_unresolved, error, run_id),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Epoch-days converter (Snowflake PENALTY_DATE is stored as epoch-days int)
# ---------------------------------------------------------------------------


def _epoch_days_to_date(value) -> Optional[date]:
    """Convert Snowflake epoch-days integer to Python date.

    e.g. 19845 → 2024-04-08
    Mirrors _parse_sf_date in snowflake_client.py for small int values.
    """
    if value is None:
        return None
    try:
        n = int(value)
        return date(1970, 1, 1) + timedelta(days=n)
    except (TypeError, ValueError, OverflowError):
        return None


# ---------------------------------------------------------------------------
# Core row processor
# ---------------------------------------------------------------------------


@dataclass
class _PenaltyRow:
    """Validated, mapped row ready for upsert."""

    specialist_id: int
    penalty_date: date
    category: str
    issue_type: str
    reason: str
    points: Optional[int]
    penalty_rs: Optional[int]
    auditor_user_id: Optional[int]
    shift_code: Optional[str]
    shift_observed_at: Optional[datetime]
    extra_remark: Optional[str]
    is_active: bool
    source_natural_id: str
    raw_payload: str  # JSON string


def _build_snowflake_client():
    """Build SnowflakeClient from env vars. Raises ValueError on missing config."""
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


def _process_raw_row(
    raw: tuple,
    columns: list[str],
    coc_rules: dict[str, _IssueTypeRule],
    log: logging.Logger,
) -> Optional[_PenaltyRow]:
    """Map one Snowflake result row → _PenaltyRow, or None if it must be skipped.

    Returns None on unmapped category (caller increments rows_skipped).
    rows_unresolved counted by caller when specialist FK fails at upsert.
    """
    row_dict = dict(zip(columns, raw, strict=False))

    # --- Category mapping ---
    category_raw = row_dict.get("category_raw") or ""
    category = _CATEGORY_MAP.get(category_raw)
    if category is None:
        log.warning(
            "category_unmapped",
            extra={
                "ep_id": row_dict.get("ID"),
                "category_raw": category_raw,
                "specialist_id": row_dict.get("SPECIALIST_ID"),
            },
        )
        return None

    # --- Issue-type mapping: SF UPPERCASE → YAML key → ₹/points ---
    issue_type_raw = (row_dict.get("issue_type_raw") or "").upper()
    yaml_key = _ISSUE_TYPE_SF_TO_YAML.get(issue_type_raw)
    if yaml_key is None:
        # Unknown issue type — store as-is with NULL ₹/points (G-guard: issue-type drift)
        log.warning(
            "issue_type_unknown",
            extra={"ep_id": row_dict.get("ID"), "issue_type_raw": issue_type_raw},
        )
        rule = _IssueTypeRule(penalty_rs=None, penalty_points=None)
    else:
        rule = coc_rules.get(yaml_key, _IssueTypeRule(penalty_rs=None, penalty_points=None))

    # Store issue_type in the canonical Snowflake UPPERCASE form (matches migration CHECK constraints)
    issue_type_canonical = issue_type_raw if issue_type_raw else "UNKNOWN"

    # --- PENALTY_DATE: epoch-days int → date ---
    penalty_date = _epoch_days_to_date(row_dict.get("PENALTY_DATE"))
    if penalty_date is None:
        # Corrupt date — skip row
        log.warning(
            "penalty_date_invalid",
            extra={"ep_id": row_dict.get("ID"), "penalty_date_raw": row_dict.get("PENALTY_DATE")},
        )
        return None

    # --- REMARKS parse ---
    remarks_raw = row_dict.get("REMARKS")
    shift_code, shift_observed_at, extra_remark, parse_err = _parse_remarks(remarks_raw)
    if parse_err:
        log.warning(
            "remarks_parse_failed",
            extra={
                "ep_id": row_dict.get("ID"),
                "reason": parse_err,
            },
        )
        # On failure: store raw REMARKS as extra_remark, NULL parsed fields (per spec)
        extra_remark = remarks_raw
        shift_code = None
        shift_observed_at = None

    # --- is_active: IS_DELETED='true' → False, IS_ACTIVE='true' → True ---
    from src.lib.snowflake_client import _parse_sf_bool  # type: ignore[attr-defined]

    is_deleted = _parse_sf_bool(row_dict.get("IS_DELETED"))
    is_active_sf = _parse_sf_bool(row_dict.get("IS_ACTIVE"))
    is_active = (not is_deleted) and is_active_sf

    # --- auditor ---
    try:
        auditor = int(row_dict.get("CREATED_BY_ID")) if row_dict.get("CREATED_BY_ID") else None
    except (TypeError, ValueError):
        auditor = None

    # --- specialist_id ---
    try:
        specialist_id = int(row_dict["SPECIALIST_ID"])
    except (TypeError, ValueError, KeyError):
        log.warning("specialist_id_invalid", extra={"ep_id": row_dict.get("ID")})
        return None

    return _PenaltyRow(
        specialist_id=specialist_id,
        penalty_date=penalty_date,
        category=category,
        issue_type=issue_type_canonical,
        reason=str(row_dict.get("reason") or ""),
        points=rule.penalty_points,
        penalty_rs=rule.penalty_rs,
        auditor_user_id=auditor,
        shift_code=shift_code,
        shift_observed_at=shift_observed_at,
        extra_remark=extra_remark,
        is_active=is_active,
        source_natural_id=str(row_dict.get("ID", "")),
        raw_payload=json.dumps({str(k): str(v) if v is not None else None for k, v in row_dict.items()}, default=str),
    )


def _upsert_penalty_row(conn, row: _PenaltyRow) -> bool:
    """INSERT … ON CONFLICT (source, source_natural_id) DO UPDATE.

    Returns True on upsert success.
    Raises psycopg.errors.ForeignKeyViolation when specialist_id is not in specialist.master
    (caller catches and increments rows_unresolved).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO penalty.event (
                specialist_id, penalty_date, category, issue_type, reason,
                points, penalty_rs,
                auditor_user_id,
                shift_code, shift_observed_at, extra_remark,
                is_active,
                source, source_natural_id, raw_payload,
                inserted_at, updated_at
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s,
                %s,
                %s, %s, %s,
                %s,
                %s, %s, %s,
                NOW(), NOW()
            )
            -- Post-mig-111: dedupe key is (specialist_id, penalty_date, category, reason).
            -- Scheduler ALWAYS wins (Mohan rule 2026-05-17 Option A) — overrides any
            -- sheet row that landed first for the same violation.
            ON CONFLICT (specialist_id, penalty_date, category, reason) DO UPDATE SET
                issue_type        = EXCLUDED.issue_type,
                points            = EXCLUDED.points,
                penalty_rs        = EXCLUDED.penalty_rs,
                auditor_user_id   = EXCLUDED.auditor_user_id,
                shift_code        = EXCLUDED.shift_code,
                shift_observed_at = EXCLUDED.shift_observed_at,
                extra_remark      = EXCLUDED.extra_remark,
                is_active         = EXCLUDED.is_active,
                source            = EXCLUDED.source,
                source_natural_id = EXCLUDED.source_natural_id,
                raw_payload       = EXCLUDED.raw_payload,
                updated_at        = NOW()
            """,
            (
                row.specialist_id,
                row.penalty_date,
                row.category,
                row.issue_type,
                row.reason,
                row.points,
                row.penalty_rs,
                row.auditor_user_id,
                row.shift_code,
                row.shift_observed_at,
                row.extra_remark,
                row.is_active,
                _SOURCE,
                row.source_natural_id,
                row.raw_payload,
            ),
        )
    return True


# ---------------------------------------------------------------------------
# Main run logic
# ---------------------------------------------------------------------------


def _run(
    mode: str,
    dry_run: bool,
    log: logging.Logger,
) -> PenaltySyncSummary:
    """Core sync logic. Returns a PenaltySyncSummary."""

    rows_read = 0
    rows_upserted = 0
    rows_skipped = 0
    rows_unresolved = 0
    run_id: Optional[int] = None

    # --- Load CoC rules (always — fails fast on missing YAML) ---
    try:
        coc_rules = _load_coc_rules()
    except Exception as exc:
        log.error("coc_rules_load_failed", extra={"reason": str(exc)})
        return PenaltySyncSummary(
            mode=mode,
            status="error",
            error=f"CoC rules load failed: {exc}",
        )

    # --- DB connection ---
    conn = None
    watermark: Optional[datetime] = None

    if not dry_run:
        try:
            conn = _get_pg_conn()
        except Exception as exc:
            log.error("db_connect_failed", extra={"reason": str(exc)})
            return PenaltySyncSummary(
                mode=mode,
                status="error",
                error=f"DB connect failed: {exc}",
            )

        # Determine watermark
        if mode == "full_resync":
            watermark = None
            log.info("run_mode_full_resync")
        else:
            try:
                watermark = _read_watermark(conn)
                log.info(
                    "watermark_read",
                    extra={"watermark": watermark.isoformat() if watermark else "null"},
                )
            except Exception as exc:
                log.warning("watermark_read_failed", extra={"reason": str(exc)})
                watermark = None

        # Record ingest run
        try:
            run_id = _insert_run(conn, mode)
            log.info("run_started", extra={"run_id": run_id, "mode": mode})
        except Exception as exc:
            log.warning("run_insert_failed", extra={"reason": str(exc)})
            run_id = None
    else:
        log.info("dry_run_mode", extra={"mode": mode})

    # --- Build Snowflake query ---
    try:
        sf_client = _build_snowflake_client()
    except ValueError as exc:
        log.error("snowflake_config_missing", extra={"reason": str(exc)})
        _maybe_finalize_run(conn, run_id, "error", 0, 0, 0, 0, str(exc))
        _close(conn)
        return PenaltySyncSummary(
            mode=mode,
            status="error",
            error=f"Snowflake config: {exc}",
        )

    sql = _PENALTY_SQL_BASE.strip()
    if watermark is not None and mode == "nightly":
        # Subtract 1-hour safety lap to catch late-arriving rows
        wm_with_lap = watermark - timedelta(hours=1)
        # Snowflake INSERT_TIMESTAMP is unix epoch seconds (float)
        wm_epoch = wm_with_lap.timestamp()
        sql += _PENALTY_SQL_INCREMENTAL_SUFFIX.format(watermark_epoch=wm_epoch)
        log.info(
            "incremental_watermark_applied",
            extra={
                "watermark": watermark.isoformat(),
                "with_safety_lap": wm_with_lap.isoformat(),
            },
        )

    # --- Fetch from Snowflake ---
    from src.lib.snowflake_client import SnowflakeClientError  # type: ignore[import]

    try:
        result = sf_client.query(sql, timeout_s=120, nocache=True)
        columns = result.columns
        rows_read = result.row_count
        log.info("rows_fetched", extra={"rows_read": rows_read, "elapsed_ms": result.elapsed_ms})
    except SnowflakeClientError as exc:
        log.error("snowflake_query_failed", extra={"reason": str(exc)})
        _maybe_finalize_run(conn, run_id, "error", 0, 0, 0, 0, str(exc))
        _close(conn)
        return PenaltySyncSummary(
            mode=mode,
            status="error",
            error=f"Snowflake query failed: {exc}",
        )
    except Exception as exc:
        log.error("snowflake_unexpected_error", extra={"reason": str(exc)})
        _maybe_finalize_run(conn, run_id, "error", 0, 0, 0, 0, str(exc))
        _close(conn)
        return PenaltySyncSummary(
            mode=mode,
            status="error",
            error=f"Unexpected Snowflake error: {exc}",
        )

    if dry_run:
        log.info(
            "dry_run_complete",
            extra={"rows_read": rows_read, "mode": mode},
        )
        return PenaltySyncSummary(
            mode=mode,
            status="dry_run",
            rows_read=rows_read,
        )

    # --- Process + upsert rows ---
    try:
        import psycopg  # type: ignore[import]

        FKViolation = psycopg.errors.ForeignKeyViolation
    except (ImportError, AttributeError):
        FKViolation = Exception  # fallback for test environments without psycopg

    for raw_row in result.rows:
        mapped = _process_raw_row(raw_row, columns, coc_rules, log)
        if mapped is None:
            rows_skipped += 1
            continue

        try:
            _upsert_penalty_row(conn, mapped)
            conn.commit()
            rows_upserted += 1
        except FKViolation:
            # specialist_id not in specialist.master — log + count, continue
            conn.rollback()
            rows_unresolved += 1
            log.warning(
                "specialist_id_not_in_master",
                extra={
                    "source_natural_id": mapped.source_natural_id,
                    "specialist_id": mapped.specialist_id,
                },
            )
        except Exception as exc:
            conn.rollback()
            rows_skipped += 1
            log.warning(
                "upsert_failed",
                extra={
                    "source_natural_id": mapped.source_natural_id,
                    "reason": str(exc),
                },
            )

    # --- Finalize run ---
    final_status = "ok" if rows_unresolved == 0 and rows_skipped == 0 else "partial"
    _maybe_finalize_run(
        conn,
        run_id,
        final_status,
        rows_read,
        rows_upserted,
        rows_skipped,
        rows_unresolved,
    )
    _close(conn)

    log.info(
        "run_completed",
        extra={
            "mode": mode,
            "status": final_status,
            "rows_read": rows_read,
            "rows_upserted": rows_upserted,
            "rows_skipped": rows_skipped,
            "rows_unresolved": rows_unresolved,
        },
    )

    return PenaltySyncSummary(
        mode=mode,
        status=final_status,
        run_id=run_id,
        rows_read=rows_read,
        rows_upserted=rows_upserted,
        rows_skipped=rows_skipped,
        rows_unresolved=rows_unresolved,
    )


def _maybe_finalize_run(conn, run_id, status, rows_read, rows_upserted, rows_skipped, rows_unresolved, error=None):
    if conn and run_id:
        try:
            _finalize_run(conn, run_id, status, rows_read, rows_upserted, rows_skipped, rows_unresolved, error)
        except Exception:
            pass


def _close(conn):
    if conn:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="penalty-sync-scheduler",
    help="Nightly ingest of SPECIALIST_PENALTY from Scheduler into penalty.event. See plan §18.7.1.",
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "nightly",
        help="nightly | full_resync",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse + validate only; no DB writes. Always exits 0.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="Logging level: DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Nightly ingest of SPECIALIST_PENALTY from Scheduler into penalty.event."""
    log = setup_worker_logging("penalty-sync-scheduler")

    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"nightly", "full_resync"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = PenaltySyncSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    log.info(
        "penalty_sync_start",
        extra={"mode": mode, "dry_run": dry_run},
    )

    summary = _run(mode=mode, dry_run=dry_run, log=log)

    if summary.status == "error":
        log.error("penalty_sync_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info("penalty_sync_ok", extra={"status": summary.status, "rows_upserted": summary.rows_upserted})
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
