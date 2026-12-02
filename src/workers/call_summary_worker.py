"""
call-summary-worker — M11 W1 LLM call-summary writer.

For each transcript in TelephonyProvider.transcript without an TelephonyProvider.call_summary row,
ask Claude to emit a structured narrative summary (summary_text + key_quote +
sentiment + next_action_hint + confidence) and persist.

Invocation:
    # Single transcript
    python -m src.workers.call_summary_worker --transcript-id 1234

    # Backfill all uncovered transcripts
    python -m src.workers.call_summary_worker --backfill [--limit 100] [--max-spend-usd 20]

    # Dry-run (LLM call + summary, no DB write)
    python -m src.workers.call_summary_worker --transcript-id 1234 --dry-run

Exit codes (per src.workers._cli.ExitCode):
    0 = ok | 1 = upstream-error (Anthropic API) | 2 = data-error (transcript missing)
    3 = config-error (missing key, DB unreachable, missing SDK)

# DESCRIPTIVE — caching only, no batching
# Per ~/.claude/rules/llm-cost-engineering.md: free-form narrative output;
# DO NOT batch multiple transcripts in one call (cross-contamination of
# evidence quotes between cases). Cache_control:ephemeral on system block
# delivers ~90% cache-read discount across the warm 5-min window.
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

import typer
from pydantic import BaseModel

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging

app = typer.Typer(
    name="call-summary-worker",
    help="Generate Claude call summaries for TelephonyProvider.transcript rows. See docs/plans/TelephonyProvider-spec.md.",
    add_completion=False,
)


# ---------------------------------------------------------------------------
# Summary result emitted to stdout
# ---------------------------------------------------------------------------


class CallSummaryResult(BaseModel):
    summary_id: int = 0
    transcript_id: int
    processed: int = 0
    skipped_existing: int = 0
    failed: int = 0
    spent_usd: float = 0.0
    cache_hit_rate: float = 0.0
    elapsed_seconds: float = 0.0
    backfill_mode: bool = False


# ---------------------------------------------------------------------------
# Claude system prompt (kept stable for prompt-cache hit)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are a call-summary synthesizer for Northstar Operations (a B2C
diagnostic-sample-collection service in India). You receive the redacted
transcript of a callback that a VoC associate placed to a customer who left a
low-NPS or painful-prick survey response after an at-home FieldSpecialist visit.

The transcript is speaker-labelled with **Agent:** (NorthstarOps VoC associate)
and **Customer:** lines. PII (phone numbers, full names, addresses) is already
masked.

Your job is to emit a structured summary by calling the `emit_call_summary` tool.

Style for `summary_text` (3-6 sentences, ~80-400 chars):
  - BLUF: lead with the bottom line (what the customer reported, then context)
  - Refer to the FieldSpecialist generically ("the FieldSpecialist") — never use names
  - Past-tense, third-person, factual
  - Surface the customer's specific complaint (late · rough · multi-prick · rude · grooming)
  - If the customer is happy / wrong-person / unreachable, say so plainly

For `key_quote`: pick ONE diagnostic verbatim line from the customer that best
captures their state. Up to 200 chars. Use direct quotation marks. If no
diagnostic quote exists (silent call, agent-only talk, refusal), emit "".

For `sentiment`:
  - positive    → customer recommends or praises
  - neutral     → factual report, no strong tone either way
  - mixed       → both good and bad notes
  - negative    → clear dissatisfaction, but not in distress
  - distressed  → emotional / scared / angry / unwell — needs immediate human touch

For `next_action_hint`:
  - no_action       → resolved on call, customer is fine
  - capa_trigger    → confirmed FieldSpecialist-side issue worth a CoC penalty / training
  - callback        → customer needs follow-up by lab/operations
  - escalate        → needs manager attention (medical safety, legal, refund dispute)
  - wrong_person    → call reached someone else; survey is not the customer's

For `confidence` (0.0-1.0): how clear is the customer's signal in this call?
Long clear customer turns → 0.8-0.95. Short / ambiguous / silent → 0.4-0.6.
Mostly silent / agent-only → 0.2-0.4."""


