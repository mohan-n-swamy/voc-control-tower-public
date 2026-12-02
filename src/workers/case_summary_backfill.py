"""
case-summary-backfill — POST /v1/case-summary/{id}/synthesize for cq rows
without a workbench.case_summary entry.

Background (2026-05-12 Mohan + Claude session):
  Auto-synthesis was designed to fire when nps.extraction is written
  (case_summary_trigger.py eager path). But extraction only exists post-
  transcript (manual S3 paste), so fresh NPS-flagged cases NEVER get
  synthesised. 12,431 historical rows came from a one-shot lift tool;
  no continuous mechanism existed. Result: 3,474 cases since 2026-05-11
  had no synthesis → queue UI shows "(no synthesis yet)".

This worker closes that gap. It:
  1. Selects nps.callback_queue rows lacking a workbench.case_summary
  2. POSTs each to case-summary-api's /synthesize endpoint
  3. The API idempotently re-uses any existing row (force_resynthesize=False)
  4. Concurrency via asyncio + semaphore (default 5 parallel calls)
  5. Cost-capped via --max-cost-usd (default $50; bypass with --no-cost-cap)

Modes:
  --mode backfill     one-shot; ALL rows lacking summary (capped by --limit)
  --mode incremental  hourly; rows scheduled in last N hours (--since-hours)

Idempotency: case-summary-api default body (no force_resynthesize) returns
existing row when present → safe to re-run.

Cost: ~$0.045/case (Sonnet 4.6 + extended thinking; system prompt cached).
  3,474 backfill = ~$156 one-time
  Steady-state hourly: 50-200/day = $2-10/day

Invocation:
  python -m src.workers.case_summary_backfill --mode backfill --limit 5      # smoke
  python -m src.workers.case_summary_backfill --mode backfill --max-cost-usd 200
  python -m src.workers.case_summary_backfill --mode incremental --since-hours 24
  python -m src.workers.case_summary_backfill --mode backfill --dry-run     # list-only

Exit codes:
  0 = ok | 1 = upstream-error (case-summary-api unreachable / 5xx loop)
  2 = data-error (cost cap hit before completion)
  3 = config-error (missing env: PG_*, VOC_CT_INTERNAL_API_KEY, CASE_SUMMARY_API_URL)
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx
import typer

# ── env / defaults ────────────────────────────────────────────────────────────
_DEFAULT_CASE_SUMMARY_URL = "http://voc-ct-case-summary:8004"
_DEFAULT_TIMEOUT_S = 60.0  # Sonnet+thinking median 2-4s, cap conservative
_DEFAULT_CONCURRENCY = 5  # parallel /synthesize POSTs
_DEFAULT_MAX_COST_USD = 50.0
_DEFAULT_LIMIT = 5000  # cap rows per backfill run
_PER_CASE_COST_GUESS = 0.045  # for pre-flight cost cap; actual cost from response

app = typer.Typer(add_completion=False, no_args_is_help=False)


@dataclass
class _Summary:
    mode: str
    rows_eligible: int = 0
    rows_attempted: int = 0
    rows_synthesised: int = 0
    rows_existing: int = 0  # API idempotent-hit (already present)
    rows_failed: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    error: Optional[str] = None
    errors_by_kind: dict[str, int] = field(default_factory=dict)
    cost_cap_hit: bool = False


# ── DB ────────────────────────────────────────────────────────────────────────
def _get_pg_conn():
    """Open psycopg conn as voc_case_summary via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.

    NOTE: legacy implementation forced PG_HOST + PG_USER + PG_PASSWORD env
    vars (KeyError if absent). The substrate lib walks WORKER_DATABASE_URL →
    composed → DATABASE_URL with proper precedence, matching the rest of the
    worker fleet. PG_* env vars still work as overrides.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_case_summary")


