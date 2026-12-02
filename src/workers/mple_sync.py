"""
mple-sync worker — FieldSpecialist training data ingest from Mple AI CSV exports.

Run-log decision: option (a) — training.ingest_run (see migration 032).
Each run is logged with source, mode, row counts, and status. Keeps the
training domain self-contained; penalty.ingest_run is penalty-only.

Source: CSV files written by the sibling `mple-puller` repo.
  • all_courses_all_employees.csv   — aggregate (one row per employee × course)
  • history_<type>.csv              — per-attempt (one row per attempt)
    Supported types: roleplay | coach | assessment | activity | evaluations

Bridge: employee_code (Mple) → specialist.master.emp_id → specialist_id (BIGINT).
Normalize: strip whitespace + uppercase on both sides before matching.
Unresolved bridge → WARN log + rows_unresolved++, row skipped.

Upsert conflict key: UNIQUE (specialist_id, course_id, COALESCE(started_at, assigned_at)).
Idempotent: running the same CSV twice produces the same final row count.

Empty data dir or missing CSVs → INFO log + exit 0.
mple-puller scaffold may have no data yet — this is a normal startup state.

course_kind derivation:
  all_courses_all_employees.csv  → 'course'
  history_roleplay.csv           → 'roleplay'
  history_coach.csv              → 'coach'
  history_assessment.csv         → 'assessment'
  history_activity.csv           → 'activity'
  history_evaluations.csv        → 'recertification'

status derivation (aggregate CSV):
  is_completed == 'True' (case-insensitive) → 'completed'
  training_assigned == 'True' AND not completed → 'in_progress'
  else → 'assigned'

Schedule: nightly 05:00 IST (after mat-view refresh at 04:30, specialist_sync at 04:00).

Exit codes (per LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import MpleSyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SCHEDULE_IST = "05:00"

# Default location of mple-puller CSV exports.
# Override via MPLE_PULLER_DATA_DIR env var.
_DEFAULT_DATA_DIR = Path.home() / "code workshop" / "claude projects" / "NorthstarOps" / "mple-puller" / "data"

# Filename → course_kind
_AGGREGATE_FILENAME = "all_courses_all_employees.csv"
_HISTORY_FILENAME_PREFIX = "history_"
_HISTORY_KIND_MAP: dict[str, str] = {
    "roleplay": "roleplay",
    "coach": "coach",
    "assessment": "assessment",
    "activity": "activity",
    "evaluations": "recertification",
}

# Aggregate CSV column names (verified from mple-puller data/ header 2026-05-12)
_AGG_COL_EMPLOYEE_CODE = "employee_code"
_AGG_COL_TRAINING_ID = "training_id"
_AGG_COL_TRAINING_TITLE = "training_title"
_AGG_COL_TRAINING_ASSIGNED = "training_assigned"
_AGG_COL_TRAINING_ASSIGNED_DATE = "training_assigned_date"
_AGG_COL_IS_COMPLETED = "is_completed"
_AGG_COL_MAX_ASSESSMENT_SCORE = "max_assessment_score"
_AGG_COL_MAX_ROLEPLAY_SCORE = "max_roleplay_score"
_AGG_COL_MAX_COACH_SCORE = "max_coach_score"
_AGG_COL_MAX_ACTIVITY_SCORE = "max_activity_score"
_AGG_COL_MAX_INTERVIEW_SCORE = "max_interview_score"

# Minimum required columns for aggregate CSV
_AGG_REQUIRED_COLS = {
    _AGG_COL_EMPLOYEE_CODE,
    _AGG_COL_TRAINING_ID,
    _AGG_COL_TRAINING_TITLE,
    _AGG_COL_IS_COMPLETED,
}

# History CSV has variable columns depending on attempt type.
# Bridge column is common across all history types.
_HIST_COL_EMPLOYEE_CODE = "employee_code"
_HIST_COL_COURSE_ID = "training_id"
_HIST_COL_COURSE_NAME = "training_title"
_HIST_COL_ASSIGNED_DATE = "training_assigned_date"
_HIST_COL_COMPLETED_DATE = "completed_date"
_HIST_COL_STARTED_DATE = "started_date"
_HIST_COL_PRE_SCORE = "pre_score"
_HIST_COL_POST_SCORE = "post_score"
_HIST_COL_SCORE = "score"

_HIST_REQUIRED_COLS = {
    _HIST_COL_EMPLOYEE_CODE,
    _HIST_COL_COURSE_ID,
    _HIST_COL_COURSE_NAME,
}


# ---------------------------------------------------------------------------
# DB helpers (psycopg sync — same pattern as penalty_sync_scheduler)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _insert_run(conn, source: str, mode: str) -> int:
    """INSERT a new training.ingest_run row; return run_id."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO training.ingest_run (source, mode, started_at, status)
            VALUES (%s, %s, %s, 'running')
            RETURNING run_id
            """,
            (source, mode, now),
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
    """UPDATE training.ingest_run to final state."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE training.ingest_run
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
# Bridge: employee_code → specialist_id
# ---------------------------------------------------------------------------


