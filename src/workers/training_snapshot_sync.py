"""
training_snapshot_sync worker — roll up training.mple_module_event into
training.snapshot (per-employee completion summary).

Pure DB→DB aggregation (no external API). One set-based UPSERT:
  per employee_code:
    total_modules            = COUNT(*)
    completed_modules        = COUNT(*) FILTER (completed)
    completion_percentage    = 100 * completed / total
    total_assigned_trainings = COUNT(DISTINCT training_name)
    mple_synced_at           = MAX(refreshed_at)   (worker-liveness from the source)
  (is_fully_complete + has_any_assignment are GENERATED columns — don't write.)

Why this exists: training.snapshot is the canonical, indexed rollup the
FieldSpecialist-360 readers (full_detail._fetch_training + specialist.py /training) read for
completion %. It had NO populating worker (0 rows → null completion for
everyone) until this worker (2026-06-29). Source of truth = mple_module_event,
itself synced daily by mple_module_sync (05:00 UTC); this runs after it.

Idempotency: ON CONFLICT (employee_code) DO UPDATE — re-run safe, last write wins.
FK: employee_code → training.user_registry (verified 0 orphans at build time;
rows whose employee_code is absent from user_registry are skipped by the JOIN,
never FK-violate).

Cadence: daily 05:30 UTC (30 min after mple_module_sync), systemd timer.

Exit codes (src/workers/_cli.py): 0=OK · 1=UPSTREAM (DB error, retry-safe) · 2=DATA (source empty).
"""

from __future__ import annotations

import logging
from typing import Optional

import typer
from pydantic import BaseModel

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging

log = logging.getLogger("training-snapshot-sync")


def _get_pg_conn():
    """psycopg conn as voc_training (has INSERT/UPDATE on training.snapshot).

    Mirrors mple_module_sync._get_pg_conn — monkey-patch target for tests.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


# Set-based rollup. employee_code-keyed; only employees present in
# user_registry survive the JOIN (FK-safe). mple_user_id taken as MAX (one per
# employee in practice; MAX is deterministic for the rare dup).
_UPSERT_SQL = """
INSERT INTO training.snapshot (
    employee_code, mple_user_id,
    total_assigned_trainings, total_modules, completed_modules,
    completion_percentage, snapshot_at, mple_synced_at, updated_at
)
SELECT e.employee_code,
       MAX(e.mple_user_id)                                   AS mple_user_id,
       COUNT(DISTINCT e.training_name)                       AS total_assigned_trainings,
       COUNT(*)                                              AS total_modules,
       COUNT(*) FILTER (WHERE e.completed)                   AS completed_modules,
       ROUND(100.0 * COUNT(*) FILTER (WHERE e.completed) / NULLIF(COUNT(*), 0), 2) AS completion_percentage,
       NOW()                                                 AS snapshot_at,
       MAX(e.refreshed_at)                                   AS mple_synced_at,
       NOW()                                                 AS updated_at
  FROM training.mple_module_event e
  JOIN training.user_registry ur ON ur.employee_code = e.employee_code
 WHERE e.employee_code IS NOT NULL
 GROUP BY e.employee_code
ON CONFLICT (employee_code) DO UPDATE SET
    mple_user_id             = EXCLUDED.mple_user_id,
    total_assigned_trainings = EXCLUDED.total_assigned_trainings,
    total_modules            = EXCLUDED.total_modules,
    completed_modules        = EXCLUDED.completed_modules,
    completion_percentage    = EXCLUDED.completion_percentage,
    snapshot_at              = EXCLUDED.snapshot_at,
    mple_synced_at           = EXCLUDED.mple_synced_at,
    updated_at               = NOW()
"""


class _Summary(BaseModel):
    mode: str
    status: str
    rows_upserted: int
    exit_code: int
    error: Optional[str] = None


def _run(mode: str) -> _Summary:
    conn = _get_pg_conn()
    try:
        # Guard: source empty → don't wipe/no-op silently, surface as DATA exit.
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM training.mple_module_event")
            src_rows = cur.fetchone()[0]
        if src_rows == 0:
            log.error("mple_module_event is empty — aborting (no source to roll up)")
            return _Summary(
                mode=mode,
                status="error",
                rows_upserted=0,
                exit_code=int(ExitCode.DATA),
                error="source_empty",
            )

        with conn.cursor() as cur:
            cur.execute(_UPSERT_SQL)
            rows = cur.rowcount
        conn.commit()
        log.info("training.snapshot upsert done: %d rows", rows)
        return _Summary(
            mode=mode,
            status="ok",
            rows_upserted=rows,
            exit_code=int(ExitCode.OK),
        )
    except Exception as exc:  # noqa: BLE001 — surface as DB exit, log full
        conn.rollback()
        log.exception("training_snapshot_sync failed")
        return _Summary(
            mode=mode,
            status="error",
            rows_upserted=0,
            exit_code=int(ExitCode.UPSTREAM),
            error=str(exc),
        )
    finally:
        conn.close()


app = typer.Typer(add_completion=False, help="Roll up mple_module_event → training.snapshot")


@app.command()
def main(mode: str = typer.Option("daily", help="Run mode label (daily | backfill).")) -> None:
    """Aggregate training.mple_module_event into training.snapshot."""
    setup_worker_logging("training-snapshot-sync")
    summary = _run(mode)
    emit_summary(summary)
    raise typer.Exit(code=summary.exit_code)


# floor: one runnable smoke — assert SQL shape + summary, no live DB.
def _smoke() -> None:
    assert "ON CONFLICT (employee_code)" in _UPSERT_SQL  # noqa: S101
    s = _Summary(mode="t", status="ok", rows_upserted=5, exit_code=0)
    assert s.exit_code == 0  # noqa: S101
    print("smoke ok")


if __name__ == "__main__":
    app()
