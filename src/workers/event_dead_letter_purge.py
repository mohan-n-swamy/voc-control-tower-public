"""
event_dead_letter_purge — TTL purge for request_journey.event_dead_letter.

Context (2026-05-16 Axis 8 audit):
    The event_dead_letter table has grown to 4.18M rows / 794MB, all with
    reason='request_not_in_journey'. At ~13.5K rows/day and with no TTL,
    the table will accumulate 2.5M+ additional rows over 6 months.

This worker deletes rows older than --retention-days (default 30) using
a single idempotent DELETE. Re-running against the same DB produces 0 net
deletes once old rows are gone.

Invocation:
    python -m src.workers.event_dead_letter_purge [--dry-run] [--retention-days N]

Exit codes:
    0 = ok | 1 = config-error | 2 = db-error

Last stdout line: JSON summary {"deleted_rows": N, "retention_days": N, "mode": "..."}

G-guards:
    G-1 — systemd timer: voc-ct-event-dead-letter-purge.timer (daily 03:33 UTC)
    G-2 — ops/data-quality-check.sh guard: event_dead_letter row count < 500K

V-gates:
    V-dry-run  — --dry-run: prints would-delete count, writes nothing
    V-idempotent — re-run after purge: deleted_rows=0
"""

from __future__ import annotations

import json
import os

import typer

app = typer.Typer(
    name="event-dead-letter-purge",
    help="TTL purge for request_journey.event_dead_letter. See Axis 8 audit 2026-05-16.",
    add_completion=False,
)


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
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
        help="Delete rows with inserted_at older than this many days. Default: 30.",
    ),
) -> None:
    """Purge stale rows from request_journey.event_dead_letter."""
    mode = "dry-run" if dry_run else "live"

    # ── 1. Check DB config ──────────────────────────────────────────────────
    # 2026-05-20: stale pre-sync_db env-var check. Worker connects via
    # get_sync_conn("voc_orchestrator") → reads VOC_PG_ORCHESTRATOR_PASSWORD
    # (or DATABASE_URL fallback) per registry. PG_PASSWORD/VOC_PG_PASSWORD
    # legacy aliases no longer needed.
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

    # ── 2. Connect ──────────────────────────────────────────────────────────
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        _emit({"error": f"db_connect_failed: {exc}", "mode": mode})
        raise typer.Exit(code=2)

    # ── 3. Dry-run: COUNT only ──────────────────────────────────────────────
    if dry_run:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM request_journey.event_dead_letter "
                "WHERE inserted_at < NOW() - INTERVAL '%s days'",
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

    # ── 4. Live DELETE ──────────────────────────────────────────────────────
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM request_journey.event_dead_letter " "WHERE inserted_at < NOW() - INTERVAL '%s days'",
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
    """Print JSON summary as the last stdout line (matches worker convention)."""
    print(json.dumps(payload))


if __name__ == "__main__":
    app()
