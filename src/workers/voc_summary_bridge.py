"""M16-W2 bridge worker — composes case_summary_synthesizer (W2, LLM brain)
with voc_complaints.case (M16, central case spine).

Typer CLI with two subcommands:

  synthesize-batch : Cron path (every 5 min via systemd timer
                     voc-ct-voc-summary.{service,timer}). Selects up to
                     --limit cases where summary IS NULL / empty AND
                     last_human_edit_at IS NULL AND pipeline_status IN
                     ('new', 'triaged', 'investigating') AND received_at >
                     NOW() - INTERVAL '14 days'. Per case: gathers M16-native
                     inputs → synthesizes via Sonnet 4.6 (descriptive output,
                     caching-only) → PATCHes the case via voc-complaints-api
                     with summary + llm_cost_usd_total + llm_model + provider.
                     Re-synthesis path (--rerun-limit, default 5): pulls cases
                     whose case_action.action_type='llm_rerun' is newer than
                     case.refreshed_at AND last_human_edit_at IS NULL. Daily
                     cost cap via VOC_SUMMARY_DAILY_BUDGET_USD (default $50);
                     worker exits clean (code 0) when budget hit.

  synthesize-one   : On-demand path — process a single voc_case_id passed via
                     --voc-case-id. Same logic as one iteration of the batch
                     loop. For manual operator use + debugging.

Locked design (spec docs/plans/voc-summary-m16-integration.md, 2026-05-15):
  - PATCH via voc-complaints-api (NOT direct PG write). M16 audit trail.
  - last_human_edit_at sticky-edit lock = invariant. Worker NEVER overrides.
  - PG role: voc_aggregator (read-only on enrichment surfaces).
  - HTTP PATCH headers: X-Internal-Key (auth) + X-Actor-Email (audit clean).
  - Advisory lock 820 (M16: 816 / reflect 817 / sheet 818 / gap 819 / summary 820).

LLM cost discipline (per ~/.claude/rules/llm-cost-engineering.md):
  - Lever 1 (prompt caching) active inside synthesizer (system block cached).
  - Lever 2 (tool schema with enums + bounds) active inside synthesizer.
  - Lever 3 (output batching) SKIPPED — descriptive narrative; batching mixes
    voices. Marked `# DESCRIPTIVE — caching only, no batching` at call site.
  - Lever 4 (Batch API) SKIPPED — near-real-time bridge worker on standard
    endpoint.

Exit codes (src.workers._cli.ExitCode):
  0 = ok           | 1 = upstream-error (LLM / HTTP / DB unreachable)
  2 = data-error   | 3 = config-error (missing env)
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]

# Lazy import — pydantic-typed summary lives next to the worker
try:  # pragma: no cover
    from pydantic import BaseModel
except ImportError:  # pragma: no cover
    BaseModel = object  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ADVISORY_LOCK_KEY = 820  # M16 family: 816/817/818/819/820
_DEFAULT_LIMIT = 30
_DEFAULT_RERUN_LIMIT = 5
_LOOKBACK_DAYS = 14
_DEFAULT_DAILY_BUDGET_USD = 50.0
_BRIDGE_ACTOR_EMAIL = "voc_summary_bridge@ops.example.org"
_LLM_PROVIDER = "anthropic"


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_SYNTHESIZED = Counter(
        "voc_summary_synthesized_total",
        "voc_summary_bridge synthesize-and-PATCH outcomes",
        ["source", "status"],  # status: ok / patch_failed / synth_failed / skipped
    )
    _M_FAILED = Counter(
        "voc_summary_failed_total",
        "voc_summary_bridge unrecoverable per-case errors by reason",
        ["reason"],
    )
    _M_BUDGET_CAP = Counter(
        "voc_summary_budget_cap_hits_total",
        "Number of runs where the daily cost cap aborted the batch",
    )
else:  # pragma: no cover
    _M_SYNTHESIZED = _M_FAILED = _M_BUDGET_CAP = None


def _metric_inc(metric, labels: dict[str, str], n: int = 1) -> None:
    if metric is None or n == 0:
        return
    try:
        if labels:
            metric.labels(**labels).inc(n)
        else:
            metric.inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Summary dataclass — emitted as last stdout line (orchestrator-friendly)
# ---------------------------------------------------------------------------


class _BridgeSummary(BaseModel):  # type: ignore[misc]
    """Final summary line for orchestrator consumption."""

    mode: str
    rows_seen: int = 0
    rows_synthesized: int = 0
    rows_patch_failed: int = 0
    rows_synth_failed: int = 0
    rows_rerun: int = 0
    cost_usd_total: float = 0.0
    budget_cap_hit: bool = False
    daily_budget_usd: float = _DEFAULT_DAILY_BUDGET_USD
    spent_usd_24h_before: float = 0.0
    elapsed_seconds: float = 0.0
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# DB connection — voc_aggregator (read-only on reflector sources via mig 080)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_aggregator via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_aggregator", autocommit=False)


def _try_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Selection queries — locked verbatim from spec §"Selection query"
# ---------------------------------------------------------------------------


# New-cases batch: never synthesized + sticky-edit unlocked + in active pipeline.
#
# FOR UPDATE SKIP LOCKED was removed 2026-05-16 (substrate move). The advisory
# lock at _try_advisory_lock() in cmd_synthesize_batch is the actual concurrency
# mechanism — only one bridge worker pass runs at a time per pg_advisory_lock
# key 820. The PATCH path opens its own conn via voc-complaints-api which holds
# its own row lock during the case-row mutation. FOR UPDATE here was redundant
# with the advisory lock AND fragile per
# memory/feedback_for_update_per_row_commit_is_honor_system.md (works only
# because the role owns the table → no privilege failure, but the design
# was honor-system the moment the pass started doing work outside the
# transaction-boundary).
_NEW_BATCH_SQL = """
SELECT voc_case_id, source, source_pk
FROM voc_complaints.case
WHERE (summary IS NULL OR summary = '')
  AND last_human_edit_at IS NULL
  AND pipeline_status IN ('new', 'triaged', 'investigating')
  AND received_at > NOW() - make_interval(days => %s)