TOOL_DEFINITION: dict[str, Any] = {
    "name": "emit_call_summary",
    "description": "Emit a structured summary of a callback transcript.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary_text": {"type": "string", "minLength": 40, "maxLength": 800},
            "key_quote": {"type": "string", "maxLength": 200},
            "sentiment": {
                "type": "string",
                "enum": ["positive", "neutral", "mixed", "negative", "distressed"],
            },
            "next_action_hint": {
                "type": "string",
                "enum": ["no_action", "capa_trigger", "callback", "escalate", "wrong_person"],
            },
            "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        },
        "required": ["summary_text", "sentiment", "next_action_hint", "confidence"],
    },
}


# ---------------------------------------------------------------------------
# Pricing (Sonnet 4.6 as of 2026-05-14; update if pricing changes)
# ---------------------------------------------------------------------------

_PRICE_INPUT_PER_M = 3.00  # USD / 1M input tokens (uncached)
_PRICE_CACHED_PER_M = 0.30  # USD / 1M cache-read tokens
_PRICE_CACHE_WRITE_PER_M = 3.75  # USD / 1M cache-creation tokens (5min TTL)
_PRICE_OUTPUT_PER_M = 15.00  # USD / 1M output tokens


def _compute_cost_usd(usage: Any) -> float:
    """Compute call cost in USD from anthropic.types.Usage."""
    inp = float(getattr(usage, "input_tokens", 0))
    out = float(getattr(usage, "output_tokens", 0))
    cache_read = float(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cache_create = float(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    cost = (
        (inp - cache_read - cache_create) * _PRICE_INPUT_PER_M / 1_000_000
        + cache_read * _PRICE_CACHED_PER_M / 1_000_000
        + cache_create * _PRICE_CACHE_WRITE_PER_M / 1_000_000
        + out * _PRICE_OUTPUT_PER_M / 1_000_000
    )
    return round(cost, 6)


# ---------------------------------------------------------------------------
# Claude call
# ---------------------------------------------------------------------------


def _synthesize_one(
    client: Any,
    model: str,
    raw_text_redacted: str,
    nps: Optional[int],
    is_vpp: Optional[bool],
) -> tuple[dict[str, Any], Any, str, str]:
    """Returns (parsed_tool_input, usage, llm_provider, llm_model)."""
    # Tiny user-block context — kept SHORT so cache hit ratio stays high.
    ctx_bits = []
    if nps is not None:
        ctx_bits.append(f"NPS score: {nps}/5")
    if is_vpp:
        ctx_bits.append("VPP (painful-prick) survey")
    ctx_line = " · ".join(ctx_bits) if ctx_bits else "Bad-experience callback"

    user_block = f"Survey: {ctx_line}\n\nTranscript:\n{raw_text_redacted}"

    resp = client.messages.create(
        model=model,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[TOOL_DEFINITION],
        tool_choice={"type": "tool", "name": "emit_call_summary"},
        max_tokens=1024,
        messages=[{"role": "user", "content": [{"type": "text", "text": user_block}]}],
    )

    # Find the tool_use block
    parsed: Optional[dict[str, Any]] = None
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == "emit_call_summary":
            parsed = block.input  # type: ignore[attr-defined]
            break

    if parsed is None:
        raise RuntimeError(f"emit_call_summary tool_use not found in response (stop_reason={resp.stop_reason})")

    return parsed, resp.usage, "anthropic", model


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _connect():
    """Open psycopg conn as voc_telephony via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_telephony")


def _fetch_transcript(cur, transcript_id: int) -> Optional[dict[str, Any]]:
    cur.execute(
        """
        SELECT t.transcript_id, t.recording_id, t.queue_id, t.raw_text_redacted,
               q.request_id, q.specialist_id, q.nps, q.is_vpp
          FROM TelephonyProvider.transcript t
          JOIN nps.callback_queue q ON q.queue_id = t.queue_id
         WHERE t.transcript_id = %s
        """,
        (transcript_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _fetch_uncovered_transcript_ids(cur, limit: int, since: str) -> list[int]:
    """Return transcript_ids without a summary AND transcribed_at >= since.

    `since` scopes the backfill universe (per 2026-05-14 narrowing — only May 2026
    onwards rows get LLM summaries; older paid-Whisper transcripts stay as raw
    text without narrative). Cost & quality control: avoids unvalidated synthesis
    over the historical corpus per spec §15 stress-test Q5 residual.
    """
    cur.execute(
        """
        SELECT t.transcript_id
          FROM TelephonyProvider.transcript t
          LEFT JOIN TelephonyProvider.call_summary s ON s.transcript_id = t.transcript_id
         WHERE s.summary_id IS NULL
           AND t.transcribed_at >= %s
         ORDER BY t.transcribed_at ASC
         LIMIT %s
        """,
        (since, limit),
    )
    return [r[0] for r in cur.fetchall()]


def _resolve_customer_id(cur, request_id: Optional[str]) -> Optional[int]:
    if not request_id:
        return None
    try:
        cur.execute(
            "SELECT customer_id FROM request_journey.journey WHERE request_id = %s LIMIT 1",
            (request_id,),
        )
        row = cur.fetchone()
        return row[0] if row and row[0] else None
    except Exception:  # noqa: BLE001
        return None  # request_journey/customer_id not populated for this row — acceptable


def _insert_summary(
    cur,
    transcript_row: dict[str, Any],
    parsed: dict[str, Any],
    usage: Any,
    llm_provider: str,
    llm_model: str,
    cost_usd: float,
    customer_id: Optional[int],
) -> int:
    cur.execute(
        """
        INSERT INTO TelephonyProvider.call_summary
            (transcript_id, recording_id, queue_id, request_id, specialist_id, customer_id,
             summary_text, key_quote, sentiment, next_action_hint, confidence,
             llm_provider, llm_model, tokens_in, tokens_out, cached_tokens_in, cost_usd)
        VALUES (%s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s)
        ON CONFLICT (transcript_id) DO NOTHING
        RETURNING summary_id
        """,
        (
            transcript_row["transcript_id"],
            transcript_row["recording_id"],
            transcript_row["queue_id"],
            transcript_row.get("request_id"),
            transcript_row.get("specialist_id"),
            customer_id,
            parsed["summary_text"],
            parsed.get("key_quote", ""),
            parsed["sentiment"],
            parsed["next_action_hint"],
            float(parsed["confidence"]),
            llm_provider,
            llm_model,
            int(getattr(usage, "input_tokens", 0) or 0),
            int(getattr(usage, "output_tokens", 0) or 0),
            int(getattr(usage, "cache_read_input_tokens", 0) or 0),
            cost_usd,
        ),
    )
    row = cur.fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@app.command()
def main(
    transcript_id: Optional[int] = typer.Option(
        None, "--transcript-id", help="Generate summary for a single transcript_id."
    ),
    backfill: bool = typer.Option(False, "--backfill", help="Iterate all uncovered transcripts."),
    limit: int = typer.Option(100, "--limit", help="Max transcripts per backfill pass."),
    max_spend_usd: float = typer.Option(20.0, "--max-spend-usd", help="Abort backfill if running total exceeds this."),
    model: str = typer.Option("claude-sonnet-4-6", "--model", help="Anthropic model id."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Run LLM but skip DB write."),
    since: str = typer.Option(
        "2026-05-01",
        "--since",
        help="Backfill scope floor — only synthesise summaries for transcripts "
        "transcribed_at >= this date. Default 2026-05-01 keeps the historical "
        "paid-Whisper corpus untouched (older calls stay as raw text only).",
    ),
) -> None:
    """Generate Claude narrative summaries for TelephonyProvider.transcript rows."""
    log = setup_worker_logging("call-summary-worker")
    t0 = time.monotonic()

    # Mode validation
    if not (transcript_id or backfill):
        log.error("config_error", extra={"reason": "must pass --transcript-id N or --backfill"})
        emit_summary(CallSummaryResult(transcript_id=0))
        raise typer.Exit(code=ExitCode.CONFIG)

    # SDK + key
    try:
        import anthropic
    except ImportError:
        log.error("config_error", extra={"reason": "anthropic SDK not installed"})
        emit_summary(CallSummaryResult(transcript_id=transcript_id or 0))
        raise typer.Exit(code=ExitCode.CONFIG)

    if not os.environ.get("ANTHROPIC_API_KEY"):
        log.error("config_error", extra={"reason": "ANTHROPIC_API_KEY not set"})
        emit_summary(CallSummaryResult(transcript_id=transcript_id or 0))
        raise typer.Exit(code=ExitCode.CONFIG)

    client = anthropic.Anthropic()

    # DB
    try:
        conn = _connect()
    except Exception as e:  # noqa: BLE001
        log.error("config_error", extra={"reason": f"DB connection failed: {str(e)[:200]}"})
        emit_summary(CallSummaryResult(transcript_id=transcript_id or 0))
        raise typer.Exit(code=ExitCode.CONFIG)

    processed = 0
    skipped = 0
    failed = 0
    spent = 0.0
    cache_in_total = 0
    in_total = 0
    last_summary_id = 0

    try:
        with conn:
            with conn.cursor() as cur:
                # Build the work-list
                if backfill:
                    ids = _fetch_uncovered_transcript_ids(cur, limit, since)
                    log.info(
                        "backfill_start",
                        extra={
                            "queued": len(ids),
                            "limit": limit,
                            "since": since,
                        },
                    )
                else:
                    ids = [int(transcript_id)]  # type: ignore[arg-type]

                for tid in ids:
                    # Cost cap
                    if backfill and spent >= max_spend_usd:
                        log.info("cost_cap_hit", extra={"spent_usd": spent, "cap_usd": max_spend_usd})
                        break

                    tx = _fetch_transcript(cur, tid)
                    if not tx:
                        log.error("data_error", extra={"transcript_id": tid, "reason": "not found"})
                        failed += 1
                        continue

                    if not (tx.get("raw_text_redacted") or "").strip():
                        log.error("data_error", extra={"transcript_id": tid, "reason": "empty redacted text"})
                        failed += 1
                        continue

                    try:
                        parsed, usage, provider, model_used = _synthesize_one(
                            client,
                            model,
                            tx["raw_text_redacted"],
                            tx.get("nps"),
                            tx.get("is_vpp"),
                        )
                    except Exception as e:  # noqa: BLE001
                        log.error(
                            "upstream_error",
                            extra={
                                "transcript_id": tid,
                                "reason": str(e)[:300],
                            },
                        )
                        failed += 1
                        continue

                    cost = _compute_cost_usd(usage)
                    spent += cost
                    in_total += int(getattr(usage, "input_tokens", 0) or 0)
                    cache_in_total += int(getattr(usage, "cache_read_input_tokens", 0) or 0)

                    if dry_run:
                        log.info(
                            "dry_run_summary",
                            extra={
                                "transcript_id": tid,
                                "sentiment": parsed["sentiment"],
                                "next_action_hint": parsed["next_action_hint"],
                                "confidence": parsed["confidence"],
                                "cost_usd": cost,
                            },
                        )
                        processed += 1
                        continue

                    # Per-row SAVEPOINT: a DB error on one transcript's write
                    # must NOT poison the surrounding `with conn:` transaction
                    # (prior crash: InFailedSqlTransaction — an unguarded insert
                    # error aborted the txn, then every later _fetch_transcript
                    # failed "commands ignored until end of transaction block",
                    # 2026-06-19). Roll back only the failed row, keep the rest.
                    cur.execute("SAVEPOINT cs_row")
                    try:
                        customer_id = _resolve_customer_id(cur, tx.get("request_id"))
                        sid = _insert_summary(
                            cur,
                            tx,
                            parsed,
                            usage,
                            provider,
                            model_used,
                            cost,
                            customer_id,
                        )
                        cur.execute("RELEASE SAVEPOINT cs_row")
                    except Exception as e:  # noqa: BLE001
                        cur.execute("ROLLBACK TO SAVEPOINT cs_row")
                        cur.execute("RELEASE SAVEPOINT cs_row")
                        log.error(
                            "db_error",
                            extra={"transcript_id": tid, "reason": str(e)[:300]},
                        )
                        failed += 1
                        continue
                    if sid == 0:
                        skipped += 1
                    else:
                        processed += 1
                        last_summary_id = sid

                    if processed and processed % 25 == 0:
                        log.info(
                            "backfill_progress",
                            extra={
                                "processed": processed,
                                "skipped": skipped,
                                "failed": failed,
                                "spent_usd": round(spent, 4),
                            },
                        )
    finally:
        conn.close()

    cache_hit_rate = round(cache_in_total / in_total, 4) if in_total else 0.0

    summary = CallSummaryResult(
        summary_id=last_summary_id,
        transcript_id=transcript_id or 0,
        processed=processed,
        skipped_existing=skipped,
        failed=failed,
        spent_usd=round(spent, 4),
        cache_hit_rate=cache_hit_rate,
        elapsed_seconds=round(time.monotonic() - t0, 3),
        backfill_mode=backfill,
    )

    log.info("call_summary_worker_ok", extra=summary.model_dump(mode="json"))
    emit_summary(summary)

    if failed > 0 and processed == 0:
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
