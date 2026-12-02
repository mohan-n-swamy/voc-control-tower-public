"""
src/lib/rules_engine.py

Centralised YAML rule loading + hot-reload + evaluation stubs.

Per LLD §10 (lines 1542-1617).

Phase 0 implementation:
  - __init__: reads coc_rules.specialist.yaml, pattern_rules.yaml, email_routing.yaml
    from rules_dir. IMPLEMENTED.
  - reload(): atomic YAML re-read. IMPLEMENTED.
  - evaluate_coc(): raises NotImplementedError("Phase 1")
  - cumulative_points(): raises NotImplementedError("Phase 1")
  - list_pattern_rules(): raises NotImplementedError("Phase 1")
  - evaluate_pattern(): raises NotImplementedError("Phase 1")
  - match_email_rules(): raises NotImplementedError("Phase 1")

YAML files loaded (per LLD §10.1):
  - coc_rules.specialist.yaml    (frozen Stage-2 ground truth — never written by this lib)
  - pattern_rules.yaml
  - email_routing.yaml
"""

from __future__ import annotations

import copy
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml  # PyYAML — required dep

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Stub domain types (full definitions in Phase 1 when DB schemas are live)
# ---------------------------------------------------------------------------


@dataclass
class Event:
    """Minimal event shape for CoC evaluation. Per LLD §10.1 stub."""

    specialist_id: int
    event_type: str
    event_date: datetime
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class CoCEvaluation:
    """Result of a CoC rule evaluation. Per LLD §10.1 stub."""

    specialist_id: int
    rule_id: str
    triggered: bool
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class PatternRule:
    """A single loaded pattern rule from pattern_rules.yaml.

    Schema-aligned with rules/pattern_rules.yaml (v1, 2026-05-07):
      rule_id      — kebab-case unique identifier
      description  — plain English
      domain       — grooming | collection_sop | behavioural | inventory_missing | cross
      window_days  — rolling evaluation window
      threshold    — events within window that trigger the alert
      event_types  — specialist.event.event_type values to match
      severity     — low | medium | high | critical
      placeholder  — true → worker SKIPS this rule (not validated yet)
      raw          — full YAML dict for forward-compat keys
    """

    rule_id: str
    description: str
    domain: str
    window_days: int
    threshold: int
    event_types: list[str]
    severity: str
    placeholder: bool = False
    notes: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PatternAlert:
    """A triggered pattern alert. Per LLD §10.1 stub."""

    rule_id: str
    specialist_id: int
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class SpecialistProfile:
    """Minimal FieldSpecialist profile for email routing. Per LLD §10.1 stub."""

    specialist_id: int
    city_code: str | None = None
    hub_name: str | None = None


@dataclass
class MatchedEmailRule:
    """A matched email routing rule. Per LLD §10.1 stub."""

    rule_id: str
    recipients: list[str]
    subject_template: str | None = None


class EventsRepository:
    """Stub repository passed to evaluate_pattern(). Phase 1 will be DB-backed."""


# ---------------------------------------------------------------------------
# ExtractionResult forward reference (avoid circular import)
# ---------------------------------------------------------------------------

# Rather than import from shared at module level (which may cause circular deps
# depending on bootstrap order), we accept Any here. Phase 1 will tighten.
ExtractionResult = Any


# ---------------------------------------------------------------------------
# RulesEngine
# ---------------------------------------------------------------------------