def _build_bridge(conn) -> dict[str, int]:
    """Load the full employee_code → specialist_id map from specialist.master.

    Normalizes: strip whitespace + uppercase on both sides (Mple gotcha #4).
    Returns {normalized_employee_code: specialist_id (BIGINT)}.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT emp_id, specialist_id
            FROM specialist.master
            WHERE emp_id IS NOT NULL
              AND is_deleted = FALSE
            """
        )
        rows = cur.fetchall()
    bridge: dict[str, int] = {}
    for emp_id, specialist_id in rows:
        if emp_id:
            key = str(emp_id).strip().upper()
            bridge[key] = int(specialist_id)
    return bridge


def _resolve_specialist_id(employee_code: str, bridge: dict[str, int]) -> Optional[int]:
    """Normalize employee_code and look up specialist_id from bridge map.

    Returns None if unresolved.
    """
    if not employee_code:
        return None
    key = str(employee_code).strip().upper()
    return bridge.get(key)


# ---------------------------------------------------------------------------
# CSV discovery
# ---------------------------------------------------------------------------


@dataclass
class _CsvFile:
    path: Path
    course_kind: str
    source_label: str  # 'mple_csv:aggregate' or 'mple_csv:history_<type>'


def _discover_csv_files(data_dir: Path, log: logging.Logger) -> list[_CsvFile]:
    """Find aggregate + history CSVs in data_dir.

    Returns empty list (not error) if dir is missing or has no matching files.
    """
    if not data_dir.exists():
        # PII/deploy pass-2 fix: was INFO (silent in journalctl filters).
        # Promote to WARNING so the missing-data-dir state surfaces in monitoring
        # while Mple API ramp is pending (M5 deferred). When Mple ships, this
        # path retires — switch to ERROR + non-zero exit at that point.
        log.warning(
            "data_dir_missing",
            extra={"data_dir": str(data_dir)},
        )
        return []

    found: list[_CsvFile] = []

    # Aggregate
    agg_path = data_dir / _AGGREGATE_FILENAME
    if agg_path.exists():
        found.append(
            _CsvFile(
                path=agg_path,
                course_kind="course",
                source_label="mple_csv:aggregate",
            )
        )
    else:
        log.info("aggregate_csv_not_found", extra={"path": str(agg_path)})

    # History files: history_<type>.csv
    for type_name, kind in _HISTORY_KIND_MAP.items():
        hist_path = data_dir / f"{_HISTORY_FILENAME_PREFIX}{type_name}.csv"
        if hist_path.exists():
            found.append(
                _CsvFile(
                    path=hist_path,
                    course_kind=kind,
                    source_label=f"mple_csv:history_{type_name}",
                )
            )

    if not found:
        log.info("no_csv_files_found", extra={"data_dir": str(data_dir)})

    return found


# ---------------------------------------------------------------------------
# Row mapping
# ---------------------------------------------------------------------------


