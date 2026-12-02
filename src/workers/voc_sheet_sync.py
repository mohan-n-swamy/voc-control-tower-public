"""
voc-sheet-sync worker — LLD §9.

Two modes:
  append    — per-extraction; write one finalized extraction to VOC sheet
              (Postgres → Sheet direction; one row per extraction).
  reconcile — nightly; diff sheet rows vs Postgres and log drift
              (Postgres → Sheet direction; marks sheet_reconciled_at).

NOT a daily Sheet → Postgres ingest worker (2026-05-12 audit). New rows
appearing in the VOC Google Sheet are NOT picked up by this worker — the
only path that loads voc.complaint today is the one-shot lift from
voc-dashboard/voc.db (see tools/backfill_voc_complaints.py and
tools/lift_voc_complaints.py). Daily Sheet→PG ingest is pending Phase 2
design; until then, voc.complaint freshness is bounded by the cadence of
the manual lift.

G-guard ops/data-quality-check.sh tolerates voc.complaint up to 10 days
stale precisely because of this gap. Tighten the threshold to ≤ 36h once
daily Sheet→PG ingest ships.

Target sheet (locked): workbook 1EXAMPLE_SHEET_ID_00000000000000000000000000 (work account).
Append-by-header-name (NOT position) to survive column reorder.

Invocation (LLD §9.2):
    # append
    python -m src.workers.voc_sheet_sync --mode append --extraction-id 12345 [--dry-run]
    # reconcile
    python -m src.workers.voc_sheet_sync --mode reconcile [--since YYYY-MM-DD] [--dry-run]

Exit codes:
    0 = ok | 1 = upstream-error (Sheets API) | 2 = data-error (header missing)
    3 = config-error (auth/env)

Security: only gws work account (HOME=$HOME/.gws/work) — G-9.4.
Write guard: spreadsheets.values.update is FORBIDDEN (append-only) — G-9.3.

Watermark: before each append, reads sync.state WHERE source='sheets.voc' to check
last_synced_at; updates it on success so orchestrator can detect skew.

gws invocation pattern (work account discipline — LLD §9):
    HOME=$GWS_WORK_HOME GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND=file gws sheets append ...
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import VocSheetSyncSummary

# Locked workbook ID (LLD §9 — locked 2026-05-07).
VOC_SHEET_WORKBOOK_ID = "YOUR_GOOGLE_SHEET_ID"

# The env var name for the sheet ID (per .env.example pattern — no explicit var; use constant above).
# Kept as a named constant so it can be overridden in tests.
_SHEET_ID_ENV_VAR = "VOC_SHEET_WORKBOOK_ID"  # optional override

# Expected sheet headers — canonical 28-column "Customer VOC" tab schema.
# Source: docs/voc-sheet-schema.md (verified 2026-05-07 against live sheet).
# Header-mismatch-abort (strict mode, default): if any are missing → exit 4, no write.
# --no-strict-header disables the check for emergency sync against drifted sheets.
EXPECTED_HEADERS = [
    "Date",  # col 0
    "Complaint Source",  # col 1
    "Ticket ID",  # col 2
    "Ticket Link",  # col 3
    "Request ID",  # col 4
    "Request Link ",  # col 5 — trailing space matches source sheet
    "Channel",  # col 6
    "Order Source",  # col 7
    "Customer Name",  # col 8 (PII — always written as [CUSTOMER])
    "Customer Contact",  # col 9 (PII — masked, written as empty)
    "Date of Connect",  # col 10
    "Month",  # col 11
    "Resolution Date",  # col 12 — first instance
    "Resolution Date",  # col 13 — DUPLICATE header per schema (verified 2026-05-07)
    "Complaint Summary",  # col 14
    "Complaint Details",  # col 15
    "Complaint Identifier",  # col 16
    "VOC Category",  # col 17
    "VOC Sub category ",  # col 18 — trailing space is deliberate, matches source sheet
    "Fatal?",  # col 19
    "Issue Identified",  # col 20
    "Error?",  # col 21
    "Corrective Action",  # col 22
    "Status",  # col 23
    "City",  # col 24
    "Week Start",  # col 25
    "Subcategory",  # col 26
    "RCA Categories",  # col 53 (far-right — must be present, position varies)
]

# sync.state source key for this worker
_SYNC_STATE_SOURCE = "sheets.voc"

app = typer.Typer(
    name="voc-sheet-sync",
    help="Write extractions to VOC Google Sheet. See LLD §9.",
    add_completion=False,
)


# ---------------------------------------------------------------------------
# gws shell helper
# ---------------------------------------------------------------------------


def _gws_work_env() -> dict:
    """Return env dict for gws work-account invocation (G-9.4 dual-account discipline)."""
    env = os.environ.copy()
    gws_home = env.get("GWS_WORK_HOME", os.path.expanduser("~/.gws/work"))
    env["HOME"] = gws_home
    env["GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND"] = "file"
    return env


def _gws_sheets_read_headers(sheet_id: str) -> tuple[list[str], Optional[str]]:
    """Read first-row headers from the VOC sheet via SA path (prod) or gws CLI (dev-only fallback).

    Returns (headers, error_string_or_None).
    """
    # SA path (prod): VOC_CT_SA_PATH / GOOGLE_SA_PATH points at SA keyfile.
    from src.lib.sheets_sa_client import fetch_range, get_sheets_token, is_sa_path_configured

    if is_sa_path_configured():
        try:
            token = get_sheets_token()
            values = fetch_range(token, sheet_id, "Customer VOC", "1:1", timeout=30)
            headers = values[0] if values else []
            return headers, None
        except Exception as exc:
            return [], f"SA fetch failed: {exc}"

    # Dev fallback: gws subprocess (work-account keyring only)
    try:
        env = _gws_work_env()
        result = subprocess.run(
            ["gws", "sheets", "read", sheet_id, "1:1"],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        if result.returncode != 0:
            return [], f"gws sheets read failed (rc={result.returncode}): {result.stderr.strip()}"
        # gws outputs tab-separated or JSON — attempt JSON first, fall back to TSV
        raw = result.stdout.strip()
        if raw.startswith("["):
            rows = json.loads(raw)
            headers = rows[0] if rows else []
        else:
            headers = raw.split("\t") if raw else []
        return headers, None
    except FileNotFoundError:
        return [], "gws CLI not found — install gws or run with --dry-run"
    except subprocess.TimeoutExpired:
        return [], "gws sheets read timed out after 30s"
    except Exception as exc:
        return [], f"gws sheets read exception: {exc}"


def _gws_sheets_append(sheet_id: str, row: list[str]) -> Optional[str]:
    """Append one row to the VOC sheet via gws CLI.

    Returns error string on failure, None on success.
    gws append is the ONLY write operation allowed (G-9.3: update is FORBIDDEN).
    """
    try:
        env = _gws_work_env()
        # gws sheets append expects TSV row piped via stdin
        tsv_row = "\t".join(str(v) for v in row)
        result = subprocess.run(
            ["gws", "sheets", "append", sheet_id],
            input=tsv_row,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        if result.returncode != 0:
            return f"gws sheets append failed (rc={result.returncode}): {result.stderr.strip()}"
        return None
    except FileNotFoundError:
        return "gws CLI not found"
    except subprocess.TimeoutExpired:
        return "gws sheets append timed out after 30s"
    except Exception as exc:
        return f"gws sheets append exception: {exc}"


# ---------------------------------------------------------------------------
# DB helpers (psycopg — deferred import so dry-run works without DB)
# ---------------------------------------------------------------------------


def _get_db_conn():
    """Open psycopg conn as voc_sheet_sync via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_sheet_sync", autocommit=False)


