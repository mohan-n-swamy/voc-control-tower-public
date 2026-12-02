"""
src/lib/extractors/freshdesk_journey.py

Freshdesk full-journey extractor. Key insight (case-study-HYD1002036.md §G):
FreshChat-originated tickets return 0 from /conversations — full transcript is
in ticket.description (HTML). Primary path = parse description. Fallback = append
/conversations rows if they exist. Per extractor-modules-v0.md §5.

2026-05-09: optional Sonnet 4.6 classify pass added (per Mohan T2 dual-axis
taxonomy decision). Off by default — flip env FRESHDESK_JOURNEY_LLM_CLASSIFY=1
to enable. When enabled, returns voc_category + voc_subcategory + severity in
structured payload. Gated because most tickets are already covered by the
upgraded llm_extract_worker downstream; this is for chat-only flows that
never trigger a callback queue row.
"""

from __future__ import annotations

import html
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from src.lib.extractors.base import ExtractorContext, ExtractorResult
from src.lib.pii_scrubber import detect_residual, scrub
from src.shared.llm_pricing import estimate_sonnet_cost
from src.shared.voc_taxonomy import (
    VocCategory,
    all_subcategory_strings,
    normalize_to_canonical,
)
from src.shared.voc_taxonomy import (
    format_for_llm_prompt as _voc_taxonomy_prompt,
)

logger = logging.getLogger(__name__)

_NAME = "freshdesk_journey"
_VERSION = "0.1.0"
_TIMEOUT_S = 6.0
_COST_CLASS = "medium"
_CF_INTENT = "cf_ticket_intent"

# Speaker detection — ordered: BOT/META before AGENT to avoid overlap
_SPEAKER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("BOT", re.compile(r"^(?:Bot|ORG Edit|Riya|System)\s*[:\(]", re.IGNORECASE)),
    ("META", re.compile(r"^(?:Conversation (?:start|end)|Ticket|Status|Note|Resolution)\s*[:\(]", re.IGNORECASE)),
    ("CUSTOMER", re.compile(r"^(?:Customer|User|Caller|Patient)\s*[:\(]", re.IGNORECASE)),
    ("AGENT", re.compile(r"^(?:Agent|Support)\s*[:\(]", re.IGNORECASE)),
]

_TS_RE = re.compile(r"\(?\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?(?:,\s*\d{1,2}\s+\w+)?)\s*\)?")

_CHANNEL_MAP = {1: "email", 2: "portal", 3: "phone", 7: "chat", 9: "email", 10: "freshchat"}


def _strip_html(raw: str) -> str:
    """HTML → plain text. <br> → \\n, </p|div|...> → \\n, strip tags, unescape entities."""
    if not raw:
        return raw
    t = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    t = re.sub(r"</(?:p|div|tr|li|h[1-6])>", "\n", t, flags=re.IGNORECASE)
    t = re.sub(r"<li[^>]*>", "\n- ", t, flags=re.IGNORECASE)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    return "\n".join(lines)


def _detect_speaker(line: str) -> str:
    for label, pat in _SPEAKER_PATTERNS:
        if pat.match(line):
            return label
    return "AGENT"


def _extract_ts(line: str) -> Optional[str]:
    m = _TS_RE.search(line)
    return m.group(1).strip() if m else None


def _parse_transcript(description_html: str) -> list[dict[str, Any]]:
    """Convert raw HTML description into structured speaker turns (merged same-speaker)."""
    plain = _strip_html(description_html)
    if not plain:
        return []
    turns: list[dict[str, Any]] = []
    for line in plain.splitlines():
        line = line.strip()
        if not line:
            continue
        speaker = _detect_speaker(line)
        ts = _extract_ts(line)
        text_body = re.sub(r"^[^:]+:\s*", "", line, count=1).strip() or line
        if turns and turns[-1]["speaker"] == speaker:
            turns[-1]["text"] += " " + text_body
            if ts and not turns[-1]["ts"]:
                turns[-1]["ts"] = ts
        else:
            turns.append({"speaker": speaker, "ts": ts, "text": text_body})
    return turns


