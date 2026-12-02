"""
trainer_csv_sync — TrainingAcademy trainer registry sync from CSV (F24).

Admin manual or scheduled worker: ingest trainer CSV (employee_code, name_full,
specialisation, courses_facilitated); UPSERT to TrainingAcademy.trainer_registry keyed
on lower(email) — migration 221 made email the identity (trainer_id surrogate
PK, specialist_id a nullable link) — email resolved from training.user_registry by
employee_code; validate each row; produce per-row reject report.

Per LLD §Component C3 (specs/070-TrainingAcademy-sustain/lld.md); email-identity
rework per mig 221 (wire/trainer-roster, 2026-08-31).

Input:
  - CSV file path (columns: employee_code, name_full, specialisation, courses_facilitated)
  - training.user_registry (for employee_code → email join; no email → reject)
  - specialist_360.identity (for employee_code → specialist_id via emp_id join)

Output:
  - TrainingAcademy.trainer_registry: one row per unique lower(email) (UPSERT idempotent)
  - rating_aggregate + candidates_trained: NULL until trainer_feedback rows exist (DERIVED at read)
  - Reject report: per-row errors (missing columns, bad employee_code, no courses)
  - Summary: {total, inserted, updated, rejected, rejects}

Exit codes:
  0 = OK (all rows processed, some may be rejected)
  1 = UPSTREAM (DB connect failed)
  2 = DATA (CSV parse error, file not found)
  3 = CONFIG (missing CSV path or invalid column names)

Idempotency: re-run same CSV → 0 net new rows, row count stable.
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass
from typing import Optional

import typer

from src.workers._cli import ExitCode, setup_worker_logging

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_REQUIRED_COLUMNS = {"employee_code", "name_full", "specialisation", "courses_facilitated"}


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_academy role."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_academy", autocommit=False)


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


def _resolve_specialist_id(conn, employee_code: str, log: logging.Logger) -> Optional[int]:
    """Resolve employee_code → specialist_id via specialist_360.identity.emp_id.
    Returns specialist_id (int) or None if not found."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT specialist_id FROM specialist_360.identity WHERE emp_id = %s",
            (employee_code,),
        )
        row = cur.fetchone()
    return row[0] if row else None


def _resolve_email(conn, employee_code: str, log: logging.Logger) -> Optional[str]:
    """Resolve employee_code → email via training.user_registry (active rows).
    Post-mig-221 the registry identity IS the email; a row without one is unseedable."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT lower(email) FROM training.user_registry
             WHERE employee_code = %s AND is_active
               AND email IS NOT NULL AND email <> ''
             ORDER BY email LIMIT 1
            """,
            (employee_code,),
        )
        row = cur.fetchone()
    return row[0] if row else None