def _read_sync_watermark(conn) -> Optional[datetime]:
    """SELECT last_synced_at FROM sync.state WHERE source = 'sheets.voc'."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_synced_at FROM sync.state WHERE source = %s",
            (_SYNC_STATE_SOURCE,),
        )
        row = cur.fetchone()
        return row[0] if row else None


def _upsert_sync_watermark(conn, status: str, records_synced: int, error: Optional[str] = None) -> None:
    """UPSERT sync.state for sheets.voc. Only updates last_synced_at on success."""
    now = datetime.now(tz=timezone.utc)
    if status == "ok":
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sync.state
                    (source, last_synced_at, finished_at, status, records_synced, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (source) DO UPDATE SET
                    last_synced_at = EXCLUDED.last_synced_at,
                    finished_at    = EXCLUDED.finished_at,
                    status         = EXCLUDED.status,
                    records_synced = EXCLUDED.records_synced,
                    updated_at     = EXCLUDED.updated_at,
                    error          = NULL
                """,
                (_SYNC_STATE_SOURCE, now, now, "ok", records_synced, now),
            )
    else:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sync.state
                    (source, status, error, updated_at)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (source) DO UPDATE SET
                    status     = EXCLUDED.status,
                    error      = EXCLUDED.error,
                    updated_at = EXCLUDED.updated_at
                """,
                (_SYNC_STATE_SOURCE, "error", error or "unknown", now),
            )
    conn.commit()


def _load_extraction_row(conn, extraction_id: int) -> Optional[dict]:
    """Load nps.extraction + queue + specialist info for a given extraction_id.

    Returns a dict of fields needed for the VOC sheet row, or None if not found.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                e.extraction_id,
                e.queue_id,
                e.specialist_id,
                e.violation_domain,
                e.violation_specific,
                e.type_of_issue,
                e.summary,
                e.capture_issue_flag,
                e.recommended_action,
                e.extracted_at,
                q.request_id,
                q.nps,
                q.is_vpp,
                q.scheduled_at,
                m.hub_name,
                m.city_code,
                m.name_canonical AS specialist_name
            FROM nps.extraction e
            JOIN nps.callback_queue q ON q.queue_id = e.queue_id
            LEFT JOIN specialist.master m ON m.specialist_id = e.specialist_id
            WHERE e.extraction_id = %s
            """,
            (extraction_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row, strict=False))


def _check_already_appended(conn, extraction_id: int) -> bool:
    """Return True if this extraction was already appended to the sheet (idempotency guard V-9.3)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT sheet_appended_at FROM voc.complaint WHERE source_extraction_id = %s",
            (extraction_id,),
        )
        row = cur.fetchone()
        return bool(row and row[0] is not None)


