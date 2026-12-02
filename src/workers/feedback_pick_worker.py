"""
src/workers/feedback_pick_worker.py

E3 — LLM-picked top-3 best + top-3 worst feedback quotes per FieldSpecialist.

For each active FieldSpecialist with NPS feedback (event_type='nps_comment_extract' in
specialist.event), Claude Haiku picks:
  - 3 "best" quotes  (most-positive, representative — severity=1 candidates first)
  - 3 "worst" quotes (most-negative, representative — severity=5/4 candidates first)

Results are stored in specialist.feedback_pick with rank ∈ {1,2,3}.  Rebuild semantics:
DELETE+INSERT, idempotent on re-run.  No per-day rows anymore.

SOURCE CHANGE (vs prior version)
  Old worker read from nps.callback_queue LEFT JOIN nps.extraction —
  but extraction has 0 rows (extraction is manual post-transcript).
  New worker reads from specialist.event WHERE event_type='nps_comment_extract',
  which is the actual NPS quote substrate populated by the nps_comment_extract
  worker from Snowflake.  Payload JSONB fields used:
    - summary_text  : human-readable summary
    - customer_quote: verbatim customer quote
    - severity      : 1..5 (1=positive/good, 5=fatal/worst)
    - source_id     : request_id
  nps_score is NOT in payload; we LEFT JOIN nps.callback_queue on
  (specialist_id, request_id=source_id) to pull it when available.

COST LEVERS — all 4 stacked per ~/.claude/rules/llm-cost-engineering.md:

  Lever 1 — Prompt caching
    System block + tools block both carry cache_control: {"type": "ephemeral"}.

  Lever 2 — Tool schema with enums
    `kind` enum ["best","worst"]; `rank` int 1..3;
    `nps_score` int 1..5 nullable; `quote` maxLength=500.

  Lever 3 — Output batching (_BATCH_SIZE FieldSpecialist per Haiku call)
    Each call returns up to _BATCH_SIZE result objects, each with up to 6 picks.
    Sized to keep worst-case output (_BATCH_SIZE × 6 × ~80 tok) inside
    Haiku 4.5's 8192-token output ceiling.

  Lever 4 — Anthropic Batch API for rebuild
    `--mode rebuild` (and the now-alias `--mode nightly`) submit via
    client.beta.messages.batches.create() for 50% discount on input + output.

Exit codes (LLD §Conventions):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import anthropic as _anthropic_lib
import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import FeedbackPickSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Model: Haiku per plan §9.
_MODEL_ID = "claude-haiku-4-5-20251001"

# Lever 3: 15 FieldSpecialist per LLM call.
# Cap chosen so that worst-case output (15 × 6 picks × ~80 tokens each ≈ 7,200
# tokens) fits inside max_tokens=8192 for Haiku 4.5. The Batch API run on
# 2026-05-12 with _BATCH_SIZE=50 hit stop_reason=max_tokens on every chunk
# and returned empty `results` arrays. 15 keeps Lever-3 amortization
# meaningful (system prompt charged once per 15 FieldSpecialist, ~3× cheaper than
# unbatched) while staying within the output-token ceiling.
_BATCH_SIZE = 15

# Window — pull everything we have (~5,975 rows total, ~5 days), no cap needed.
# Keep param plumbed for safety / tests.
_WINDOW_DAYS = 180

# Top-N per kind (best, worst)
_TOP_N = 3

# Lever 2: maxLength on quote field
_QUOTE_MAX_LEN = 500

# Cap candidate rows per FieldSpecialist shipped to Haiku — keep prompts compact.
# Even prolific FieldSpecialist top out around 60 events; we order severity-prioritized
# then take this many for the LLM to choose from.
_MAX_CANDIDATES_PER_SPECIALIST = 40

# Haiku 4.5 pricing (per 1M tokens)
_HAIKU_INPUT_PER_M: float = 0.25
_HAIKU_OUTPUT_PER_M: float = 1.25
_HAIKU_CACHE_WRITE_PER_M: float = _HAIKU_INPUT_PER_M * 1.25  # $0.3125/M
_HAIKU_CACHE_READ_PER_M: float = _HAIKU_INPUT_PER_M * 0.10  # $0.025/M
_BATCH_API_DISCOUNT: float = 0.50

_SCHEDULE_IST = "04:20"

# ---------------------------------------------------------------------------
# Tool schema (Lever 2 — all closed-set fields are enums)
# ---------------------------------------------------------------------------

_TOOL_NAME = "pick_feedback"

_TOOL_DEF: dict[str, Any] = {
    "name": _TOOL_NAME,
    "description": (
        "For each FieldSpecialist in the input list, pick up to 3 best (most positive, most "
        "representative of genuine praise) and up to 3 worst (most negative, most "
        "representative of complaints / service failures) customer feedback quotes. "
        "Output one result object per input FieldSpecialist, ordered by input_id. "
        "Ranks within a kind are 1=top pick, 2=second, 3=third. If fewer than 3 "
        "distinct quotes exist in a direction, return as many as available (1, 2, "
        "or 0). Never invent quotes."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "minItems": 0,
                "items": {
                    "type": "object",
                    "properties": {
                        "input_id": {
                            "type": "integer",
                            "description": (
                                "Matches the input_id from the request array. "
                                "Must round-trip exactly for order-safe matching."
                            ),
                        },
                        "specialist_id": {
                            "type": "integer",
                            "description": "The FieldSpecialist's BIGINT id (copied from input).",
                        },
                        "best": {
                            "type": "array",
                            "minItems": 0,
                            "maxItems": _TOP_N,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "rank": {
                                        "type": "integer",
                                        "minimum": 1,
                                        "maximum": _TOP_N,
                                        "description": "1=top, 2=second, 3=third.",
                                    },
                                    "quote": {
                                        "type": "string",
                                        "maxLength": _QUOTE_MAX_LEN,
                                        "description": (
                                            "Verbatim customer quote (≤500 chars). "
                                            "Mask phones/names/addresses as [REDACTED]."
                                        ),
                                    },
                                    "request_id": {
                                        "type": "string",
                                        "description": "request_id of the source event. Null if unknown.",
                                    },
                                    "nps_score": {
                                        "type": "integer",
                                        "minimum": 1,
                                        "maximum": 5,
                                        "description": "NPS score 1..5 if provided in input row.",
                                    },
                                    "feedback_date": {
                                        "type": "string",
                                        "description": "ISO date YYYY-MM-DD.",
                                    },
                                },
                                "required": ["rank", "quote"],
                            },
                            "description": (
                                "Up to 3 best quotes for this FieldSpecialist. " "Empty array if no positive feedback exists."
                            ),
                        },
                        "worst": {
                            "type": "array",
                            "minItems": 0,
                            "maxItems": _TOP_N,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "rank": {
                                        "type": "integer",
                                        "minimum": 1,
                                        "maximum": _TOP_N,
                                    },
                                    "quote": {
                                        "type": "string",
                                        "maxLength": _QUOTE_MAX_LEN,
                                    },
                                    "request_id": {"type": "string"},
                                    "nps_score": {
                                        "type": "integer",
                                        "minimum": 1,
                                        "maximum": 5,
                                    },
                                    "feedback_date": {"type": "string"},
                                },
                                "required": ["rank", "quote"],
                            },
                            "description": (
                                "Up to 3 worst quotes for this FieldSpecialist. " "Empty array if no negative feedback exists."
                            ),
                        },
                    },
                    "required": ["input_id", "specialist_id", "best", "worst"],
                },
                "description": (
                    "One result object per input FieldSpecialist, in same order. " "input_id must round-trip exactly."
                ),
            }
        },
        "required": ["results"],
    },
}

# ---------------------------------------------------------------------------
# System prompt (cached via Lever 1)
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = (
    "You are a customer feedback analyst for Northstar Operations, a home blood-collection service. "
    "You receive batches of FieldSpecialist (phlebotomist) feedback data. "
    "Each FieldSpecialist has NPS feedback events from customers; each event row already includes a "
    "severity (1=positive/good, 5=fatal/worst), a verbatim customer_quote, a summary, "
    "and a request_id.\n\n"
    "Your task: for EACH FieldSpecialist, pick up to 3 BEST (most positive, genuine praise — usually severity=1) "
    "and up to 3 WORST (most negative, complaints / service failures — usually severity 4/5).\n\n"
    "RULES:\n"
    f"1. Output rank 1..{_TOP_N} per kind. Rank 1 = strongest example, rank 3 = third-strongest.\n"
    "2. Quotes MUST be VERBATIM from the input's customer_quote (or summary if quote is null). "
    "Do NOT paraphrase. Do NOT invent.\n"
    "3. Mask any phone numbers, full names, or addresses as [REDACTED].\n"
    "4. 'best' = genuine warmth, specific compliment, vivid praise. NOT generic ('good service').\n"
    "5. 'worst' = genuine complaint, pain, delay, service failure, fatal issue.\n"
    "6. Pick DISTINCT events — do not return the same request_id twice in either array.\n"
    "7. If an FieldSpecialist has only positive feedback, return best=[1..3] and worst=[].\n"
    "8. If an FieldSpecialist has only negative feedback, return best=[] and worst=[1..3].\n"
    "9. If fewer than 3 distinct examples in a direction exist, return as many as exist.\n"
    "10. Output MUST use the pick_feedback tool. input_id must round-trip exactly.\n"
)

# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _fetch_active_specialists(conn, max_specialists: Optional[int] = None) -> list[int]:
    """Return specialist_ids of active, non-deleted FieldSpecialist.

    Canonical active filter: status='active' AND is_deleted=FALSE
    (per memory/feedback_active_specialist_definition.md — never 'is_active').
    """
    sql = """
        SELECT specialist_id
        FROM specialist.master
        WHERE status = 'active'
          AND is_deleted = FALSE
        ORDER BY specialist_id
    """
    if max_specialists is not None:
        sql += f" LIMIT {int(max_specialists)}"
    with conn.cursor() as cur:
        cur.execute(sql)
        return [row[0] for row in cur.fetchall()]


def _fetch_feedback_for_specialists(
    conn,
    specialist_ids: list[int],
    window_days: int = _WINDOW_DAYS,
) -> dict[int, list[dict]]:
    """Fetch last {window_days}d nps_comment_extract events for the given specialist_ids.

    Source: specialist.event WHERE event_type='nps_comment_extract'.
    Payload JSONB carries: summary_text, customer_quote, severity (1..5), etc.
    nps_score is pulled from nps.callback_queue via LEFT JOIN on (specialist_id, request_id).

    Returns {specialist_id: [{"severity": int, "customer_quote": str, "summary_text": str,
                          "request_id": str, "nps_score": int|None,
                          "feedback_date": date}, ...]}

    Rows ordered: severity DESC, inserted_at DESC — so "worst" candidates float
    first within each FieldSpecialist. The LLM gets the full slate and picks 3+3.
    Capped at _MAX_CANDIDATES_PER_SPECIALIST rows per FieldSpecialist to keep token budget bounded.
    """
    if not specialist_ids:
        return {}

    placeholders = ", ".join("%s" for _ in specialist_ids)
    since = datetime.now(tz=timezone.utc) - timedelta(days=window_days)

    sql = f"""
        WITH ranked AS (
            SELECT
                e.specialist_id,
                e.source_id        AS request_id,
                e.event_date       AS feedback_date,
                e.payload,
                NULLIF((e.payload->>'severity'), '')::int  AS severity,
                cq.nps             AS nps_score,
                ROW_NUMBER() OVER (
                    PARTITION BY e.specialist_id
                    ORDER BY
                        NULLIF((e.payload->>'severity'), '')::int DESC NULLS LAST,
                        e.inserted_at DESC
                ) AS rn
            FROM specialist.event e
            LEFT JOIN nps.callback_queue cq
                   ON cq.request_id = e.source_id
                  AND cq.specialist_id  = e.specialist_id
            WHERE e.event_type = 'nps_comment_extract'
              AND e.specialist_id IN ({placeholders})
              AND e.inserted_at >= %s
        )
        SELECT
            specialist_id,
            request_id,
            feedback_date,
            severity,
            nps_score,
            payload->>'customer_quote'  AS customer_quote,
            payload->>'summary_text'    AS summary_text
        FROM ranked
        WHERE rn <= %s
        ORDER BY specialist_id, rn
    """
    params = list(specialist_ids) + [since, _MAX_CANDIDATES_PER_SPECIALIST]

    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    result: dict[int, list[dict]] = {eid: [] for eid in specialist_ids}
    for row in rows:
        eid, req_id, feedback_date, severity, nps_score, cquote, summary = row
        # Skip rows where both quote and summary are null/empty.
        if not (cquote or summary):
            continue
        # Clamp nps_score to 1..5 if present (best-effort).
        nps_clamped: Optional[int] = None
        if nps_score is not None:
            try:
                n = int(nps_score)
                if 1 <= n <= 5:
                    nps_clamped = n
            except (TypeError, ValueError):
                nps_clamped = None
        result[eid].append(
            {
                "severity": severity,
                "customer_quote": cquote,
                "summary_text": summary,
                "request_id": req_id,
                "nps_score": nps_clamped,
                "feedback_date": feedback_date,
            }
        )

    return result


def _delete_picks_for(conn, specialist_ids: list[int]) -> int:
    """DELETE FROM specialist.feedback_pick WHERE specialist_id IN (...) → returns row count."""
    if not specialist_ids:
        return 0
    placeholders = ", ".join("%s" for _ in specialist_ids)
    with conn.cursor() as cur:
        cur.execute(
            f"DELETE FROM specialist.feedback_pick WHERE specialist_id IN ({placeholders})",
            list(specialist_ids),
        )
        deleted = cur.rowcount or 0
    return deleted


def _insert_pick(
    conn,
    specialist_id: int,
    kind: str,
    rank: int,
    quote: str,
    request_id: Optional[str],
    nps_score: Optional[int],
    feedback_date: Optional[date],
) -> None:
    """INSERT one row into specialist.feedback_pick.

    Rebuild flow: DELETE happens before INSERT batch, so a plain INSERT is safe.
    ON CONFLICT DO UPDATE on (specialist_id, kind, rank) keeps re-runs forgiving in
    case the DELETE was partial (e.g. row written outside the worker).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO specialist.feedback_pick
                (specialist_id, kind, rank, quote, request_id, nps_score, feedback_date,
                 picked_at, picked_by_model)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, NOW(), %s)
            ON CONFLICT (specialist_id, kind, rank)
            DO UPDATE SET
                quote          = EXCLUDED.quote,
                request_id     = EXCLUDED.request_id,
                nps_score      = EXCLUDED.nps_score,
                feedback_date  = EXCLUDED.feedback_date,
                picked_at      = NOW(),
                picked_by_model = EXCLUDED.picked_by_model
            """,
            (
                specialist_id,
                kind,
                rank,
                quote[:_QUOTE_MAX_LEN],
                request_id,
                nps_score,
                feedback_date,
                _MODEL_ID,
            ),
        )


# ---------------------------------------------------------------------------
# Cost accounting
# ---------------------------------------------------------------------------


def _estimate_haiku_cost(
    tokens_in: int,
    tokens_out: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    batch_api: bool = False,
) -> float:
    """USD cost for one Haiku call with prompt caching.

    Lever 1: cache_read_tokens billed at 0.1× input rate.
    Lever 4: batch_api=True applies 50% discount on all rates.
    """
    base_input = max(0, tokens_in - cache_read_tokens - cache_write_tokens)
    cost = (
        base_input * _HAIKU_INPUT_PER_M
        + cache_write_tokens * _HAIKU_CACHE_WRITE_PER_M
        + cache_read_tokens * _HAIKU_CACHE_READ_PER_M
        + tokens_out * _HAIKU_OUTPUT_PER_M
    ) / 1_000_000
    if batch_api:
        cost *= 1.0 - _BATCH_API_DISCOUNT
    return round(cost, 8)


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------


def _build_user_message(
    batch: list[tuple[int, int, list[dict]]],
) -> str:
    """Build the user message for a batch of FieldSpecialist.

    batch: list of (input_id, specialist_id, feedback_rows)
    Each feedback row: {severity, customer_quote, summary_text, request_id,
                        nps_score, feedback_date}

    Lever 3: all 50 FieldSpecialist in ONE user message → system prompt amortized once.
    """
    parts = [
        f"Below are {len(batch)} FieldSpecialist feedback batches. "
        f"For EACH, pick up to {_TOP_N} best and up to {_TOP_N} worst quotes. "
        "Use the pick_feedback tool. input_id in each result must match exactly.",
        "",
    ]
    for input_id, specialist_id, feedback_rows in batch:
        parts.append(f"<specialist input_id={input_id} specialist_id={specialist_id}>")
        if not feedback_rows:
            parts.append("  (no feedback in window)")
        else:
            for fb in feedback_rows:
                sev = fb.get("severity") if fb.get("severity") is not None else "?"
                nps = fb.get("nps_score") if fb.get("nps_score") is not None else "?"
                quote = (fb.get("customer_quote") or "").strip()
                summary = (fb.get("summary_text") or "").strip()
                # Prefer verbatim quote; fall back to summary.
                text = quote or summary
                req = fb.get("request_id") or "?"
                fdate = fb.get("feedback_date") or ""
                # Cap at 300 chars per event to keep batch token cost bounded.
                text_capped = text[:300] + ("…" if len(text) > 300 else "")
                parts.append(f"  [sev={sev} nps={nps} req={req} date={fdate}] {text_capped}")
        parts.append("</specialist>")
        parts.append("")
    parts.append(
        f"Pick up to {_TOP_N} best + up to {_TOP_N} worst per FieldSpecialist using the "
        "pick_feedback tool. Rank 1 = strongest."
    )
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Standard-endpoint call (Lever 1+2+3)
# ---------------------------------------------------------------------------


def _call_haiku_standard(
    client,
    batch: list[tuple[int, int, list[dict]]],
    log: logging.Logger,
) -> tuple[list[dict], int, int, int, int]:
    """Standard-endpoint Haiku call for a batch of ≤50 FieldSpecialist.

    Returns (raw_results, tokens_in, tokens_out, cache_read, cache_write).
    """
    user_msg = _build_user_message(batch)

    # max_tokens needs to fit 50 FieldSpecialist × (3+3 picks × ~150 toks/pick) ≈ 45,000 tokens worst-case.
    # Practically much less; cap at 8192 to be safe.
    resp = client.messages.create(
        model=_MODEL_ID,
        max_tokens=8192,
        system=[
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                # Lever 1: cache system block
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[
            {
                **_TOOL_DEF,
                # Lever 1: cache the tool schema too
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tool_choice={"type": "tool", "name": _TOOL_NAME},
        messages=[{"role": "user", "content": user_msg}],
    )

    tokens_in = getattr(resp.usage, "input_tokens", 0) if resp.usage else 0
    tokens_out = getattr(resp.usage, "output_tokens", 0) if resp.usage else 0
    cache_read = getattr(resp.usage, "cache_read_input_tokens", 0) if resp.usage else 0
    cache_write = getattr(resp.usage, "cache_creation_input_tokens", 0) if resp.usage else 0

    raw_results: list[dict] = []
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and block.name == _TOOL_NAME:
            raw_results = (block.input or {}).get("results", [])
            break

    log.debug(
        "haiku_call_done",
        extra={
            "batch_size": len(batch),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "results_count": len(raw_results),
        },
    )

    return raw_results, tokens_in, tokens_out, cache_read, cache_write


# ---------------------------------------------------------------------------
# Batch API helpers (Lever 4)
# ---------------------------------------------------------------------------


def _build_batch_api_request(
    custom_id: str,
    batch: list[tuple[int, int, list[dict]]],
) -> dict:
    """Build one Anthropic Batch API request dict for a batch of FieldSpecialist.

    Lever 4: caller aggregates and submits via
        client.beta.messages.batches.create(requests=list_of_these)
    50% off all token rates. Prompt caching still applies within the batch.
    """
    user_msg = _build_user_message(batch)
    return {
        "custom_id": custom_id,
        "params": {
            "model": _MODEL_ID,
            "max_tokens": 8192,
            "system": [
                {
                    "type": "text",
                    "text": _SYSTEM_PROMPT,
                    # Lever 1: cache system block in batch request
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "tools": [
                {
                    **_TOOL_DEF,
                    # Lever 1: cache tool schema in batch request
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "tool_choice": {"type": "tool", "name": _TOOL_NAME},
            "messages": [{"role": "user", "content": user_msg}],
        },
    }


# ---------------------------------------------------------------------------
# Result processing (shared by standard + batch_api paths)
# ---------------------------------------------------------------------------


def _process_results(
    raw_results: list[dict],
    input_id_to_specialist: dict[int, int],
    conn,
    dry_run: bool,
    log: logging.Logger,
) -> tuple[int, int, int]:
    """Parse Haiku output + INSERT into specialist.feedback_pick.

    Returns (rows_upserted, rows_skipped, rows_no_feedback).

    Per FieldSpecialist result object:
      {"input_id": int, "specialist_id": int,
       "best":  [{"rank":1, "quote":"...", "request_id":"...", "nps_score":5, "feedback_date":"..."}, ...],
       "worst": [...]}

    rows_no_feedback counts FieldSpecialist with BOTH best=[] AND worst=[].
    """
    rows_upserted = 0
    rows_skipped = 0
    rows_no_feedback = 0

    for result in raw_results:
        if not isinstance(result, dict):
            log.warning("result_not_dict", extra={"result": str(result)[:100]})
            rows_skipped += 1
            continue

        input_id = result.get("input_id")
        specialist_id = result.get("specialist_id") or input_id_to_specialist.get(input_id)
        best_list = result.get("best") or []
        worst_list = result.get("worst") or []

        if not isinstance(best_list, list) or not isinstance(worst_list, list):
            log.warning(
                "picks_not_list",
                extra={
                    "input_id": input_id,
                    "best_type": type(best_list).__name__,
                    "worst_type": type(worst_list).__name__,
                },
            )
            rows_skipped += 1
            continue

        if not best_list and not worst_list:
            rows_no_feedback += 1
            continue

        for kind, picks in (("best", best_list), ("worst", worst_list)):
            seen_ranks: set[int] = set()
            for pick in picks:
                if not isinstance(pick, dict):
                    log.warning("pick_not_dict", extra={"input_id": input_id, "kind": kind})
                    rows_skipped += 1
                    continue

                rank = pick.get("rank")
                quote = pick.get("quote")
                request_id = pick.get("request_id") or None
                nps_score = pick.get("nps_score")
                feedback_date_raw = pick.get("feedback_date")

                # Rank validation (Lever 2 belt-and-suspenders)
                try:
                    rank_int = int(rank)
                except (TypeError, ValueError):
                    log.warning(
                        "rank_not_int",
                        extra={"input_id": input_id, "kind": kind, "rank": rank},
                    )
                    rows_skipped += 1
                    continue
                if not (1 <= rank_int <= _TOP_N):
                    log.warning(
                        "rank_out_of_range",
                        extra={"input_id": input_id, "kind": kind, "rank": rank_int},
                    )
                    rows_skipped += 1
                    continue
                if rank_int in seen_ranks:
                    # Duplicate rank in same kind — keep first, skip duplicates
                    log.warning(
                        "rank_duplicate",
                        extra={"input_id": input_id, "kind": kind, "rank": rank_int},
                    )
                    rows_skipped += 1
                    continue
                seen_ranks.add(rank_int)

                # Quote validation
                if not quote or not isinstance(quote, str) or not quote.strip():
                    log.warning(
                        "quote_empty",
                        extra={"input_id": input_id, "kind": kind, "rank": rank_int},
                    )
                    rows_skipped += 1
                    continue

                # nps_score range validation (Lever 2 belt+suspenders)
                if nps_score is not None:
                    try:
                        nps_score = int(nps_score)
                        if not (1 <= nps_score <= 5):
                            log.warning(
                                "nps_score_out_of_range",
                                extra={"input_id": input_id, "nps_score": nps_score},
                            )
                            nps_score = None
                    except (TypeError, ValueError):
                        nps_score = None

                feedback_date: Optional[date] = None
                if feedback_date_raw and isinstance(feedback_date_raw, str):
                    try:
                        feedback_date = date.fromisoformat(feedback_date_raw[:10])
                    except ValueError:
                        feedback_date = None

                if not dry_run:
                    try:
                        _insert_pick(
                            conn,
                            specialist_id=int(specialist_id),
                            kind=kind,
                            rank=rank_int,
                            quote=quote.strip()[:_QUOTE_MAX_LEN],
                            request_id=request_id,
                            nps_score=nps_score,
                            feedback_date=feedback_date,
                        )
                        conn.commit()
                        rows_upserted += 1
                    except Exception as exc:
                        conn.rollback()
                        log.warning(
                            "insert_failed",
                            extra={
                                "specialist_id": specialist_id,
                                "kind": kind,
                                "rank": rank_int,
                                "reason": str(exc)[:200],
                            },
                        )
                        rows_skipped += 1
                else:
                    rows_upserted += 1

    return rows_upserted, rows_skipped, rows_no_feedback


# ---------------------------------------------------------------------------
# Rebuild — Batch API path (Lever 4)
# ---------------------------------------------------------------------------


def _run_rebuild(
    dry_run: bool,
    max_specialists: Optional[int],
    use_batch_api: bool,
    log: logging.Logger,
) -> "FeedbackPickSummary":
    """Rebuild specialist.feedback_pick top-3-best + top-3-worst for all active FieldSpecialist.

    Idempotent: DELETE picks for the FieldSpecialist we're rebuilding, then INSERT new.
    Lever 4: use_batch_api=True submits via Batch API for 50% discount.
    Lever 4 fallback: use_batch_api=False uses standard endpoint (suitable for tests / small re-runs).
    """
    from src.workers._summary import FeedbackPickSummary

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return FeedbackPickSummary(mode="nightly", status="error", error="ANTHROPIC_API_KEY not set")

    try:
        conn = _get_pg_conn()
    except Exception as exc:
        return FeedbackPickSummary(mode="nightly", status="error", error=f"DB connect: {exc}")

    try:
        specialist_ids = _fetch_active_specialists(conn, max_specialists=max_specialists)
    except Exception as exc:
        conn.close()
        return FeedbackPickSummary(mode="nightly", status="error", error=f"Fetch active FieldSpecialist: {exc}")

    log.info("active_specialists_fetched", extra={"count": len(specialist_ids)})

    if not specialist_ids:
        conn.close()
        return FeedbackPickSummary(
            mode="nightly",
            status="ok",
            specialists_attempted=0,
            rows_upserted=0,
        )

    try:
        feedback_map = _fetch_feedback_for_specialists(conn, specialist_ids)
    except Exception as exc:
        conn.close()
        return FeedbackPickSummary(mode="nightly", status="error", error=f"Fetch feedback: {exc}")

    specialists_with_feedback = [eid for eid in specialist_ids if feedback_map.get(eid)]
    specialists_no_feedback = len(specialist_ids) - len(specialists_with_feedback)
    log.info(
        "specialists_with_feedback",
        extra={"with_feedback": len(specialists_with_feedback), "no_feedback": specialists_no_feedback},
    )

    if not specialists_with_feedback:
        conn.close()
        return FeedbackPickSummary(
            mode="nightly",
            status="ok",
            specialists_attempted=0,
            rows_upserted=0,
            rows_no_feedback=specialists_no_feedback,
        )

    # Idempotent rebuild: DELETE existing picks for these FieldSpecialist first.
    # Only the FieldSpecialist we're about to rewrite — keeps other rows alone if --max-specialist is set.
    if not dry_run:
        try:
            deleted = _delete_picks_for(conn, specialists_with_feedback)
            conn.commit()
            log.info("picks_deleted", extra={"rows": deleted})
        except Exception as exc:
            conn.rollback()
            conn.close()
            return FeedbackPickSummary(mode="nightly", status="error", error=f"DELETE picks failed: {exc}")

    client = _anthropic_lib.Anthropic(api_key=api_key)

    # ----- Build batches -----
    batches: list[list[tuple[int, int, list[dict]]]] = []
    chunk_meta: list[dict[int, int]] = []
    for chunk_start in range(0, len(specialists_with_feedback), _BATCH_SIZE):
        chunk = specialists_with_feedback[chunk_start : chunk_start + _BATCH_SIZE]
        batch: list[tuple[int, int, list[dict]]] = []
        input_id_to_specialist: dict[int, int] = {}
        for pos, eid in enumerate(chunk):
            batch.append((pos, eid, feedback_map.get(eid, [])))
            input_id_to_specialist[pos] = eid
        batches.append(batch)
        chunk_meta.append(input_id_to_specialist)

    if dry_run:
        conn.close()
        log.info("dry_run_no_llm_calls", extra={"batches": len(batches)})
        return FeedbackPickSummary(
            mode="nightly",
            status="dry_run",
            specialists_attempted=len(specialists_with_feedback),
            rows_no_feedback=specialists_no_feedback,
        )

    total_rows_upserted = 0
    total_rows_skipped = 0
    total_no_feedback = specialists_no_feedback
    total_tokens_in = 0
    total_tokens_out = 0
    total_cost_usd = 0.0
    errors: list[str] = []

    if use_batch_api:
        # ----- Lever 4: Anthropic Batch API -----
        # Each request dict from _build_batch_api_request() carries
        # cache_control: {"type": "ephemeral"} on BOTH the system block AND the
        # tools block — Lever 1 stays applied inside Batch API.
        requests_list = [_build_batch_api_request(f"chunk-{i}", batch) for i, batch in enumerate(batches)]
        log.info("batch_api_submit", extra={"request_count": len(requests_list)})

        try:
            # cache_control is set per-request inside _build_batch_api_request above.
            batch_obj = client.beta.messages.batches.create(requests=requests_list)
            batch_id = batch_obj.id
        except Exception as exc:
            conn.close()
            return FeedbackPickSummary(
                mode="nightly",
                status="error",
                error=f"Batch API submit failed: {exc}",
            )

        log.info("batch_api_submitted", extra={"batch_id": batch_id})

        poll_interval_s = int(os.environ.get("FEEDBACK_PICK_BATCH_POLL_INTERVAL_S", "30"))
        while True:
            try:
                batch_status = client.beta.messages.batches.retrieve(batch_id)
            except Exception as exc:
                conn.close()
                return FeedbackPickSummary(
                    mode="nightly",
                    status="error",
                    error=f"Batch API poll failed: {exc}",
                )
            if batch_status.processing_status == "ended":
                break
            log.info("batch_api_polling", extra={"batch_id": batch_id, "status": batch_status.processing_status})
            time.sleep(poll_interval_s)

        try:
            results_iter = client.beta.messages.batches.results(batch_id)
        except Exception as exc:
            conn.close()
            return FeedbackPickSummary(
                mode="nightly",
                status="error",
                error=f"Batch API results retrieval failed: {exc}",
            )

        chunk_idx_by_custom: dict[str, int] = {f"chunk-{i}": i for i in range(len(batches))}

        for result in results_iter:
            custom_id = getattr(result, "custom_id", None)
            chunk_idx = chunk_idx_by_custom.get(custom_id)
            if chunk_idx is None:
                log.warning("unknown_custom_id", extra={"custom_id": custom_id})
                continue

            result_body = getattr(result, "result", None)
            result_type = getattr(result_body, "type", None) if result_body else None
            if result_type != "succeeded":
                log.warning("batch_result_not_succeeded", extra={"custom_id": custom_id, "type": result_type})
                errors.append(f"{custom_id}: {result_type}")
                continue

            msg = getattr(result_body, "message", None)
            if msg is None:
                errors.append(f"{custom_id}: no message")
                continue

            content = getattr(msg, "content", []) or []
            raw_results: list[dict] = []
            for block in content:
                if getattr(block, "type", None) == "tool_use" and block.name == _TOOL_NAME:
                    raw_results = (block.input or {}).get("results", [])
                    break

            # Token usage when available
            usage = getattr(msg, "usage", None)
            if usage is not None:
                tin = getattr(usage, "input_tokens", 0) or 0
                tout = getattr(usage, "output_tokens", 0) or 0
                cread = getattr(usage, "cache_read_input_tokens", 0) or 0
                cwrite = getattr(usage, "cache_creation_input_tokens", 0) or 0
                total_tokens_in += tin
                total_tokens_out += tout
                total_cost_usd += _estimate_haiku_cost(tin, tout, cread, cwrite, batch_api=True)

            upserted, skipped, no_fb = _process_results(
                raw_results, chunk_meta[chunk_idx], conn, dry_run=False, log=log
            )
            total_rows_upserted += upserted
            total_rows_skipped += skipped
            total_no_feedback += no_fb

    else:
        # ----- Standard endpoint (Lever 1+2+3, no Lever 4 discount) -----
        for i, batch in enumerate(batches):
            try:
                raw_results, tin, tout, cread, cwrite = _call_haiku_standard(client, batch, log)
            except Exception as exc:
                log.warning(
                    "haiku_call_failed",
                    extra={"chunk_idx": i, "reason": str(exc)[:300]},
                )
                errors.append(f"chunk@{i}: {exc}")
                continue

            cost = _estimate_haiku_cost(tin, tout, cread, cwrite, batch_api=False)
            total_tokens_in += tin
            total_tokens_out += tout
            total_cost_usd += cost

            log.info(
                "batch_cost_telemetry",
                extra={
                    "chunk_idx": i,
                    "chunk_size": len(batch),
                    "tokens_in": tin,
                    "tokens_out": tout,
                    "cache_read": cread,
                    "cache_write": cwrite,
                    "cost_usd": cost,
                },
            )

            upserted, skipped, no_fb = _process_results(raw_results, chunk_meta[i], conn, dry_run=False, log=log)
            total_rows_upserted += upserted
            total_rows_skipped += skipped
            total_no_feedback += no_fb

    conn.close()

    status = "ok" if not errors else "partial"
    return FeedbackPickSummary(
        mode="nightly",
        status=status,
        specialists_attempted=len(specialists_with_feedback),
        rows_upserted=total_rows_upserted,
        rows_skipped=total_rows_skipped,
        rows_no_feedback=total_no_feedback,
        tokens_in=total_tokens_in,
        tokens_out=total_tokens_out,
        cost_usd=total_cost_usd,
        errors=errors,
    )


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="feedback-pick-worker",
    help=(
        f"Haiku batch: pick top-{_TOP_N} best+worst feedback quotes per FieldSpecialist. "
        "Idempotent rebuild from specialist.event (event_type='nps_comment_extract'). "
        "All 4 LLM cost levers stacked: caching + tool-schema + batch + Batch API."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "rebuild",
        help="rebuild | nightly (alias of rebuild) | batch_backfill (alias of rebuild)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch + plan only; no DB writes and no LLM calls. Exits 0.",
    ),
    max_specialists: Optional[int] = typer.Option(
        None,
        "--max-specialist",
        help="Cap FieldSpecialist count (for testing). Default: all active FieldSpecialist.",
    ),
    use_batch_api: bool = typer.Option(
        True,
        "--use-batch-api/--no-batch-api",
        help=(
            "Lever 4: submit via Anthropic Batch API for 50% discount. "
            "Default ON for rebuild (large FieldSpecialist count amortizes Batch API overhead). "
            "Use --no-batch-api for synchronous standard-endpoint (testing / small re-runs)."
        ),
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Pick top-3 best + top-3 worst feedback quotes per FieldSpecialist via Claude Haiku."""
    log = setup_worker_logging("feedback-pick-worker")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    # `nightly` and `batch_backfill` both alias to rebuild — no per-day semantics anymore.
    valid_modes = {"rebuild", "nightly", "batch_backfill"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        import json as _json
        import sys as _sys

        _sys.stdout.write(
            _json.dumps(
                {
                    "summary": {
                        "mode": mode,
                        "status": "error",
                        "error": f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
                    }
                }
            )
            + "\n"
        )
        _sys.stdout.flush()
        raise typer.Exit(code=ExitCode.CONFIG)

    log.info(
        "feedback_pick_start",
        extra={"mode": mode, "dry_run": dry_run, "use_batch_api": use_batch_api},
    )

    summary = _run_rebuild(
        dry_run=dry_run,
        max_specialists=max_specialists,
        use_batch_api=use_batch_api,
        log=log,
    )

    if summary.status == "error":
        log.error("feedback_pick_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info(
        "feedback_pick_ok",
        extra={
            "status": summary.status,
            "rows_upserted": summary.rows_upserted,
            "cost_usd": summary.cost_usd,
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