def _parse_conversations(conversations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert /conversations API rows into the same speaker-turn shape."""
    turns: list[dict[str, Any]] = []
    for conv in conversations:
        body_html = conv.get("body") or conv.get("body_text") or ""
        if conv.get("private"):
            speaker = "META"
        elif conv.get("incoming") is False:
            speaker = "AGENT"
        else:
            speaker = "CUSTOMER"
        text_body = _strip_html(body_html).strip() if body_html else ""
        if not text_body:
            continue
        ts_raw = conv.get("created_at")
        turns.append({"speaker": speaker, "ts": str(ts_raw) if ts_raw else None, "text": text_body})
    return turns


def _resolution_min(ticket: dict[str, Any]) -> Optional[int]:
    created, resolved = ticket.get("created_at"), ticket.get("resolved_at")
    if not created or not resolved:
        return None
    try:

        def _p(s: str) -> datetime:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))

        return max(0, int((_p(resolved) - _p(created)).total_seconds() / 60))
    except Exception:
        return None


def _first_response_min(ticket: dict[str, Any]) -> Optional[int]:
    created = ticket.get("created_at")
    first_resp = ticket.get("first_responded_at") or ticket.get("stats", {}).get("first_responded_at")
    if not created or not first_resp:
        return None
    try:

        def _p(s: str) -> datetime:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))

        return max(0, int((_p(first_resp) - _p(created)).total_seconds() / 60))
    except Exception:
        return None


_LLM_CLASSIFY_ENV = "FRESHDESK_JOURNEY_LLM_CLASSIFY"
_LLM_MODEL_ID = "claude-sonnet-4-6"
_LLM_THINKING_BUDGET = 1024  # smaller than NPS extractor — chat is more verbose, less ambiguous
_LLM_MAX_TOKENS = 3072
_LLM_MIN_TRANSCRIPT_CHARS = 200  # don't burn LLM cost on trivial chat


def _build_classify_tool() -> dict[str, Any]:
    return {
        "name": "classify_chat_transcript",
        "description": (
            "Classify a chat transcript into the VoC taxonomy. Score severity 1-5 "
            "anchored to customer harm. Extract a representative customer quote."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "voc_category": {
                    "type": "string",
                    "enum": list(VocCategory.values()),
                    "description": (
                        "OMIT this field if no category fits cleanly. "
                        "Post-processing will route omitted classifications to review."
                    ),
                },
                "voc_subcategory": {
                    "type": "string",
                    "enum": all_subcategory_strings(),
                    "maxLength": 200,
                    "description": "Verbatim from allowlist for picked category",
                },
                "severity": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5,
                    "description": "1=minor, 5=safety/legal/integrity",
                },
                "customer_quote": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Verbatim quote from customer turn(s); mask PII as [REDACTED]",
                },
                "language": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "rationale": {"type": "string", "maxLength": 300},
            },
            # voc_category intentionally NOT required — matches nps_comment.py
            # pattern (LLM omits when uncertain rather than hallucinate).
            "required": ["severity", "language", "confidence", "rationale"],
        },
    }


def _classify_transcript_via_llm(
    transcript: list[dict[str, Any]],
    ticket_meta: dict[str, Any],
    anthropic_client: Any,
) -> dict[str, Any]:
    """Call Sonnet 4.6 + thinking on the assembled transcript. Returns structured dict.

    Returns empty dict on any failure (caller handles missing voc_category).
    """
    if anthropic_client is None:
        return {}

    customer_text = "\n".join(
        f"[{t.get('speaker', '?')}] {t.get('text', '')}" for t in transcript if t.get("text")
    ).strip()
    if len(customer_text) < _LLM_MIN_TRANSCRIPT_CHARS:
        return {}

    system_prompt = (
        "You are a Voice-of-Customer triage assistant for Northstar Operations.\n"
        "You receive a multi-turn chat transcript between a customer and a support agent.\n"
        "Use the classify_chat_transcript tool to produce a structured output.\n\n"
        "Severity is anchored to CUSTOMER HARM (1=minor, 5=safety/legal/integrity).\n"
        "voc_subcategory MUST be verbatim from the allowlist below. If nothing fits, "
        "use ('Other', 'Other').\n"
        "Use extended thinking for ambiguous severity or integrity-tier signals.\n\n" + _voc_taxonomy_prompt()
    )

    subject = ticket_meta.get("subject", "(no subject)")
    user_msg = (
        f"## Ticket meta\n"
        f"  - subject: {subject}\n"
        f"  - status: {ticket_meta.get('status', '?')}\n\n"
        f"## Transcript\n```\n{customer_text}\n```\n\n"
        "Classify using the classify_chat_transcript tool."
    )

    try:
        # Prompt caching: system block (~3.7K-token taxonomy) + tool schema
        # are constant per call; cache_control marker gives ~10× input cost
        # reduction on subsequent calls within 5-min TTL.
        resp = anthropic_client.messages.create(
            model=_LLM_MODEL_ID,
            max_tokens=_LLM_MAX_TOKENS,
            thinking={"type": "enabled", "budget_tokens": _LLM_THINKING_BUDGET},
            system=[
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            tools=[_build_classify_tool()],
            tool_choice={"type": "any"},
            messages=[{"role": "user", "content": user_msg}],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("freshdesk_journey_llm_classify_error: %s", str(exc)[:300])
        return {}

    tool_input: Optional[dict[str, Any]] = None
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and block.name == "classify_chat_transcript":
            tool_input = block.input
            break
    if tool_input is None:
        return {}

    cat_norm, sub_norm = normalize_to_canonical(
        tool_input.get("voc_category", ""),
        tool_input.get("voc_subcategory"),
    )

    # Residual-PII scan on LLM-returned customer_quote (parity with
    # llm_extract_worker.py + nps_comment.py). Sonnet may reconstruct
    # PII from context even after pre-call scrub.
    quote_raw = tool_input.get("customer_quote")
    residual_hits: list[str] = []
    if quote_raw:
        found = detect_residual(str(quote_raw))
        if found:
            residual_hits.append(f"residual_pii_customer_quote: {found}")
            quote_raw = "[REDACTED — residual PII detected]"

    tokens_in = getattr(resp.usage, "input_tokens", 0) if resp.usage else 0
    tokens_out = getattr(resp.usage, "output_tokens", 0) if resp.usage else 0
    cache_read = getattr(resp.usage, "cache_read_input_tokens", 0) if resp.usage else 0
    cache_write = getattr(resp.usage, "cache_creation_input_tokens", 0) if resp.usage else 0
    cost = estimate_sonnet_cost(
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
    )

    severity = max(1, min(5, int(tool_input.get("severity", 1))))
    confidence = max(0.0, min(1.0, float(tool_input.get("confidence", 0.0))))

    return {
        "voc_category": cat_norm,
        "voc_subcategory": sub_norm,
        "severity": severity,
        "customer_quote": quote_raw,  # may be redacted
        "language": str(tool_input.get("language", "unknown")),
        "confidence": confidence,
        "rationale": tool_input.get("rationale", ""),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "cost_usd": cost,
        "model": _LLM_MODEL_ID,
        "residual_pii_reasons": residual_hits,
        "classify_unknown": cat_norm is None,
    }


def _build_summary(transcript: list[dict[str, Any]], meta: dict[str, Any], intent: str) -> str:
    total = len(transcript)
    agent_n = sum(1 for t in transcript if t["speaker"] == "AGENT")
    parts = [f"{total} message turns, {agent_n} agent replies"]
    if intent:
        parts.append(f"intent={intent}")
    if meta.get("subject"):
        parts.append(f"subject='{meta['subject'][:60]}'")
    if meta.get("status"):
        parts.append(f"status={meta['status']}")
    return ", ".join(parts)


class FreshdeskJourneyExtractor:
    """Freshdesk full-journey extractor. Parses description HTML as primary source;
    appends /conversations rows as fallback. Per extractor-modules-v0.md §5."""

    name = _NAME
    version = _VERSION
    timeout_s = _TIMEOUT_S
    cost_class = _COST_CLASS

    async def fetch(self, ctx: ExtractorContext) -> ExtractorResult:
        t0 = time.monotonic()
        ticket_id = ctx.ticket_id
        domain = os.environ.get("FRESHDESK_DOMAIN", "").rstrip("/")
        if not domain.startswith("http"):
            domain = f"https://{domain}"
        auth = (os.environ.get("FRESHDESK_API_KEY", ""), "X")

        try:
            async with httpx.AsyncClient(auth=auth, base_url=domain, timeout=self.timeout_s) as client:
                resp = await client.get(f"/api/v2/tickets/{ticket_id}", params={"include": "conversations,stats"})
                resp.raise_for_status()
                ticket: dict[str, Any] = resp.json()
        except httpx.TimeoutException as exc:
            duration_ms = int((time.monotonic() - t0) * 1000)
            logger.warning("freshdesk_journey timeout ticket=%s: %s", ticket_id, exc)
            return ExtractorResult(
                module_name=_NAME,
                version=_VERSION,
                ticket_id=ticket_id,
                fetched_at=datetime.now(timezone.utc),
                duration_ms=duration_ms,
                status="timeout",
                summary="Freshdesk API timeout.",
                error_message=str(exc),
            )
        except httpx.HTTPStatusError as exc:
            duration_ms = int((time.monotonic() - t0) * 1000)
            logger.error("freshdesk_journey HTTP error ticket=%s: %s", ticket_id, exc)
            return ExtractorResult(
                module_name=_NAME,
                version=_VERSION,
                ticket_id=ticket_id,
                fetched_at=datetime.now(timezone.utc),
                duration_ms=duration_ms,
                status="error",
                summary="Freshdesk API error.",
                error_message=str(exc),
            )

        custom_fields: dict[str, Any] = ticket.get("custom_fields") or {}
        intent_label = str(custom_fields.get(_CF_INTENT) or "")

        ticket_meta = {
            "subject": ticket.get("subject", ""),
            "status": str(ticket.get("status", "")),
            "created_at": ticket.get("created_at", ""),
            "agent": str(ticket.get("responder_id") or ""),
            "group": str(ticket.get("group_id") or ""),
        }

        # PRIMARY: description HTML
        transcript = _parse_transcript(ticket.get("description") or "")

        # FALLBACK: /conversations rows
        conversations: list[dict[str, Any]] = ticket.get("conversations") or []
        if conversations:
            transcript.extend(_parse_conversations(conversations))

        # PII scrub all turns
        requester = ticket.get("requester") or {}
        customer_name = requester.get("name", "") if isinstance(requester, dict) else ""
        specialist_ctx = {"customer_name": customer_name} if customer_name else None
        for turn in transcript:
            turn["text"] = scrub(turn["text"], specialist_context=specialist_ctx)

        channel = _CHANNEL_MAP.get(ticket.get("channel_id", 0), "email")

        hints: dict[str, Any] = {"drawer_accordion_label": "Freshdesk Journey"}
        resolution = _resolution_min(ticket)
        first_resp = _first_response_min(ticket)
        if resolution is not None:
            hints["resolution_min"] = resolution
        if first_resp is not None:
            hints["first_response_min"] = first_resp

        # Optional Sonnet classify pass — gated by env flag for cost control.
        # When enabled, adds voc_category/voc_subcategory/severity to structured payload.
        # Sonnet client injected via ctx.extras['anthropic_client'] (worker / orchestrator).
        structured: dict[str, Any] = {
            "transcript": transcript,
            "channel": channel,
            "ticket_meta": ticket_meta,
            "intent_label": intent_label,
        }
        if os.environ.get(_LLM_CLASSIFY_ENV, "0") == "1":
            anthropic_client = ctx.extras.get("anthropic_client")
            voc_fields = _classify_transcript_via_llm(transcript, ticket_meta, anthropic_client)
            if voc_fields:
                structured["voc_classification"] = voc_fields
                hints["voc_category"] = voc_fields.get("voc_category")
                hints["voc_subcategory"] = voc_fields.get("voc_subcategory")
                hints["severity"] = voc_fields.get("severity")

        duration_ms = int((time.monotonic() - t0) * 1000)
        return ExtractorResult(
            module_name=_NAME,
            version=_VERSION,
            ticket_id=ticket_id,
            fetched_at=datetime.now(timezone.utc),
            duration_ms=duration_ms,
            status="ok",
            summary=_build_summary(transcript, ticket_meta, intent_label),
            structured=structured,
            surface_hints=hints,
        )

    async def healthz(self) -> bool:
        domain = os.environ.get("FRESHDESK_DOMAIN", "").rstrip("/")
        if not domain.startswith("http"):
            domain = f"https://{domain}"
        try:
            async with httpx.AsyncClient(
                auth=(os.environ.get("FRESHDESK_API_KEY", ""), "X"),
                base_url=domain,
                timeout=5.0,
            ) as client:
                return (await client.get("/api/v2/agents/me")).status_code == 200
        except Exception:
            return False
