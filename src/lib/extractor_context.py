"""
src/lib/extractor_context.py

LLM context bundler — wires the 4 extractor modules into the Haiku prompt.

Per docs/plans/extractor-modules-v0.md §9 "LLM context bundler":
  - gather_extractor_context(): runs all 4 extractors concurrently via asyncio.gather
  - format_for_prompt(): renders results into a fenced markdown block (per-module)
  - upsert_extractor_result(): persists / updates a row in extractor.result

Design constraints:
  - One extractor failure must NOT sink the others (return_exceptions=True).
  - Per-module length capped at 1500 chars to fit Haiku prompt budget.
  - Module render order: snowflake_nps → oms → freshdesk_journey → specialist_360
    (spec §9: "trigger context first").
  - Prometheus counter: llm_extract_with_extractor_context_total{outcome=...}
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from src.lib.extractors.base import ExtractorContext, ExtractorResult

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prometheus counter (lazy — skips silently if prometheus_client unavailable)
# ---------------------------------------------------------------------------


def _make_counter():
    try:
        from prometheus_client import Counter

        return Counter(
            "llm_extract_with_extractor_context_total",
            "LLM extraction extractor-context adoption",
            ["outcome"],
        )
    except Exception:
        return None


_COUNTER = _make_counter()


def _inc(outcome: str) -> None:
    if _COUNTER is not None:
        try:
            _COUNTER.labels(outcome=outcome).inc()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Render order (spec §9)
# ---------------------------------------------------------------------------

_MODULE_ORDER = ["snowflake_nps", "oms", "freshdesk_journey", "specialist_360"]
_PER_MODULE_CAP = 1500  # chars — keep Haiku prompt under budget


# ---------------------------------------------------------------------------
# Core gather function
# ---------------------------------------------------------------------------


async def gather_extractor_context(
    ctx: ExtractorContext,
    snowflake_client,
    pg_pool,
    fd_client,
) -> dict[str, ExtractorResult]:
    """Run all 4 extractor modules concurrently and cache their results.

    One module raising does NOT propagate — the others still complete.
    Returns dict[module_name → ExtractorResult] for immediate in-memory use.

    Args:
        ctx: frozen ExtractorContext (ticket_id, request_id, specialist_id, …)
        snowflake_client: SnowflakeClient instance (injected by caller)
        pg_pool: asyncpg pool (for upsert_extractor_result)
        fd_client: Freshdesk client instance (injected by caller)
    """
    from src.lib.extractors.specialist_360 import specialist360Extractor
    from src.lib.extractors.freshdesk_journey import FreshdeskJourneyExtractor
    from src.lib.extractors.oms import OMSExtractor
    from src.lib.extractors.snowflake_nps import SnowflakeNPSExtractor

    # Inject clients into ctx.extras so each module can pick its own key
    enriched_extras = dict(ctx.extras)
    enriched_extras["snowflake_client"] = snowflake_client
    enriched_extras["fd_client"] = fd_client
    enriched_ctx = ctx.model_copy(update={"extras": enriched_extras})

    modules = [
        SnowflakeNPSExtractor(),
        OMSExtractor(),
        FreshdeskJourneyExtractor(),
        specialist360Extractor(),
    ]

    raw_results = await asyncio.gather(
        *[_run_module(m, enriched_ctx) for m in modules],
        return_exceptions=True,
    )

    out: dict[str, ExtractorResult] = {}
    for m, raw in zip(modules, raw_results, strict=False):
        if isinstance(raw, BaseException):
            log.warning(
                "extractor_module_exception",
                extra={"extractor_module": m.name, "error": str(raw)},
            )
            result = ExtractorResult(
                module_name=m.name,
                version=getattr(m, "version", "0.0.0"),
                ticket_id=ctx.ticket_id,
                fetched_at=datetime.now(tz=timezone.utc),
                duration_ms=0,
                status="error",
                summary=f"{m.name}: fetch failed ({type(raw).__name__})",
                structured={},
                surface_hints={},
                error_message=str(raw)[:500],
            )
        else:
            result = raw

        out[result.module_name] = result

        # Persist to extractor.result (best-effort — don't fail gather on DB error)
        if pg_pool is not None:
            try:
                await upsert_extractor_result(pg_pool, result)
            except Exception as db_exc:
                log.warning(
                    "extractor_upsert_failed",
                    extra={"extractor_module": result.module_name, "error": str(db_exc)},
                )

    return out


async def _run_module(module, ctx: ExtractorContext) -> ExtractorResult:
    """Thin wrapper: enforces per-module timeout from module.timeout_s."""
    timeout = getattr(module, "timeout_s", 5.0)
    return await asyncio.wait_for(module.fetch(ctx), timeout=timeout)


# ---------------------------------------------------------------------------
# Prompt formatter
# ---------------------------------------------------------------------------


def format_for_prompt(results: dict[str, ExtractorResult]) -> str:
    """Render extractor results as a fenced markdown block for the Haiku prompt.

    Order: snowflake_nps → oms → freshdesk_journey → specialist_360 (spec §9).
    Skips modules with status != 'ok' (marks [unavailable]).
    Caps each module at _PER_MODULE_CAP chars (summary kept whole; structured
    JSON truncated by key if needed).
    """
    lines: list[str] = ["```extractor-context"]

    for module_name in _MODULE_ORDER:
        result = results.get(module_name)
        if result is None or result.status != "ok":
            status_str = result.status if result else "missing"
            lines.append(f"### {module_name} [unavailable: {status_str}]")
            continue

        header = f"### {module_name}"
        summary_line = f"summary: {result.summary}"

        structured_str = _render_structured(result.structured, module_name)

        block = f"{header}\n{summary_line}\n{structured_str}"
        if len(block) > _PER_MODULE_CAP:
            # Try truncating only the structured part
            available = _PER_MODULE_CAP - len(header) - len(summary_line) - 2
            block = f"{header}\n{summary_line}\n{structured_str[:max(0, available)]}…"

        lines.append(block)

    lines.append("```")
    return "\n".join(lines)


def _render_structured(structured: dict[str, Any], module_name: str) -> str:
    """Render structured dict as compact JSON, truncating keys if needed."""
    if not structured:
        return "structured: {}"

    try:
        full_json = json.dumps(structured, default=str, separators=(",", ":"))
    except Exception:
        return "structured: [unserializable]"

    if len(full_json) <= _PER_MODULE_CAP // 2:
        return f"structured: {full_json}"

    # Truncate: keep first N keys until we hit budget
    budget = _PER_MODULE_CAP // 2
    partial: dict[str, Any] = {}
    for k, v in structured.items():
        partial[k] = v
        candidate = json.dumps(partial, default=str, separators=(",", ":"))
        if len(candidate) > budget:
            # Remove last key added
            partial.pop(k, None)
            break

    truncated_json = json.dumps(partial, default=str, separators=(",", ":"))
    skipped = len(structured) - len(partial)
    return f"structured: {truncated_json} …+{skipped} keys"


# ---------------------------------------------------------------------------
# DB upsert
# ---------------------------------------------------------------------------


async def upsert_extractor_result(pool, result: ExtractorResult) -> None:
    """Write or update one row in extractor.result.

    UNIQUE(ticket_id, module_name) → ON CONFLICT DO UPDATE so re-runs are
    idempotent and a module-version bump just overwrites the stale row.
    """
    try:
        structured_json = json.dumps(result.structured, default=str)
        surface_hints_json = json.dumps(result.surface_hints, default=str)
    except Exception as e:
        raise ValueError(f"JSON serialisation failed for {result.module_name}: {e}") from e

    sql = """
        INSERT INTO extractor.result (
            ticket_id, module_name, module_version,
            fetched_at, duration_ms, status, error_reason,
            summary, structured, surface_hints
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb)
        ON CONFLICT (ticket_id, module_name) DO UPDATE SET
            module_version  = EXCLUDED.module_version,
            fetched_at      = EXCLUDED.fetched_at,
            duration_ms     = EXCLUDED.duration_ms,
            status          = EXCLUDED.status,
            error_reason    = EXCLUDED.error_reason,
            summary         = EXCLUDED.summary,
            structured      = EXCLUDED.structured,
            surface_hints   = EXCLUDED.surface_hints
    """

    async with pool.acquire() as conn:
        await conn.execute(
            sql,
            result.ticket_id,
            result.module_name,
            result.version,
            result.fetched_at,
            result.duration_ms,
            result.status,
            result.error_message,
            result.summary,
            structured_json,
            surface_hints_json,
        )
