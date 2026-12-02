"""
_paraphrase.py — LLM paraphrase helper for Stage 3 (Section 12).

Converts a raw STT transcript into a concise investigator-facing summary.

DESCRIPTIVE output — caching only, no batching.
(Per llm-cost-engineering.md §exception: each case produces unique narrative
prose for a human investigator; cross-case contamination risk prohibits batching.)

Levers applied:
  1. cache_control: ephemeral on the system block — always-on.
  2. Tool-schema output wrapper — confidence + text fields.
  3. No output batching — descriptive exception.
  4. No Batch API — real-time path, investigator is waiting.
"""

from __future__ import annotations

import os
from typing import Optional

# ──────────────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────────────

_MODEL_ID = "claude-sonnet-4-5"  # sensible default; caller may override
_MAX_TOKENS = 1024

_SYSTEM_PROMPT = (
    "You are a quality reviewer assistant at Northstar Operations. "
    "You receive the auto-transcribed recording of a callback call between "
    "an investigator and a customer who gave a low NPS / bad experience rating. "
    "Produce a concise, factual 3-6 sentence paraphrase of what was discussed: "
    "the customer's core complaint, any explanations given, and any commitments made. "
    "Use neutral clinical language. Do NOT include phone numbers, names, or PII. "
    "Do NOT invent details not present in the transcript."
)


# ──────────────────────────────────────────────────────────────────────────────
# Public function
# ──────────────────────────────────────────────────────────────────────────────


def paraphrase_transcript(
    raw_text: str,
    model_id: Optional[str] = None,
) -> tuple[str, str, float]:
    """
    Paraphrase a call transcript for the investigator summary (Section 12 / 13b).

    # DESCRIPTIVE — caching only, no batching

    Args:
        raw_text:  Full STT transcript text (already PII-scrubbed by stt_worker).
        model_id:  Anthropic model to use (default: claude-sonnet-4-5).

    Returns:
        Tuple of (paraphrase_text, model_used, cost_usd_estimate).

    Raises:
        RuntimeError: if ANTHROPIC_API_KEY is missing or the API call fails.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set — cannot paraphrase transcript.")

    import anthropic  # lazy import: only needed when paraphrase actually runs

    _model = model_id or _MODEL_ID

    # DESCRIPTIVE output — caching only, no batching (LLM cost engineering §exception).
    # cache_control on system block = Lever 1 (always-on).
    # Tool-schema wrapper with paraphrase_text + confidence = Lever 2.
    client = anthropic.Anthropic(api_key=api_key)

    _tool_def = {
        "name": "paraphrase_result",
        "description": (
            "Structured output for the call transcript paraphrase. "
            "paraphrase_text is a 3-6 sentence neutral summary of the call. "
            "confidence is 0.0–1.0 indicating how clearly the key points emerged."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "paraphrase_text": {
                    "type": "string",
                    "description": "3-6 sentence neutral summary of the call.",
                    "maxLength": 2000,
                },
                "confidence": {
                    "type": "number",
                    "description": "0.0–1.0 confidence that the summary captures the key points.",
                    "minimum": 0.0,
                    "maximum": 1.0,
                },
            },
            "required": ["paraphrase_text", "confidence"],
        },
    }

    resp = client.messages.create(
        model=_model,
        max_tokens=_MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[_tool_def],
        tool_choice={"type": "any"},
        messages=[
            {
                "role": "user",
                "content": (
                    f"Transcript:\n---\n{raw_text[:6000]}\n---\n"
                    "Please call paraphrase_result with a concise summary."
                ),
            }
        ],
    )

    # Extract tool_use block
    tool_input = None
    for block in resp.content:
        if hasattr(block, "type") and block.type == "tool_use" and block.name == "paraphrase_result":
            tool_input = block.input
            break

    if tool_input is None:
        # Fallback: return first text block if no tool call
        text_fallback = ""
        for block in resp.content:
            if hasattr(block, "type") and block.type == "text":
                text_fallback = getattr(block, "text", "") or ""
                break
        if not text_fallback.strip():
            raise RuntimeError("LLM did not return a paraphrase — empty response.")
        return text_fallback.strip(), _model, 0.0

    paraphrase_text: str = str(tool_input.get("paraphrase_text", "")).strip()
    if not paraphrase_text:
        raise RuntimeError("LLM returned empty paraphrase_text.")

    # Rough cost estimate (Sonnet-4.5: $3/Mtok input, $15/Mtok output)
    tokens_in = resp.usage.input_tokens if resp.usage else 0
    tokens_out = resp.usage.output_tokens if resp.usage else 0
    cost_usd = (tokens_in / 1_000_000) * 3.0 + (tokens_out / 1_000_000) * 15.0

    return paraphrase_text, _model, cost_usd