def _parse_iso_dt(value: str) -> Optional[datetime]:
    """Parse ISO 8601 timestamp string → UTC-aware datetime; None on failure."""
    if not value or not value.strip():
        return None
    v = value.strip().rstrip("Z")
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(v, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _derive_status_aggregate(row: dict[str, str]) -> str:
    """Derive training.event.status from aggregate CSV row.

    is_completed True → 'completed'
    training_assigned True (not yet completed) → 'in_progress'
    else → 'assigned'
    """
    is_completed = row.get(_AGG_COL_IS_COMPLETED, "").strip().lower()
    if is_completed == "true":
        return "completed"
    training_assigned = row.get(_AGG_COL_TRAINING_ASSIGNED, "").strip().lower()
    if training_assigned == "true":
        return "in_progress"
    return "assigned"


def _derive_status_history(row: dict[str, str]) -> str:
    """Derive training.event.status from history CSV row.

    Completed date present → 'completed'.
    Score present (attempt made) → 'in_progress'.
    else → 'assigned'.
    """
    completed = row.get(_HIST_COL_COMPLETED_DATE, "").strip()
    if completed:
        return "completed"
    score = row.get(_HIST_COL_SCORE, row.get(_HIST_COL_POST_SCORE, "")).strip()
    if score:
        return "in_progress"
    return "assigned"


def _parse_numeric(value: str) -> Optional[float]:
    if not value or not value.strip():
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


@dataclass
class _TrainingRow:
    """Mapped row ready for upsert into training.event."""

    specialist_id: int  # BIGINT — verified per instructions
    course_id: str
    course_name: str
    course_kind: str
    assigned_at: Optional[datetime]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    preeval_score: Optional[float]
    posteval_score: Optional[float]
    next_refresher_at: Optional[datetime]  # DATE in schema, stored as datetime here
    status: str
    raw_payload: str  # JSON string of original row dict
    source_pull_id: str  # stable hash of (csv_file_stem + employee_code + course_id)


def _make_source_pull_id(file_stem: str, employee_code: str, course_id: str) -> str:
    """Stable, collision-resistant identifier for a source row.

    Used for dedup bookkeeping in logs; NOT the DB unique key (which is
    UNIQUE (specialist_id, course_id, COALESCE(started_at, assigned_at))).
    """
    raw = f"{file_stem}|{employee_code}|{course_id}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _map_aggregate_row(
    row: dict[str, str],
    bridge: dict[str, int],
    csv_file: _CsvFile,
    log: logging.Logger,
) -> Optional[_TrainingRow]:
    """Map one row from all_courses_all_employees.csv → _TrainingRow.

    Returns None if required fields are missing or bridge lookup fails.
    """
    employee_code = row.get(_AGG_COL_EMPLOYEE_CODE, "").strip()
    course_id = row.get(_AGG_COL_TRAINING_ID, "").strip()
    course_name = row.get(_AGG_COL_TRAINING_TITLE, "").strip()

    if not employee_code or not course_id or not course_name:
        log.warning(
            "aggregate_row_missing_required_field",
            extra={
                "employee_code": employee_code,
                "course_id": course_id,
                "course_name": course_name,
            },
        )
        return None

    specialist_id = _resolve_specialist_id(employee_code, bridge)
    if specialist_id is None:
        log.warning(
            "employee_code_unresolved",
            extra={"employee_code": employee_code, "course_id": course_id},
        )
        return None  # caller counts as rows_unresolved

    assigned_at = _parse_iso_dt(row.get(_AGG_COL_TRAINING_ASSIGNED_DATE, ""))
    completed_at_str = row.get(_AGG_COL_IS_COMPLETED, "").strip().lower()
    completed_at = assigned_at if completed_at_str == "true" else None
    # Aggregate CSV has no per-row completion timestamp; assigned_at used as proxy
    # when completed. This is acceptable — aggregate grain is (employee × course), not attempt.

    preeval_score = _parse_numeric(row.get(_AGG_COL_MAX_ASSESSMENT_SCORE, ""))
    posteval_score = _parse_numeric(
        row.get(_AGG_COL_MAX_ROLEPLAY_SCORE, "")
        or row.get(_AGG_COL_MAX_COACH_SCORE, "")
        or row.get(_AGG_COL_MAX_ACTIVITY_SCORE, "")
        or row.get(_AGG_COL_MAX_INTERVIEW_SCORE, "")
    )

    status = _derive_status_aggregate(row)
    source_pull_id = _make_source_pull_id(csv_file.path.stem, employee_code, course_id)

    return _TrainingRow(
        specialist_id=specialist_id,
        course_id=course_id,
        course_name=course_name,
        course_kind=csv_file.course_kind,  # always 'course' for aggregate
        assigned_at=assigned_at,
        started_at=None,  # aggregate CSV has no per-attempt start time
        completed_at=completed_at,
        preeval_score=preeval_score,
        posteval_score=posteval_score,
        next_refresher_at=None,
        status=status,
        raw_payload=json.dumps(row, default=str),
        source_pull_id=source_pull_id,
    )