ORDER BY received_at DESC
LIMIT %s
"""

# Re-synthesis batch: explicit llm_rerun emission newer than refreshed_at +
# sticky-edit unlocked. Distinct so a single case isn't pulled twice when
# multiple llm_rerun rows exist.
_RERUN_BATCH_SQL = """
SELECT c.voc_case_id, c.source, c.source_pk
FROM voc_complaints.case c
WHERE c.last_human_edit_at IS NULL
  AND EXISTS (
    SELECT 1 FROM voc_complaints.case_action a
    WHERE a.voc_case_id = c.voc_case_id
      AND a.action_type = 'llm_rerun'
      AND a.action_at > c.refreshed_at
      AND a.action_at > NOW() - INTERVAL '24 hours'
  )
ORDER BY c.refreshed_at ASC
LIMIT %s
"""

# Budget probe — sum cost over last 24h, regardless of who wrote it.
_BUDGET_PROBE_SQL = """
SELECT COALESCE(SUM(llm_cost_usd_total), 0.0)
FROM voc_complaints.case
WHERE refreshed_at > NOW() - INTERVAL '24 hours'
  AND llm_cost_usd_total IS NOT NULL
"""


# ---------------------------------------------------------------------------
# HTTP PATCH to voc-complaints-api — single mutation path
# ---------------------------------------------------------------------------


def _voc_complaints_base_url() -> str:
    """Compose the voc-complaints-api base URL.

    Defaults to the docker-compose service DNS name (port 8019).
    Override with VOC_COMPLAINTS_API_URL for local / smoke testing.
    """
    # `or` handles both unset AND empty-string (systemd substitutes ${VAR:-default}
    # to empty string, not the default — caught live 2026-05-15).
    return (os.environ.get("VOC_COMPLAINTS_API_URL", "").strip() or "http://voc-ct-voc-complaints:8019").rstrip("/")


def _patch_case(
    voc_case_id: int,
    summary_text: str,
    cost_usd: Optional[float],
    model_id: Optional[str],
    *,
    actor_email: str = _BRIDGE_ACTOR_EMAIL,
    timeout: float = 30.0,
) -> tuple[bool, Optional[str]]:
    """PATCH /v1/voc/case/{voc_case_id} with the synthesized summary + cost.

    Returns (ok, error_text). Body is the M16 PATCH allowlist subset:
        {summary, llm_cost_usd_total, llm_model, llm_provider}
    M16 PATCH auto-emits a summary_edited case_action in the SAME txn.
    """
    import httpx  # type: ignore[import]

    api_key = os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip()
    if not api_key:
        return False, "VOC_CT_INTERNAL_API_KEY env var not set"

    url = f"{_voc_complaints_base_url()}/v1/voc/case/{voc_case_id}"
    body: dict[str, Any] = {
        "summary": summary_text,
        "llm_model": model_id,
        "llm_provider": _LLM_PROVIDER,
    }
    if cost_usd is not None:
        body["llm_cost_usd_total"] = round(float(cost_usd), 6)

    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.patch(
                url,
                json=body,
                headers={
                    "X-Internal-Key": api_key,
                    "X-Actor-Email": actor_email,
                    "Content-Type": "application/json",
                },
            )
        if 200 <= resp.status_code < 300:
            return True, None
        return False, f"PATCH {url} → {resp.status_code} {resp.text[:200]}"
    except Exception as e:  # noqa: BLE001
        return False, f"PATCH exception: {str(e)[:200]}"


# ---------------------------------------------------------------------------
# Per-case core — gather → synthesize → PATCH
# ---------------------------------------------------------------------------


def _synthesize_and_patch_one(
    voc_case_id: int,
    source: str,
    *,
    pg_conn,
    anthropic_client,
    log: "logging.Logger",
) -> tuple[bool, Optional[float], Optional[str], Optional[str]]:
    """Process one case end-to-end.

    Returns (ok, cost_usd, model_id, failure_reason).
    Caller increments the appropriate counters based on the return.
    """
    from src.lib.case_summary_synthesizer import (
        gather_inputs_from_voc_case,
        synthesize,
    )

    # 1. Gather inputs — pure read on aggregator role
    try:
        inputs = gather_inputs_from_voc_case(voc_case_id, pg_conn)
    except ValueError as e:
        log.warning(
            "voc_summary_bridge_case_not_found",
            extra={"voc_case_id": voc_case_id, "error": str(e)[:120]},
        )
        return False, None, None, "case_not_found"
    except Exception as e:  # noqa: BLE001
        log.warning(
            "voc_summary_bridge_gather_failed",
            extra={"voc_case_id": voc_case_id, "error": str(e)[:200]},
        )
        return False, None, None, "gather_failed"

    # 2. Synthesize — descriptive narrative; cache hit on system block.
    # DESCRIPTIVE — caching only, no batching
    # Each case-summary is a multi-paragraph narrative built from a unique
    # set of M16 inputs. Batching across cases risks evidence cross-contam.
    # Lever 1 (cache) is wired inside synthesize(); Lever 3+4 deliberately
    # skipped. See ~/.claude/rules/llm-cost-engineering.md §descriptive-output.
    try:
        rec = synthesize(inputs, anthropic_client, version=1)
    except Exception as e:  # noqa: BLE001
        log.warning(
            "voc_summary_bridge_synth_failed",
            extra={
                "voc_case_id": voc_case_id,
                "source": source,
                "error": str(e)[:200],
            },
        )
        return False, None, None, "synth_failed"

    # 3. PATCH the case via voc-complaints-api (M16 audit auto-emits).
    ok, err = _patch_case(
        voc_case_id=voc_case_id,
        summary_text=rec.synthesis_text,
        cost_usd=rec.cost_usd,
        model_id=rec.llm_model,
    )
    if not ok:
        log.warning(
            "voc_summary_bridge_patch_failed",
            extra={
                "voc_case_id": voc_case_id,
                "source": source,
                "error": (err or "")[:200],
            },
        )
        return False, rec.cost_usd, rec.llm_model, "patch_failed"

    return True, rec.cost_usd, rec.llm_model, None


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="voc-summary-bridge",
    add_completion=False,
    no_args_is_help=True,
    help=(
        "M16-W2 bridge — synthesize voc_complaints.case.summary via Sonnet 4.6 "
        "and PATCH back through voc-complaints-api."
    ),
)


@app.command("synthesize-batch")
def cmd_synthesize_batch(
    limit: int = typer.Option(
        _DEFAULT_LIMIT,
        min=1,
        max=500,
        help="Max NEW-case cases to synthesize this pass.",
    ),
    rerun_limit: int = typer.Option(
        _DEFAULT_RERUN_LIMIT,
        min=0,
        max=50,
        help="Max llm_rerun re-synthesis cases this pass.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Skip LLM + PATCH; just log selection.",
    ),
) -> None:
    """Every 5min cron pass — pick + synthesize + PATCH new (and rerun) cases."""
    log = setup_worker_logging("voc_summary_bridge")
    t0 = time.monotonic()
    summary = _BridgeSummary(mode="synthesize-batch")

    # Config — daily budget gate
    try:
        summary.daily_budget_usd = float(
            os.environ.get(
                "VOC_SUMMARY_DAILY_BUDGET_USD",
                str(_DEFAULT_DAILY_BUDGET_USD),
            )
        )
    except ValueError:
        summary.daily_budget_usd = _DEFAULT_DAILY_BUDGET_USD

    if not os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip():
        log.error(
            "voc_summary_bridge_missing_env",
            extra={"env": "VOC_CT_INTERNAL_API_KEY"},
        )
        summary.error = "missing VOC_CT_INTERNAL_API_KEY"
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    if not dry_run and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        log.error(
            "voc_summary_bridge_missing_env",
            extra={"env": "ANTHROPIC_API_KEY"},
        )
        summary.error = "missing ANTHROPIC_API_KEY"
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Open DB
    try:
        conn = _get_pg_conn()
    except Exception as e:  # noqa: BLE001
        log.error(
            "voc_summary_bridge_db_unreachable",
            extra={"error": str(e)[:200]},
        )
        summary.error = f"db_unreachable: {str(e)[:120]}"
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        # Advisory lock — silently skip if another pass is mid-flight
        if not _try_advisory_lock(conn):
            log.info(
                "voc_summary_bridge_lock_held_skipping",
                extra={"key": _ADVISORY_LOCK_KEY},
            )
            summary.elapsed_seconds = round(time.monotonic() - t0, 3)
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        # Budget circuit-breaker
        with conn.cursor() as cur:
            cur.execute(_BUDGET_PROBE_SQL)
            spent_row = cur.fetchone()
        spent = float(spent_row[0]) if spent_row else 0.0
        summary.spent_usd_24h_before = round(spent, 6)
        if spent >= summary.daily_budget_usd:
            log.warning(
                "voc_summary_bridge_budget_cap_hit",
                extra={
                    "spent_usd": spent,
                    "daily_budget_usd": summary.daily_budget_usd,
                },
            )
            summary.budget_cap_hit = True
            _metric_inc(_M_BUDGET_CAP, {}, 1)
            summary.elapsed_seconds = round(time.monotonic() - t0, 3)
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        # Anthropic client
        anthropic_client = None
        if not dry_run:
            try:
                import anthropic  # type: ignore[import]

                anthropic_client = anthropic.Anthropic(
                    api_key=os.environ["ANTHROPIC_API_KEY"],
                )
            except Exception as e:  # noqa: BLE001
                log.error(
                    "voc_summary_bridge_anthropic_init_failed",
                    extra={"error": str(e)[:200]},
                )
                summary.error = f"anthropic_init: {str(e)[:120]}"
                summary.elapsed_seconds = round(time.monotonic() - t0, 3)
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.UPSTREAM)

        # Select new-case batch (advisory lock key 820 already prevents
        # concurrent passes; FOR UPDATE removed 2026-05-16 — see _NEW_BATCH_SQL
        # comment + memory/feedback_for_update_per_row_commit_is_honor_system.md).
        # The PATCH path opens its own conn via voc-complaints-api which serialises
        # the case-row mutation under its own SELECT ... FOR UPDATE inside the
        # mutation transaction.
        with conn.cursor() as cur:
            cur.execute(_NEW_BATCH_SQL, (_LOOKBACK_DAYS, int(limit)))
            new_rows = cur.fetchall()

        # Select re-synthesis batch (idempotent — re-pass overwrites + emits
        # summary_edited audit row via M16 PATCH path).
        rerun_rows: list[tuple] = []
        if rerun_limit > 0:
            with conn.cursor() as cur:
                cur.execute(_RERUN_BATCH_SQL, (int(rerun_limit),))
                rerun_rows = cur.fetchall()

        all_rows: list[tuple[int, str, Optional[str], bool]] = []
        for r in new_rows:
            all_rows.append((int(r[0]), str(r[1]), r[2], False))
        for r in rerun_rows:
            all_rows.append((int(r[0]), str(r[1]), r[2], True))

        summary.rows_seen = len(all_rows)
        log.info(
            "voc_summary_bridge_selected",
            extra={
                "new_count": len(new_rows),
                "rerun_count": len(rerun_rows),
                "limit": limit,
                "rerun_limit": rerun_limit,
                "dry_run": dry_run,
            },
        )

        if dry_run:
            log.info(
                "voc_summary_bridge_dry_run_exit",
                extra={"rows_seen": summary.rows_seen},
            )
            summary.elapsed_seconds = round(time.monotonic() - t0, 3)
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        # Per-case loop — skip-and-retain on failure, no batch crash
        for voc_case_id, source, _source_pk, is_rerun in all_rows:
            ok, cost_usd, _model_id, reason = _synthesize_and_patch_one(
                voc_case_id=voc_case_id,
                source=source,
                pg_conn=conn,
                anthropic_client=anthropic_client,
                log=log,
            )
            if is_rerun:
                summary.rows_rerun += 1
            if ok:
                summary.rows_synthesized += 1
                if cost_usd is not None:
                    summary.cost_usd_total += float(cost_usd)
                _metric_inc(_M_SYNTHESIZED, {"source": source, "status": "ok"}, 1)
            else:
                if reason == "patch_failed":
                    summary.rows_patch_failed += 1
                    _metric_inc(
                        _M_SYNTHESIZED,
                        {"source": source, "status": "patch_failed"},
                        1,
                    )
                else:
                    summary.rows_synth_failed += 1
                    _metric_inc(
                        _M_SYNTHESIZED,
                        {"source": source, "status": "synth_failed"},
                        1,
                    )
                _metric_inc(_M_FAILED, {"reason": reason or "unknown"}, 1)

            # Per-case mid-pass cost cap re-check — if a single pass blows
            # past the daily cap, bail. Cheap re-probe avoids overshoot.
            if summary.cost_usd_total + summary.spent_usd_24h_before >= summary.daily_budget_usd:
                log.warning(
                    "voc_summary_bridge_budget_cap_mid_pass",
                    extra={
                        "cost_so_far": summary.cost_usd_total,
                        "spent_before": summary.spent_usd_24h_before,
                        "cap_usd": summary.daily_budget_usd,
                    },
                )
                summary.budget_cap_hit = True
                _metric_inc(_M_BUDGET_CAP, {}, 1)
                break

    finally:
        try:
            _release_advisory_lock(conn)
        except Exception:  # pragma: no cover
            pass
        try:
            conn.close()
        except Exception:  # pragma: no cover
            pass

    summary.cost_usd_total = round(summary.cost_usd_total, 6)
    summary.elapsed_seconds = round(time.monotonic() - t0, 3)
    log.info(
        "voc_summary_bridge_done",
        extra={
            "rows_seen": summary.rows_seen,
            "rows_synthesized": summary.rows_synthesized,
            "rows_synth_failed": summary.rows_synth_failed,
            "rows_patch_failed": summary.rows_patch_failed,
            "rows_rerun": summary.rows_rerun,
            "cost_usd_total": summary.cost_usd_total,
            "budget_cap_hit": summary.budget_cap_hit,
            "elapsed_seconds": summary.elapsed_seconds,
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


@app.command("synthesize-one")
def cmd_synthesize_one(
    voc_case_id: int = typer.Option(
        ...,
        "--voc-case-id",
        min=1,
        help="The single voc_complaints.case.voc_case_id to synthesize.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Skip LLM + PATCH; just log gather.",
    ),
) -> None:
    """On-demand path — synthesize + PATCH a single case. For ops + debug."""
    log = setup_worker_logging("voc_summary_bridge")
    t0 = time.monotonic()
    summary = _BridgeSummary(mode="synthesize-one")

    if not os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip():
        log.error(
            "voc_summary_bridge_missing_env",
            extra={"env": "VOC_CT_INTERNAL_API_KEY"},
        )
        summary.error = "missing VOC_CT_INTERNAL_API_KEY"
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    if not dry_run and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        log.error(
            "voc_summary_bridge_missing_env",
            extra={"env": "ANTHROPIC_API_KEY"},
        )
        summary.error = "missing ANTHROPIC_API_KEY"
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        conn = _get_pg_conn()
    except Exception as e:  # noqa: BLE001
        log.error(
            "voc_summary_bridge_db_unreachable",
            extra={"error": str(e)[:200]},
        )
        summary.error = f"db_unreachable: {str(e)[:120]}"
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        # Look up source so we can label metrics + audit appropriately.
        with conn.cursor() as cur:
            cur.execute(
                "SELECT source FROM voc_complaints.case WHERE voc_case_id = %s",
                (voc_case_id,),
            )
            row = cur.fetchone()
        if not row:
            log.error(
                "voc_summary_bridge_case_not_found",
                extra={"voc_case_id": voc_case_id},
            )
            summary.error = f"voc_case_id {voc_case_id} not found"
            summary.elapsed_seconds = round(time.monotonic() - t0, 3)
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.DATA)
        source = str(row[0])
        summary.rows_seen = 1

        if dry_run:
            log.info(
                "voc_summary_bridge_dry_run_one",
                extra={"voc_case_id": voc_case_id, "source": source},
            )
            summary.elapsed_seconds = round(time.monotonic() - t0, 3)
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            import anthropic  # type: ignore[import]

            anthropic_client = anthropic.Anthropic(
                api_key=os.environ["ANTHROPIC_API_KEY"],
            )
        except Exception as e:  # noqa: BLE001
            log.error(
                "voc_summary_bridge_anthropic_init_failed",
                extra={"error": str(e)[:200]},
            )
            summary.error = f"anthropic_init: {str(e)[:120]}"
            summary.elapsed_seconds = round(time.monotonic() - t0, 3)
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)

        ok, cost_usd, _model_id, reason = _synthesize_and_patch_one(
            voc_case_id=voc_case_id,
            source=source,
            pg_conn=conn,
            anthropic_client=anthropic_client,
            log=log,
        )

        if ok:
            summary.rows_synthesized = 1
            if cost_usd is not None:
                summary.cost_usd_total = round(float(cost_usd), 6)
            _metric_inc(_M_SYNTHESIZED, {"source": source, "status": "ok"}, 1)
        else:
            if reason == "patch_failed":
                summary.rows_patch_failed = 1
                _metric_inc(
                    _M_SYNTHESIZED,
                    {"source": source, "status": "patch_failed"},
                    1,
                )
            else:
                summary.rows_synth_failed = 1
                _metric_inc(
                    _M_SYNTHESIZED,
                    {"source": source, "status": "synth_failed"},
                    1,
                )
            _metric_inc(_M_FAILED, {"reason": reason or "unknown"}, 1)
            summary.error = reason
    finally:
        try:
            conn.close()
        except Exception:  # pragma: no cover
            pass

    summary.elapsed_seconds = round(time.monotonic() - t0, 3)
    log.info(
        "voc_summary_bridge_done",
        extra={
            "mode": "synthesize-one",
            "voc_case_id": voc_case_id,
            "ok": summary.rows_synthesized == 1,
            "cost_usd": summary.cost_usd_total,
            "elapsed_seconds": summary.elapsed_seconds,
        },
    )
    emit_summary(summary)
    exit_code = ExitCode.OK if summary.rows_synthesized == 1 else ExitCode.UPSTREAM
    raise typer.Exit(code=exit_code)


# ---------------------------------------------------------------------------
# __main__ entry — `python -m src.workers.voc_summary_bridge ...`
# ---------------------------------------------------------------------------


def main() -> None:  # pragma: no cover
    """Entrypoint for `python -m src.workers.voc_summary_bridge`."""
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
