"""
src/lib/name_resolver.py

Name resolver library — exact + variant + fuzzy name → specialist_id.

Per LLD §13 (lines 1713-1771).

Resolution cascade (per §13.2):
  1. Exact match on name_canonical
  2. Variant match on name_variants[] array
  3. RapidFuzz token_set_ratio fuzzy match
  4. Unresolved — write to specialist.name_resolver_unresolved (Phase 0: TODO stub)

Phase 0 implementation:
  - Exact + variant + RapidFuzz: IMPLEMENTED
  - DB connection (psycopg): lazy; if DATABASE_URL absent, falls back to in-memory list
  - Write to name_resolver_unresolved: # TODO Phase 1 stub (per task instructions)
"""

import os
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

try:
    from rapidfuzz import fuzz
    from rapidfuzz import process as rf_process

    _RAPIDFUZZ_AVAILABLE = True
except ImportError:
    _RAPIDFUZZ_AVAILABLE = False


# ---------------------------------------------------------------------------
# Data models (per LLD §13.2)
# ---------------------------------------------------------------------------


class NameResolution(BaseModel):
    """Result of a single name resolution attempt. Per LLD §13.2."""

    raw_name: str
    specialist_id: int | None
    name_canonical: str | None
    confidence: float
    method: Literal["exact", "variant", "fuzzy", "unresolved"]


@dataclass
class ResolveItem:
    """Input item for batch resolution. Per LLD §13.2."""

    raw_name: str
    hub_hint: str | None = None
    source: str = "unknown"


# ---------------------------------------------------------------------------
# Internal row shape (mirrors specialist.master relevant columns)
# ---------------------------------------------------------------------------


@dataclass
class _SpecialistRow:
    """Minimal FieldSpecialist master row for name resolution."""

    specialist_id: int
    name_canonical: str
    name_variants: list[str]  # array of known alternate spellings
    hub_name: str | None = None


# ---------------------------------------------------------------------------
# NameResolver class
# ---------------------------------------------------------------------------