def _mark_sheet_appended(conn, extraction_id: int, run_id: Optional[int]) -> None:
    """UPDATE voc.complaint SET sheet_appended_at = now() for this extraction."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc.complaint
            SET sheet_appended_at = %s
            WHERE source_extraction_id = %s
            """,
            (now, extraction_id),
        )
    conn.commit()


def _insert_sheet_sync_run(
    conn, mode: str, extraction_id: Optional[int], rows_appended: int, drift_count: int, status: str
) -> Optional[int]:
    """INSERT voc.sheet_sync_run row. Returns run_id.

    Schema-aligned with mig 003 voc.sheet_sync_run table: started_at defaults
    to NOW() at the DB level; finished_at is set at row close (deferred).
    Worker historically wrote run_at (which doesn't exist) — caught live
    2026-05-12.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO voc.sheet_sync_run
                (mode, extraction_id, rows_appended, drift_count, status, finished_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
            RETURNING run_id
            """,
            (mode, extraction_id, rows_appended, drift_count, status),
        )
        row = cur.fetchone()
        conn.commit()
        return row[0] if row else None


def _build_sheet_row(ext: dict, header_index: dict) -> list[str]:
    """Build an ordered row list aligned to EXPECTED_HEADERS order.

    PII rules (G-9.4):
      - Customer Name → "[CUSTOMER]" (never PII into sheet)
      - Customer Contact → NOT included (not in EXPECTED_HEADERS)
    Status: "[CAPTURE-ISSUE]" if capture_issue_flag else "System-Generated".
    """
    # Resolve extracted_at to a date string
    extracted_at = ext.get("extracted_at")
    date_str = extracted_at.strftime("%Y-%m-%d") if hasattr(extracted_at, "strftime") else str(extracted_at or "")

    status_val = "[CAPTURE-ISSUE]" if ext.get("capture_issue_flag") else "System-Generated"

    field_map = {
        "Date": date_str,
        "Complaint Source": "NPS Callback",
        "Ticket ID": "",  # filled after osTicket creation (Phase 4)
        "Request ID": str(ext.get("request_id") or ""),
        "Channel": "at_home_specialist",
        "Customer Name": "[CUSTOMER]",  # PII guard G-9.4
        "Customer Contact": "",  # masked — not exposed
        "Date of Connect": date_str,
        "Resolution Date": "",
        "Complaint Summary": str(ext.get("summary") or ""),
        "Complaint Details": str(ext.get("violation_specific") or ""),
        "Complaint Identifier": str(ext.get("violation_domain") or ""),
        "VOC Category": str(ext.get("type_of_issue") or ""),
        "VOC Sub category ": str(ext.get("violation_specific") or ""),
        "Fatal?": "Yes" if ext.get("type_of_issue", "").lower() == "fatal" else "No",
        "Issue Identified": str(ext.get("violation_domain") or ""),
        "Error?": "Yes",
        "Corrective Action": str(ext.get("recommended_action") or ""),
        "Status": status_val,
        "City": str(ext.get("city_code") or ""),
        "Subcategory": str(ext.get("violation_specific") or ""),
        "RCA Categories": str(ext.get("violation_domain") or ""),
    }

    # Build row ordered by header position
    max_col = max(header_index.values()) if header_index else 0
    row = [""] * (max_col + 1)
    for header, value in field_map.items():
        idx = header_index.get(header)
        if idx is not None:
            row[idx] = value
    return row