def _map_history_row(
    row: dict[str, str],
    bridge: dict[str, int],
    csv_file: _CsvFile,
    log: logging.Logger,
) -> Optional[_TrainingRow]:
    """Map one row from history_<type>.csv → _TrainingRow.

    Returns None if required fields are missing or bridge lookup fails.
    """
    employee_code = row.get(_HIST_COL_EMPLOYEE_CODE, "").strip()
    course_id = row.get(_HIST_COL_COURSE_ID, "").strip()
    course_name = row.get(_HIST_COL_COURSE_NAME, "").strip()

    if not employee_code or not course_id:
        log.warning(
            "history_row_missing_required_field",
            extra={"employee_code": employee_code, "course_id": course_id},
        )
        return None

    specialist_id = _resolve_specialist_id(employee_code, bridge)
    if specialist_id is None:
        log.warning(
            "employee_code_unresolved",
            extra={"employee_code": employee_code, "course_id": course_id},
        )
        return None

    assigned_at = _parse_iso_dt(row.get(_HIST_COL_ASSIGNED_DATE, ""))
    started_at = _parse_iso_dt(row.get(_HIST_COL_STARTED_DATE, ""))
    completed_at = _parse_iso_dt(row.get(_HIST_COL_COMPLETED_DATE, ""))

    preeval_score = _parse_numeric(row.get(_HIST_COL_PRE_SCORE, ""))
    posteval_score = _parse_numeric(row.get(_HIST_COL_POST_SCORE, "") or row.get(_HIST_COL_SCORE, ""))

    status = _derive_status_history(row)
    source_pull_id = _make_source_pull_id(csv_file.path.stem, employee_code, course_id)

    return _TrainingRow(
        specialist_id=specialist_id,
        course_id=course_id,
        course_name=course_name or f"course:{course_id}",
        course_kind=csv_file.course_kind,
        assigned_at=assigned_at,
        started_at=started_at,
        completed_at=completed_at,
        preeval_score=preeval_score,
        posteval_score=posteval_score,
        next_refresher_at=None,
        status=status,
        raw_payload=json.dumps(row, default=str),
        source_pull_id=source_pull_id,
    )


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------


_UPSERT_SQL = """
INSERT INTO training.event (
    specialist_id,
    course_id,
    course_name,
    course_kind,
    assigned_at,
    started_at,
    completed_at,
    preeval_score,
    posteval_score,
    next_refresher_at,
    status,
    raw_payload,
    source_pull_id,
    inserted_at
) VALUES (
    %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    %s,
    %s, %s,
    NOW()
)
ON CONFLICT (specialist_id, course_id, COALESCE(started_at, assigned_at)) DO UPDATE SET
    course_name       = EXCLUDED.course_name,
    course_kind       = EXCLUDED.course_kind,
    assigned_at       = EXCLUDED.assigned_at,
    completed_at      = EXCLUDED.completed_at,
    preeval_score     = EXCLUDED.preeval_score,
    posteval_score    = EXCLUDED.posteval_score,
    next_refresher_at = EXCLUDED.next_refresher_at,
    status            = EXCLUDED.status,
    raw_payload       = EXCLUDED.raw_payload,
    source_pull_id    = EXCLUDED.source_pull_id
"""


def _upsert_training_row(conn, row: _TrainingRow) -> None:
    """INSERT … ON CONFLICT DO UPDATE into training.event.

    Raises psycopg.errors.ForeignKeyViolation if specialist_id not in specialist.master
    (bridge map is built from is_deleted=FALSE; still possible for brand-new or
    recently-deleted FieldSpecialist in an edge race; caller catches and counts).
    """
    next_refresher_date = row.next_refresher_at.date() if row.next_refresher_at else None
    with conn.cursor() as cur:
        cur.execute(
            _UPSERT_SQL,
            (
                row.specialist_id,
                row.course_id,
                row.course_name,
                row.course_kind,
                row.assigned_at,
                row.started_at,
                row.completed_at,
                row.preeval_score,
                row.posteval_score,
                next_refresher_date,
                row.status,
                row.raw_payload,
                row.source_pull_id,
            ),
        )


# ---------------------------------------------------------------------------
# CSV processing loop
# ---------------------------------------------------------------------------


