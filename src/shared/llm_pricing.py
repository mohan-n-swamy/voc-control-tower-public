"""
src/shared/llm_pricing.py

Single source of truth for Anthropic LLM pricing constants used across
all 3 LLM consumers:
  - src/lib/extractors/nps_comment.py        (Sonnet 4.6 + extended thinking)
  - src/workers/llm_extract_worker.py        (Sonnet 4.6 + extended thinking)
  - src/lib/extractors/freshdesk_journey.py  (Sonnet 4.6 + extended thinking, gated)

Pricing reference: anthropic.com/pricing 2026-05.
Update here when pricing changes — single edit, 3 callers re-pick up.

Note on thinking tokens: Anthropic bills extended-thinking tokens as part of
`output_tokens` in the response — they're already included in the output rate.
No separate price needed.

Note on prompt caching: cache writes are 1.25× input rate; cache reads are
0.1× input rate. See `cache_*` constants below; they apply when system prompt
is sent as a list of blocks with `cache_control: {"type": "ephemeral"}`.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Sonnet 4.6 base pricing (per 1M tokens)
# ---------------------------------------------------------------------------

SONNET_PRICE_INPUT_PER_M: float = 3.00
SONNET_PRICE_OUTPUT_PER_M: float = 15.00

# ---------------------------------------------------------------------------
# Anthropic prompt-cache pricing (per 1M tokens)
# Cache write: 1.25× input rate
# Cache read:  0.10× input rate (90% discount)
# ---------------------------------------------------------------------------

SONNET_PRICE_CACHE_WRITE_PER_M: float = SONNET_PRICE_INPUT_PER_M * 1.25  # $3.75/M
SONNET_PRICE_CACHE_READ_PER_M: float = SONNET_PRICE_INPUT_PER_M * 0.10  # $0.30/M

# Haiku 4.5 — kept for fallback / older code paths
HAIKU_PRICE_INPUT_PER_M: float = 0.25
HAIKU_PRICE_OUTPUT_PER_M: float = 1.25


def estimate_sonnet_cost(
    tokens_in: int,
    tokens_out: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Estimate USD cost for one Sonnet 4.6 call.

    `tokens_in` should EXCLUDE cache_read + cache_write tokens (those bill at
    different rates). `tokens_out` includes extended-thinking tokens billed at
    output rate.

    Returns rounded float to 6 decimal places.
    """
    base_input = max(0, tokens_in - cache_read_tokens - cache_write_tokens)
    cost = (
        base_input * SONNET_PRICE_INPUT_PER_M
        + cache_write_tokens * SONNET_PRICE_CACHE_WRITE_PER_M
        + cache_read_tokens * SONNET_PRICE_CACHE_READ_PER_M
        + tokens_out * SONNET_PRICE_OUTPUT_PER_M
    ) / 1_000_000
    return round(cost, 6)


# ---------------------------------------------------------------------------
# Anthropic Batch API discount (Lever 4)
# ---------------------------------------------------------------------------

# Batch API applies 50% discount on both input and output tokens.
# Cache write / cache read rates are also discounted 50%.
BATCH_API_DISCOUNT: float = 0.50


def cost_for_batch_api(
    tokens_in: int,
    tokens_out: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Estimate USD cost for one Sonnet 4.6 call routed through Batch API.

    Anthropic Batch API pricing is 50% of standard rates on all token types
    (input, output, cache write, cache read).  Prompt caching still applies
    within a batch — same content-hashed cache key as standard endpoint.

    Returns rounded float to 6 decimal places.
    """
    base_input = max(0, tokens_in - cache_read_tokens - cache_write_tokens)
    cost = (
        base_input * SONNET_PRICE_INPUT_PER_M
        + cache_write_tokens * SONNET_PRICE_CACHE_WRITE_PER_M
        + cache_read_tokens * SONNET_PRICE_CACHE_READ_PER_M
        + tokens_out * SONNET_PRICE_OUTPUT_PER_M
    ) / 1_000_000
    return round(cost * (1.0 - BATCH_API_DISCOUNT), 6)