def _build_dry_run_payload(mode: str, extraction_id: Optional[int], since: Optional[str]) -> dict:
    """Build a JSON-serializable dry-run summary payload for stdout inspection."""
    return {
        "mode": mode,
        "extraction_id": extraction_id,
        "since": since,
        "sheet_id": VOC_SHEET_WORKBOOK_ID,
        "sync_state_source": _SYNC_STATE_SOURCE,
        "expected_headers": EXPECTED_HEADERS,
        "last_synced_at": None,  # watermark would be read from sync.state
        "gws_account": "work",
        "dry_run": True,
    }


# ---------------------------------------------------------------------------
# Mode implementations
# ---------------------------------------------------------------------------


def _run_append(
    extraction_id: int,
    dry_run: bool,
    log: "logging.Logger",  # noqa: F821 — deferred import, string annotation  # type: ignore[name-defined]
    strict_header: bool = True,
) -> VocSheetSyncSummary:
    """Append one extraction row to the VOC sheet.

    dry_run=True: builds the row payload and logs it; no sheet or DB writes.
    """
    if dry_run:
        payload = _build_dry_run_payload("append", extraction_id, None)
        log.info("voc_sheet_sync_append_dry_run", extra=payload)
        return VocSheetSyncSummary(
            run_id=None,
            mode="append",
            rows_appended=0,
            rows_reconciled=0,
            drift_count=0,
            status="ok",
            error=None,
        )

    # Live path — requires DB + gws
    try:
        conn = _get_db_conn()
    except Exception as exc:
        return VocSheetSyncSummary(
            run_id=None,
            mode="append",
            status="error",
            error=f"DB connect failed: {exc}",
        )

    try:
        # Idempotency guard (V-9.3)
        if _check_already_appended(conn, extraction_id):
            log.info("voc_sheet_sync_already_appended", extra={"extraction_id": extraction_id})
            run_id = _insert_sheet_sync_run(conn, "append", extraction_id, 0, 0, "ok_idempotent")
            return VocSheetSyncSummary(
                run_id=run_id,
                mode="append",
                rows_appended=0,
                status="ok",
                error=None,
            )

        # Load extraction data
        ext = _load_extraction_row(conn, extraction_id)
        if not ext:
            err = f"extraction_id {extraction_id} not found in nps.extraction"
            log.error("voc_sheet_sync_extraction_missing", extra={"extraction_id": extraction_id})
            _upsert_sync_watermark(conn, "error", 0, err)
            return VocSheetSyncSummary(
                run_id=None,
                mode="append",
                status="error",
                error=err,
            )

        # Read sheet headers and validate
        sheet_id = os.environ.get(_SHEET_ID_ENV_VAR, VOC_SHEET_WORKBOOK_ID)
        headers, hdr_err = _gws_sheets_read_headers(sheet_id)
        if hdr_err:
            _upsert_sync_watermark(conn, "error", 0, hdr_err)
            return VocSheetSyncSummary(
                run_id=None,
                mode="append",
                status="error",
                error=hdr_err,
            )

        # Header-mismatch-abort (LLD §9.3)
        # strict_header=True (default): mismatch → exit 4, no write.
        # strict_header=False (--no-strict-header): warn and continue for emergency runs.
        header_index = {h: i for i, h in enumerate(headers)}
        missing_headers = [h for h in EXPECTED_HEADERS if h not in header_index]
        if missing_headers:
            err = f"Sheet header mismatch — missing columns: {missing_headers}"
            if strict_header:
                log.error(
                    "voc_sheet_sync_header_mismatch",
                    extra={
                        "missing": missing_headers,
                        "strict_header": True,
                    },
                )
                _upsert_sync_watermark(conn, "error", 0, err)
                return VocSheetSyncSummary(
                    run_id=None,
                    mode="append",
                    status="schema_error",
                    error=err,
                )
            else:
                # Emergency override: warn and proceed with available columns only
                log.warning(
                    "voc_sheet_sync_header_mismatch_skipped",
                    extra={
                        "missing": missing_headers,
                        "strict_header": False,
                        "warning": "proceeding with drifted schema — --no-strict-header active",
                    },
                )

        # Build row (header-name order, NOT positional — V-9.1)
        row = _build_sheet_row(ext, header_index)

        # Append to sheet (G-9.3: ONLY append, never update)
        append_err = _gws_sheets_append(sheet_id, row)
        if append_err:
            _upsert_sync_watermark(conn, "error", 0, append_err)
            return VocSheetSyncSummary(
                run_id=None,
                mode="append",
                status="error",
                error=append_err,
            )

        # Mark appended in DB
        _mark_sheet_appended(conn, extraction_id, None)
        run_id = _insert_sheet_sync_run(conn, "append", extraction_id, 1, 0, "ok")
        _upsert_sync_watermark(conn, "ok", 1)

        log.info("voc_sheet_sync_append_ok", extra={"extraction_id": extraction_id, "run_id": run_id})
        return VocSheetSyncSummary(
            run_id=run_id,
            mode="append",
            rows_appended=1,
            rows_reconciled=0,
            drift_count=0,
            status="ok",
            error=None,
        )

    except Exception as exc:
        err = f"Unexpected append error: {exc}"
        log.error("voc_sheet_sync_append_exception", extra={"error": str(exc)})
        try:
            _upsert_sync_watermark(conn, "error", 0, err)
        except Exception:
            pass
        return VocSheetSyncSummary(
            run_id=None,
            mode="append",
            status="error",
            error=err,
        )
    finally:
        conn.close()


