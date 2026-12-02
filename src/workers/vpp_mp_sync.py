"""
vpp_mp_sync — M5 cross-link bridge worker.

Reads the "VPP & MP tracker" tab from the FieldSpecialist Training Tracker workbook
and UPSERTs into training.vpp_mp_event. Idempotent on
(sheet_source, sheet_row_num).

Modes:
    --mode backfill    Read whole tab; upsert every row.
    --mode refresh     Same shape; daily cron.
    --dry-run          Parse + report; no DB writes.

Workbook (locked):
    1EXAMPLE_SHEET_ID_00000000000000000000000000  ("FieldSpecialist Training Tracker")
    tab "VPP & MP tracker" -- 16 active cols.

Active-specialist JOIN canon (memory/feedback_active_specialist_definition.md):
    SELECT specialist_id FROM specialist_360.identity
    WHERE emp_id = $1 AND status='active' AND is_deleted=FALSE

Bridge value semantics: request_id + freshdesk_ticket_id are preserved verbatim
even when specialist_id is unresolved -- the bridge value MUST survive end-to-end.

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
from src.workers._summary import VppMpSyncSummary
from src.workers._training_shared import (
    build_specialist_bridge,
    cell,
    gws_work_env,
    parse_dmy_date,
    resolve_specialist_id,
)

# Workbook + tab locks
TRAINING_WORKBOOK_ID = "YOUR_GOOGLE_SHEET_ID"
VPP_TAB = "VPP & MP tracker"
SHEET_SOURCE = f"{TRAINING_WORKBOOK_ID}::{VPP_TAB}"

# Column index lock (16 active cols)
COL_PRICK_TYPE = 0
COL_TRAINER = 1
COL_EMP_ID = 2
COL_SPECIALIST_NAME = 3
COL_TYPE_OF_ISSUE = 4
COL_HUB_OCC = 5
COL_CITY = 6
COL_HUB_CLINIC = 7
COL_INCIDENT_DATE = 8
COL_FEEDBACK_SOURCE = 9
COL_FEEDBACK_DATE = 10
COL_REQUEST_ID = 11
COL_TICKET_ID = 12
COL_CLOSURE_DATE = 13
COL_STATUS = 14
COL_REMARKS = 15

VALID_PRICK_TYPES = {"Multiple pricks", "Very Painful prick"}
VALID_TYPE_OF_ISSUE = {"MP", "VPP"}

EXECUTE_FLAG_ENV = "EXECUTE_M5_INGEST"

app = typer.Typer(
    name="vpp-mp-sync",
    help="Ingest VPP & MP tracker tab -> training.vpp_mp_event.",
    add_completion=False,
)


# ---------------------------------------------------------------------------
# Sheet read
# ---------------------------------------------------------------------------


def _read_sheet(log) -> list[list[str]]:
    """Read whole VPP & MP tracker tab. SA path preferred; gws fallback."""
    # SA path (prod): VOC_CT_SA_PATH / GOOGLE_SA_PATH points at SA keyfile.
    from src.lib.sheets_sa_client import fetch_range, get_sheets_token, is_sa_path_configured

    if is_sa_path_configured():
        try:
            token = get_sheets_token()
            values = fetch_range(token, TRAINING_WORKBOOK_ID, VPP_TAB, "A1:P5000")
            log.info("vpp_mp_sync_sheet_read_sa", extra={"rows": len(values)})
            return values
        except Exception as exc:
            raise RuntimeError(f"SA fetch failed: {exc}") from exc

    # Dev fallback: gws subprocess (work-account keyring)
    env = gws_work_env()
    rng = f"{VPP_TAB}!A1:P5000"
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
    # Skip pre-banner ("Using keyring backend: file\n")
    idx = raw.find("{")
    if idx < 0:
        raise RuntimeError("gws +read returned no JSON")
    payload = json.loads(raw[idx:])
    values = payload.get("values") or []
    log.info("vpp_mp_sync_sheet_read_gws", extra={"rows": len(values)})
    return values


# ---------------------------------------------------------------------------
# Row parse
# ---------------------------------------------------------------------------


def _normalize_prick_type(raw: Optional[str]) -> Optional[str]:
    """Normalize to enum; 'Other' for unknown non-blank; None if blank."""
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    for canon in VALID_PRICK_TYPES:
        if s.lower() == canon.lower():
            return canon
    return "Other"


def _normalize_type_of_issue(raw: Optional[str]) -> Optional[str]:
    """Map to enum or None."""
    if raw is None:
        return None
    s = raw.strip().upper()
    return s if s in VALID_TYPE_OF_ISSUE else None


def parse_row(row: list, row_num: int) -> Optional[dict]:
    """Parse one sheet row to a record dict. Returns None when no prick_type."""
    prick_type = _normalize_prick_type(cell(row, COL_PRICK_TYPE))
    if prick_type is None:
        return None  # skip empty / non-data rows
    rec = {
        "prick_type": prick_type,
        "type_of_issue": _normalize_type_of_issue(cell(row, COL_TYPE_OF_ISSUE)),
        "trainer_name_raw": cell(row, COL_TRAINER),
        "specialist_emp_id_raw": cell(row, COL_EMP_ID),
        "specialist_name_raw": cell(row, COL_SPECIALIST_NAME),
        "hub_occ": cell(row, COL_HUB_OCC),
        "city": cell(row, COL_CITY),
        "hub_clinic_name": cell(row, COL_HUB_CLINIC),
        "incident_date": parse_dmy_date(cell(row, COL_INCIDENT_DATE)),
        "feedback_source": cell(row, COL_FEEDBACK_SOURCE),
        "feedback_date": parse_dmy_date(cell(row, COL_FEEDBACK_DATE)),
        "request_id": cell(row, COL_REQUEST_ID),
        "freshdesk_ticket_id": cell(row, COL_TICKET_ID),
        "feedback_closure_date": parse_dmy_date(cell(row, COL_CLOSURE_DATE)),
        "status": cell(row, COL_STATUS),
        "remarks": cell(row, COL_REMARKS),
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
INSERT INTO training.vpp_mp_event (
    prick_type, type_of_issue, trainer_name_raw, specialist_emp_id_raw, specialist_id,
    specialist_name_raw, hub_occ, city, hub_clinic_name, incident_date,
    feedback_source, feedback_date, request_id, freshdesk_ticket_id,
    feedback_closure_date, status, remarks,
    sheet_source, sheet_row_num, raw_payload, source_pull_id, refreshed_at
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s::jsonb, %s, NOW()
)
ON CONFLICT (sheet_source, sheet_row_num) DO UPDATE SET
    prick_type            = EXCLUDED.prick_type,
    type_of_issue         = EXCLUDED.type_of_issue,
    trainer_name_raw      = EXCLUDED.trainer_name_raw,
    specialist_emp_id_raw     = EXCLUDED.specialist_emp_id_raw,
    specialist_id             = EXCLUDED.specialist_id,
    specialist_name_raw       = EXCLUDED.specialist_name_raw,
    hub_occ               = EXCLUDED.hub_occ,
    city                  = EXCLUDED.city,
    hub_clinic_name       = EXCLUDED.hub_clinic_name,
    incident_date         = EXCLUDED.incident_date,
    feedback_source       = EXCLUDED.feedback_source,
    feedback_date         = EXCLUDED.feedback_date,
    request_id            = EXCLUDED.request_id,
    freshdesk_ticket_id   = EXCLUDED.freshdesk_ticket_id,
    feedback_closure_date = EXCLUDED.feedback_closure_date,
    status                = EXCLUDED.status,
    remarks               = EXCLUDED.remarks,
    raw_payload           = EXCLUDED.raw_payload,
    source_pull_id        = EXCLUDED.source_pull_id,
    refreshed_at          = NOW()
"""


