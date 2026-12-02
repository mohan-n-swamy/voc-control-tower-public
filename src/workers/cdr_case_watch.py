"""cdr-case-watch — auto fetch-calls after a workbench click-to-call.

Locked design (Mohan 2026-07-23): fully ON-DEMAND transcription. When an
agent dials a customer from the case page (case_action
'click_to_call_requested'), the recording posts to TelephonyProvider a few minutes
after hangup. This worker — 5-min systemd timer
(ops/systemd/voc-ct-cdr-case-watch.timer) — finds those dials and runs the
SAME fetch-calls chain as the manual case-page button
(src.lib.cdr_case_fetch.run_fetch_chain, days=2) so the fresh call lands
imported + transcribed + summarized without a manual click.

Selection (per pass):
  - click_to_call_requested in the last 12h, at least 4 min old (recording
    needs time to post after hangup),
  - no newer fetch_calls_auto marker (chain already ran for this dial),
  - no non-stale running fetch_call_job (manual button may be mid-flight),
  - no cdr.call_transcript on a phone-matched row since the dial (someone
    already transcribed it — the dial-outcome UCID is PII-scrubbed, so this
    check matches by phone via nps.callback_queue, never by UCID).

Completion: the chain itself emits case_action 'fetch_calls_auto' (success
or failure), which excludes the dial from future passes. A dial whose
recording never posts is tried once, marked, and not retried until a newer
dial arrives.

Invocation:
    python -m src.workers.cdr_case_watch [--limit N] [--dry-run]

Exit codes (per src.workers._cli.ExitCode):
    0 = ok | 1 = upstream-error | 3 = config-error
"""

from __future__ import annotations

import time

import typer
from pydantic import BaseModel, Field

from src.lib.cdr_case_fetch import _emit_auto_marker, run_fetch_chain
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging

app = typer.Typer(name="cdr-case-watch", add_completion=False)

_ACTOR = "cdr_case_watch"
_LOOKBACK = "12 hours"
_MIN_DIAL_AGE = "4 minutes"
_AUTO_DAYS = 2  # recording posts minutes after hangup; 2 days is ample


class CdrCaseWatchSummary(BaseModel):
    candidates: int = 0
    chains_run: int = 0
    skipped_transcript_present: int = 0
    dry_run: bool = False
    elapsed_seconds: float = 0.0
    errors: list[str] = Field(default_factory=list)


# Dials eligible for an auto fetch-calls run. Marker + running-job guards are
# anti-joins; the transcript-presence check runs per candidate below (it needs
# the case's phone join, which is cheaper to probe one case at a time).
_SELECTION_SQL = """
SELECT a.voc_case_id, a.action_at
  FROM voc_complaints.case_action a
 WHERE a.action_type = 'click_to_call_requested'
   -- PostgreSQL does not allow a bind parameter inside INTERVAL syntax:
   -- psycopg renders it as $1, producing `INTERVAL $1` (syntax error).
   -- Bind the string, then cast the bound value to interval instead.
   AND a.action_at > NOW() - %(lookback)s::interval
   AND a.action_at < NOW() - %(min_age)s::interval
   AND NOT EXISTS (
       SELECT 1 FROM voc_complaints.case_action f
        WHERE f.voc_case_id = a.voc_case_id
          AND f.action_type = 'fetch_calls_auto'
          AND f.action_at > a.action_at
   )
   AND NOT EXISTS (
       SELECT 1 FROM voc_complaints.fetch_call_job j
        WHERE j.voc_case_id = a.voc_case_id
          AND j.status = 'running'
          AND j.created_at > NOW() - INTERVAL '30 minutes'
   )
 ORDER BY a.action_at ASC
 LIMIT %(limit)s
"""

# Phone-matched transcript landed since the dial? Matches via
# nps.callback_queue.customer_phone (routes_mutations precedent) — the
# dial-outcome audit's UCID is PII-scrubbed and MUST NOT be relied on.
_TRANSCRIPT_SINCE_DIAL_SQL = """
SELECT 1
  FROM voc_complaints.case vc
  JOIN nps.callback_queue cq ON cq.request_id = vc.request_id
  JOIN cdr.import_row cr ON cr.customer_phone = cq.customer_phone
  JOIN cdr.call_transcript ct ON ct.import_row_id = cr.import_row_id
 WHERE vc.voc_case_id = %s
   AND cr.call_started_at >= %s
 LIMIT 1
"""


def _connect():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator")


def select_candidates(cur, limit: int) -> list[dict]:
    """Dials needing an auto fetch-calls run. Extracted for unit tests."""
    cur.execute(_SELECTION_SQL, {"lookback": _LOOKBACK, "min_age": _MIN_DIAL_AGE, "limit": limit})
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]


def transcript_since_dial(cur, voc_case_id: int, dial_at) -> bool:
    cur.execute(_TRANSCRIPT_SINCE_DIAL_SQL, (voc_case_id, dial_at))
    return cur.fetchone() is not None


@app.command()
def watch(
    limit: int = typer.Option(10, "--limit", min=1, max=50, help="Max cases to process per pass."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Select only; no chain runs, no markers."),
) -> None:
    """One watch pass: find post-dial cases, run the fetch-calls chain for each."""
    log = setup_worker_logging("cdr_case_watch")
    t0 = time.monotonic()
    summary = CdrCaseWatchSummary(dry_run=dry_run)

    try:
        conn = _connect()
    except Exception as exc:  # noqa: BLE001
        log.error("config_error", extra={"reason": f"DB connection failed: {str(exc)[:200]}"})
        summary.errors.append(f"db_unreachable: {str(exc)[:120]}")
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG) from exc

    try:
        with conn.cursor() as cur:
            candidates = select_candidates(cur, limit)
        conn.commit()
        summary.candidates = len(candidates)
        log.info("cdr_case_watch_selected", extra={"candidates": len(candidates), "dry_run": dry_run})

        for cand in candidates:
            voc_case_id = int(cand["voc_case_id"])
            dial_at = cand["action_at"]

            with conn.cursor() as cur:
                already = transcript_since_dial(cur, voc_case_id, dial_at)
            conn.commit()
            if already:
                summary.skipped_transcript_present += 1
                if not dry_run:
                    # Mark so this dial isn't re-selected every pass.
                    _emit_auto_marker(conn, voc_case_id, _ACTOR, "skipped: transcript already present since dial")
                continue

            if dry_run:
                log.info("cdr_case_watch_dry_run", extra={"voc_case_id": voc_case_id})
                continue

            # Job row first (trigger_source='auto_watch') — the chain updates it.
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO voc_complaints.fetch_call_job
                        (voc_case_id, status, stage, days, created_by, trigger_source)
                    VALUES (%s, 'running', 'queued', %s, %s, 'auto_watch')
                    RETURNING job_id
                    """,
                    (voc_case_id, _AUTO_DAYS, _ACTOR),
                )
                job_id = int(cur.fetchone()[0])
            conn.commit()

            # The chain emits the fetch_calls_auto marker itself (done or failed).
            counts = run_fetch_chain(
                job_id=job_id,
                voc_case_id=voc_case_id,
                days=_AUTO_DAYS,
                actor=_ACTOR,
                trigger_source="auto_watch",
                log=log,
            )
            summary.chains_run += 1
            log.info("cdr_case_watch_chain_done", extra={"voc_case_id": voc_case_id, "job_id": job_id, **counts})
    finally:
        conn.close()

    summary.elapsed_seconds = round(time.monotonic() - t0, 3)
    log.info("cdr_case_watch_done", extra=summary.model_dump(mode="json"))
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
