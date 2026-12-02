"""
src/shared/voc_taxonomy.py

Single source of truth for VoC customer-feedback taxonomy across ALL LLM consumers:
  - src/lib/extractors/nps_comment.py       (free-text NPS comments)
  - src/workers/llm_extract_worker.py       (TelephonyProvider call STT)
  - src/lib/extractors/freshdesk_journey.py (chat / Freshdesk transcripts)

Taxonomy = customer-language axis (what the customer complained about).
Sister axis = quality-engineering / CAPA (ViolationDomain in extraction_schema.py).
Per Mohan 2026-05-09: dual-axis (T2). All 3 consumers emit BOTH axes.

CANONICAL SOURCE: rules/voc_taxonomy.yaml (1012 lines, 11 categories ×
480 failure_points × `fatal: true/false` flag, generated 2026-05-08 from
Google Sheet EXAMPLE_VOC_TAXONOMY_SHEET_ID "VoC category" tab).

This module loads the YAML at import time and exposes:
  - VocCategory          — dynamic Enum (str values match YAML category names)
  - VOC_FAILURE_POINTS   — dict[VocCategory, frozenset[str]]
  - VOC_FATAL_FAILURES   — frozenset[tuple[str, str]]: (category, failure_point) marked fatal
  - VOC_STAGES_BY_CATEGORY — dict[VocCategory, tuple[str, ...]]
  - is_valid_pair, is_fatal, normalize_to_canonical, format_for_llm_prompt

When the sheet changes:
  1. Re-run the upstream YAML regen pipeline (whatever wrote rules/voc_taxonomy.yaml)
  2. This module picks up changes on next process restart — no code edit needed
  3. CI test suite catches drift via `_stats()` snapshot

UI sister: ui_kits/voc_workbench/voc_taxonomy.jsx (798-line repo version)
also reads from the same YAML — keep both in sync via the regen pipeline.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# YAML load — done once at import; module-level cache
# ---------------------------------------------------------------------------

# Locate the YAML relative to this file: src/shared/voc_taxonomy.py → ../../rules/voc_taxonomy.yaml
_YAML_PATH = Path(__file__).resolve().parents[2] / "rules" / "voc_taxonomy.yaml"


def _load_yaml() -> dict[str, Any]:
    if not _YAML_PATH.exists():
        raise FileNotFoundError(
            f"Canonical voc taxonomy YAML missing at {_YAML_PATH}. "
            "Run the upstream regen pipeline that produces rules/voc_taxonomy.yaml."
        )
    with _YAML_PATH.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


_RAW: dict[str, Any] = _load_yaml()
_META: dict[str, Any] = _RAW.get("_meta", {})
_CATEGORIES_RAW: list[dict[str, Any]] = _RAW.get("categories", [])

# Preserve the YAML order (for prompt formatting) — Python 3.7+ dicts retain insertion order.
_CATEGORY_NAMES: tuple[str, ...] = tuple(c["name"] for c in _CATEGORIES_RAW)


# ---------------------------------------------------------------------------
# VocCategory — dynamic Enum built from YAML
# ---------------------------------------------------------------------------


def _enum_member_name(category_name: str) -> str:
    """Convert 'Sample Collection' → 'SAMPLE_COLLECTION' for enum member ident."""
    return category_name.upper().replace(" ", "_").replace("/", "_").replace("-", "_")


# Build a str-Enum so values serialize as the canonical strings.
VocCategory = Enum(  # type: ignore[misc]
    "VocCategory",
    {_enum_member_name(name): name for name in _CATEGORY_NAMES},
    type=str,
)


def _category_values() -> tuple[str, ...]:
    return tuple(c.value for c in VocCategory)  # type: ignore[union-attr]


# Monkey-patch the dynamic enum with a values() classmethod (Enum doesn't get this for free)
VocCategory.values = classmethod(lambda cls: _category_values())  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Derived structures (failure_points, stages, fatal flag)
# ---------------------------------------------------------------------------


def _build_indices() -> (
    tuple[
        dict[VocCategory, frozenset[str]],
        dict[VocCategory, tuple[str, ...]],
        frozenset[tuple[str, str]],
    ]
):
    failure_points: dict[VocCategory, frozenset[str]] = {}
    stages: dict[VocCategory, tuple[str, ...]] = {}
    fatal_pairs: set[tuple[str, str]] = set()

    for cat_raw in _CATEGORIES_RAW:
        cat_name = cat_raw["name"]
        cat_enum = VocCategory(cat_name)  # type: ignore[call-arg]
        cat_stages = cat_raw.get("stages", [])
        stage_names: list[str] = [s["name"] for s in cat_stages]
        stages[cat_enum] = tuple(stage_names)

        # Aggregate failure_points across all stages of this category. The current
        # YAML has one stage per category, but the schema supports more — be safe.
        fps: set[str] = set()
        for stage in cat_stages:
            for fp in stage.get("failure_points", []):
                fp_name = fp["name"]
                fps.add(fp_name)
                if fp.get("fatal", False):
                    fatal_pairs.add((cat_name, fp_name))
        failure_points[cat_enum] = frozenset(fps)

    return failure_points, stages, frozenset(fatal_pairs)


VOC_FAILURE_POINTS: dict[VocCategory, frozenset[str]]
VOC_STAGES_BY_CATEGORY: dict[VocCategory, tuple[str, ...]]
VOC_FATAL_FAILURES: frozenset[tuple[str, str]]
VOC_FAILURE_POINTS, VOC_STAGES_BY_CATEGORY, VOC_FATAL_FAILURES = _build_indices()


# Backward-compat alias (the prior version of this module called this VOC_SUBCATEGORIES)
VOC_SUBCATEGORIES: dict[VocCategory, frozenset[str]] = VOC_FAILURE_POINTS


# Flat allowlist for fast membership test
ALL_FAILURE_POINTS: frozenset[str] = frozenset(fp for fps in VOC_FAILURE_POINTS.values() for fp in fps)
ALL_SUBCATEGORIES = ALL_FAILURE_POINTS  # alias


def all_subcategory_strings() -> list[str]:
    """Return deduplicated flat list of all subcategory strings from the canonical YAML.

    Used as `enum` in the violations[].voc_subcategory tool-schema field so the
    LLM is schema-constrained to valid strings (defense layer on top of the
    system-prompt taxonomy block).

    Notes:
      - Verbatim strings — no [FATAL] markers, no whitespace-stripping beyond
        what the YAML already provides.
      - Deduplication: a subcat appearing under multiple categories is listed once.
        Post-processing validates (category, subcategory) pair membership separately.
      - Order: stable alphabetical — avoids LLM positional bias and makes the
        list deterministic across Python versions.
    """
    return sorted(ALL_FAILURE_POINTS)


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def is_valid_pair(category: str | None, subcategory: str | None) -> bool:
    """True if (category, subcategory) is in the canonical YAML allowlist.

    None / empty subcategory is never valid (every category in YAML has
    failure_points). Use normalize_to_canonical() for fallthrough handling.
    """
    if not category or not subcategory:
        return False
    try:
        cat_enum = VocCategory(category)  # type: ignore[call-arg]
    except ValueError:
        return False
    return subcategory in VOC_FAILURE_POINTS.get(cat_enum, frozenset())


def is_fatal(category: str | None, failure_point: str | None) -> bool:
    """True if (category, failure_point) is marked fatal in the canonical YAML.

    Fatal failures escalate severity automatically. Used by extractor + worker
    to set capture_issue_flag without LLM reasoning.
    """
    if not category or not failure_point:
        return False
    return (category, failure_point) in VOC_FATAL_FAILURES


def normalize_to_canonical(
    category: str | None,
    subcategory: str | None,
) -> tuple[str | None, str | None]:
    """Clamp LLM output to the canonical (category, subcategory) pair.

    Returns:
      (category, subcategory) verbatim if valid pair
      (category, None) if category valid but subcategory unknown
      (None, None) if category itself is unknown — let the caller decide:
        either route to a 'classify_unknown' bucket OR fall through to
        ('Not A Complaint', 'No issues identified'). Defer the policy to
        the consumer; this module only validates.

    NEVER raises — designed for LLM-output post-processing.
    """
    if not category:
        return (None, None)

    try:
        cat_enum = VocCategory(category.strip())  # type: ignore[call-arg]
    except ValueError:
        return (None, None)

    sub = subcategory.strip() if subcategory else None
    if not sub:
        return (cat_enum.value, None)

    allowed = VOC_FAILURE_POINTS.get(cat_enum, frozenset())
    if sub in allowed:
        return (cat_enum.value, sub)

    return (cat_enum.value, None)


# ---------------------------------------------------------------------------
# LLM prompt formatter
# ---------------------------------------------------------------------------


def format_for_llm_prompt(*, mark_fatal: bool = True, max_subcats_per_cat: int | None = None) -> str:
    """Render the taxonomy as a prompt block for Sonnet/Opus consumption.

    Args:
      mark_fatal: prefix fatal failure_points with [FATAL] so LLM knows to
                  weight severity higher.
      max_subcats_per_cat: cap subcat count per category (None = no cap).
                  Useful if total prompt size becomes prohibitive — current
                  full prompt ≈ 480 lines × ~50 chars = ~25KB / ~6K tokens.

    Used by all 3 consumers via system prompt injection.
    """
    lines: list[str] = []
    lines.append("VoC Customer-Feedback Taxonomy — Categories and Failure Points " "(canonical, generated from sheet):")
    lines.append("")

    for cat in VocCategory:  # type: ignore[union-attr]
        fps = sorted(VOC_FAILURE_POINTS.get(cat, frozenset()))
        if not fps:
            continue
        if max_subcats_per_cat is not None:
            fps = fps[:max_subcats_per_cat]
        lines.append(f"## {cat.value}")
        for fp in fps:
            prefix = "[FATAL] " if (mark_fatal and (cat.value, fp) in VOC_FATAL_FAILURES) else ""
            lines.append(f"  - {prefix}{fp}")
        lines.append("")

    rules: list[str] = [
        "Rules:",
        "  * Pick exactly one (voc_category, voc_subcategory) pair from the lists above.",
        "  * voc_subcategory MUST be verbatim from the bullet items under the picked category.",
    ]
    if mark_fatal:
        rules.append("  * [FATAL] markers indicate severity-5 candidates per the CAPA framework.")
    rules.extend(
        [
            "  * Preserve verbatim strings (typos and all) — downstream consumers join on exact match.",
            "  * If the comment doesn't fit any category cleanly, OMIT both fields rather than",
            "    invent a category. Set confidence < 0.3 in that case.",
        ]
    )
    lines.append("\n".join(rules))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stats (G-guard for taxonomy drift)
# ---------------------------------------------------------------------------


def _stats() -> dict[str, Any]:
    return {
        "yaml_path": str(_YAML_PATH),
        "yaml_last_modified": _META.get("last_modified"),
        "yaml_ingested": _META.get("ingested"),
        "category_count": len(VocCategory),  # type: ignore[arg-type]
        "failure_point_count": sum(len(v) for v in VOC_FAILURE_POINTS.values()),
        "failure_point_unique_count": len(ALL_FAILURE_POINTS),
        "fatal_count": len(VOC_FATAL_FAILURES),
    }
