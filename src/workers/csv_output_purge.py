"""
csv_output_purge — TTL purge for data/outputs/*.csv files.

Context (Axis 7 PII audit 2026-05-16):
    callback_csv_writer emits TelephonyProvider-callbacks-YYYY-MM-DD.csv files
    containing customer_phone in E.164 format. Files are gitignored but
    transit email/Slack/USB to TelephonyProvider ops — no encryption-at-rest, no TTL.
    This worker deletes files older than --retention-days (default 7) to
    bound the exposure window.

Invocation:
    python -m src.workers.csv_output_purge [--dry-run] [--retention-days N]
    python -m src.workers.csv_output_purge --output-dir data/outputs/ --dry-run

Exit codes:
    0 = ok | 1 = config-error | 2 = runtime-error

Last stdout line: JSON summary {"deleted_files": N, "retention_days": N, "mode": "..."}

G-guards:
    G-1 — systemd timer: voc-ct-csv-output-purge.timer (daily 03:45 UTC)
    G-2 — dry-run V-gate: --dry-run should show 0 immediately after a live run

V-gates:
    V-dry-run    — --dry-run: prints would-delete count, writes nothing
    V-idempotent — re-run after purge: deleted_files=0
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import typer

app = typer.Typer(
    name="csv-output-purge",
    help="TTL purge for data/outputs/*.csv (customer_phone PII). See Axis 7 audit 2026-05-16.",
    add_completion=False,
)


@app.command()
def main(
    output_dir: str = typer.Option(
        "data/outputs",
        "--output-dir",
        help="Directory containing *.csv files to purge.",
    ),
    retention_days: int = typer.Option(
        7,
        "--retention-days",
        min=1,
        max=365,
        help="Delete *.csv files with mtime older than this many days. Default: 7.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="List files that would be deleted without deleting them.",
    ),
) -> None:
    """Purge stale *.csv files from the output directory."""
    mode = "dry-run" if dry_run else "live"
    out_path = Path(output_dir)

    if not out_path.exists():
        _emit({"mode": mode, "deleted_files": 0, "note": f"directory {output_dir!r} does not exist; nothing to purge"})
        raise typer.Exit(code=0)

    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=retention_days)
    candidates = [
        f
        for f in out_path.glob("*.csv")
        if f.is_file() and datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc) < cutoff
    ]

    if dry_run:
        for f in candidates:
            mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat()
            print(json.dumps({"action": "would_delete", "file": f.name, "mtime": mtime}))
        _emit(
            {
                "mode": mode,
                "would_delete": len(candidates),
                "retention_days": retention_days,
            }
        )
        raise typer.Exit(code=0)

    deleted = 0
    errors = []
    for f in candidates:
        try:
            mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat()
            size_bytes = f.stat().st_size
            f.unlink()
            deleted += 1
            print(
                json.dumps(
                    {
                        "action": "deleted",
                        "file": f.name,
                        "mtime": mtime,
                        "size_bytes": size_bytes,
                    }
                )
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{f.name}: {exc}")
            print(json.dumps({"action": "delete_failed", "file": f.name, "reason": str(exc)}), file=sys.stderr)

    _emit(
        {
            "mode": mode,
            "deleted_files": deleted,
            "retention_days": retention_days,
            "errors": errors,
        }
    )
    raise typer.Exit(code=0 if not errors else 2)


def _emit(payload: dict) -> None:
    """Print JSON summary as the last stdout line (matches worker convention)."""
    print(json.dumps(payload))


if __name__ == "__main__":
    app()
