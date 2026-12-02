"""
notification_log_purge — TTL purge for notification_log.

Context (2026-06-13 Audit Theme 2):
    The notification_log table grows unbounded: 1 row per outbound notification event.
    No TTL = silent accumulation until storage/performance critical.

This worker deletes rows older than --retention-days (default 30).

Invocation:
    python -m src.workers.notification_log_purge [--dry-run] [--retention-days N]

Exit codes:
    0 = ok | 1 = config-error | 2 = db-error

Last stdout line: JSON summary {"deleted_rows": N, "retention_days": N, "mode": "..."}
"""

from __future__ import annotations

import json
import os

import typer

app = typer.Typer(
    name="notification-log-purge",
    help="TTL purge for notification_log. See Audit Theme 2.",
    add_completion=False,
)


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator (notification_log writer)."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator")


@app.command()
def main(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Count rows to delete but write nothing.",
    ),
    retention_days: int = typer.Option(
        30,
        "--retention-days",
        min=1,
        max=365,
        help="Delete rows with created_at older than this many days. Default: 30.",
    ),
) -> None:
    """Purge stale rows from notification_log."""
    mode = "dry-run" if dry_run else "live"

    if not (
        os.environ.get("VOC_PG_ORCHESTRATOR_PASSWORD")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("PG_PASSWORD")
        or os.environ.get("VOC_PG_PASSWORD")
    ):
        _emit(
            {
                "error": (
                    "No DB credentials found in env (need one of: "
                    "VOC_PG_ORCHESTRATOR_PASSWORD, DATABASE_URL, "
                    "PG_PASSWORD, VOC_PG_PASSWORD)."
                ),
                "mode": mode,
            }
        )
        raise typer.Exit(code=1)

    try:
        conn = _get_pg_conn()
    except Exception as exc:
        _emit({"error": f"db_connect_failed: {exc}", "mode": mode})
        raise typer.Exit(code=2)

    if dry_run:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM notification_log " "WHERE created_at < NOW() - INTERVAL '%s days'",
                (retention_days,),
            )
            would_delete = cur.fetchone()[0]
        conn.close()
        _emit(
            {
                "mode": mode,
                "would_delete": would_delete,
                "retention_days": retention_days,
            }
        )
        raise typer.Exit(code=0)

    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM notification_log " "WHERE created_at < NOW() - INTERVAL '%s days'",
                (retention_days,),
            )
            deleted_rows = cur.rowcount
        conn.commit()
    except Exception as exc:
        conn.rollback()
        conn.close()
        _emit({"error": f"delete_failed: {exc}", "mode": mode})
        raise typer.Exit(code=2)
    finally:
        conn.close()

    _emit(
        {
            "mode": mode,
            "deleted_rows": deleted_rows,
            "retention_days": retention_days,
        }
    )
    raise typer.Exit(code=0)


def _emit(payload: dict) -> None:
    print(json.dumps(payload))


if __name__ == "__main__":
    app()