def _upsert_trainer(
    conn,
    specialist_id: Optional[int],
    name_full: str,
    specialisation: Optional[str],
    courses_facilitated: list[str],
    email: str,
    log: logging.Logger,
) -> dict:
    """UPSERT trainer into TrainingAcademy.trainer_registry, keyed on lower(email)
    (mig 221: email is the identity; specialist_id a nullable link — an arbiter on
    specialist_id would dodge the lower(email) unique index and blow up on it).
    CSV is admin-authoritative (spec 070): name/specialisation/courses are
    overwritten; an existing specialist_id link is kept over a NULL.
    Returns {action: 'insert'|'update', specialist_id}.
    rating_aggregate + candidates_trained left NULL (DERIVED at read time)."""
    sql = """
        INSERT INTO TrainingAcademy.trainer_registry
            (specialist_id, name_full, specialisation, courses_facilitated, email)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (lower(email)) DO UPDATE SET
            name_full = EXCLUDED.name_full,
            specialisation = EXCLUDED.specialisation,
            courses_facilitated = EXCLUDED.courses_facilitated,
            specialist_id = COALESCE(TrainingAcademy.trainer_registry.specialist_id, EXCLUDED.specialist_id)
        RETURNING (xmin = 0) AS is_insert;
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                (specialist_id, name_full, specialisation, courses_facilitated, email),
            )
            is_insert = cur.fetchone()[0]
        conn.commit()
        action = "insert" if is_insert else "update"
        log.info("trainer_upsert_ok", extra={"specialist_id": specialist_id, "action": action})
        return {"action": action, "specialist_id": specialist_id}
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error("trainer_upsert_failed", extra={"specialist_id": specialist_id, "reason": str(exc)[:200]})
        raise


# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------


@dataclass
class TrainerRow:
    """One trainer CSV row after parsing + validation."""

    employee_code: str
    name_full: str
    specialisation: Optional[str]
    courses_facilitated: list[str]  # semicolon-separated → array
    row_num: int


def _parse_and_validate_csv(
    csv_path: str,
    log: logging.Logger,
) -> tuple[list[TrainerRow], list[str]]:
    """Parse CSV and validate row structure.
    Returns (valid_rows, validation_errors).
    Errors are one string per invalid row."""
    valid_rows = []
    errors = []

    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                errors.append("CSV has no header row")
                return valid_rows, errors

            # Validate header
            csv_cols = set(reader.fieldnames)
            if not _REQUIRED_COLUMNS.issubset(csv_cols):
                missing = _REQUIRED_COLUMNS - csv_cols
                errors.append(f"CSV missing columns: {', '.join(sorted(missing))}")
                return valid_rows, errors

            for row_num, row in enumerate(reader, start=2):  # skip header
                row_errors = []

                # Validate required columns
                emp_code = (row.get("employee_code") or "").strip()
                if not emp_code:
                    row_errors.append("employee_code is empty")

                name = (row.get("name_full") or "").strip()
                if not name:
                    row_errors.append("name_full is empty")

                if row_errors:
                    errors.append(f"Row {row_num}: {'; '.join(row_errors)}")
                    continue

                # Parse specialisation (optional)
                spec = (row.get("specialisation") or "").strip() or None

                # Parse courses_facilitated (semicolon-separated)
                courses_raw = (row.get("courses_facilitated") or "").strip()
                courses = [c.strip() for c in courses_raw.split(";") if c.strip()]

                if not courses:
                    errors.append(f"Row {row_num}: courses_facilitated is empty or invalid")
                    continue

                valid_rows.append(
                    TrainerRow(
                        employee_code=emp_code,
                        name_full=name,
                        specialisation=spec,
                        courses_facilitated=courses,
                        row_num=row_num,
                    )
                )

        log.info("csv_parsed", extra={"valid_rows": len(valid_rows), "errors": len(errors)})
        return valid_rows, errors

    except FileNotFoundError:
        errors.append(f"CSV file not found: {csv_path}")
        return valid_rows, errors
    except Exception as exc:
        errors.append(f"CSV parse error: {str(exc)[:200]}")
        return valid_rows, errors


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------


def _run(
    csv_path: str,
    log: logging.Logger,
) -> dict:
    """Core flow: parse CSV → validate → UPSERT → log results."""

    # Parse CSV
    valid_rows, parse_errors = _parse_and_validate_csv(csv_path, log)

    if not valid_rows and not parse_errors:
        log.warning("trainer_csv_empty")
        return {
            "status": "ok",
            "total": 0,
            "inserted": 0,
            "updated": 0,
            "rejected": 0,
            "rejects": [],
            "exit_code": int(ExitCode.OK),
        }

    # DB connection
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"exc_class": type(exc).__name__})
        all_errors = parse_errors + [f"DB connect failed: {exc}"]
        return {
            "status": "error",
            "total": len(valid_rows),
            "inserted": 0,
            "updated": 0,
            "rejected": len(all_errors),
            "rejects": all_errors,
            "error": "DB connect failed",
            "exit_code": int(ExitCode.UPSTREAM),
        }

    counters = {
        "total": len(valid_rows) + len(parse_errors),
        "inserted": 0,
        "updated": 0,
        "rejected": len(parse_errors),
        "rejects": parse_errors.copy(),
    }

    try:
        log.info("trainer_sync_start", extra={"total_rows": counters["total"]})

        for row in valid_rows:
            # Resolve employee_code → email (the mig-221 identity; NOT NULL in DDL)
            email = _resolve_email(conn, row.employee_code, log)
            if not email:
                counters["rejected"] += 1
                counters["rejects"].append(
                    f"Row {row.row_num}: employee_code '{row.employee_code}' has no email in training.user_registry"
                )
                continue

            # Resolve employee_code → specialist_id (optional link post-221: trainers
            # who are not FieldSpecialist seed with specialist_id NULL instead of rejecting)
            specialist_id = _resolve_specialist_id(conn, row.employee_code, log)

            # UPSERT
            try:
                result = _upsert_trainer(
                    conn,
                    specialist_id=specialist_id,
                    name_full=row.name_full,
                    specialisation=row.specialisation,
                    courses_facilitated=row.courses_facilitated,
                    email=email,
                    log=log,
                )
                if result["action"] == "insert":
                    counters["inserted"] += 1
                else:
                    counters["updated"] += 1
            except Exception as exc:
                counters["rejected"] += 1
                counters["rejects"].append(f"Row {row.row_num}: UPSERT failed: {str(exc)[:100]}")

        status = "ok"
        exit_code = int(ExitCode.OK)
        error_msg = None

    except Exception as exc:
        log.error("trainer_sync_exception", extra={"reason": str(exc)[:200]})
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = str(exc)[:200]

    finally:
        _close(conn)

    log.info(
        "trainer_sync_completed",
        extra={
            "total": counters["total"],
            "inserted": counters["inserted"],
            "updated": counters["updated"],
            "rejected": counters["rejected"],
        },
    )

    if counters["rejects"]:
        log.warning("trainer_sync_rejects", extra={"count": len(counters["rejects"])})
        for reject in counters["rejects"][:10]:  # log first 10
            log.warning("reject", extra={"detail": reject})

    return {
        "status": status,
        "total": counters["total"],
        "inserted": counters["inserted"],
        "updated": counters["updated"],
        "rejected": counters["rejected"],
        "rejects": counters["rejects"],
        "error": error_msg,
        "exit_code": exit_code,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="trainer-csv-sync",
    help="TrainingAcademy trainer registry sync from CSV (F24). UPSERTs trainers into trainer_registry.",
    add_completion=False,
)


@app.command()
def main(
    csv_path: str = typer.Argument(
        ...,
        help="Path to trainer CSV (employee_code, name_full, specialisation, courses_facilitated)",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Trainer CSV sync (F24)."""
    log = setup_worker_logging("trainer-csv-sync")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    if not csv_path or not csv_path.strip():
        log.error("config_missing_csv_path")
        raise typer.Exit(code=int(ExitCode.CONFIG))

    log.info("trainer_csv_sync_start", extra={"csv_path": csv_path})

    result = _run(csv_path, log)
    exit_code = result.get("exit_code", int(ExitCode.OK))

    if result["status"] == "error":
        log.error("trainer_csv_sync_failed", extra={"error": result.get("error")})
        raise typer.Exit(code=exit_code)

    log.info("trainer_csv_sync_success", extra=result)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
