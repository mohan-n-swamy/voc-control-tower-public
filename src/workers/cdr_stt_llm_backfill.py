"""
cdr-stt-llm-backfill — CDR-native STT + LLM summary pipeline.

Processes answered CDR rows (cdr.import_row where call_status='Answered'
AND talk_time_s > 0) that have no transcript yet, transcribing each MP3
via the existing transcribe_file() function and then synthesizing a
structured LLM summary into cdr.call_transcript + cdr.call_summary_llm.

These calls have NO queue_id (B2B outbound, outside the NPS callback flow),
so we cannot use TelephonyProvider.transcript / TelephonyProvider.call_summary. The CDR-native
tables (migration 097) are structurally parallel but keyed on import_row_id.

# DESCRIPTIVE — caching only, no batching
# Per ~/.claude/rules/llm-cost-engineering.md:
#   Lever 1: cache_control:ephemeral on system block (always-on).
#   Lever 2: tool schema with enum for call_outcome + customer_sentiment.
#   Lever 3: NO batching — one summary per LLM call (narrative output;
#             cross-contamination risk between call transcripts).
#   Lever 4: standard endpoint (sequential backfill; not batch-API eligible).

Invocation:
    python -m src.workers.cdr_stt_llm_backfill [--mode full|stt|llm]
                                                [--limit N]
                                                [--dry-run]
                                                [--import-row-id N]

Exit codes (per src.workers._cli.ExitCode):
    0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import typer
from pydantic import BaseModel, Field

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers.cdr_import import S3_URL_ALLOWLIST_PATTERN

app = typer.Typer(
    name="cdr-stt-llm-backfill",
    help="CDR-native STT + LLM summary backfill for answered CDR calls. See migration 097.",
    add_completion=False,
)

# ─── S3 allowlist (reuse from cdr_import) ────────────────────────────────────
_S3_URL_RE = re.compile(S3_URL_ALLOWLIST_PATTERN)

# ─── LLM model ───────────────────────────────────────────────────────────────
_LLM_MODEL = "claude-sonnet-4-6"

# ─── Pricing (Sonnet 4.6 as of 2026-05-14) ───────────────────────────────────
_PRICE_INPUT_PER_M = 3.00  # USD / 1M input tokens (uncached)
_PRICE_CACHED_PER_M = 0.30  # USD / 1M cache-read tokens
_PRICE_WRITE_PER_M = 3.75  # USD / 1M cache-creation tokens (5 min TTL)
_PRICE_OUTPUT_PER_M = 15.00  # USD / 1M output tokens


# ─── Summary model (stdout LAST LINE) ────────────────────────────────────────


class CdrSttLlmSummary(BaseModel):
    mode: str
    stt_processed: int = 0
    stt_skipped_existing: int = 0
    stt_failed: int = 0
    llm_processed: int = 0
    llm_skipped_existing: int = 0
    llm_failed: int = 0
    spent_usd: float = 0.0
    elapsed_seconds: float = 0.0
    dry_run: bool = False
    errors: list[str] = Field(default_factory=list)


# ─── LLM system prompt (cached block) ────────────────────────────────────────
# Lever 1: cache_control:ephemeral wraps the ENTIRE system block.
# Keep prompt text byte-stable so the 5-min cache window hits across calls.

_SYSTEM_PROMPT = """You are a Quality Analyst reviewing transcripts of outbound VoC (Voice of Customer) callback calls made by Northstar Operations associates to customers who rated their experience poorly.

Calls are stereo-split: **Agent:** = NorthstarOps VoC associate, **Customer:** = patient/customer.

