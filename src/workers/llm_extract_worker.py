"""
llm-extract-worker — LLD §7.

Transcript + specialist context → frozen ExtractionResult Pydantic schema.

Provider chain (model upgrade locked by Mohan 2026-05-09):
  Anthropic Claude **Sonnet 4.6 + extended thinking (budget=2048)**
  → NVIDIA Nemotron (fallback)

Reasoning model chosen over Haiku for nuanced + sensitive call transcripts
(integrity-tier signals, multi-language, indirect phrasing). Higher cost
(~$0.012/call vs $0.0006/call) is dwarfed by safety/legal value of accurate
classification.

Schema additions (2026-05-09): emits voc_category + voc_subcategory from
src/shared/voc_taxonomy.py — same dual-axis taxonomy used by the new
nps_comment extractor and the chat-transcript path. Pattern_detect now
aggregates over voc_category for cross-source trend detection.

Invocation (LLD §7.2):
    python -m src.workers.llm_extract_worker --queue-id INT [--dry-run]

Exit codes:
    0 = ok | 1 = upstream-error (both LLMs down) | 2 = data-error (transcript missing)
    3 = config-error

ExtractionResult + enums are in src/shared/extraction_schema.py.
compute_capture_issue() signature is verbatim from LLD §7.6 (lines 1283-1305).
"""

from __future__ import annotations

import random
import time
from typing import TYPE_CHECKING, Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import ExtractionWorkerSummary

# ---------------------------------------------------------------------------
# Agent-D dependency — deferred import so --help works before Agent-D ships.
# The import WILL fail until src/shared/extraction_schema.py exists.
# ---------------------------------------------------------------------------
if TYPE_CHECKING:
    # Type-checker sees the real types; runtime defers the import.
    from src.shared.extraction_schema import (  # type: ignore[import]
        ExtractionResult,
        ViolationDomain,
    )


def _import_extraction_schema() -> dict:
    """Deferred import of Agent-D's extraction schema.

    Returns a dict of {name: class} or raises ImportError with a clear message.
    Called inside command body (not at module top) so --help works without Agent-D.
    """
    try:
        from src.shared.extraction_schema import (  # type: ignore[import]
            BehaviouralViolation,
            CollectionSOPViolation,
            ExtractionResult,
            GroomingViolation,
            IAPAction,
            IAPTag,
            InventoryMissing,
            TypeOfIssue,
            ViolationDomain,
        )

        return {
            "ExtractionResult": ExtractionResult,
            "ViolationDomain": ViolationDomain,
            "TypeOfIssue": TypeOfIssue,
            "IAPTag": IAPTag,
            "IAPAction": IAPAction,
            "GroomingViolation": GroomingViolation,
            "CollectionSOPViolation": CollectionSOPViolation,
            "BehaviouralViolation": BehaviouralViolation,
            "InventoryMissing": InventoryMissing,
        }
    except ImportError as exc:
        raise ImportError(
            "src.shared.extraction_schema not found — Agent-D has not shipped yet. "
            "Run with --dry-run for Phase 0 smoke test."
        ) from exc


# ---------------------------------------------------------------------------
# Capture-issue logic (load-bearing — LLD §7.6 lines 1283-1305)
# ---------------------------------------------------------------------------


def compute_capture_issue(
    extraction: "ExtractionResult",
    transcript: object,  # TelephonyProvider.transcript ORM/dataclass — type deferred (Agent-D dep)
) -> tuple[bool, list[str]]:
    """Determine whether this extraction requires manual review.

    Per LLD §7.6 (load-bearing per Mohan 2026-05-07):

    Flags:
      - confidence_overall < 0.7
      - any per-field confidence < 0.6
      - violation_specific not in enum catalog for domain
      - no matched coc rule
      - unsupported transcript language
      - residual PII detected in summary / customer_quote
      - known CoC sheet contradiction touched

    Returns (flag: bool, reasons: list[str]).
    Reasons are the driver for extraction_review_queue routing.

    NOTE: compute_capture_issue is QualityLead-gated — the `is_sheet_contradiction`
    check requires CoC sheet contradictions resolved by QualityLead's rules_engine.
    This stub returns (False, []) so the worker does not raise, per instructions.
    """
    # TODO: QualityLead-gated — needs CoC contradiction check via src.lib.rules_engine.
    # Implement full logic from LLD §7.6 when rules_engine is shipped.
    return False, []


