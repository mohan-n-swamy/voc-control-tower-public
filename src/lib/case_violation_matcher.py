"""
src/lib/case_violation_matcher.py

Multi-violation CoC matcher for Stage-4 penalty computation.

The matcher translates an LLM extraction payload (matched_coc_ids or
mentioned_violations) into a list of ViolationMatch objects, each
carrying the denormalised penalty (₹ + points) from the CoC YAML.
The case-level penalty is the SUM across all matches.

Design: YAML-canonical, in-memory cache.
  - `load_coc_rules(rules_dir)` reads coc_rules.specialist.yaml once.
  - `lookup_violation(coc_id)` fetches from the in-process dict.
  - No Postgres table for the violation catalog (YAML-only decision,
    2026-05-12). Migration 026 stores denormalised snapshots at match
    time so queries never need to re-read the YAML.

Usage pattern (in issue-capa handler):
    from src.lib.case_violation_matcher import (
        match_violations,
        compute_case_penalty,
        lookup_violation,
        load_coc_rules,
    )

    # Load once at service startup via load_coc_rules():
    load_coc_rules(rules_dir)

    matches = match_violations(extraction_payload)
    penalty = compute_case_penalty(matches)
    # penalty = {total_rs, total_points, breakdown, highest_action}

G-8 guard test (test_case_violation_matcher.py):
  Hand-computed SUM for 3 known violations pinned in tests to detect YAML drift.

LLM cost lint: no Anthropic API calls in this module — not applicable.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml  # PyYAML

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level catalog (loaded once at startup via load_coc_rules)
# ---------------------------------------------------------------------------

# Flat dict: coc_violation_id → ViolationSpec
_VIOLATION_CATALOG: dict[str, "ViolationSpec"] = {}
_CATALOG_LOADED = False

# Default rules dir — can be overridden via VOC_CT_RULES_DIR or load_coc_rules()
_DEFAULT_RULES_DIR = "/etc/voc-ct"

# Action severity ordering for "highest action" computation
_ACTION_SEVERITY: dict[str, int] = {
    "Termination": 4,
    "PIP": 3,
    "BIP": 2,
    "Coaching": 1,
    "Warning": 1,
    "None": 0,
}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ViolationSpec:
    """Canonical spec for one CoC violation (loaded from YAML)."""

    coc_violation_id: str
    label: str
    domain: str  # grooming | collection_sop | behavioural | inventory_missing
    type_of_issue: str  # Integrity | Attitude | Fatal | Non-Fatal
    penalty_rs: Optional[int]  # None for Integrity-tier
    penalty_points: Optional[int]
    iap_action: Optional[str]
    raw: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


@dataclass
class ViolationMatch:
    """One matched CoC violation for a case."""

    coc_violation_id: str
    type_of_issue: str
    penalty_rs: Optional[int]
    penalty_points: Optional[int]
    confidence: Optional[float]  # 0.0-1.0; None for investigator-added
    evidence_quote: Optional[str]
    match_source: str = "llm_auto"  # 'llm_auto' | 'investigator_added'
    iap_action: Optional[str] = None
    label: Optional[str] = None
    domain: Optional[str] = None


@dataclass
class CasePenalty:
    """Aggregated penalty for a case (SUM across all matches)."""

    total_rs: int  # SUM(penalty_rs) — 0 for Integrity-only cases
    total_points: int  # SUM(penalty_points) — 0 for Integrity-only cases
    has_integrity: bool  # True if any Integrity-tier match
    highest_action: Optional[str]  # BIP | PIP | Termination | None
    breakdown: list[dict[str, Any]]  # per-violation summary for UI display


# ---------------------------------------------------------------------------
# YAML loader
# ---------------------------------------------------------------------------


def load_coc_rules(rules_dir: str | None = None) -> int:
    """Load coc_rules.specialist.yaml into the module-level catalog.

    Idempotent — safe to call multiple times (re-loads catalog each time,
    useful for hot-reload scenarios). Returns number of violations loaded.

    Args:
        rules_dir: Directory containing coc_rules.specialist.yaml.
            Falls back to VOC_CT_RULES_DIR env var, then /etc/voc-ct.

    Raises:
        FileNotFoundError: If the YAML file does not exist in rules_dir.
        yaml.YAMLError: If the file is not valid YAML.
    """
    global _VIOLATION_CATALOG, _CATALOG_LOADED

    rdir = Path(rules_dir or os.environ.get("VOC_CT_RULES_DIR", _DEFAULT_RULES_DIR))
    yaml_path = rdir / "coc_rules.specialist.yaml"

    if not yaml_path.exists():
        raise FileNotFoundError(
            f"coc_rules.specialist.yaml not found at {yaml_path}. " "Set VOC_CT_RULES_DIR or pass rules_dir explicitly."
        )

    with yaml_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    violations_block: dict[str, list[dict[str, Any]]] = raw.get("violations", {})
    new_catalog: dict[str, ViolationSpec] = {}

    for domain, items in violations_block.items():
        if not isinstance(items, list):
            log.warning("load_coc_rules: domain %r is not a list — skipping", domain)
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            vid = item.get("id")
            if not vid:
                log.warning("load_coc_rules: item missing id in domain %r — skipping", domain)
                continue
            new_catalog[vid] = ViolationSpec(
                coc_violation_id=vid,
                label=item.get("label", vid),
                domain=domain,
                type_of_issue=item.get("type_of_issue", "Non-Fatal"),
                penalty_rs=item.get("penalty_rs"),  # None for Integrity
                penalty_points=item.get("penalty_points"),
                iap_action=item.get("iap_action"),
                raw=dict(item),
            )

    _VIOLATION_CATALOG = new_catalog
    _CATALOG_LOADED = True
    count = len(new_catalog)
    log.info("load_coc_rules: loaded %d violations from %s", count, yaml_path)
    return count


def _ensure_catalog_loaded() -> None:
    """Load the catalog from the default rules dir if not already loaded.

    Used as a lazy-init guard so callers don't need to explicitly call
    load_coc_rules() in unit tests that don't care about the catalog.
    Raises FileNotFoundError if the YAML is missing.
    """
    if not _CATALOG_LOADED:
        load_coc_rules()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def lookup_violation(coc_id: str) -> Optional[ViolationSpec]:
    """Look up a violation by its YAML id.

    Returns None (does NOT raise) for unknown ids — callers handle gracefully.
    Lazy-loads the catalog from default rules dir if not already loaded.

    Args:
        coc_id: Kebab-case id from coc_rules.specialist.yaml (e.g. 'grooming_trouser_missing').

    Returns:
        ViolationSpec if found, None otherwise.
    """
    if not _CATALOG_LOADED:
        try:
            load_coc_rules()
        except FileNotFoundError:
            log.warning("lookup_violation: catalog not loaded and rules file not found")
            return None
    return _VIOLATION_CATALOG.get(coc_id)


def match_violations(
    extraction_payload: dict[str, Any],
    *,
    min_confidence: float = 0.0,
) -> list[ViolationMatch]:
    """Translate an LLM extraction payload into a list of ViolationMatch objects.

    Reads `matched_coc_ids` from the payload (new Stage-0 field on the
    nps_comment extractor). Unknown ids are skipped with a warning — they
    don't break the match.

    For pilot α where the LLM emits `mentioned_violations` (the older
    CAPA-axis flags) instead of specific coc ids, the caller should resolve
    those to coc ids before calling this function (or pass matched_coc_ids=[]).

    Args:
        extraction_payload: Dict with at least 'matched_coc_ids' (list of str).
            May also include 'confidence' (float) and per-violation evidence_quote.
        min_confidence: Violations with confidence < min_confidence are skipped.
            Default 0.0 — accept all (confidence guard done at LLM level).

    Returns:
        List of ViolationMatch, one per successfully matched violation id.
        Empty list if payload has no matched_coc_ids or none are known.
    """
    if not _CATALOG_LOADED:
        try:
            load_coc_rules()
        except FileNotFoundError:
            log.warning("match_violations: catalog not loaded — returning empty matches")
            return []

    raw_ids: list[Any] = extraction_payload.get("matched_coc_ids") or []
    overall_confidence: Optional[float] = extraction_payload.get("confidence")

    matches: list[ViolationMatch] = []
    for coc_id in raw_ids:
        if not isinstance(coc_id, str) or not coc_id.strip():
            log.warning("match_violations: skipping non-string coc_id %r", coc_id)
            continue

        spec = _VIOLATION_CATALOG.get(coc_id.strip())
        if spec is None:
            log.warning(
                "match_violations: unknown coc_violation_id %r — skipped (not in catalog)",
                coc_id,
            )
            continue

        confidence = overall_confidence
        evidence_quote: Optional[str] = None

        if confidence is not None and confidence < min_confidence:
            log.debug("match_violations: %r confidence %.2f < %.2f — skipped", coc_id, confidence, min_confidence)
            continue

        matches.append(
            ViolationMatch(
                coc_violation_id=spec.coc_violation_id,
                type_of_issue=spec.type_of_issue,
                penalty_rs=spec.penalty_rs,
                penalty_points=spec.penalty_points,
                confidence=confidence,
                evidence_quote=evidence_quote,
                match_source="llm_auto",
                iap_action=spec.iap_action,
                label=spec.label,
                domain=spec.domain,
            )
        )

    return matches


def compute_case_penalty(matches: list[ViolationMatch]) -> CasePenalty:
    """Compute the case-level penalty from a list of ViolationMatch objects.

    SUM rule:
        total_rs     = SUM(match.penalty_rs for match if penalty_rs is not None)
        total_points = SUM(match.penalty_points for match if penalty_points is not None)

    Integrity-tier violations contribute 0 ₹ / 0 points (they carry null
    penalty_rs/penalty_points) but set has_integrity=True and push
    highest_action to "Termination".

    Returns a CasePenalty with SUM amounts, highest_action flag, and
    a breakdown list for the Section 14 UI display.

    Args:
        matches: List of ViolationMatch (may be empty).

    Returns:
        CasePenalty. If matches is empty, total_rs=0, total_points=0, no action.
    """
    total_rs = 0
    total_points = 0
    has_integrity = False
    highest_action: Optional[str] = None
    highest_action_sev = -1
    breakdown: list[dict[str, Any]] = []

    for m in matches:
        rs = m.penalty_rs or 0
        pts = m.penalty_points or 0
        total_rs += rs
        total_points += pts

        if m.type_of_issue == "Integrity":
            has_integrity = True

        # Track highest-severity action across all matches
        action = m.iap_action or _default_action(m.type_of_issue)
        action_sev = _ACTION_SEVERITY.get(action or "None", 0)
        if action_sev > highest_action_sev:
            highest_action = action
            highest_action_sev = action_sev

        breakdown.append(
            {
                "coc_violation_id": m.coc_violation_id,
                "label": m.label,
                "domain": m.domain,
                "type_of_issue": m.type_of_issue,
                "penalty_rs": m.penalty_rs,
                "penalty_points": m.penalty_points,
                "confidence": m.confidence,
                "evidence_quote": m.evidence_quote,
                "match_source": m.match_source,
                "iap_action": action,
            }
        )

    # Integrity always trumps everything else for action
    if has_integrity:
        highest_action = "Termination"

    return CasePenalty(
        total_rs=total_rs,
        total_points=total_points,
        has_integrity=has_integrity,
        highest_action=highest_action,
        breakdown=breakdown,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _default_action(type_of_issue: str) -> Optional[str]:
    """Return the default IAP action for a violation tier (from YAML §type_of_issue)."""
    defaults = {
        "Integrity": "Termination",
        "Attitude": "BIP",
        "Fatal": None,
        "Non-Fatal": None,
    }
    return defaults.get(type_of_issue)


def list_all_violations() -> list[ViolationSpec]:
    """Return all loaded ViolationSpec objects sorted by domain then id.

    Used by the Section 14 '+Add violation' dropdown to render the full 95-item list.
    """
    if not _CATALOG_LOADED:
        try:
            load_coc_rules()
        except FileNotFoundError:
            return []
    return sorted(
        _VIOLATION_CATALOG.values(),
        key=lambda v: (v.domain, v.coc_violation_id),
    )
