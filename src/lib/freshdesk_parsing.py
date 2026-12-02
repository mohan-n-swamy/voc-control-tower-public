"""
src/lib/freshdesk_parsing.py
============================

Shared Freshdesk payload parsing helpers — used by:
  - freshdesk-webhook service (:8001)
  - freshdesk_voc_ingestor worker (M6, in flight)
  - voc_complaints_aggregator `_map_freshdesk_row` (M16 Phase 1b wire-up)

Track 2 (tactical). Pure functions; no DB, no network.

Why a shared module:
    Freshdesk's `cf_request_id` custom-field is widely absent on customer-
    support tickets — request_id is often filled in MANUALLY downstream by
    a VOC associate via the workbench's `Link Request ID` CTA (M16 Phase 1b
    POST /v1/voc/case/{id}/link-request-id).

    Three independent code paths need to recognise "absent" identically.
    Drifting between them = silent data corruption (one path strips, another
    enrols "NA" as a real request_id, etc).

Contract (locked 2026-05-15 by Mohan):
    `_normalize_request_id(raw) -> Optional[str]` treats ALL of the following
    as absent → returns None:
      - Python None
      - empty string ""
      - whitespace-only "   "
      - literal "NA" / "N/A" / "Na" / "na" (case-insensitive)
      - literal "None" / "none" / "null" (case-insensitive)
      - literal "-" (single dash placeholder)
      - literal "TBD" / "tbd" (case-insensitive)
"""

from __future__ import annotations

import re
from typing import Optional

# Sentinels that VOC associates / FD integrations use to mean "no request_id".
# All matched case-insensitively after .strip().
_REQUEST_ID_ABSENCE_SENTINELS: frozenset[str] = frozenset(
    {
        "na",
        "n/a",
        "none",
        "null",
        "-",
        "tbd",
    }
)


def normalize_request_id(raw: object) -> Optional[str]:
    """
    Normalize a raw `cf_request_id` value (from FD JSON payload, sheet cell,
    or workbench form input) into either a non-empty trimmed string or None.

    Returns:
        - None if `raw` is None / empty / whitespace-only / a known absence
          sentinel (NA, N/A, None, null, -, TBD; all case-insensitive)
        - the trimmed string value otherwise

    Examples:
        >>> normalize_request_id(None)
        >>> normalize_request_id("")
        >>> normalize_request_id("   ")
        >>> normalize_request_id("NA")
        >>> normalize_request_id("N/A")
        >>> normalize_request_id("na")
        >>> normalize_request_id("None")
        >>> normalize_request_id("null")
        >>> normalize_request_id("-")
        >>> normalize_request_id("TBD")
        >>> normalize_request_id("BLR1007556")
        'BLR1007556'
        >>> normalize_request_id("  MUM1234567  ")
        'MUM1234567'

    Note:
        Returns the raw string AS-IS once trimmed — does NOT strip the city
        prefix. Per `feedback_request_id_city_prefix_is_segment_key` (2026-05-14
        M16 probe), the city prefix is part of the segment key, not decoration.
        Cross-city numeric collisions (37 real cases in prod) make prefix-strip
        a corruption bug.
    """
    if raw is None:
        return None

    s = str(raw).strip()
    if not s:
        return None

    if s.lower() in _REQUEST_ID_ABSENCE_SENTINELS:
        return None

    return s


# City-prefixed request_id shape used in synthetic fixtures (BLR1007556, MUM1234567, ...).
# Prefix is PART OF THE KEY — never stripped (feedback_request_id_city_prefix_is_segment_key:
# 37 real cross-city numeric collisions). Pattern: 2-4 uppercase letters + 6-8 digits.
_REQUEST_ID_TEXT_RE = re.compile(r"\b([A-Z]{2,4}\d{6,8})\b")


def extract_request_id_from_text(*texts: object) -> Optional[str]:
    """Best-effort request_id extraction from free text (FD subject/description).

    Returns the request_id ONLY when exactly one DISTINCT candidate appears
    across all supplied texts — ambiguity (0 or ≥2 distinct) returns None so a
    human links it manually. Never guesses between candidates.
    """
    candidates: set[str] = set()
    for text in texts:
        if text:
            candidates.update(_REQUEST_ID_TEXT_RE.findall(str(text)))
    if len(candidates) != 1:
        return None
    return normalize_request_id(candidates.pop())


# Backwards-compat alias — clarifier 2026-05-15 spec used the _normalize_request_id
# name. Keep both exposed; same function.
_normalize_request_id = normalize_request_id


__all__ = [
    "extract_request_id_from_text",
    "normalize_request_id",
    "_normalize_request_id",
    "_REQUEST_ID_ABSENCE_SENTINELS",
]