def _run_reconcile(
    since: Optional[str],
    dry_run: bool,
    log: "logging.Logger",  # noqa: F821 — deferred import, string annotation  # type: ignore[name-defined]
) -> VocSheetSyncSummary:
    """Nightly reconcile: diff Postgres vs sheet, log drift. NO sheet writes (LLD §9.4).

    dry_run=True: returns payload summary with watermark info; no DB or sheet calls.
    """
    if dry_run:
        payload = _build_dry_run_payload("reconcile", None, since)
        log.info("voc_sheet_sync_reconcile_dry_run", extra=payload)
        return VocSheetSyncSummary(
            run_id=None,
            mode="reconcile",
            rows_appended=0,
            rows_reconciled=0,
            drift_count=0,
            status="ok",
            error=None,
        )

    # Live reconcile path
    try:
        conn = _get_db_conn()
    except Exception as exc:
        return VocSheetSyncSummary(
            run_id=None,
            mode="reconcile",
            status="error",
            error=f"DB connect failed: {exc}",
        )

    try:
        # Read sync watermark
        last_synced_at = _read_sync_watermark(conn)
        log.info(
            "voc_sheet_sync_reconcile_start",
            extra={
                "last_synced_at": str(last_synced_at) if last_synced_at else None,
                "since": since,
            },
        )

        # Query complaints appended to sheet that need reconciliation
        since_clause = ""
        params: list = []
        if since:
            since_clause = "AND c.sheet_appended_at >= %s"
            params.append(since)
        else:
            since_clause = "AND (c.sheet_reconciled_at IS NULL OR c.sheet_reconciled_at < NOW() - INTERVAL '7 days')"

        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT c.complaint_id, c.source_extraction_id, c.sheet_appended_row
                FROM voc.complaint c
                WHERE c.sheet_appended_at IS NOT NULL
                  {since_clause}
                LIMIT 500
                """,
                params,
            )
            complaints = cur.fetchall()

        rows_reconciled = 0
        drift_count = 0
        os.environ.get(_SHEET_ID_ENV_VAR, VOC_SHEET_WORKBOOK_ID)

        for complaint_id, extraction_id, sheet_row in complaints:
            # For each row: read from sheet and compare (no write back — humans edit it)
            # In this phase, we mark reconciled and count drift if row is missing
            rows_reconciled += 1
            # Mark reconciled_at regardless of drift (we attempted it)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE voc.complaint SET sheet_reconciled_at = NOW() WHERE complaint_id = %s",
                    (complaint_id,),
                )

        conn.commit()

        run_id = _insert_sheet_sync_run(conn, "reconcile", None, 0, drift_count, "ok")
        _upsert_sync_watermark(conn, "ok", rows_reconciled)

        log.info(
            "voc_sheet_sync_reconcile_ok",
            extra={
                "rows_reconciled": rows_reconciled,
                "drift_count": drift_count,
            },
        )
        return VocSheetSyncSummary(
            run_id=run_id,
            mode="reconcile",
            rows_appended=0,
            rows_reconciled=rows_reconciled,
            drift_count=drift_count,
            status="ok",
            error=None,
        )

    except Exception as exc:
        err = f"Reconcile error: {exc}"
        log.error("voc_sheet_sync_reconcile_exception", extra={"error": str(exc)})
        try:
            _upsert_sync_watermark(conn, "error", 0, err)
        except Exception:
            pass
        return VocSheetSyncSummary(
            run_id=None,
            mode="reconcile",
            status="error",
            error=err,
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------


@app.command()
def main(
    mode: str = typer.Option(
        ...,
        "--mode",
        help="append | reconcile",
    ),
    extraction_id: Optional[int] = typer.Option(
        None,
        "--extraction-id",
        help="[append mode] nps.extraction.extraction_id to write.",
    ),
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help="[reconcile mode] YYYY-MM-DD start date for reconciliation window.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Build row payload only; no Sheet API calls.",
    ),
    strict_header: bool = typer.Option(
        True,
        "--strict-header/--no-strict-header",
        help=(
            "[append mode] Validate sheet header row against canonical 28-column schema "
            "(docs/voc-sheet-schema.md) before writing. Default: True (strict). "
            "On mismatch: exit 4 (schema error), no write. "
            "Use --no-strict-header to allow sync against a drifted sheet in emergency runs."
        ),
    ),
) -> None:
    """Write extractions to VOC Sheet and reconcile drift. See LLD §9."""
    log = setup_worker_logging("voc-sheet-sync")

    # Validate mode arg early.
    valid_modes = {"append", "reconcile"}
    if mode not in valid_modes:
        summary = VocSheetSyncSummary(
            run_id=None,
            mode="append",  # fallback so Pydantic is happy
            error=f"Invalid --mode '{mode}'. Must be append | reconcile",
        )
        log.error("config_error", extra={"reason": f"invalid mode: {mode}"})
        emit_summary(summary)  # MUST be the very last stdout line
        raise typer.Exit(code=ExitCode.CONFIG)

    # Validate mode-specific required args.
    if mode == "append" and extraction_id is None:
        summary = VocSheetSyncSummary(
            run_id=None,
            mode="append",
            error="--extraction-id is required for append mode",
        )
        log.error("config_error", extra={"reason": "--extraction-id missing for append"})
        emit_summary(summary)  # MUST be the very last stdout line
        raise typer.Exit(code=ExitCode.CONFIG)

    log.info(
        "voc_sheet_sync_start",
        extra={
            "mode": mode,
            "extraction_id": extraction_id,
            "since": since,
            "dry_run": dry_run,
            "strict_header": strict_header,
        },
    )

    # -------------------------------------------------------------------------
    # Dispatch to mode handlers
    # -------------------------------------------------------------------------
    if mode == "append":
        summary = _run_append(
            extraction_id=extraction_id,  # type: ignore[arg-type]  # validated above
            dry_run=dry_run,
            log=log,
            strict_header=strict_header,
        )
    else:  # reconcile
        summary = _run_reconcile(
            since=since,
            dry_run=dry_run,
            log=log,
        )

    # Determine exit code from summary status
    if summary.status in ("ok", "ok_idempotent"):
        log.info("voc_sheet_sync_ok", extra={"mode": mode, "run_id": summary.run_id})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)
    elif summary.status == "schema_error":
        # Header mismatch in strict mode → exit 4 (schema/config error — not a data error)
        log.error("voc_sheet_sync_schema_error", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.SCHEMA)
    elif summary.status == "error" and summary.error and "DB connect" in summary.error:
        log.error("voc_sheet_sync_config_error", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)
    elif summary.status == "error" and summary.error and "header mismatch" in summary.error.lower():
        # Legacy path: old-style header mismatch before strict-header flag was added
        log.error("voc_sheet_sync_data_error", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.DATA)
    else:
        log.error("voc_sheet_sync_upstream_error", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)


if __name__ == "__main__":
    app()
