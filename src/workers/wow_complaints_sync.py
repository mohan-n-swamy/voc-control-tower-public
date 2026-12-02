"""
wow_complaints_sync — M5 cross-link bridge worker.

Reads the "WOW Complaints Tracker" tab from the FieldSpecialist Training Tracker
workbook and UPSERTs into training.complaint_link. Idempotent on
(sheet_source, sheet_row_num).

Modes:
    --mode backfill    Read whole tab; upsert every row.
    --mode refresh     Same shape; daily cron.
    --dry-run          Parse + report; no DB writes.

Workbook (locked):
    1EXAMPLE_SHEET_ID_00000000000000000000000000  ("FieldSpecialist Training Tracker")
    tab "WOW Complaints Tracker" -- 10 active cols.

Active-specialist JOIN canon (memory/feedback_active_specialist_definition.md):
    SELECT specialist_id FROM specialist_360.identity
    WHERE emp_id = $1 AND status='active' AND is_deleted=FALSE

Exit codes (LLD §Conventions):
    0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import WowComplaintsSyncSummary
from src.workers._training_shared import (
    build_specialist_bridge,
    cell,
    gws_work_env,
    parse_dmy_date,
    resolve_specialist_id,
)

# Workbook + tab locks
TRAINING_WORKBOOK_ID = "YOUR_GOOGLE_SHEET_ID"
WOW_TAB = "WOW Complaints Tracker"
SHEET_SOURCE = f"{TRAINING_WORKBOOK_ID}::{WOW_TAB}"

# Column index lock (10 active cols)
COL_DATE = 0
COL_NATURE = 1
COL_REQUEST_ID = 2
COL_TICKET_ID = 3
COL_CITY = 4
COL_TRAINER = 5
COL_EMP_ID = 6
COL_SPECIALIST_NAME = 7
COL_INTERVENTION = 8
COL_STATUS = 9

VALID_INTERVENTIONS = {"Deroster", "Retraining", "Pre-evaluation", "Refresher"}

EXECUTE_FLAG_ENV = "EXECUTE_M5_INGEST"

app = typer.Typer(
    name="wow-complaints-sync",
    help="Ingest WOW Complaints Tracker tab -> training.complaint_link.",
    add_completion=False,
)


# ---------------------------------------------------------------------------
# Sheet read
# ---------------------------------------------------------------------------


def _read_sheet(log) -> list[list[str]]:
    """Read whole WOW Complaints Tracker tab. SA path preferred; gws fallback."""
    from src.lib.sheets_sa_client import fetch_range, get_sheets_token, is_sa_path_configured

    if is_sa_path_configured():
        try:
            token = get_sheets_token()
            values = fetch_range(token, TRAINING_WORKBOOK_ID, WOW_TAB, "A1:J5000")
            log.info("wow_sync_sheet_read_sa", extra={"rows": len(values)})
            return values
        except Exception as exc:
            raise RuntimeError(f"SA fetch failed: {exc}") from exc

    # Dev fallback: gws subprocess
    env = gws_work_env()
    rng = f"{WOW_TAB}!A1:J5000"
    try:
        result = subprocess.run(
            [
                "gws",
                "sheets",
                "+read",
                "--spreadsheet",
                TRAINING_WORKBOOK_ID,
                "--range",
                rng,
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
    except FileNotFoundError:
        raise RuntimeError("gws CLI not found")
    except subprocess.TimeoutExpired:
        raise RuntimeError("gws +read timeout after 60s")
    if result.returncode != 0:
        raise RuntimeError(f"gws +read rc={result.returncode}: {result.stderr.strip()}")
    raw = result.stdout
    idx = raw.find("{")
    if idx < 0:
        raise RuntimeError("gws +read returned no JSON")
    payload = json.loads(raw[idx:])
    values = payload.get("values") or []
    log.info("wow_sync_sheet_read_gws", extra={"rows": len(values)})
    return values


# ---------------------------------------------------------------------------
# Row parse
# ---------------------------------------------------------------------------


def _normalize_intervention(raw: Optional[str]) -> Optional[str]:
    """Normalize to enum or None. Blank stays NULL (no intervention assigned)."""
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    for canon in VALID_INTERVENTIONS:
        if s.lower() == canon.lower():
            return canon
    # Preserve unknown non-blank (curator may use a new label)
    return s


def parse_row(row: list, row_num: int) -> Optional[dict]:
    """Parse one WOW row. Returns None if row is entirely empty."""
    # Skip rows where every cell is blank
    if not any(cell(row, i) for i in range(0, 10)):
        return None
    rec = {
        "complaint_date": parse_dmy_date(cell(row, COL_DATE)),
        "nature_of_complaint": cell(row, COL_NATURE),
        "request_id": cell(row, COL_REQUEST_ID),
        "ticket_id": cell(row, COL_TICKET_ID),
        "city": cell(row, COL_CITY),
        "trainer_name_raw": cell(row, COL_TRAINER),
        "specialist_emp_id_raw": cell(row, COL_EMP_ID),
        "specialist_name_raw": cell(row, COL_SPECIALIST_NAME),
        "training_intervention": _normalize_intervention(cell(row, COL_INTERVENTION)),
        "status": cell(row, COL_STATUS),
        "sheet_row_num": row_num,
    }
    return rec


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------


def _get_db_conn():
    """Open psycopg conn as voc_training via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