def _upsert_row(conn, rec: dict, specialist_id: Optional[int], source_pull_id: str) -> None:
    """UPSERT one parsed row."""
    raw_payload = json.dumps(rec, default=str)
    with conn.cursor() as cur:
        cur.execute(
            _UPSERT_SQL,
            (
                rec["prick_type"],
                rec["type_of_issue"],
                rec["trainer_name_raw"],
                rec["specialist_emp_id_raw"],
                specialist_id,
                rec["specialist_name_raw"],
                rec["hub_occ"],
                rec["city"],
                rec["hub_clinic_name"],
                rec["incident_date"],
                rec["feedback_source"],
                rec["feedback_date"],
                rec["request_id"],
                rec["freshdesk_ticket_id"],
                rec["feedback_closure_date"],
                rec["status"],
                rec["remarks"],
                SHEET_SOURCE,
                rec["sheet_row_num"],
                raw_payload,
                source_pull_id,
            ),
        )


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


def _run(mode: str, dry_run: bool, log) -> VppMpSyncSummary:
    """Main path: read sheet, parse rows, upsert with active-specialist resolution."""
    source_pull_id = f"vpp_mp_sync_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    summary = VppMpSyncSummary(
        mode=mode,  # type: ignore[arg-type]
        dry_run=dry_run,
        sheet_source=SHEET_SOURCE,
        source_pull_id=source_pull_id,
        status="dry_run" if dry_run else "ok",
    )
    t0 = time.time()

    # 1. Read sheet
    try:
        values = _read_sheet(log)
    except Exception as exc:
        summary.status = "error"
        summary.error = f"sheet_read: {exc}"
        summary.duration_seconds = round(time.time() - t0, 3)
        return summary

    if not values:
        summary.error = "empty sheet"
        summary.status = "error"
        return summary

    # 2. Parse all rows (skip header row idx 0)
    parsed: list[dict] = []
    for sheet_idx, row in enumerate(values[1:], start=2):  # sheet row num 1-indexed; header=1
        rec = parse_row(row, sheet_idx)
        summary.rows_read += 1
        if rec is None:
            summary.rows_skipped += 1
            continue
        parsed.append(rec)

    log.info(
        "vpp_mp_sync_parsed",
        extra={
            "rows_read": summary.rows_read,
            "rows_kept": len(parsed),
            "rows_skipped": summary.rows_skipped,
        },
    )

    if dry_run:
        summary.duration_seconds = round(time.time() - t0, 3)
        return summary

    # 3. Open DB + resolve + upsert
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
    log = setup_worker_logging("vpp-mp-sync")

    if mode not in ("backfill", "refresh"):
        summary = VppMpSyncSummary(error=f"invalid mode: {mode}", status="error")
        log.error("config_error", extra={"reason": "invalid mode"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Live-write requires EXECUTE_M5_INGEST=1 unless --dry-run
    if not dry_run and os.environ.get(EXECUTE_FLAG_ENV, "0") != "1":
        log.info("vpp_mp_sync_execute_disabled", extra={"env": EXECUTE_FLAG_ENV})
        dry_run = True  # downgrade to dry-run when guard is off

    log.info("vpp_mp_sync_start", extra={"mode": mode, "dry_run": dry_run})
    summary = _run(mode=mode, dry_run=dry_run, log=log)

    if summary.status in ("ok", "dry_run"):
        log.info("vpp_mp_sync_ok", extra={"rows_upserted": summary.rows_upserted})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)
    elif summary.status == "partial":
        log.warning("vpp_mp_sync_partial", extra={"errors": summary.errors[:5]})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)
    else:
        log.error("vpp_mp_sync_error", extra={"error": summary.error})
        emit_summary(summary)
        if summary.error and "db_connect" in summary.error:
            raise typer.Exit(code=ExitCode.CONFIG)
        raise typer.Exit(code=ExitCode.UPSTREAM)


if __name__ == "__main__":
    app()
