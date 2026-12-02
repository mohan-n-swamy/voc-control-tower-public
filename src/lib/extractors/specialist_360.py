"""
src/lib/extractors/specialist_360.py

FieldSpecialist-360 extractor — lazy reader of the materialised aggregate table.

Per extractor-modules-v0.md §5 (specialist_360 row, lazy) and
specialist-context-percentiles.md §4 (schema for specialist.context_aggregate).

Reads ONLY from Postgres `specialist.context_aggregate` (created by migration 013).
NO Snowflake calls — that cost is paid by the nightly recompute worker.
Target latency: p95 < 100ms (in practice < 5ms; network + index lookup only).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from src.lib.extractors.base import ExtractorContext, ExtractorResult
from src.shared.db import get_conn

# ---------------------------------------------------------------------------
# SQL — single-row lookup by PK (covered by PRIMARY KEY index, sub-ms)
# ---------------------------------------------------------------------------

# SELECT * is safe here: schema is migration-controlled (013) and the extractor
# passes the full row dict through to structured; no column-enumeration needed.
_SELECT_AGGREGATE = "SELECT * FROM specialist.context_aggregate WHERE specialist_id = $1"


# ---------------------------------------------------------------------------
# Derived-signal helpers
# ---------------------------------------------------------------------------


def _signal_age_concern(row: dict[str, Any]) -> bool:
    """True when FieldSpecialist's NPS among 65+ patients is meaningfully worse than <65y.

    Threshold: p50 gap > 0.5 AND sample size >= 5 (low-n segments are noise).
    Per specialist-context-percentiles.md §2 "Per-segment cuts".
    """
    p50_gte65 = row.get("nps_p50_age_gte_65")
    p50_lt65 = row.get("nps_p50_age_lt_65")
    n_gte65 = row.get("nps_n_age_gte_65") or 0
    if p50_gte65 is None or p50_lt65 is None:
        return False
    return p50_gte65 < (p50_lt65 - 0.5) and n_gte65 >= 5


def _signal_recent_drop(row: dict[str, Any]) -> bool:
    """True when ≥2 of the last 3 NPS ratings were ≤3 (recency decline).

    Per specialist-context-percentiles.md §2 "NPS distribution — nps_last_3_low_count".
    """
    low_count = row.get("nps_last_3_low_count") or 0
    return low_count >= 2


def _signal_recent_trend(row: dict[str, Any]) -> bool:
    """True when 30d median NPS has dropped ≥0.5 vs prior 30d–150d window.

    Per specialist-context-percentiles.md §2 "Volume + Trend — nps_p50_trend_30d_vs_prior".
    Negative delta = decline.
    """
    trend = row.get("nps_p50_trend_30d_vs_prior")
    if trend is None:
        return False
    return trend <= -0.5


# ---------------------------------------------------------------------------
# Summary builder
# ---------------------------------------------------------------------------


def _build_summary(row: dict[str, Any], flags: list[str]) -> str:
    """Short human-readable summary injectable into LLM context (≤500 chars).

    Format: "NPS p50=4 (n=125), age65+ p50=3, last 3 dropping"
    Trailing flag list appended only when signals fired.
    """
    nps_p50 = row.get("nps_p50")
    nps_n = row.get("nps_n") or 0
    p50_gte65 = row.get("nps_p50_age_gte_65")

    parts: list[str] = []

    if nps_p50 is not None:
        parts.append(f"NPS p50={nps_p50:.4g} (n={nps_n})")
    else:
        parts.append(f"NPS data pending (n={nps_n})")

    if p50_gte65 is not None:
        parts.append(f"age65+ p50={p50_gte65:.4g}")

    if flags:
        parts.append(", ".join(flags))

    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Extractor
# ---------------------------------------------------------------------------


class specialist360Extractor:
    """Lazy reader of `specialist.context_aggregate` for the workbench FieldSpecialist profile.

    cost_class = 'cheap-cached': drawer-open fires this; the row is already
    materialised by the nightly recompute worker so the SELECT itself is cheap.
    """

    name: str = "specialist_360"
    version: str = "0.1.0"
    timeout_s: float = 0.3
    cost_class: str = "cheap-cached"

    async def fetch(self, ctx: ExtractorContext) -> ExtractorResult:
        t0 = time.monotonic()

        # ── Short-circuit: no specialist linked ──────────────────────────────────
        if ctx.specialist_id is None:
            return ExtractorResult(
                module_name=self.name,
                version=self.version,
                ticket_id=ctx.ticket_id,
                fetched_at=datetime.now(tz=timezone.utc),
                duration_ms=_elapsed_ms(t0),
                status="ok",
                summary="no specialist linked",
                structured={},
                surface_hints={"flags": []},
            )

        # ── Postgres lookup ───────────────────────────────────────────────────
        async with get_conn() as conn:
            row_record = await conn.fetchrow(_SELECT_AGGREGATE, ctx.specialist_id)

        duration_ms = _elapsed_ms(t0)

        # ── Aggregate pending (recompute hasn't run yet) ──────────────────────
        if row_record is None:
            return ExtractorResult(
                module_name=self.name,
                version=self.version,
                ticket_id=ctx.ticket_id,
                fetched_at=datetime.now(tz=timezone.utc),
                duration_ms=duration_ms,
                status="ok",
                summary="aggregate pending",
                structured={"aggregate_pending": True},
                surface_hints={"flags": []},
            )

        # ── Row found: compose payload ────────────────────────────────────────
        row = dict(row_record)

        # Derived signals
        age_concern = _signal_age_concern(row)
        recent_drop = _signal_recent_drop(row)
        recent_trend = _signal_recent_trend(row)

        flags: list[str] = []
        if age_concern:
            flags.append("age_concern")
        if recent_drop:
            flags.append("recent_drop")
        if recent_trend:
            flags.append("recent_trend")

        structured: dict[str, Any] = {
            **row,
            "signal_age_concern": age_concern,
            "signal_recent_drop": recent_drop,
            "signal_recent_trend": recent_trend,
        }

        return ExtractorResult(
            module_name=self.name,
            version=self.version,
            ticket_id=ctx.ticket_id,
            fetched_at=datetime.now(tz=timezone.utc),
            duration_ms=duration_ms,
            status="ok",
            summary=_build_summary(row, flags),
            structured=structured,
            surface_hints={"flags": flags},
        )


# ---------------------------------------------------------------------------
# Module-level singleton (orchestrator imports this)
# ---------------------------------------------------------------------------

specialist_360 = specialist360Extractor()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _elapsed_ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)
