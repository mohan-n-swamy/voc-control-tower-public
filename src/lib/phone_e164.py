"""
src/lib/phone_e164.py

Shared E.164 normalizer for Indian mobile numbers.

Extracted from src/workers/nps_callback.py (2026-05-16) so the same logic
can be used in cdr_import without duplication.
"""

from __future__ import annotations


def normalize_to_e164(phone: str | None) -> str | None:
    """Normalize an Indian mobile number to E.164 (+91XXXXXXXXXX).

    Accepted inputs and their treatment:
      None / empty / whitespace                  → None (DROP)
      '+91XXXXXXXXXX'  (13 chars, valid)          → returned as-is
      '91XXXXXXXXXX'   (12 all-digit, starts 91)  → prefix '+'
      '0091XXXXXXXXXX' (14 chars, starts '0091')  → swap '00' → '+'
      'XXXXXXXXXX'     (10 digits, starts 6-9)    → prefix '+91'
      Above accept also if input had spaces or dashes (e.g. '+91 98765 43210').
      All-zeros or all-same-digit garbage         → None (DROP)
      Everything else (too short/long, letters)   → None (DROP)

    The caller is responsible for logging phone_normalize_dropped when None
    is returned for a row that carried a non-empty input.

    Cleanup (2026-05-20, Ax2 P1-1): strip whitespace + dashes inside the
    string (subsumes callback_csv_writer._normalize_phone). Adds explicit
    '0091' prefix support (subsumes customer_360_sync.canonical_e164 for
    that case). Does NOT subsume the aggressive ALL-non-digit-strip of
    customer_360_sync.canonical_e164: that lets free-text strings like
    'PHONE: 9876543210' through, which is a parser-bug risk we explicitly
    avoid in the canonical normalizer.
    """
    if phone is None:
        return None
    # Strip whitespace + dashes anywhere. Do NOT strip arbitrary punctuation —
    # that would silently accept malformed inputs like 'foo:9876543210'.
    stripped = phone.strip().replace(" ", "").replace("-", "")
    if not stripped:
        return None

    # Already E.164 — validate shape strictly
    if stripped.startswith("+91"):
        digits = stripped[3:]
        if len(digits) == 10 and digits.isdigit() and digits[0] in "6789":
            if len(set(digits)) > 1:  # reject all-same-digit
                return stripped
        return None

    # International '00' prefix (some legacy CRM payloads use 0091...)
    if stripped.startswith("0091") and len(stripped) == 14 and stripped[2:].isdigit():
        digits = stripped[4:]
        if digits[0] in "6789" and len(set(digits)) > 1:
            return "+91" + digits
        return None

    # Strip any leading country code '91' (12-digit all-numeric)
    if len(stripped) == 12 and stripped.isdigit() and stripped.startswith("91"):
        digits = stripped[2:]
        if digits[0] in "6789" and len(set(digits)) > 1:
            return "+" + stripped
        return None

    # Bare 10-digit
    if len(stripped) == 10 and stripped.isdigit() and stripped[0] in "6789":
        if len(set(stripped)) > 1:  # reject 0000000000, 9999999999, etc.
            return "+91" + stripped
        return None

    return None