def _process_csv_file(
    csv_file: _CsvFile,
    bridge: dict[str, int],
    conn,
    run_id: Optional[int],
    mode: str,
    dry_run: bool,
    log: logging.Logger,
) -> tuple[int, int, int, int]:
    """Read and process one CSV file.

    Returns (rows_read, rows_upserted, rows_skipped, rows_unresolved).
    rows_unresolved = bridge misses (employee_code not in specialist.master).
    rows_skipped    = required field missing (bad/empty rows).
    """
    rows_read = 0
    rows_upserted = 0
    rows_skipped = 0
    rows_unresolved = 0

    is_aggregate = csv_file.path.name == _AGGREGATE_FILENAME

    try:
        import psycopg  # type: ignore[import]

        FKViolation = psycopg.errors.ForeignKeyViolation
    except (ImportError, AttributeError):
        FKViolation = Exception

    try:
        with csv_file.path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for raw_row in reader:
                rows_read += 1

                if is_aggregate:
                    mapped = _map_aggregate_row(raw_row, bridge, csv_file, log)
                else:
                    mapped = _map_history_row(raw_row, bridge, csv_file, log)

                if mapped is None:
                    # Distinguish bridge miss vs field miss by checking employee_code present
                    emp_code = raw_row.get(
                        _AGG_COL_EMPLOYEE_CODE if is_aggregate else _HIST_COL_EMPLOYEE_CODE, ""
                    ).strip()
                    course_id = raw_row.get(_AGG_COL_TRAINING_ID if is_aggregate else _HIST_COL_COURSE_ID, "").strip()
                    if emp_code and course_id:
                        # Both keys present → bridge miss
                        rows_unresolved += 1
                    else:
                        # Missing required field
                        rows_skipped += 1
                    continue

                if dry_run:
                    rows_upserted += 1  # count as "would upsert"
                    continue

                try:
                    _upsert_training_row(conn, mapped)
                    conn.commit()
                    rows_upserted += 1
                except FKViolation:
                    conn.rollback()
                    rows_unresolved += 1
                    log.warning(
                        "specialist_id_not_in_master_fk",
                        extra={
                            "specialist_id": mapped.specialist_id,
                            "source_pull_id": mapped.source_pull_id,
                        },
                    )
                except Exception as exc:
                    conn.rollback()
                    rows_skipped += 1
                    log.warning(
                        "upsert_failed",
                        extra={
                            "source_pull_id": mapped.source_pull_id,
                            "reason": str(exc),
                        },
                    )

    except OSError as exc:
        log.error(
            "csv_read_error",
            extra={"path": str(csv_file.path), "reason": str(exc)},
        )
        rows_skipped += max(0, rows_read - rows_upserted - rows_skipped - rows_unresolved)

    log.info(
        "csv_processed",
        extra={
            "path": str(csv_file.path),
            "source": csv_file.source_label,
            "course_kind": csv_file.course_kind,
            "rows_read": rows_read,
            "rows_upserted": rows_upserted,
            "rows_skipped": rows_skipped,
            "rows_unresolved": rows_unresolved,
        },
    )
    return rows_read, rows_upserted, rows_skipped, rows_unresolved


# ---------------------------------------------------------------------------
# Core run logic
# ---------------------------------------------------------------------------