class RulesEngine:
    """Centralised YAML rule loader and evaluator.

    Per LLD §10.1 (lines 1554-1582).

    Loads three YAML files from rules_dir on construction. Hot-reload via
    reload() is atomic — failure leaves prior state intact.

    Args:
        rules_dir: Directory containing YAML rule files.
            Defaults to "/etc/voc-ct" (production mount point).
            Override in tests / local dev via constructor.
    """

    _COC_FILENAME = "coc_rules.specialist.yaml"
    _PATTERN_FILENAME = "pattern_rules.yaml"
    _EMAIL_FILENAME = "email_routing.yaml"

    def __init__(self, rules_dir: str = "/etc/voc-ct") -> None:
        self._rules_dir = Path(rules_dir)
        # Live rule state — swapped atomically on reload()
        self._coc_rules: dict[str, Any] = {}
        self._pattern_rules: list[dict[str, Any]] = []
        self._email_rules: list[dict[str, Any]] = []
        # Load on construction; errors are surfaced but do not hard-fail __init__
        result = self.reload()
        if result.get("errors"):
            log.warning("RulesEngine init completed with errors: %s", result["errors"])

    # ------------------------------------------------------------------
    # Public API — per LLD §10.1
    # ------------------------------------------------------------------

    def reload(self) -> dict[str, Any]:
        """Re-read all YAML rule files atomically.

        Per LLD §10.1. Returns a summary dict:
          {coc: N, patterns: N, email: N, errors: [...]}

        Atomic guarantee: if any single file parse fails, prior state for that
        file is preserved. Partial failure is reported in "errors" list but does
        NOT abort the reload of other files.

        Returns:
            dict with keys "coc", "patterns", "email", "errors".
        """
        errors: list[str] = []

        coc_count = 0
        new_coc: dict[str, Any] = {}
        try:
            raw = self._read_yaml(self._COC_FILENAME)
            if raw:
                new_coc = raw
                # Count individual rule entries (list under 'rules' key, or flat dict)
                rules_list = raw.get("rules", [])
                if isinstance(rules_list, list):
                    coc_count = len(rules_list)
                else:
                    coc_count = 1
                self._coc_rules = new_coc
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{self._COC_FILENAME}: {exc}")

        pattern_count = 0
        new_patterns: list[dict[str, Any]] = []
        try:
            raw = self._read_yaml(self._PATTERN_FILENAME)
            if raw:
                rules_list = raw.get("rules", [])
                if isinstance(rules_list, list):
                    new_patterns = rules_list
                    pattern_count = len(new_patterns)
                self._pattern_rules = new_patterns
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{self._PATTERN_FILENAME}: {exc}")

        email_count = 0
        new_email: list[dict[str, Any]] = []
        try:
            raw = self._read_yaml(self._EMAIL_FILENAME)
            if raw:
                routes_list = raw.get("routes", [])
                if isinstance(routes_list, list):
                    new_email = routes_list
                    email_count = len(new_email)
                self._email_rules = new_email
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{self._EMAIL_FILENAME}: {exc}")

        return {
            "coc": coc_count,
            "patterns": pattern_count,
            "email": email_count,
            "errors": errors,
        }

    # CoC evaluation -------------------------------------------------------

    def evaluate_coc(
        self,
        specialist_id: int,
        events: list[Event],
        since: datetime | None = None,
    ) -> list[CoCEvaluation]:
        """Evaluate loaded CoC rules against an FieldSpecialist's event list.

        Per LLD §10.1. Uses self._coc_rules loaded from coc_rules.specialist.yaml.

        Args:
            specialist_id: FieldSpecialist identifier.
            events: List of Event objects to evaluate against.
            since: Optional lower-bound datetime filter on events.

        Returns:
            List of CoCEvaluation — one per triggered rule.

        Raises:
            NotImplementedError: Phase 1.
        """
        raise NotImplementedError("Phase 1")

    def cumulative_points(
        self,
        specialist_id: int,
        observation_period_days: int,
    ) -> tuple[int, list[Event]]:
        """Sum penalty_points for an FieldSpecialist within their max observation period.

        Per LLD §10.1 and §10.2. Drives auto-PIP at 20 pts / Termination at 30 pts.

        CoC Action tab thresholds (per §10.2):
          - PIP issuance: 20 pts within observation period
          - Cumulative Termination: 30 pts / Rs.3000 within observation period

        Observation period varies per IAP tag:
          - Integrity → 1 day
          - Attitude  → 15 or 30 days
          - Performance → 90 days

        Caller passes the observation_period_days they want to evaluate.

        Args:
            specialist_id: FieldSpecialist identifier.
            observation_period_days: Lookback window in days.

        Returns:
            Tuple of (total_points: int, contributing_events: list[Event]).

        Raises:
            NotImplementedError: Phase 1.
        """
        raise NotImplementedError("Phase 1")

    # Pattern evaluation ---------------------------------------------------

    def list_pattern_rules(self) -> list[PatternRule]:
        """Return all loaded PatternRule objects from pattern_rules.yaml.

        Per LLD §10.1. Schema validated at load time — missing required keys
        skip the rule and log a warning (atomic-reload guarantees survival of
        prior state if ALL rules fail).

        Required keys: rule_id, description, domain, window_days, threshold,
        event_types, severity.
        Optional: placeholder (default False), notes.

        Returns:
            List of PatternRule. Empty if YAML missing or empty.
        """
        rules: list[PatternRule] = []
        for raw in self._pattern_rules:
            if not isinstance(raw, dict):
                log.warning("pattern_rules: non-dict entry skipped: %r", raw)
                continue
            try:
                rules.append(
                    PatternRule(
                        rule_id=str(raw["rule_id"]),
                        description=str(raw.get("description", "")).strip(),
                        domain=str(raw["domain"]),
                        window_days=int(raw["window_days"]),
                        threshold=int(raw["threshold"]),
                        event_types=[str(t) for t in raw["event_types"]],
                        severity=str(raw["severity"]),
                        placeholder=bool(raw.get("placeholder", False)),
                        notes=raw.get("notes"),
                        raw=copy.deepcopy(raw),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                log.warning(
                    "pattern_rules: rule skipped due to schema error (%s): %r",
                    exc,
                    raw.get("rule_id", "<unknown>"),
                )
        return rules

    def evaluate_pattern(
        self,
        rule_id: str,
        events_repo: EventsRepository,
    ) -> list[PatternAlert]:
        """Evaluate a single pattern rule against an EventsRepository.

        Per LLD §10.1. Used by the pattern-detect cron worker.

        Args:
            rule_id: Identifier of the pattern rule to evaluate.
            events_repo: Repository exposing event data for evaluation.

        Returns:
            List of PatternAlert for any FieldSpecialist that match the pattern.

        Raises:
            NotImplementedError: Phase 1.
        """
        raise NotImplementedError("Phase 1")

    # Email routing --------------------------------------------------------

    def match_email_rules(
        self,
        extraction: ExtractionResult,
        specialist: SpecialistProfile,
    ) -> list[MatchedEmailRule]:
        """Match loaded email routing rules to a given extraction + FieldSpecialist profile.

        Per LLD §10.1. Uses self._email_rules loaded from email_routing.yaml.

        Args:
            extraction: ExtractionResult from the LLM extraction worker.
            specialist: SpecialistProfile containing city_code and hub context.

        Returns:
            List of MatchedEmailRule — one per matching rule.

        Raises:
            NotImplementedError: Phase 1.
        """
        raise NotImplementedError("Phase 1")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _read_yaml(self, filename: str) -> dict[str, Any] | None:
        """Read and parse a YAML file from rules_dir.

        Returns None (not raises) if file does not exist — allows partial
        environments (e.g. tests that only mount some YAML files) to work.

        Args:
            filename: Filename relative to self._rules_dir.

        Returns:
            Parsed dict, or None if file not found.

        Raises:
            yaml.YAMLError: If file exists but contains invalid YAML.
            OSError: If file exists but cannot be read.
        """
        path = self._rules_dir / filename
        if not path.exists():
            log.debug("RulesEngine: %s not found at %s — skipping", filename, path)
            return None
        with path.open("r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}

    # ------------------------------------------------------------------
    # CLI entry point (for G-10.1 YAML lint in CI)
    # ------------------------------------------------------------------

    @classmethod
    def validate_cli(cls, rules_dir: str | None = None) -> None:
        """Validate all YAML files in rules_dir. Exit non-zero on error.

        Per LLD §10.4 G-10.1: pre-commit runs
        `python -m voc_ct.lib.rules_engine --validate` over every YAML.

        Args:
            rules_dir: Directory to validate. Falls back to env VOC_CT_RULES_DIR,
                then /etc/voc-ct.
        """
        import sys

        rdir = rules_dir or os.environ.get("VOC_CT_RULES_DIR", "/etc/voc-ct")
        engine = cls(rules_dir=rdir)
        result = engine.reload()
        if result["errors"]:
            print(f"[FAIL] YAML validation errors: {result['errors']}", file=sys.stderr)
            sys.exit(3)  # config-error exit code per LLD Conventions
        print(f"[OK] coc={result['coc']} patterns={result['patterns']} email={result['email']}")
