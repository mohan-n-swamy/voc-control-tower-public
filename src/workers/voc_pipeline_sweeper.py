"""
voc-pipeline-sweeper — off-peak backlog driver.

Scans nps.callback_queue for rows stuck in pre-terminal states and dispatches
the appropriate next-stage worker via asyncio.create_subprocess_exec.

State → worker mapping (mirrors _WORKER_AUTO_ADVANCE in
src/services/voc_orchestrator/routes/pipelines.py):

    completed_call      → cdr_import
    recording_received  → stt_worker
    transcribed         → llm_extract_worker
    extracted           → voc_sheet_sync

State transitions are handled by Slice H's auto-advance after each worker
exits — this sweeper only kicks off the next stage.

Usage:
    python -m src.workers.voc_pipeline_sweeper sweep
    python -m src.workers.voc_pipeline_sweeper sweep --off-peak-only
    python -m src.workers.voc_pipeline_sweeper sweep --dry-run
    python -m src.workers.voc_pipeline_sweeper sweep --max-rows 20 --capacity-threshold-cpu 60

Exit codes:
    0 = ok (including "skipped" cases — nothing dispatched is still 0)
    1 = upstream-error (subprocess dispatch failure)
    2 = data-error
    3 = config-error
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, setup_worker_logging

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Off-peak window in IST: 02:00-06:00 (exclusive of 06:00)
_OFFPEAK_IST_START_H = 2  # 02:00 IST
_OFFPEAK_IST_END_H = 6  # 06:00 IST (exclusive)

# Eligible states and their next worker
# Must stay in sync with _WORKER_AUTO_ADVANCE in routes/pipelines.py
_STATE_WORKER_MAP: dict[str, str] = {
    "completed_call": "cdr_import",
    "recording_received": "stt_worker",
    "transcribed": "llm_extract_worker",
    "extracted": "voc_sheet_sync",
}

_ELIGIBLE_STATES: tuple[str, ...] = tuple(_STATE_WORKER_MAP.keys())

app = typer.Typer(
    name="voc-pipeline-sweeper",
    help=(
        "Off-peak backlog sweeper: scans nps.callback_queue for stuck rows "
        "and dispatches the appropriate next-stage worker."
    ),
    add_completion=False,
)


# ---------------------------------------------------------------------------
# Off-peak check
# ---------------------------------------------------------------------------


def _ist_hour_minute(now_utc: datetime) -> tuple[int, int]:
    """Return (hour, minute) in IST (UTC+5:30) from a UTC datetime."""
    total_minutes = now_utc.hour * 60 + now_utc.minute + 330  # +5h30m
    total_minutes %= 1440  # wrap at midnight
    return divmod(total_minutes, 60)


def is_offpeak(now_utc: datetime | None = None) -> bool:
    """
    Return True if the current IST time is in the off-peak window
    [02:00, 06:00).

    Args:
        now_utc: UTC datetime to check (defaults to datetime.now(UTC)).
    """
    if now_utc is None:
        now_utc = datetime.now(tz=timezone.utc)
    ist_hour, _ = _ist_hour_minute(now_utc)
    return _OFFPEAK_IST_START_H <= ist_hour < _OFFPEAK_IST_END_H


# ---------------------------------------------------------------------------
# Capacity check
# ---------------------------------------------------------------------------


def _cpu_percent_psutil() -> float | None:
    """Try to get 1-second CPU utilisation via psutil. Returns None on import error."""
    try:
        import psutil  # type: ignore[import]

        return psutil.cpu_percent(interval=1)
    except ImportError:
        return None


def _cpu_percent_proc() -> float | None:
    """
    Fallback: read /proc/loadavg and normalise by CPU count.

    Returns None if /proc/loadavg is unavailable (macOS dev).
    """
    try:
        with open("/proc/loadavg") as fh:
            load1 = float(fh.read().split()[0])
        cpu_count = os.cpu_count() or 1
        return min((load1 / cpu_count) * 100.0, 100.0)
    except (OSError, ValueError):
        return None


def capacity_ok(threshold_pct: int) -> bool:
    """
    Return True if host CPU utilisation is below threshold_pct.

    Tries psutil first; falls back to /proc/loadavg; if neither available
    (macOS dev with no psutil), returns True (assume capacity is fine).
    """
    pct = _cpu_percent_psutil()
    if pct is None:
        pct = _cpu_percent_proc()
    if pct is None:
        return True  # can't measure -- optimistic
    return pct < threshold_pct


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _build_dsn() -> str:
    """Kept for back-compat with tests that monkey-patch this function. The
    canonical resolution now lives in src.lib.sync_db.get_sync_conn (substrate
    move 2026-05-16). This shim returns the composed-DSN-3rd-tier shape.
    """
    return (
        f"host={os.environ.get('PG_HOST', 'localhost')} "
        f"port={os.environ.get('PG_PORT', '5432')} "
        f"dbname={os.environ.get('PG_DB', 'voc_control_tower')} "
        f"user={os.environ.get('PG_USER', 'voc')} "
        f"password={os.environ.get('PG_PASSWORD', '')}"
    )


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator")


def _fetch_eligible_rows(max_rows: int) -> list[dict]:
    """
    SELECT up to max_rows queue rows in eligible states, oldest first.

    Returns list of dicts: {queue_id, status}.
    Raises RuntimeError on DB errors.
    """
    try:
        import psycopg  # type: ignore[import]  # noqa: F401 — kept for ImportError guard
    except ImportError:
        raise RuntimeError("psycopg not installed -- cannot query DB")

    placeholders = ", ".join(f"'{s}'" for s in _ELIGIBLE_STATES)
    sql = (
        f"SELECT q.queue_id, q.status, "
        f"(SELECT MAX(e.extraction_id) FROM nps.extraction e WHERE e.queue_id = q.queue_id) "
        f"FROM nps.callback_queue q "
        f"WHERE q.status IN ({placeholders}) "
        f"ORDER BY q.inserted_at ASC "
        f"LIMIT {int(max_rows)}"
    )
    with _get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
    return [{"queue_id": row[0], "status": row[1], "extraction_id": row[2]} for row in rows]


# ---------------------------------------------------------------------------
# Subprocess dispatch
# ---------------------------------------------------------------------------


async def _dispatch_one(
    queue_id: int,
    worker_module: str,
    extraction_id: int | None = None,
) -> tuple[int, str]:
    """
    Launch the next-stage worker for this queue row.

    Most workers take --queue-id. voc_sheet_sync is the exception: it appends a
    single extraction row to the VOC sheet and takes
    `--mode append --extraction-id <id>` (it has no --queue-id option).
    Dispatching it with --queue-id is a usage error → exit 2 (the 2026-05-26
    sweeper bug — every extracted row was skipped).

    Returns (exit_code, stdout_text).
    Uses asyncio.create_subprocess_exec -- NOT shell=True.
    All args are hardcoded module paths or validated integers.
    """
    if worker_module == "voc_sheet_sync":
        if extraction_id is None:
            return 2, "no extraction_id for voc_sheet_sync (cannot append)"
        cmd = [
            "python",
            "-m",
            f"src.workers.{worker_module}",
            "--mode",
            "append",
            "--extraction-id",
            str(extraction_id),
        ]
    else:
        cmd = [
            "python",
            "-m",
            f"src.workers.{worker_module}",
            "--queue-id",
            str(queue_id),
        ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_bytes, _stderr_bytes = await proc.communicate()
    stdout_text = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
    return proc.returncode, stdout_text


async def _run_sweep(
    rows: list[dict],
    dry_run: bool,
) -> tuple[list[dict], list[dict]]:
    """
    Dispatch workers for each eligible row sequentially.

    Returns (dispatched, worker_skipped) lists.
    """
    dispatched: list[dict] = []
    worker_skipped: list[dict] = []

    for row in rows:
        queue_id: int = row["queue_id"]
        from_state: str = row["status"]
        worker: str = _STATE_WORKER_MAP[from_state]

        if dry_run:
            dispatched.append(
                {
                    "queue_id": queue_id,
                    "from_state": from_state,
                    "worker": worker,
                    "exit_code": None,
                    "dry_run": True,
                }
            )
            continue

        exit_code, _stdout = await _dispatch_one(queue_id, worker, row.get("extraction_id"))
        entry: dict = {
            "queue_id": queue_id,
            "from_state": from_state,
            "worker": worker,
            "exit_code": exit_code,
        }
        if exit_code == 0:
            dispatched.append(entry)
        else:
            worker_skipped.append({**entry, "reason": f"worker_exit_{exit_code}"})

    return dispatched, worker_skipped


# ---------------------------------------------------------------------------
# CLI command
# ---------------------------------------------------------------------------


@app.command()
def sweep(
    off_peak_only: bool = typer.Option(
        False,
        "--off-peak-only",
        help=(
            "Skip execution if IST local time is outside the off-peak window "
            "(02:00-06:00 IST). Returns exit 0 with skipped summary."
        ),
    ),
    max_rows: int = typer.Option(
        50,
        "--max-rows",
        help="Maximum number of queue rows to process per run.",
        min=1,
        max=500,
    ),
    capacity_threshold_cpu: int = typer.Option(
        70,
        "--capacity-threshold-cpu",
        help="Skip if host CPU utilisation exceeds this percentage.",
        min=1,
        max=100,
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help=(
            "Report what WOULD be dispatched without calling any subprocess. "
            "exit_code will be null in the dispatched list."
        ),
    ),
) -> None:
    """
    One-shot sweep: find stuck queue rows, dispatch next-stage workers.

    Emits a JSON summary to stdout as the last line (orchestrator contract).
    """
    log = setup_worker_logging("voc-pipeline-sweeper")
    t0 = time.monotonic()

    log.info(
        "sweeper_start",
        extra={
            "off_peak_only": off_peak_only,
            "max_rows": max_rows,
            "capacity_threshold_cpu": capacity_threshold_cpu,
            "dry_run": dry_run,
        },
    )

    # --- Off-peak gate ---
    if off_peak_only and not is_offpeak():
        summary = {
            "scanned_rows": 0,
            "dispatched": [],
            "skipped": [],
            "skipped_reason": "outside_off_peak_window",
            "duration_seconds": round(time.monotonic() - t0, 2),
        }
        log.info("sweeper_skipped_off_peak")
        print(json.dumps(summary), flush=True)
        raise typer.Exit(code=ExitCode.OK)

    # --- Capacity gate ---
    if not capacity_ok(capacity_threshold_cpu):
        summary = {
            "scanned_rows": 0,
            "dispatched": [],
            "skipped": [],
            "skipped_reason": "capacity_high",
            "duration_seconds": round(time.monotonic() - t0, 2),
        }
        log.info(
            "sweeper_skipped_capacity",
            extra={"threshold_pct": capacity_threshold_cpu},
        )
        print(json.dumps(summary), flush=True)
        raise typer.Exit(code=ExitCode.OK)

    # --- Fetch eligible rows ---
    try:
        rows = _fetch_eligible_rows(max_rows)
    except RuntimeError as exc:
        summary = {
            "scanned_rows": 0,
            "dispatched": [],
            "skipped": [],
            "skipped_reason": f"db_error: {exc}",
            "duration_seconds": round(time.monotonic() - t0, 2),
        }
        log.error("sweeper_db_error", extra={"error": str(exc)})
        print(json.dumps(summary), flush=True)
        raise typer.Exit(code=ExitCode.CONFIG)

    if not rows:
        summary = {
            "scanned_rows": 0,
            "dispatched": [],
            "skipped": [],
            "skipped_reason": "no_eligible_rows",
            "duration_seconds": round(time.monotonic() - t0, 2),
        }
        log.info("sweeper_no_eligible_rows")
        print(json.dumps(summary), flush=True)
        raise typer.Exit(code=ExitCode.OK)

    # --- Dispatch ---
    dispatched, worker_skipped = asyncio.run(_run_sweep(rows, dry_run=dry_run))

    skipped_reason: Optional[str] = "dry_run" if dry_run else None

    duration = round(time.monotonic() - t0, 2)
    summary = {
        "scanned_rows": len(rows),
        "dispatched": dispatched,
        "skipped": worker_skipped,
        "skipped_reason": skipped_reason,
        "duration_seconds": duration,
    }

    log.info(
        "sweeper_done",
        extra={
            "scanned": len(rows),
            "dispatched": len(dispatched),
            "worker_skipped": len(worker_skipped),
            "dry_run": dry_run,
            "duration_s": duration,
        },
    )
    print(json.dumps(summary), flush=True)

    # The sweeper's job is to SCAN eligible rows and DISPATCH downstream workers.
    # If it got here it did that successfully — downstream worker failures (gws
    # missing, TelephonyProvider-403-locked recordings, fd_429) are the workers' problem,
    # surfaced in worker_skipped + their own logs + the data-quality guard, NOT
    # the sweeper's. Failing the sweeper unit on downstream failures produced a
    # permanently-red unit that masked which layer was actually broken
    # (2026-06-19 sync-outage triage). Sweeper-internal failures (DB error)
    # already exit CONFIG at the _fetch_eligible_rows guard above; everything
    # that reaches here is a clean sweep → exit 0.
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
