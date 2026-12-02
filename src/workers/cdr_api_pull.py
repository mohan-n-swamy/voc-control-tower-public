"""Pull TelephonyProvider CDR rows via API and feed the existing cdr_import path."""

from __future__ import annotations

import csv
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import typer
from pydantic import BaseModel

from src.lib.ozonetel_client import TelephonyProviderAuthError, TelephonyProviderError, fetch_cdr_day
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers.cdr_import import _CDR_COLUMN_MAP

app = typer.Typer(name="cdr-api-pull", add_completion=False)

_IST = ZoneInfo("Asia/Kolkata")

# API-row key -> cdr_import destination key. CSV source headers are derived by
# inverting cdr_import's canonical map, so this worker cannot drift from it.
_API_TO_DEST = {
    "CallDate": "call_date",
    "StartTime": "start_time",
    "Status": "status",
    "TalkTime": "talk_time",
    "CallerID": "caller_no",
    "E164": "caller_e164",
    "AgentName": "agent_name",
    "CallAudio": "recording_url",
    "UCID": "ucid",
    "CallID": "call_id",
}


class CdrApiPullSummary(BaseModel):
    days: int = 0
    rows_fetched: int = 0
    files_imported: int = 0
    dry_run: bool = False
    skipped: str | None = None


def _dest_to_source() -> dict[str, str]:
    return {dest: src for src, dest in _CDR_COLUMN_MAP.items()}


def _api_row_to_dest(row: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for api_key, dest in _API_TO_DEST.items():
        val = str(row.get(api_key, "") or "")
        if dest == "call_date" and val:
            try:
                val = datetime.strptime(val, "%Y-%m-%d").strftime("%d-%m-%Y")
            except ValueError:
                pass
        out[dest] = val
    return out


def _write_csv(rows: list[dict[str, str]], path: str) -> int:
    inv = _dest_to_source()
    headers = [inv[d] for d in _API_TO_DEST.values() if d in inv]
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({inv[d]: value for d, value in row.items() if d in inv})
    return len(rows)


def _run_import(csv_path: str) -> int:
    proc = subprocess.run(
        [sys.executable, "-m", "src.workers.cdr_import", "--csv", csv_path],
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if proc.stdout:
        print(proc.stdout[-2000:])
    if proc.returncode != 0 and proc.stderr:
        # stderr was previously swallowed — a crashing cdr_import left no trace
        # in the journal (found 2026-07-22, InFailedSqlTransaction invisible).
        print(proc.stderr[-2000:], file=sys.stderr)
    return proc.returncode


@app.command()
def pull(
    day: Optional[str] = typer.Option(None, help="YYYY-MM-DD (default: today IST)"),
    also_yesterday: bool = typer.Option(False, "--also-yesterday"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    log = setup_worker_logging("cdr_api_pull")
    if os.environ.get("VOC_CT_CDR_PULL_ENABLED", "1") != "1":
        emit_summary(CdrApiPullSummary(skipped="VOC_CT_CDR_PULL_ENABLED!=1"))
        raise typer.Exit(int(ExitCode.OK))

    today_ist = datetime.now(_IST).date()
    days: list[date] = [date.fromisoformat(day)] if day else [today_ist]
    if also_yesterday:
        days.insert(0, days[0] - timedelta(days=1))

    total_rows, imported_files, rc_worst = 0, 0, 0
    for requested_day in days:
        try:
            rows = fetch_cdr_day(requested_day)
        except TelephonyProviderAuthError as exc:
            log.error("TelephonyProvider_auth_failed", extra={"reason": str(exc)[:200]})
            raise typer.Exit(int(ExitCode.CONFIG)) from exc
        except TelephonyProviderError as exc:
            log.error(
                "TelephonyProvider_fetch_failed",
                extra={"day": str(requested_day), "reason": str(exc)[:200]},
            )
            raise typer.Exit(int(ExitCode.UPSTREAM)) from exc

        dest_rows = [_api_row_to_dest(row) for row in rows]
        total_rows += len(dest_rows)
        if dry_run or not dest_rows:
            log.info(
                "pull_day",
                extra={"day": str(requested_day), "rows": len(dest_rows), "dry_run": dry_run},
            )
            continue

        with tempfile.NamedTemporaryFile(mode="w", suffix=f"-cdr-{requested_day}.csv", delete=False) as temp_file:
            path = temp_file.name
        try:
            _write_csv(dest_rows, path)
            rc = _run_import(path)
            rc_worst = max(rc_worst, rc)
            imported_files += 1
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    emit_summary(
        CdrApiPullSummary(
            days=len(days),
            rows_fetched=total_rows,
            files_imported=imported_files,
            dry_run=dry_run,
        )
    )
    raise typer.Exit(int(ExitCode.UPSTREAM) if rc_worst != 0 else int(ExitCode.OK))


if __name__ == "__main__":
    app()