_UPSERT_SQL = """
INSERT INTO training.complaint_link (
    complaint_date, nature_of_complaint, request_id, ticket_id, city,
    trainer_name_raw, specialist_emp_id_raw, specialist_id, specialist_name_raw,
    training_intervention, status,
    sheet_source, sheet_row_num, raw_payload, source_pull_id, refreshed_at
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s,
    %s, %s, %s::jsonb, %s, NOW()
)
ON CONFLICT (sheet_source, sheet_row_num) DO UPDATE SET
    complaint_date        = EXCLUDED.complaint_date,
    nature_of_complaint   = EXCLUDED.nature_of_complaint,
    request_id            = EXCLUDED.request_id,
    ticket_id             = EXCLUDED.ticket_id,
    city                  = EXCLUDED.city,
    trainer_name_raw      = EXCLUDED.trainer_name_raw,
    specialist_emp_id_raw     = EXCLUDED.specialist_emp_id_raw,
    specialist_id             = EXCLUDED.specialist_id,
    specialist_name_raw       = EXCLUDED.specialist_name_raw,
    training_intervention = EXCLUDED.training_intervention,
    status                = EXCLUDED.status,
    raw_payload           = EXCLUDED.raw_payload,
    source_pull_id        = EXCLUDED.source_pull_id,
    refreshed_at          = NOW()
"""


def _upsert_row(conn, rec: dict, specialist_id: Optional[int], source_pull_id: str) -> None:
    """UPSERT one row."""
    raw_payload = json.dumps(rec, default=str)
    with conn.cursor() as cur:
        cur.execute(
            _UPSERT_SQL,
            (
                rec["complaint_date"],
                rec["nature_of_complaint"],
                rec["request_id"],
                rec["ticket_id"],
                rec["city"],
                rec["trainer_name_raw"],
                rec["specialist_emp_id_raw"],
                specialist_id,
                rec["specialist_name_raw"],
                rec["training_intervention"],
                rec["status"],
                SHEET_SOURCE,
                rec["sheet_row_num"],
                raw_payload,
                source_pull_id,
            ),
        )


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


def _run(mode: str, dry_run: bool, log) -> WowComplaintsSyncSummary:
    """Main path."""
    source_pull_id = f"wow_sync_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    summary = WowComplaintsSyncSummary(
        mode=mode,  # type: ignore[arg-type]
        dry_run=dry_run,
        sheet_source=SHEET_SOURCE,
        source_pull_id=source_pull_id,
        status="dry_run" if dry_run else "ok",
    )
    t0 = time.time()

    try:
        values = _read_sheet(log)
    except Exception as exc:
        summary.status = "error"
        summary.error = f"sheet_read: {exc}"
        summary.duration_seconds = round(time.time() - t0, 3)
        return summary

    if not values:
        summary.status = "error"
        summary.error = "empty sheet"
        return summary

    parsed: list[dict] = []
    for sheet_idx, row in enumerate(values[1:], start=2):
        rec = parse_row(row, sheet_idx)
        summary.rows_read += 1
        if rec is None:
            summary.rows_skipped += 1
            continue
        parsed.append(rec)

    log.info(
        "wow_sync_parsed",
        extra={
            "rows_read": summary.rows_read,
            "rows_kept": len(parsed),
            "rows_skipped": summary.rows_skipped,
        },
    )

    if dry_run:
        summary.duration_seconds = round(time.time() - t0, 3)
        return summary

    try:
        conn = _get_db_conn()
    except Exception as exc:
        summary.status = "error"
        summary.error = f"db_connect: {exc}"
        summary.duration_seconds = round(time.time() - t0, 3)
        return summary

    try:
        bridge = build_specialist_bridge(conn)
        summary.bridge_size = len(bridge)

        for rec in parsed:
            specialist_id = resolve_specialist_id(rec["specialist_emp_id_raw"], bridge)
            if specialist_id is None and rec["specialist_emp_id_raw"]:
                summary.rows_unresolved_specialist += 1
            try:
                _upsert_row(conn, rec, specialist_id, source_pull_id)
                summary.rows_upserted += 1
            except Exception as exc:
                conn.rollback()
                summary.errors.append(f"row {rec['sheet_row_num']}: {exc}")
                summary.rows_skipped += 1
                continue
        conn.commit()
    except Exception as exc:
        conn.rollback()
        summary.status = "error"
        summary.error = f"upsert_loop: {exc}"
    finally:
        conn.close()

    if summary.error:
        summary.status = "error"
    elif summary.errors:
        summary.status = "partial"
    else:
        summary.status = "ok"
    summary.duration_seconds = round(time.time() - t0, 3)
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@app.command()
def main(
    mode: str = typer.Option("refresh", "--mode", help="backfill | refresh"),
    dry_run: bool = typer.Option(False, "--dry-run", help="No DB writes."),
) -> None:
    """Entry point."""
    log = setup_worker_logging("wow-complaints-sync")

    if mode not in ("backfill", "refresh"):
        summary = WowComplaintsSyncSummary(error=f"invalid mode: {mode}", status="error")
        log.error("config_error", extra={"reason": "invalid mode"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    if not dry_run and os.environ.get(EXECUTE_FLAG_ENV, "0") != "1":
        log.info("wow_sync_execute_disabled", extra={"env": EXECUTE_FLAG_ENV})
        dry_run = True

    log.info("wow_sync_start", extra={"mode": mode, "dry_run": dry_run})
    summary = _run(mode=mode, dry_run=dry_run, log=log)

    if summary.status in ("ok", "dry_run"):
        log.info("wow_sync_ok", extra={"rows_upserted": summary.rows_upserted})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)
    elif summary.status == "partial":
        log.warning("wow_sync_partial", extra={"errors": summary.errors[:5]})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)
    else:
        log.error("wow_sync_error", extra={"error": summary.error})
        emit_summary(summary)
        if summary.error and "db_connect" in summary.error:
            raise typer.Exit(code=ExitCode.CONFIG)
        raise typer.Exit(code=ExitCode.UPSTREAM)


if __name__ == "__main__":
    app()