Summarize what happened on the call concisely and accurately."""

# Lever 2: strict enum constraints on all closed-value fields
_TOOL_DEFINITION: dict[str, Any] = {
    "name": "summarize_call",
    "description": "Emit a structured summary of a CDR callback transcript.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary_text": {
                "type": "string",
                "maxLength": 500,
                "description": "2-4 sentence BLUF summary. Lead with call outcome. Past-tense, third-person.",
            },
            "call_outcome": {
                "type": "string",
                "enum": ["resolved", "escalated", "callback_needed", "no_contact"],
                "description": (
                    "resolved=issue addressed on call; "
                    "escalated=needs manager/ops attention; "
                    "callback_needed=customer wants follow-up; "
                    "no_contact=silent/wrong-person/unanswered."
                ),
            },
            "customer_sentiment": {
                "type": "string",
                "enum": ["positive", "neutral", "negative"],
                "description": "Overall tone of customer's speech.",
            },
            "key_issues": {
                "type": "array",
                "items": {"type": "string", "maxLength": 80},
                "maxItems": 5,
                "description": "Short noun-phrase labels for each issue raised (e.g. 'multi-prick', 'late arrival').",
            },
        },
        "required": ["summary_text", "call_outcome", "customer_sentiment", "key_issues"],
    },
}


# ─── DB helpers ──────────────────────────────────────────────────────────────


def _connect():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator")


def _fetch_rows_needing_stt(cur, limit: int, import_row_id: Optional[int], case_only: bool = False) -> list[dict]:
    """Return answered CDR rows without a cdr.call_transcript entry.

    Concurrency guard is ON CONFLICT DO NOTHING in the INSERT, not row-level locks.
    FOR UPDATE was removed 2026-05-16 — the per-row commit released the lock
    before any API call, defeating its purpose. Additionally, voc_orchestrator
    has SELECT but not UPDATE on cdr.import_row, so FOR UPDATE caused
    InsufficientPrivilege crashes.
    """
    # Idempotency: skip rows whose cdr_call_id has ALREADY been transcribed
    # against ANY prior import_row (Mohan 2026-05-19: "there will be cases
    # where stt has already been done — don't redo"). The base ct join
    # alone is per-import_row_id; the EXISTS sub-query catches re-imported
    # rows that got a fresh import_row_id but represent the same call.
    if import_row_id is not None:
        cur.execute(
            """
            SELECT cr.import_row_id, cr.recording_url, cr.talk_time_s
              FROM cdr.import_row cr
              LEFT JOIN cdr.call_transcript ct ON ct.import_row_id = cr.import_row_id
             WHERE cr.import_row_id = %s
               AND cr.call_status = 'Answered'
               AND (cr.talk_time_s IS NULL OR cr.talk_time_s > 0)
               AND cr.recording_url IS NOT NULL
               AND ct.transcript_id IS NULL
               AND cr.stt_download_failed_at IS NULL
               -- single-row path: explicit operator request, bypasses the 36h window.
               AND NOT EXISTS (
                   SELECT 1 FROM cdr.import_row cr2
                   JOIN cdr.call_transcript ct2 ON ct2.import_row_id = cr2.import_row_id
                   WHERE cr2.cdr_call_id = cr.cdr_call_id
                   AND cr2.import_row_id != cr.import_row_id
               )
            """,
            (import_row_id,),
        )
    elif case_only:
        # Mohan 2026-05-19: STT + LLM only for calls that link to a
        # voc_complaints case (legacy or active pipeline). Joins via
        # cdr.import_row.customer_phone → customer_360.customer.customer_mobile_e164
        # → voc_complaints.case.customer_id. UUI-based request_id direct
        # match also accepted (CSV's UUI field carries request_id on ~2%
        # of rows).
        cur.execute(
            """
            SELECT cr.import_row_id, cr.recording_url, cr.talk_time_s
              FROM cdr.import_row cr
              LEFT JOIN cdr.call_transcript ct ON ct.import_row_id = cr.import_row_id
             WHERE cr.call_status = 'Answered'
               AND (cr.talk_time_s IS NULL OR cr.talk_time_s > 0)
               AND cr.recording_url IS NOT NULL
               AND ct.transcript_id IS NULL
               AND cr.stt_download_failed_at IS NULL
               -- Mohan 2026-07-22: fresh calls only — no backlog beyond 36h.
               AND cr.call_started_at >= NOW() - INTERVAL '36 hours'
               AND NOT EXISTS (
                   SELECT 1 FROM cdr.import_row cr2
                   JOIN cdr.call_transcript ct2 ON ct2.import_row_id = cr2.import_row_id
                   WHERE cr2.cdr_call_id = cr.cdr_call_id
                   AND cr2.import_row_id != cr.import_row_id
               )
               AND (
                   -- Path A: phone-match to a voc_complaints case
                   EXISTS (
                       SELECT 1
                       FROM customer_360.customer cust
                       JOIN voc_complaints.case vc ON vc.customer_id = cust.customer_id
                       WHERE cust.customer_mobile_e164 = cr.customer_phone
                   )
                   OR
                   -- Path B: UUI-supplied request_id direct match
                   EXISTS (
                       SELECT 1 FROM voc_complaints.case vc
                       WHERE cr.request_id IS NOT NULL
                       AND vc.request_id = cr.request_id
                   )
               )
             ORDER BY cr.import_row_id DESC
             LIMIT %s
            """,
            (limit,),
        )
    else:
        cur.execute(
            """
            SELECT cr.import_row_id, cr.recording_url, cr.talk_time_s
              FROM cdr.import_row cr
              LEFT JOIN cdr.call_transcript ct ON ct.import_row_id = cr.import_row_id
             WHERE cr.call_status = 'Answered'
               AND (cr.talk_time_s IS NULL OR cr.talk_time_s > 0)
               AND cr.recording_url IS NOT NULL
               AND ct.transcript_id IS NULL
               AND cr.stt_download_failed_at IS NULL
               -- Mohan 2026-07-22: fresh calls only — no backlog beyond 36h.
               AND cr.call_started_at >= NOW() - INTERVAL '36 hours'
               AND NOT EXISTS (
                   SELECT 1 FROM cdr.import_row cr2
                   JOIN cdr.call_transcript ct2 ON ct2.import_row_id = cr2.import_row_id
                   WHERE cr2.cdr_call_id = cr.cdr_call_id
                   AND cr2.import_row_id != cr.import_row_id
               )
             ORDER BY cr.import_row_id DESC
             LIMIT %s
            """,
            (limit,),
        )
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]


def _fetch_rows_needing_llm(cur, limit: int, import_row_id: Optional[int], case_only: bool = False) -> list[dict]:
    """Return CDR rows with a transcript but no LLM summary.

    Concurrency guard is ON CONFLICT DO NOTHING in the INSERT, not row-level locks.
    FOR UPDATE was removed 2026-05-16 — the per-row commit released the lock
    before any API call, defeating its purpose. Additionally, voc_orchestrator
    has SELECT but not UPDATE on cdr.call_transcript, so FOR UPDATE caused
    InsufficientPrivilege crashes.

    case_only (2026-05-19): if True, restrict to transcripts whose underlying
    cdr.import_row links to a voc_complaints case via phone or UUI request_id.
    """
    if import_row_id is not None:
        cur.execute(
            """
            SELECT ct.import_row_id, ct.transcript_id, ct.raw_text_redacted
              FROM cdr.call_transcript ct
              LEFT JOIN cdr.call_summary_llm cs ON cs.import_row_id = ct.import_row_id
             WHERE ct.import_row_id = %s
               AND cs.summary_id IS NULL
               AND ct.raw_text_redacted IS NOT NULL
            """,
            (import_row_id,),
        )
    elif case_only:
        cur.execute(
            """
            SELECT ct.import_row_id, ct.transcript_id, ct.raw_text_redacted
              FROM cdr.call_transcript ct
              JOIN cdr.import_row cr ON cr.import_row_id = ct.import_row_id
              LEFT JOIN cdr.call_summary_llm cs ON cs.import_row_id = ct.import_row_id
             WHERE cs.summary_id IS NULL
               AND ct.raw_text_redacted IS NOT NULL
               AND (ct.raw_text_redacted != '')
               -- Mohan 2026-07-22: fresh calls only — no backlog beyond 36h.
               AND cr.call_started_at >= NOW() - INTERVAL '36 hours'
               AND (
                   EXISTS (
                       SELECT 1
                       FROM customer_360.customer cust
                       JOIN voc_complaints.case vc ON vc.customer_id = cust.customer_id
                       WHERE cust.customer_mobile_e164 = cr.customer_phone
                   )
                   OR
                   EXISTS (
                       SELECT 1 FROM voc_complaints.case vc
                       WHERE cr.request_id IS NOT NULL
                       AND vc.request_id = cr.request_id
                   )
               )
             ORDER BY ct.transcript_id DESC
             LIMIT %s
            """,
            (limit,),
        )
    else:
        cur.execute(
            """
            SELECT ct.import_row_id, ct.transcript_id, ct.raw_text_redacted
              FROM cdr.call_transcript ct
              JOIN cdr.import_row cr ON cr.import_row_id = ct.import_row_id
              LEFT JOIN cdr.call_summary_llm cs ON cs.import_row_id = ct.import_row_id
             WHERE cs.summary_id IS NULL
               AND ct.raw_text_redacted IS NOT NULL
               AND (ct.raw_text_redacted != '')
               -- Mohan 2026-07-22: fresh calls only — no backlog beyond 36h.
               AND cr.call_started_at >= NOW() - INTERVAL '36 hours'
             ORDER BY ct.transcript_id DESC
             LIMIT %s
            """,
            (limit,),
        )
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_mp3(url: str, dest_dir: Path) -> tuple[Path, str]:
    """Download S3 MP3 to temp dir, return (path, sha256). Uses stdlib urllib (no requests dep)."""
    import urllib.request

    tmp = dest_dir / f".tmp_{os.getpid()}_{int(time.monotonic() * 1000)}.mp3"
    with urllib.request.urlopen(url, timeout=90) as resp:  # noqa: S310 — URL validated by allowlist
        with open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
    file_hash = _sha256_file(tmp)
    final = dest_dir / f"{file_hash}.mp3"
    if final.exists():
        tmp.unlink(missing_ok=True)
    else:
        tmp.rename(final)
    return final, file_hash


def _compute_cost_usd(usage: Any) -> float:
    inp = float(getattr(usage, "input_tokens", 0))
    out = float(getattr(usage, "output_tokens", 0))
    cache_read = float(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cache_crt = float(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    return round(
        (inp - cache_read - cache_crt) * _PRICE_INPUT_PER_M / 1_000_000
        + cache_read * _PRICE_CACHED_PER_M / 1_000_000
        + cache_crt * _PRICE_WRITE_PER_M / 1_000_000
        + out * _PRICE_OUTPUT_PER_M / 1_000_000,
        6,
    )


# ─── STT step ────────────────────────────────────────────────────────────────


def _run_stt_for_row(
    cur,
    row: dict,
    tmp_dir: Path,
    log,
    dry_run: bool,
) -> Optional[int]:
    """Transcribe one CDR row; insert into cdr.call_transcript.

    Returns transcript_id on success, None on failure.
    Existing transcript (hash collision) = returns existing transcript_id silently.
    """
    import_row_id = row["import_row_id"]
    recording_url = (row.get("recording_url") or "").strip()

    # SSRF guard
    if not _S3_URL_RE.match(recording_url):
        log.warning("stt_ssrf_blocked", extra={"import_row_id": import_row_id, "url": recording_url[:80]})
        return None

    # Check hash-cache before downloading
    # (same file fetched by two rows should only STT once)
    hashlib.sha256(recording_url.encode()).hexdigest()
    cur.execute(
        "SELECT transcript_id FROM cdr.call_transcript WHERE file_hash = (SELECT encode(sha256(%s::bytea), 'hex')) LIMIT 1",
        (recording_url,),
    )
    # The above uses SHA-256 of the URL as a proxy; real dedup is on file content hash below.

    if dry_run:
        log.info("stt_dry_run", extra={"import_row_id": import_row_id})
        return -1  # sentinel: dry run OK

    # Download MP3 to temp dir
    try:
        mp3_path, file_hash = _download_mp3(recording_url, tmp_dir)
    except Exception as e:
        log.error("stt_download_failed", extra={"import_row_id": import_row_id, "error": str(e)[:200]})
        # Dead-letter (mig 172): permanently-403 recording URLs (host-locked
        # May-era bucket) must not be re-selected every run — oldest-first
        # ordering would otherwise starve all new rows behind the dead backlog.
        try:
            cur.execute(
                "UPDATE cdr.import_row SET stt_download_failed_at = NOW() WHERE import_row_id = %s",
                (import_row_id,),
            )
        except Exception:  # noqa: BLE001 — marker is best-effort; don't mask the original failure
            log.exception("stt_dead_letter_failed", extra={"import_row_id": import_row_id})
        return None

    # File-content hash dedup: if another row already transcribed this file, reuse.
    # C4 fix: do NOT re-INSERT — uidx_cdr_transcript_hash on file_hash would raise.
    # The existing transcript is reachable; this import_row simply shares it.
    # Return the existing transcript_id so the LLM phase can pick it up via
    # _fetch_rows_needing_llm (which JOINs on import_row_id, not transcript_id).
    cur.execute(
        "SELECT transcript_id FROM cdr.call_transcript WHERE file_hash = %s LIMIT 1",
        (file_hash,),
    )
    cached = cur.fetchone()
    if cached:
        mp3_path.unlink(missing_ok=True)
        log.info(
            "transcript_reused",
            extra={
                "import_row_id": import_row_id,
                "existing_transcript_id": cached[0],
                "file_hash": file_hash[:16],
            },
        )
        # import_row stays without its own call_transcript row — that is intentional.
        # The row will NOT appear in _fetch_rows_needing_llm (which requires a
        # call_transcript row keyed on import_row_id). Count as skipped, not failed.
        return 0  # 0 = skipped (sentinel used by main loop)

    # Transcribe
    try:
        from src.workers.stt_worker import transcribe_file

        raw_text, stt_provider, stt_model, language, duration_s = transcribe_file(
            mp3_path, lang_hint="en", provider="groq"
        )
    except Exception as e:
        log.error("stt_transcribe_failed", extra={"import_row_id": import_row_id, "error": str(e)[:300]})
        mp3_path.unlink(missing_ok=True)
        return None

    # PII scrub
    # Ax2 P1-5 fix 2026-05-20: was silent — bare `except Exception:` set
    # raw_text_redacted = raw_text and proceeded with raw PII in the redacted
    # column. The 90-day purge_at on cdr.call_transcript caps the blast radius,
    # but a silent scrubber failure also means downstream LLM steps see PII.
    # Now: log + emit metric so the failure shows up in journald + monitoring.
    try:
        from src.lib.pii_scrubber import scrub

        raw_text_redacted = scrub(raw_text)
    except Exception as scrub_exc:  # noqa: BLE001
        log.warning(
            "pii_scrub_failed_degraded",
            extra={
                "import_row_id": import_row_id,
                "error": str(scrub_exc)[:200],
                "raw_text_length": len(raw_text or ""),
                "degraded_mode": "raw_text_used_as_redacted",
            },
        )
        try:
            from prometheus_client import Counter as _PromCounter

            _SCRUB_FAIL_COUNTER = _PromCounter(  # type: ignore[assignment]
                "cdr_stt_pii_scrub_failures_total",
                "Number of cdr_stt_llm_backfill rows where PII scrubber raised + "
                "raw_text was used as raw_text_redacted (degraded mode).",
            )
            _SCRUB_FAIL_COUNTER.inc()
        except Exception:  # noqa: BLE001
            pass  # metric is best-effort; never block the worker
        raw_text_redacted = raw_text  # degraded — still insert, LLM skips PII

    # Insert
    cur.execute(
        """
        INSERT INTO cdr.call_transcript
            (import_row_id, file_hash, raw_text, raw_text_redacted,
             language, stt_provider, stt_model, duration_s, purge_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW() + INTERVAL '90 days')
        ON CONFLICT (import_row_id) DO NOTHING
        RETURNING transcript_id
        """,
        (
            import_row_id,
            file_hash,
            raw_text,
            raw_text_redacted,
            language or "en",
            stt_provider,
            stt_model,
            int(duration_s) if duration_s else (row.get("talk_time_s") or 0),
        ),
    )
    result = cur.fetchone()

    # Clean up temp file (keep persistent if needed, but temp dir cleans up on exit anyway)
    mp3_path.unlink(missing_ok=True)

    transcript_id = result[0] if result else None
    if transcript_id:
        log.info(
            "stt_inserted",
            extra={
                "import_row_id": import_row_id,
                "transcript_id": transcript_id,
                "provider": stt_provider,
                "chars": len(raw_text),
            },
        )
    return transcript_id


# ─── LLM step ────────────────────────────────────────────────────────────────


def _synthesize_one(client: Any, raw_text_redacted: str) -> tuple[dict[str, Any], Any]:
    """Run one LLM call; return (parsed_tool_input, usage).

    # DESCRIPTIVE — caching only, no batching
    One call per transcript. System prompt cached via cache_control:ephemeral.
    """
    resp = client.messages.create(
        model=_LLM_MODEL,
        system=[
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},  # Lever 1: always-on cache
            }
        ],
        tools=[_TOOL_DEFINITION],  # Lever 2: strict enum schema
        tool_choice={"type": "tool", "name": "summarize_call"},
        max_tokens=512,
        messages=[
            {
                "role": "user",
                "content": [{"type": "text", "text": f"Transcript:\n{raw_text_redacted}"}],
            }
        ],
    )

    parsed: Optional[dict[str, Any]] = None
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == "summarize_call":
            parsed = block.input  # type: ignore[attr-defined]
            break

    if parsed is None:
        raise RuntimeError(f"summarize_call tool_use not found (stop_reason={resp.stop_reason})")
    return parsed, resp.usage


def _run_llm_for_row(
    cur,
    client: Any,
    row: dict,
    log,
    dry_run: bool,
) -> tuple[Optional[int], float]:
    """Summarize one transcript; insert into cdr.call_summary_llm.

    Returns (summary_id, cost_usd). summary_id=None on failure.
    """
    import_row_id = row["import_row_id"]
    transcript_id = row["transcript_id"]
    redacted_text = (row.get("raw_text_redacted") or "").strip()

    if not redacted_text:
        log.warning("llm_empty_transcript", extra={"import_row_id": import_row_id})
        return None, 0.0

    if dry_run:
        log.info("llm_dry_run", extra={"import_row_id": import_row_id, "chars": len(redacted_text)})
        return -1, 0.0  # sentinel

    try:
        parsed, usage = _synthesize_one(client, redacted_text)
    except Exception as e:
        log.error("llm_upstream_error", extra={"import_row_id": import_row_id, "error": str(e)[:300]})
        return None, 0.0

    cost = _compute_cost_usd(usage)

    cur.execute(
        """
        INSERT INTO cdr.call_summary_llm
            (import_row_id, transcript_id, summary_text, call_outcome,
             customer_sentiment, key_issues, tokens_in, tokens_out, cost_usd)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (import_row_id) DO NOTHING
        RETURNING summary_id
        """,
        (
            import_row_id,
            transcript_id,
            parsed["summary_text"],
            parsed["call_outcome"],
            parsed["customer_sentiment"],
            json.dumps(parsed.get("key_issues") or []),
            int(getattr(usage, "input_tokens", 0) or 0),
            int(getattr(usage, "output_tokens", 0) or 0),
            cost,
        ),
    )
    result = cur.fetchone()
    summary_id = result[0] if result else None

    if summary_id:
        log.info(
            "llm_inserted",
            extra={
                "import_row_id": import_row_id,
                "summary_id": summary_id,
                "outcome": parsed["call_outcome"],
                "sentiment": parsed["customer_sentiment"],
                "cost_usd": cost,
            },
        )
    return summary_id, cost


# ─── CLI ─────────────────────────────────────────────────────────────────────


@app.command()
def main(
    mode: str = typer.Option(
        "full",
        "--mode",
        help="stt=transcribe only · llm=summarize only · full=both",
    ),
    limit: int = typer.Option(
        50,
        "--limit",
        help="Max rows to process per run.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Estimate cost + log plan; do not write to DB or call STT/LLM APIs.",
    ),
    import_row_id: Optional[int] = typer.Option(
        None,
        "--import-row-id",
        help="Process a single cdr.import_row by id (bypasses limit).",
    ),
    case_only: bool = typer.Option(
        False,
        "--case-only",
        help="Restrict to CDR rows whose customer_phone matches a "
        "voc_complaints case (joined via customer_360.customer."
        "customer_mobile_e164) OR whose UUI-supplied request_id "
        "matches a voc_complaints case. Cost-gate filter for "
        "legacy-cases-only backfill (2026-05-19).",
    ),
) -> None:
    """CDR-native STT + LLM backfill for answered CDR calls with no transcript/summary."""
    log = setup_worker_logging("cdr-stt-llm-backfill")
    t0 = time.monotonic()

    if mode not in ("stt", "llm", "full"):
        log.error("config_error", extra={"reason": f"invalid --mode '{mode}'; must be stt|llm|full"})
        emit_summary(CdrSttLlmSummary(mode=mode, dry_run=dry_run))
        raise typer.Exit(code=ExitCode.CONFIG)

    do_stt = mode in ("stt", "full")
    do_llm = mode in ("llm", "full")

    # Verify Anthropic SDK if we need it
    if do_llm:
        try:
            import anthropic  # noqa: F401
        except ImportError:
            log.error("config_error", extra={"reason": "anthropic SDK not installed; pip install anthropic"})
            emit_summary(CdrSttLlmSummary(mode=mode, dry_run=dry_run))
            raise typer.Exit(code=ExitCode.CONFIG)

        if not os.environ.get("ANTHROPIC_API_KEY"):
            log.error("config_error", extra={"reason": "ANTHROPIC_API_KEY not set"})
            emit_summary(CdrSttLlmSummary(mode=mode, dry_run=dry_run))
            raise typer.Exit(code=ExitCode.CONFIG)

    # DB connection
    try:
        conn = _connect()
    except Exception as e:
        log.error("config_error", extra={"reason": f"DB connection failed: {str(e)[:200]}"})
        emit_summary(CdrSttLlmSummary(mode=mode, dry_run=dry_run))
        raise typer.Exit(code=ExitCode.CONFIG)

    stt_processed = stt_skipped = stt_failed = 0
    llm_processed = llm_skipped = llm_failed = 0
    spent = 0.0
    errors: list[str] = []

    # Anthropic client (lazy)
    client = None
    if do_llm and not dry_run:
        import anthropic

        client = anthropic.Anthropic()

    # Use a temp dir for MP3 downloads; cleaned up when we're done with the STT phase
    tmp_dir = Path(tempfile.mkdtemp(prefix="cdr_stt_"))

    try:
        # Per-row commit pattern — each row in its own transaction so progress
        # is durable after each STT/LLM call. A single giant `with conn:` would
        # hold one open transaction across all 3000+ rows; a crash rolls back
        # everything. ON CONFLICT guards make this fully idempotent.

        # ── STT phase ─────────────────────────────────────────────────────────
        if do_stt:
            with conn.cursor() as cur:
                stt_rows = _fetch_rows_needing_stt(cur, limit, import_row_id, case_only)
            conn.commit()  # close read transaction
            log.info(
                "stt_phase_start",
                extra={
                    "rows": len(stt_rows),
                    "dry_run": dry_run,
                    "mode": mode,
                },
            )

            for row in stt_rows:
                try:
                    with conn.cursor() as cur:
                        tid = _run_stt_for_row(cur, row, tmp_dir, log, dry_run)
                    conn.commit()  # durable after each row
                except Exception as e:
                    conn.rollback()
                    err = f"stt row {row['import_row_id']}: {type(e).__name__}: {e}"
                    log.error("stt_row_error", extra={"error": err[:300]})
                    errors.append(err)
                    stt_failed += 1
                    continue

                if tid is None:
                    stt_failed += 1
                elif tid == -1:  # dry run sentinel
                    stt_processed += 1
                elif tid == 0:
                    stt_skipped += 1
                else:
                    stt_processed += 1

            log.info(
                "stt_phase_done",
                extra={
                    "processed": stt_processed,
                    "skipped": stt_skipped,
                    "failed": stt_failed,
                },
            )

        # ── LLM phase ─────────────────────────────────────────────────────────
        if do_llm:
            with conn.cursor() as cur:
                llm_rows = _fetch_rows_needing_llm(cur, limit, import_row_id, case_only)
            conn.commit()  # close read transaction
            log.info(
                "llm_phase_start",
                extra={
                    "rows": len(llm_rows),
                    "dry_run": dry_run,
                    "mode": mode,
                },
            )

            for row in llm_rows:
                try:
                    with conn.cursor() as cur:
                        sid, cost = _run_llm_for_row(cur, client, row, log, dry_run)
                    conn.commit()  # durable after each row
                except Exception as e:
                    conn.rollback()
                    err = f"llm row {row['import_row_id']}: {type(e).__name__}: {e}"
                    log.error("llm_row_error", extra={"error": err[:300]})
                    errors.append(err)
                    llm_failed += 1
                    continue

                spent += cost
                if sid is None:
                    llm_failed += 1
                elif sid == -1:  # dry run sentinel
                    llm_processed += 1
                elif sid == 0:
                    llm_skipped += 1
                else:
                    llm_processed += 1

            log.info(
                "llm_phase_done",
                extra={
                    "processed": llm_processed,
                    "skipped": llm_skipped,
                    "failed": llm_failed,
                    "spent_usd": round(spent, 4),
                },
            )
    finally:
        conn.close()
        # Clean up any leftover MP3 temp files
        try:
            import shutil

            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass

    result = CdrSttLlmSummary(
        mode=mode,
        stt_processed=stt_processed,
        stt_skipped_existing=stt_skipped,
        stt_failed=stt_failed,
        llm_processed=llm_processed,
        llm_skipped_existing=llm_skipped,
        llm_failed=llm_failed,
        spent_usd=round(spent, 4),
        elapsed_seconds=round(time.monotonic() - t0, 3),
        dry_run=dry_run,
        errors=errors[:20],  # cap to avoid huge summary lines
    )

    log.info("cdr_stt_llm_backfill_done", extra=result.model_dump(mode="json"))
    emit_summary(result)

    if stt_failed > 0 or llm_failed > 0:
        if (stt_processed + llm_processed) == 0:
            raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
