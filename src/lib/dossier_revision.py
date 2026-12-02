"""Stable revision identifiers for asynchronous case-dossier work."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone


def _canonical_timestamp(value: datetime | None) -> str:
    if value is None:
        return "null"
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("dossier revision timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def dossier_revision_hash(
    last_action_at: datetime,
    last_human_edit_at: datetime | None,
) -> str:
    """Return the 16-hex revision used in Batch custom_id and its ledger."""
    canonical = "|".join(
        (
            _canonical_timestamp(last_action_at),
            _canonical_timestamp(last_human_edit_at),
        )
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def dossier_custom_id(
    voc_case_id: int,
    last_action_at: datetime,
    last_human_edit_at: datetime | None,
    attempt_no: int,
) -> str:
    if voc_case_id < 1:
        raise ValueError("voc_case_id must be positive")
    if attempt_no not in {1, 2, 3}:
        raise ValueError("attempt_no must be 1, 2, or 3")
    revision = dossier_revision_hash(last_action_at, last_human_edit_at)
    return f"case-{voc_case_id}-{revision}-a{attempt_no}"


__all__ = ["dossier_custom_id", "dossier_revision_hash"]
