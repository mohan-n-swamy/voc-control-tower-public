"""Shared request_id validator — single source of truth.

A request_id is an order key, optionally city-prefixed (e.g. ``BLR1007556``).
The city prefix is a *segment key*, not decoration — validation must NOT strip it
(see feedback_request_id_city_prefix_is_segment_key).

This module exists because the allowlist regex was duplicated in
``src/workers/nps_comment_extract.py`` and needed by the Snowflake extractors
(``src/lib/extractors/snowflake_nps.py`` + ``oms.py``), which interpolate
request_id into SQL that cannot use bind params (Snowflake REST API). The
validator is the only barrier against SQL injection on those paths, so it
must be single-sourced and fail-closed (raise, never sanitize-silently).

Audit ref: docs/audits/repo-audit-2026-06-10.md finding H3.
"""

from __future__ import annotations

import re

# Allowlist: alphanumeric + hyphen + underscore, 1-100 chars. Allows city
# prefixes (BLR1007556) and hyphenated ids (MUM-12345). Forbids quotes,
# semicolons, whitespace, and every SQL metacharacter.
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,100}$")


def validate_request_id(s: str) -> str:
    """Return ``s`` unchanged if it matches the allowlist; else raise ValueError.

    Fail-closed: a bad request_id raises rather than being sanitized, so a
    crafted value never reaches a Snowflake query as raw interpolated SQL.
    """
    if not REQUEST_ID_RE.match(s):
        raise ValueError(f"request_id failed allowlist regex: {s!r}")
    return s