def _select_missing(conn, *, mode: str, limit: int, since_hours: int) -> list[int]:
    """Return queue_ids that have NO workbench.case_summary row.

    backfill: ALL missing (cq) rows, newest first.
    incremental: only cq rows scheduled in the last `since_hours` hours.
    """
    where_extra = ""
    params: tuple = ()
    if mode == "incremental":
        where_extra = "AND cq.scheduled_at >= NOW() - INTERVAL '1 hour' * %s"
        params = (since_hours,)
    sql = f"""
        SELECT cq.queue_id
        FROM nps.callback_queue cq
        LEFT JOIN workbench.case_summary cs ON cs.case_id = cq.queue_id
        WHERE cs.case_id IS NULL
          {where_extra}
        ORDER BY cq.queue_id DESC
        LIMIT %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, params + (limit,))
        return [row[0] for row in cur.fetchall()]


# ── HTTP (case-summary-api) ───────────────────────────────────────────────────
async def _synthesize_one(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    queue_id: int,
    sem: asyncio.Semaphore,
) -> tuple[int, str, float]:
    """POST /v1/case-summary/{id}/synthesize. Returns (queue_id, status, cost_usd).

    status: "synthesised" | "existing" | "error:<kind>"
    """
    async with sem:
        url = f"{base_url}/v1/case-summary/{queue_id}/synthesize"
        try:
            resp = await client.post(
                url,
                headers={"X-Internal-Key": api_key, "Content-Type": "application/json"},
                json={},
                timeout=_DEFAULT_TIMEOUT_S,
            )
        except httpx.TimeoutException:
            return queue_id, "error:timeout", 0.0
        except httpx.HTTPError as exc:
            return queue_id, f"error:http_{type(exc).__name__}", 0.0

        if resp.status_code == 200:
            try:
                body = resp.json()
            except Exception:
                return queue_id, "error:non_json_200", 0.0
            cost = float(body.get("cost_usd") or 0.0)
            # API doesn't currently distinguish "newly synthesised" vs "existing"
            # in status code — both are 200. If cost_usd > 0 → newly synthesised.
            if cost > 0:
                return queue_id, "synthesised", cost
            return queue_id, "existing", 0.0
        if resp.status_code == 404:
            return queue_id, "error:case_not_found", 0.0
        if 500 <= resp.status_code < 600:
            return queue_id, f"error:server_{resp.status_code}", 0.0
        return queue_id, f"error:http_{resp.status_code}", 0.0


async def _run_backfill_async(
    queue_ids: list[int],
    base_url: str,
    api_key: str,
    concurrency: int,
    max_cost_usd: float,
    no_cost_cap: bool,
    summary: _Summary,
    log_progress_every: int = 25,
) -> None:
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient() as client:
        # Process in chunks of size `concurrency` so:
        #  (a) requests run truly in parallel (gather inside chunk), and
        #  (b) we can still cost-cap between chunks.
        i = 0
        chunk_size = max(1, concurrency)
        for start in range(0, len(queue_ids), chunk_size):
            if not no_cost_cap and summary.cost_usd >= max_cost_usd:
                summary.cost_cap_hit = True
                break
            chunk = queue_ids[start : start + chunk_size]
            results = await asyncio.gather(*[_synthesize_one(client, base_url, api_key, qid, sem) for qid in chunk])
            for qid_done, status, cost in results:
                i += 1
                summary.rows_attempted += 1
                summary.cost_usd += cost
                if status == "synthesised":
                    summary.rows_synthesised += 1
                elif status == "existing":
                    summary.rows_existing += 1
                else:
                    summary.rows_failed += 1
                    summary.errors_by_kind[status] = summary.errors_by_kind.get(status, 0) + 1
                if i % log_progress_every == 0:
                    print(
                        json.dumps(
                            {
                                "msg": "progress",
                                "attempted": summary.rows_attempted,
                                "synthesised": summary.rows_synthesised,
                                "existing": summary.rows_existing,
                                "failed": summary.rows_failed,
                                "cost_usd": round(summary.cost_usd, 4),
                            }
                        ),
                        file=sys.stderr,
                    )


# ── CLI ───────────────────────────────────────────────────────────────────────
@app.command()
def main(
    mode: str = typer.Option(
        "backfill",
        "--mode",
        help="backfill | incremental",
    ),
    limit: int = typer.Option(
        _DEFAULT_LIMIT,
        "--limit",
        help="Cap rows processed per run. Default 5000.",
        min=1,
    ),
    since_hours: int = typer.Option(
        24,
        "--since-hours",
        help="For --mode incremental: cq.scheduled_at >= NOW() - N hours. Default 24.",
        min=1,
    ),
    concurrency: int = typer.Option(
        _DEFAULT_CONCURRENCY,
        "--concurrency",
        help="Parallel /synthesize POSTs. Default 5. Cap 10 to stay within rate limits.",
        min=1,
        max=10,
    ),
    max_cost_usd: float = typer.Option(
        _DEFAULT_MAX_COST_USD,
        "--max-cost-usd",
        help="Stop when cumulative cost exceeds this. Default $50.",
        min=0.01,
    ),
    no_cost_cap: bool = typer.Option(
        False,
        "--no-cost-cap",
        help="Disable cost cap (DANGEROUS — only for authorised one-shot backfills).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="List queue_ids that would be synthesised. No POST calls.",
    ),
) -> None:
    """Synthesise missing case_summary rows by POSTing to case-summary-api."""
    t0 = time.monotonic()
    summary = _Summary(mode=mode)

    # ── env validation ───────────────────────────────────────────────────────
    base_url = os.environ.get("CASE_SUMMARY_API_URL", _DEFAULT_CASE_SUMMARY_URL)
    api_key = os.environ.get("VOC_CT_INTERNAL_API_KEY", "")
    if not api_key:
        summary.error = "VOC_CT_INTERNAL_API_KEY not set"
        _emit(summary, t0)
        raise typer.Exit(code=3)
    for k in ("PG_HOST", "PG_USER", "PG_PASSWORD"):
        if not os.environ.get(k):
            summary.error = f"{k} not set"
            _emit(summary, t0)
            raise typer.Exit(code=3)
    if mode not in ("backfill", "incremental"):
        summary.error = f"unknown mode: {mode}"
        _emit(summary, t0)
        raise typer.Exit(code=3)

    # ── select eligible queue_ids ────────────────────────────────────────────
    try:
        conn = _get_pg_conn()
        try:
            queue_ids = _select_missing(conn, mode=mode, limit=limit, since_hours=since_hours)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        summary.error = f"db_select: {exc}"[:300]
        _emit(summary, t0)
        raise typer.Exit(code=1)

    summary.rows_eligible = len(queue_ids)

    if dry_run:
        print(json.dumps({"mode": mode, "dry_run": True, "queue_ids": queue_ids[:50], "rows_eligible": len(queue_ids)}))
        _emit(summary, t0)
        return

    if summary.rows_eligible == 0:
        _emit(summary, t0)
        return

    # ── pre-flight cost cap check ────────────────────────────────────────────
    est_cost = summary.rows_eligible * _PER_CASE_COST_GUESS
    if not no_cost_cap and est_cost > max_cost_usd:
        print(
            json.dumps(
                {
                    "msg": "cost_estimate_exceeds_cap",
                    "rows_eligible": summary.rows_eligible,
                    "estimated_cost_usd": round(est_cost, 2),
                    "max_cost_usd": max_cost_usd,
                    "action": "will stop mid-run when cap hit",
                }
            ),
            file=sys.stderr,
        )

    # ── run synthesis ────────────────────────────────────────────────────────
    try:
        asyncio.run(
            _run_backfill_async(
                queue_ids=queue_ids,
                base_url=base_url,
                api_key=api_key,
                concurrency=concurrency,
                max_cost_usd=max_cost_usd,
                no_cost_cap=no_cost_cap,
                summary=summary,
            )
        )
    except KeyboardInterrupt:
        summary.error = "interrupted"

    _emit(summary, t0)


def _emit(summary: _Summary, t0: float) -> None:
    summary.duration_s = round(time.monotonic() - t0, 2)
    status = "ok" if summary.error is None and not summary.cost_cap_hit else "partial"
    if summary.error:
        status = "error"
    print(
        json.dumps(
            {
                "summary": {
                    "mode": summary.mode,
                    "status": status,
                    "rows_eligible": summary.rows_eligible,
                    "rows_attempted": summary.rows_attempted,
                    "rows_synthesised": summary.rows_synthesised,
                    "rows_existing": summary.rows_existing,
                    "rows_failed": summary.rows_failed,
                    "cost_usd": round(summary.cost_usd, 4),
                    "duration_s": summary.duration_s,
                    "cost_cap_hit": summary.cost_cap_hit,
                    "errors_by_kind": summary.errors_by_kind,
                    "error": summary.error,
                }
            }
        )
    )


if __name__ == "__main__":
    app()