class NameResolver:
    """Resolve raw names to specialist_id via exact → variant → fuzzy cascade.

    Per LLD §13.2. Unit-test friendly: pass in_memory_rows to bypass DB.
    Production: leave in_memory_rows=None and set DATABASE_URL env var.

    Args:
        in_memory_rows: Pre-loaded list of _SpecialistRow objects (for tests / no-DB).
            If None, resolver will try psycopg connection via DATABASE_URL.
        database_url: Override DATABASE_URL env var. Used only if in_memory_rows is None.
    """

    def __init__(
        self,
        in_memory_rows: list[_SpecialistRow] | None = None,
        database_url: str | None = None,
    ) -> None:
        self._in_memory_rows: list[_SpecialistRow] | None = in_memory_rows
        self._database_url: str | None = database_url or os.environ.get("DATABASE_URL")
        self._conn = None  # lazy psycopg connection

    # ------------------------------------------------------------------
    # Public API (per LLD §13.2)
    # ------------------------------------------------------------------

    def resolve(
        self,
        raw_name: str,
        hub_hint: str | None = None,
        source: str = "unknown",
        confidence_min: float = 0.85,
    ) -> NameResolution:
        """Resolve a raw name string to an specialist_id.

        Cascade per LLD §13.2:
          1. Exact match on name_canonical (case-insensitive, stripped)
          2. Variant match on name_variants[] array (case-insensitive)
          3. RapidFuzz token_set_ratio ≥ confidence_min
          4. Unresolved — row written to name_resolver_unresolved (TODO Phase 1)

        V-gates per LLD §13.3:
          V-13.1: exact match returns method='exact', confidence=1.0
          V-13.2: variant match returns method='variant', confidence=1.0
          V-13.3: fuzzy match with punctuation noise → confidence ≥ 0.9
          V-13.4: unresolved → method='unresolved', row written with occurrences=1
          V-13.5: same name 3x same source → 1 row with occurrences=3

        Args:
            raw_name: Raw name string from source system.
            hub_hint: Hub name to narrow fuzzy search (optional; used when rows have hub_name).
            source: Caller identifier for unresolved tracking.
            confidence_min: Minimum confidence threshold for fuzzy acceptance (default 0.85).

        Returns:
            NameResolution with method, confidence, and specialist_id (or None if unresolved).
        """
        normalized = _normalize(raw_name)
        rows = self._load_rows()

        # --- Stage 1: Exact match ---
        for row in rows:
            if _normalize(row.name_canonical) == normalized:
                return NameResolution(
                    raw_name=raw_name,
                    specialist_id=row.specialist_id,
                    name_canonical=row.name_canonical,
                    confidence=1.0,
                    method="exact",
                )

        # --- Stage 2: Variant array match ---
        for row in rows:
            for variant in row.name_variants:
                if _normalize(variant) == normalized:
                    return NameResolution(
                        raw_name=raw_name,
                        specialist_id=row.specialist_id,
                        name_canonical=row.name_canonical,
                        confidence=1.0,
                        method="variant",
                    )

        # --- Stage 3: RapidFuzz token_set_ratio ---
        if _RAPIDFUZZ_AVAILABLE and rows:
            # Narrow by hub_hint if provided
            candidate_rows = rows
            if hub_hint:
                hub_filtered = [r for r in rows if r.hub_name and r.hub_name.lower() == hub_hint.lower()]
                if hub_filtered:
                    candidate_rows = hub_filtered

            # Build choices: canonical names (and variants) keyed by specialist_id
            choices: dict[str, _SpecialistRow] = {}
            for row in candidate_rows:
                choices[row.name_canonical] = row
                for variant in row.name_variants:
                    if variant not in choices:
                        choices[variant] = row

            if choices:
                result = rf_process.extractOne(
                    raw_name,
                    list(choices.keys()),
                    scorer=fuzz.token_set_ratio,
                    score_cutoff=confidence_min * 100,
                )
                if result is not None:
                    matched_key, score, _ = result
                    matched_row = choices[matched_key]
                    confidence = round(score / 100.0, 4)
                    return NameResolution(
                        raw_name=raw_name,
                        specialist_id=matched_row.specialist_id,
                        name_canonical=matched_row.name_canonical,
                        confidence=confidence,
                        method="fuzzy",
                    )

        # --- Stage 4: Unresolved ---
        # Write to specialist.name_resolver_unresolved for auditing + future pattern analysis.
        # Idempotent: same name+source twice = increment occurrences, touch last_seen.
        try:
            if self._database_url:
                if self._conn is None or self._conn.closed:
                    try:
                        import psycopg  # type: ignore

                        self._conn = psycopg.connect(self._database_url)
                    except Exception:
                        pass

                if self._conn and not self._conn.closed:
                    try:
                        with self._conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO specialist.name_resolver_unresolved
                                    (raw_name, source, occurrences, last_seen)
                                VALUES (%s, %s, 1, NOW())
                                ON CONFLICT (raw_name, source) DO UPDATE SET
                                    occurrences = specialist.name_resolver_unresolved.occurrences + 1,
                                    last_seen = NOW()
                                """,
                                (raw_name, source),
                            )
                        self._conn.commit()
                    except Exception:
                        pass
        except Exception:
            pass

        return NameResolution(
            raw_name=raw_name,
            specialist_id=None,
            name_canonical=None,
            confidence=0.0,
            method="unresolved",
        )

    def resolve_batch(
        self,
        items: list[ResolveItem],
        confidence_min: float = 0.85,
    ) -> list[NameResolution]:
        """Resolve a batch of items. Per LLD §13.2.

        Sequential in Phase 0. Phase 1 may add async/parallel for large batches.

        Args:
            items: List of ResolveItem (raw_name, hub_hint, source).
            confidence_min: Minimum fuzzy confidence threshold.

        Returns:
            List of NameResolution in same order as input items.
        """
        return [
            self.resolve(
                raw_name=item.raw_name,
                hub_hint=item.hub_hint,
                source=item.source,
                confidence_min=confidence_min,
            )
            for item in items
        ]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_rows(self) -> list[_SpecialistRow]:
        """Return in-memory rows if available, else load from DB. Per §13 lazy-connect rule."""
        if self._in_memory_rows is not None:
            return self._in_memory_rows

        # DB path — lazy connect
        if self._database_url is None:
            return []

        try:
            import psycopg  # type: ignore

            if self._conn is None or self._conn.closed:
                self._conn = psycopg.connect(self._database_url)
            with self._conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT specialist_id, name_canonical, name_variants, hub_name
                    FROM specialist.master
                    WHERE status = 'active'
                    ORDER BY specialist_id
                    """
                )
                rows = []
                for row in cur.fetchall():
                    rows.append(
                        _SpecialistRow(
                            specialist_id=row[0],
                            name_canonical=row[1],
                            name_variants=row[2] if row[2] else [],
                            hub_name=row[3],
                        )
                    )
                return rows
        except Exception:
            # Fall through — DB unavailable; return empty (caller gets 'unresolved')
            return []


# ---------------------------------------------------------------------------
# Module-level convenience functions (per LLD §13.2 API shape)
# ---------------------------------------------------------------------------


def resolve(
    raw_name: str,
    hub_hint: str | None = None,
    source: str = "unknown",
    confidence_min: float = 0.85,
) -> NameResolution:
    """Module-level resolve — uses a default NameResolver backed by DATABASE_URL.

    Per LLD §13.2. For production use. Unit tests should instantiate NameResolver
    directly with in_memory_rows for DB isolation.
    """
    return _default_resolver().resolve(
        raw_name=raw_name,
        hub_hint=hub_hint,
        source=source,
        confidence_min=confidence_min,
    )


def resolve_batch(
    items: list[ResolveItem],
    confidence_min: float = 0.85,
) -> list[NameResolution]:
    """Module-level batch resolve. Per LLD §13.2."""
    return _default_resolver().resolve_batch(items=items, confidence_min=confidence_min)


_resolver_instance: NameResolver | None = None


def _default_resolver() -> NameResolver:
    """Singleton resolver backed by DATABASE_URL env var."""
    global _resolver_instance
    if _resolver_instance is None:
        _resolver_instance = NameResolver()
    return _resolver_instance


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _normalize(name: str) -> str:
    """Normalize a name for comparison: lowercase, strip, collapse whitespace, strip punctuation."""
    # Strip leading/trailing whitespace and punctuation
    s = name.strip().lower()
    # Remove trailing/leading punctuation
    s = re.sub(r"^[^\w]+|[^\w]+$", "", s)
    # Collapse internal whitespace
    s = re.sub(r"\s+", " ", s)
    return s