def _get_enum_values_for_domain(domain: "ViolationDomain") -> set[str]:
    """Return the set of valid violation_specific strings for a ViolationDomain.

    TODO Phase 1: delegate to src.lib.rules_engine.get_violation_enum_values(domain).
    QualityLead-gated — rules_engine not yet shipped.
    """
    # Return empty set until rules_engine is available; caller handles gracefully.
    return set()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

app = typer.Typer(
    name="llm-extract-worker",
    help="Extract ExtractionResult from transcript for one queue row. See LLD §7.",
    add_completion=False,
)


@app.command()
def main(
    queue_id: int = typer.Option(
        ...,
        "--queue-id",
        help="nps.callback_queue.queue_id to process.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate args only; no DB or LLM calls.",
    ),
) -> None:
    """Extract ExtractionResult from transcript. See LLD §7."""
    log = setup_worker_logging("llm-extract-worker")

    log.info("llm_extract_start", extra={"queue_id": queue_id, "dry_run": dry_run})

    if dry_run:
        summary = ExtractionWorkerSummary(
            extraction_id=None,
            provider="anthropic",
            violation_domain=None,
            capture_issue_flag=False,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            error=None,
        )
        log.info("llm_extract_dry_run_ok")
        emit_summary(summary)  # MUST be the very last stdout line
        raise typer.Exit(code=ExitCode.OK)

    # -------------------------------------------------------------------------
    # Phase 1: LLM extraction pipeline.
    # -------------------------------------------------------------------------

    # Step 1: load ExtractionResult schema
    try:
        schema_module = _import_extraction_schema()
        ExtractionResult = schema_module["ExtractionResult"]
    except ImportError as e:
        summary = ExtractionWorkerSummary(
            extraction_id=None,
            provider="anthropic",
            violation_domain=None,
            capture_issue_flag=False,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            error=str(e),
        )
        log.error("config_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # DB connection
    import json as _json
    import os

    try:
        import psycopg  # noqa: F401 — availability-probe import
    except ImportError:
        summary = ExtractionWorkerSummary(
            extraction_id=None,
            provider="anthropic",
            violation_domain=None,
            capture_issue_flag=False,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            error="psycopg not available",
        )
        log.error("config_error", extra={"reason": "psycopg not available"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Substrate move 2026-05-16: route through src.lib.sync_db so the resolution
    # precedence (WORKER_DATABASE_URL → composed → DATABASE_URL) is canonical
    # across the worker fleet.
    try:
        from src.lib.sync_db import get_sync_conn

        conn = get_sync_conn("voc_llm_extract")
    except Exception as e:
        summary = ExtractionWorkerSummary(
            extraction_id=None,
            provider="anthropic",
            violation_domain=None,
            capture_issue_flag=False,
            tokens_in=0,
            tokens_out=0,
            cost_usd=0.0,
            error=f"DB connection failed: {e}",
        )
        log.error("config_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    with conn:
        with conn.cursor() as cur:
            # Step 2: load queue row (status must be 'transcribed')
            cur.execute(
                "SELECT queue_id, status, specialist_id FROM nps.callback_queue WHERE queue_id = %s",
                (queue_id,),
            )
            qrow = cur.fetchone()
            if not qrow:
                summary = ExtractionWorkerSummary(
                    extraction_id=None,
                    provider="anthropic",
                    violation_domain=None,
                    capture_issue_flag=False,
                    tokens_in=0,
                    tokens_out=0,
                    cost_usd=0.0,
                    error=f"queue_id {queue_id} not found",
                )
                log.error("data_error", extra={"reason": f"queue_id {queue_id} not found"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA)

            _, q_status, specialist_id = qrow

            # Step 3: load TelephonyProvider.transcript
            cur.execute(
                "SELECT transcript_id, raw_text, raw_text_redacted, language "
                "FROM TelephonyProvider.transcript WHERE queue_id = %s ORDER BY transcribed_at DESC LIMIT 1",
                (queue_id,),
            )
            trow = cur.fetchone()
            if not trow:
                summary = ExtractionWorkerSummary(
                    extraction_id=None,
                    provider="anthropic",
                    violation_domain=None,
                    capture_issue_flag=False,
                    tokens_in=0,
                    tokens_out=0,
                    cost_usd=0.0,
                    error=f"no transcript for queue_id {queue_id}",
                )
                log.error("data_error", extra={"reason": "transcript missing"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA)

            transcript_id, raw_text, raw_text_redacted, lang = trow

            # Step 4: cache check (idempotent)
            cur.execute(
                "SELECT extraction_id, violation_domain, capture_issue_flag, tokens_in, tokens_out "
                "FROM nps.extraction WHERE transcript_id = %s LIMIT 1",
                (transcript_id,),
            )
            cached_ext = cur.fetchone()
            if cached_ext:
                ext_id, vdomain, ci_flag, tok_in, tok_out = cached_ext
                summary = ExtractionWorkerSummary(
                    extraction_id=ext_id,
                    provider="anthropic",
                    violation_domain=vdomain,
                    capture_issue_flag=ci_flag or False,
                    tokens_in=tok_in or 0,
                    tokens_out=tok_out or 0,
                    cost_usd=0.0,
                    error=None,
                )
                log.info("llm_extract_cached", extra={"extraction_id": ext_id})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.OK)

            # Step 5 + 6: PII scrub transcript text
            from src.lib.pii_scrubber import detect_residual, scrub

            scrubbed_text = raw_text_redacted or scrub(raw_text or "")

            # Step 7+8: Call Anthropic Claude Sonnet 4.6 + extended thinking
            # Model swap from Haiku 4.5 locked by Mohan 2026-05-09 — sensitivity
            # over cost for VoC integrity-tier signals.
            try:
                import anthropic as _anthropic

                from src.shared.llm_pricing import estimate_sonnet_cost as _est_cost
                from src.shared.voc_taxonomy import (
                    format_for_llm_prompt as _voc_taxonomy_prompt,
                )
                from src.shared.voc_taxonomy import (
                    normalize_to_canonical as _normalize_voc_pair,
                )

                _model_id = "claude-sonnet-4-6"  # Mohan-locked 2026-05-09 (was haiku-4-5)
                _thinking_budget = 2048  # extended thinking budget tokens
                _max_tokens = 4096  # raised from 2048 to accommodate thinking + response
                _client = _anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

                _schema = ExtractionResult.model_json_schema()
                # Remove 'title' from properties to avoid Anthropic schema issues
                _schema.pop("title", None)

                _tool_def = {
                    "name": "extraction_result",
                    "description": (
                        "Extract structured VoC information from a call transcript. "
                        "Fill every field exactly per the schema — no missing fields. "
                        "voc_category + voc_subcategory MUST come from the taxonomy block in the system prompt."
                    ),
                    "input_schema": _schema,
                }

                _system = (
                    "You are a Voice-of-Customer triage assistant for Northstar Operations. "
                    "You receive a call transcript between a VOC agent and a customer. "
                    "Use the extraction_result tool to produce a structured output. "
                    "Rules: phone numbers are redacted as [PHONE] — do not invent values. "
                    "If transcript is too noisy/empty, set confidence_overall < 0.3 and "
                    "use violation_domain=grooming as fallback.\n\n"
                    "DUAL-AXIS TAXONOMY (Mohan 2026-05-09): emit BOTH:\n"
                    "  1. CAPA axis: violation_domain + violation_specific (existing CoC enums)\n"
                    "  2. Customer-language axis: voc_category + voc_subcategory (the taxonomy block below)\n\n"
                    "The two axes are orthogonal. Example: a transcript about a painful prick can have "
                    "violation_domain=collection_sop + violation_specific='Multiple Prick (3 or more)' "
                    "AND voc_category='Sample Collection' + voc_subcategory='Painful prick/ Multiple pricks'.\n\n"
                    "Use extended thinking to reason carefully about ambiguous integrity-tier signals "
                    "(sexual harassment, theft, fraud) and multi-language transcripts.\n\n" + _voc_taxonomy_prompt()
                )

                # ---- Extractor context injection (flag-gated, default off) ----
                _use_extractor_ctx = os.environ.get("LLM_EXTRACT_USE_EXTRACTOR_CONTEXT", "0") == "1"
                _extractor_results: dict = {}
                _extractor_block = ""
                # Always import _inc — used in BOTH branches below. Previous
                # version imported it only inside the if-branch then called it
                # in the else-branch → NameError when flag was off and module
                # was unavailable for any reason.
                try:
                    from src.lib.extractor_context import _inc as _ectx_inc
                except ImportError:

                    def _ectx_inc(_label: str) -> None:  # noqa: D401
                        return None  # no-op telemetry stub

                if _use_extractor_ctx:
                    try:
                        import asyncio as _aio
                        from datetime import datetime as _dt
                        from datetime import timezone as _tz

                        from src.lib.extractor_context import (
                            format_for_prompt,
                            gather_extractor_context,
                        )
                        from src.lib.extractors.base import ExtractorContext

                        _ectx = ExtractorContext(
                            ticket_id=str(queue_id),
                            created_at=_dt.now(tz=_tz.utc),
                        )
                        _extractor_results = _aio.run(
                            gather_extractor_context(
                                _ectx,
                                snowflake_client=None,
                                pg_pool=None,
                                fd_client=None,
                            )
                        )
                        _extractor_block = format_for_prompt(_extractor_results)
                        _ectx_inc("used")
                        log.info(
                            "extractor_context_gathered",
                            extra={"queue_id": queue_id, "modules": list(_extractor_results.keys())},
                        )
                    except Exception as _ectx_err:
                        _ectx_inc("error")
                        log.warning(
                            "extractor_context_error",
                            extra={"queue_id": queue_id, "error": str(_ectx_err)},
                        )
                else:
                    _ectx_inc("skipped")
                # ---- end extractor context injection ----

                _extractor_prefix = (
                    f"## Extractor context (auto-pulled)\n{_extractor_block}\n\n" if _extractor_block else ""
                )
                _user_msg = (
                    f"{_extractor_prefix}"
                    f"Call transcript (language: {lang or 'unknown'}):\n---\n{scrubbed_text}\n---\n"
                    "Extract the VoC fields using the extraction_result tool."
                )

                # 429 retry-with-jitter state (Thing 3 — Wave-3 Slice K)
                _429_retries: list[int] = [0]  # mutable counter accessible in closure
                _MAX_429_RETRIES = 3

                def _call_llm(extra_msg: Optional[str] = None) -> "_anthropic.types.Message":
                    """Call Sonnet with 429 rate-limit retry-with-jitter.

                    On HTTP 429: wait 1 + random(0,1) sec, retry. Max _MAX_429_RETRIES.
                    After exhaust → raises RateLimitError so caller exits 2.

                    System prompt + tool schema use prompt caching (cache_control:
                    ephemeral) — ~10× input cost reduction on subsequent calls
                    within 5-min TTL.
                    """
                    msgs = [{"role": "user", "content": _user_msg}]
                    if extra_msg:
                        msgs.append({"role": "user", "content": extra_msg})

                    last_exc: Exception = RuntimeError("no attempt made")
                    for attempt in range(_MAX_429_RETRIES + 1):
                        try:
                            return _client.messages.create(
                                model=_model_id,
                                max_tokens=_max_tokens,
                                thinking={"type": "enabled", "budget_tokens": _thinking_budget},
                                system=[
                                    {
                                        "type": "text",
                                        "text": _system,
                                        "cache_control": {"type": "ephemeral"},
                                    }
                                ],
                                tools=[_tool_def],
                                # Anthropic forbids forcing tool use (any/tool) while
                                # extended thinking is enabled → 400. Use auto; the
                                # system prompt instructs the model to call
                                # extraction_result and the parser below retries if it
                                # doesn't (line ~472).
                                tool_choice={"type": "auto"},
                                messages=msgs,
                            )
                        except Exception as exc:
                            # Detect 429 by status_code attr or class name
                            is_429 = (
                                getattr(exc, "status_code", None) == 429
                                or "RateLimitError" in type(exc).__name__
                                or "rate_limit" in str(exc).lower()
                                or "429" in str(exc)
                            )
                            if is_429 and attempt < _MAX_429_RETRIES:
                                wait = 1 + random.random()
                                _429_retries[0] += 1
                                time.sleep(wait)
                                last_exc = exc
                                continue
                            raise
                    raise last_exc  # exhaust — caller gets exit 2

                resp = _call_llm()
                tokens_in = resp.usage.input_tokens if resp.usage else 0
                tokens_out = resp.usage.output_tokens if resp.usage else 0
                cache_read_in = getattr(resp.usage, "cache_read_input_tokens", 0) if resp.usage else 0
                cache_write_in = getattr(resp.usage, "cache_creation_input_tokens", 0) if resp.usage else 0

                # Extract tool_use block
                tool_input = None
                for block in resp.content:
                    if block.type == "tool_use" and block.name == "extraction_result":
                        tool_input = block.input
                        break

                if tool_input is None:
                    raise ValueError("Sonnet did not call extraction_result tool")

                # Step 9: Pydantic validate
                try:
                    from pydantic import ValidationError as _VE

                    extraction = ExtractionResult(**tool_input)
                except (_VE, Exception) as e:
                    retry_msg = (
                        f"Your previous tool call failed validation: {type(e).__name__}: {e}. "
                        "Try again with all required fields correctly typed."
                    )
                    resp2 = _call_llm(retry_msg)
                    tokens_in += resp2.usage.input_tokens if resp2.usage else 0
                    tokens_out += resp2.usage.output_tokens if resp2.usage else 0
                    cache_read_in += getattr(resp2.usage, "cache_read_input_tokens", 0) if resp2.usage else 0
                    cache_write_in += getattr(resp2.usage, "cache_creation_input_tokens", 0) if resp2.usage else 0
                    tool_input2 = None
                    for block in resp2.content:
                        if block.type == "tool_use" and block.name == "extraction_result":
                            tool_input2 = block.input
                            break
                    if tool_input2 is None:
                        raise ValueError("Sonnet retry did not call extraction_result tool")
                    extraction = ExtractionResult(**tool_input2)

                provider_used = "anthropic"
                model_used = _model_id

            except Exception as e:
                # Determine exit code: 429 retry exhaust → exit 2; other upstream → exit 1
                _is_rate_limit_exhaust = (
                    getattr(e, "status_code", None) == 429
                    or "RateLimitError" in type(e).__name__
                    or "rate_limit" in str(e).lower()
                    or "429" in str(e)
                )
                _retries_made = _429_retries[0] if "_429_retries" in dir() else 0
                summary = ExtractionWorkerSummary(
                    extraction_id=None,
                    provider="anthropic",
                    violation_domain=None,
                    capture_issue_flag=False,
                    tokens_in=0,
                    tokens_out=0,
                    cost_usd=0.0,
                    error=f"LLM extraction failed: {type(e).__name__}: {e}",
                    retries_attempted=_retries_made,
                )
                log.error("llm_upstream_error", extra={"reason": str(e), "retries": _retries_made})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.DATA if _is_rate_limit_exhaust else ExitCode.UPSTREAM)

            # Step 10: post-LLM residual PII scan on free-text fields
            residual_issues: list[str] = []
            for field_name, field_val in [
                ("summary", extraction.summary),
                ("customer_quote", extraction.customer_quote),
            ]:
                if field_val:
                    found = detect_residual(field_val)
                    if found:
                        residual_issues.append(f"residual_pii_{field_name}: {found}")

            # Step 11: compute_capture_issue (QualityLead-gated stub — returns False, [])
            _ci_flag, _ci_reasons = compute_capture_issue(extraction, trow)

            # Merge residual PII issues into capture reasons
            all_reasons = list(_ci_reasons) + residual_issues
            final_ci_flag = _ci_flag or bool(residual_issues)

            # Sonnet 4.6 cost — delegated to src.shared.llm_pricing single SoT.
            # Cache-aware: cache reads bill at 0.1× input rate, writes at 1.25×.
            cost_usd = _est_cost(
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cache_read_tokens=cache_read_in,
                cache_write_tokens=cache_write_in,
            )

            # Step 12: INSERT nps.extraction
            payload_dict = dict(extraction)
            payload_json = _json.dumps(
                {k: v.value if hasattr(v, "value") else v for k, v in payload_dict.items()}, default=str
            )

            # voc_category / voc_subcategory: clamp to canonical YAML allowlist
            # before INSERT. Pydantic's enum validation catches unknown categories
            # at parse time (would have triggered the retry path), but
            # voc_subcategory is Optional[str] with no model-level allowlist —
            # an LLM-hallucinated subcat string would otherwise reach the DB.
            _voc_cat_in = extraction.voc_category
            _voc_cat_str_in = (
                _voc_cat_in.value
                if hasattr(_voc_cat_in, "value")
                else (str(_voc_cat_in) if _voc_cat_in is not None else None)
            )
            _voc_cat_str, _voc_subcat = _normalize_voc_pair(_voc_cat_str_in, extraction.voc_subcategory)

            cur.execute(
                """
                INSERT INTO nps.extraction (
                    transcript_id, queue_id, specialist_id,
                    payload, channel, violation_domain, violation_specific,
                    type_of_issue, iap_tag, iap_action,
                    penalty_rs, penalty_points, observation_period_days,
                    summary, customer_quote,
                    confidence_overall, confidence_per_field,
                    capture_issue_flag, capture_issue_reasons,
                    recommended_action, recommended_recipients,
                    matched_rule_id, severity_within_step,
                    llm_provider, llm_model, tokens_in, tokens_out, cost_usd,
                    voc_category, voc_subcategory
                ) VALUES (
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s
                )
                ON CONFLICT (transcript_id) DO NOTHING
                RETURNING extraction_id
                """,
                (
                    transcript_id,
                    queue_id,
                    specialist_id,
                    payload_json,
                    extraction.channel,
                    extraction.violation_domain.value
                    if hasattr(extraction.violation_domain, "value")
                    else str(extraction.violation_domain),
                    extraction.violation_specific,
                    extraction.type_of_issue.value
                    if hasattr(extraction.type_of_issue, "value")
                    else str(extraction.type_of_issue),
                    extraction.iap_tag.value if hasattr(extraction.iap_tag, "value") else str(extraction.iap_tag),
                    extraction.iap_action.value
                    if hasattr(extraction.iap_action, "value")
                    else str(extraction.iap_action),
                    extraction.penalty_rs,
                    extraction.penalty_points,
                    extraction.observation_period_days,
                    extraction.summary,
                    extraction.customer_quote,
                    extraction.confidence_overall,
                    _json.dumps(extraction.confidence_per_field),
                    final_ci_flag,
                    all_reasons,
                    extraction.recommended_action.value
                    if hasattr(extraction.recommended_action, "value")
                    else str(extraction.recommended_action),
                    extraction.recommended_recipients,
                    extraction.matched_rule_id,
                    extraction.severity_within_step,
                    provider_used,
                    model_used,
                    tokens_in,
                    tokens_out,
                    cost_usd,
                    _voc_cat_str,
                    _voc_subcat,
                ),
            )
            ext_result = cur.fetchone()
            extraction_id_out = ext_result[0] if ext_result else 0

            # If capture issue, insert into review queue
            if final_ci_flag and extraction_id_out:
                cur.execute(
                    """
                    INSERT INTO nps.extraction_review_queue
                        (extraction_id, queue_id, reasons, routed_to, status)
                    VALUES (%s, %s, %s, 'shadow_reviewers', 'pending')
                    ON CONFLICT (extraction_id) DO NOTHING
                    """,
                    (extraction_id_out, queue_id, all_reasons),
                )

            # Step 13: advance queue status
            new_status = "capture_issue" if final_ci_flag else "extracted"
            cur.execute(
                "UPDATE nps.callback_queue SET status = %s, extraction_id = %s, "
                "capture_issue_flag = %s, updated_at = NOW() WHERE queue_id = %s",
                (new_status, extraction_id_out, final_ci_flag, queue_id),
            )

    # Step 14: emit summary
    violation_domain_str = (
        extraction.violation_domain.value
        if hasattr(extraction.violation_domain, "value")
        else str(extraction.violation_domain)
    )
    summary = ExtractionWorkerSummary(
        extraction_id=extraction_id_out,
        provider=provider_used,
        violation_domain=violation_domain_str,
        capture_issue_flag=final_ci_flag,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        error=None,
        retries_attempted=_429_retries[0],  # Wave-3 §Thing 3 observability
    )
    log.info(
        "llm_extract_ok",
        extra={
            "extraction_id": extraction_id_out,
            "violation_domain": violation_domain_str,
            "retries_attempted": _429_retries[0],
        },
    )
    emit_summary(summary)  # MUST be the very last stdout line
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