def _run(
    mode: str,
    data_dir: Path,
    dry_run: bool,
    log: logging.Logger,
) -> "MpleSyncSummary":
    """Core sync logic. Returns MpleSyncSummary."""

    total_rows_read = 0
    total_rows_upserted = 0
    total_rows_skipped = 0
    total_rows_unresolved = 0

    # --- Discover CSV files ---
    csv_files = _discover_csv_files(data_dir, log)
    if not csv_files:
        log.info("mple_sync_no_files", extra={"data_dir": str(data_dir), "mode": mode})
        return MpleSyncSummary(
            mode=mode,
            status="ok",
            files_processed=0,
            rows_read=0,
            rows_upserted=0,
            rows_skipped=0,
            rows_unresolved=0,
        )

    # --- DB connection ---
    conn = None
    run_id: Optional[int] = None

    if not dry_run:
        try:
            conn = _get_pg_conn()
        except Exception as exc:
            log.error("db_connect_failed", extra={"reason": str(exc)})
            return MpleSyncSummary(
                mode=mode,
                status="error",
                error=f"DB connect failed: {exc}",
            )

        # Record ingest run (one aggregate run for the whole batch)
        try:
            run_id = _insert_run(conn, "mple_csv:batch", mode)
            log.info("run_started", extra={"run_id": run_id, "mode": mode})
        except Exception as exc:
            log.warning("run_insert_failed", extra={"reason": str(exc)})
            run_id = None

        # Build bridge map
        try:
            bridge = _build_bridge(conn)
            log.info("bridge_loaded", extra={"bridge_size": len(bridge)})
        except Exception as exc:
            log.error("bridge_build_failed", extra={"reason": str(exc)})
            _maybe_finalize_run(conn, run_id, "error", 0, 0, 0, 0, str(exc))
            _close(conn)
            return MpleSyncSummary(
                mode=mode,
                status="error",
                error=f"Bridge build failed: {exc}",
            )
    else:
        log.info("dry_run_mode", extra={"mode": mode, "files": len(csv_files)})
        # In dry_run we still parse CSVs but need a bridge; use empty map.
        # This means all rows will count as "would-upsert" only if already in bridge.
        # For dry_run accuracy, attempt to build bridge if DB is available; else empty.
        try:
            conn = _get_pg_conn()
            bridge = _build_bridge(conn)
            _close(conn)
            conn = None
        except Exception:
            bridge = {}

    # --- Process each CSV ---
    for csv_file in csv_files:
        r, u, sk, un = _process_csv_file(
            csv_file=csv_file,
            bridge=bridge,
            conn=conn,
            run_id=run_id,
            mode=mode,
            dry_run=dry_run,
            log=log,
        )
        total_rows_read += r
        total_rows_upserted += u
        total_rows_skipped += sk
        total_rows_unresolved += un

    if dry_run:
        return MpleSyncSummary(
            mode=mode,
            status="dry_run",
            files_processed=len(csv_files),
            rows_read=total_rows_read,
            rows_upserted=total_rows_upserted,
            rows_skipped=total_rows_skipped,
            rows_unresolved=total_rows_unresolved,
        )

    # --- Finalize run ---
    final_status = "ok" if total_rows_unresolved == 0 and total_rows_skipped == 0 else "partial"
    _maybe_finalize_run(
        conn,
        run_id,
        final_status,
        total_rows_read,
        total_rows_upserted,
        total_rows_skipped,
        total_rows_unresolved,
    )
    _close(conn)

    log.info(
        "mple_sync_completed",
        extra={
            "mode": mode,
            "status": final_status,
            "files_processed": len(csv_files),
            "rows_read": total_rows_read,
            "rows_upserted": total_rows_upserted,
            "rows_skipped": total_rows_skipped,
            "rows_unresolved": total_rows_unresolved,
        },
    )

    return MpleSyncSummary(
        mode=mode,
        status=final_status,
        run_id=run_id,
        files_processed=len(csv_files),
        rows_read=total_rows_read,
        rows_upserted=total_rows_upserted,
        rows_skipped=total_rows_skipped,
        rows_unresolved=total_rows_unresolved,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="mple-sync",
    help=(
        "Nightly ingest of Mple AI CSV exports into training.event. "
        "Reads all_courses_all_employees.csv + history_<type>.csv from MPLE_PULLER_DATA_DIR."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "nightly",
        help="nightly | full_resync",
    ),
    data_dir: str = typer.Option(
        "",
        "--data-dir",
        help=(
            "Path to mple-puller data/ directory. "
            "Defaults to MPLE_PULLER_DATA_DIR env var or ~/.../mple-puller/data."
        ),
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
    """Nightly ingest of Mple AI CSV exports into training.event."""
    log = setup_worker_logging("mple-sync")

    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"nightly", "full_resync"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = MpleSyncSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Resolve data_dir: CLI arg > env var > default
    resolved_dir = Path(data_dir) if data_dir else Path(os.environ.get("MPLE_PULLER_DATA_DIR", str(_DEFAULT_DATA_DIR)))

    log.info(
        "mple_sync_start",
        extra={"mode": mode, "dry_run": dry_run, "data_dir": str(resolved_dir)},
    )

    summary = _run(mode=mode, data_dir=resolved_dir, dry_run=dry_run, log=log)

    if summary.status == "error":
        log.error("mple_sync_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info(
        "mple_sync_ok",
        extra={"status": summary.status, "rows_upserted": summary.rows_upserted},
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
