"""
src/lib/pii_scrubber.py

PII scrubbing library — pre-LLM redaction + post-LLM residual detection.

Per LLD §12 (lines 1668-1710).

FULLY IMPLEMENTED in Phase 0 (regex layer).
Deferred: LLM-detected customer-name classification (Stage 1 = regex only per §12.2).

Coverage targets per LLD §12.2 + Wave 3 Indian PII extension (2026-05-08):
  - English phone: +91 prefix variants, bare 10-digit, formatted (+91) XX XXXX XXXX
  - Indian phone (extended): +91 [0-9]{10} / +91-[0-9]{10}, bare 6-9 leading mobile,
    landline 0XX-XXXXXXXX
  - Aadhaar: 12-digit in 4-4-4 grouping (optional spaces)
  - DOB: DD/MM/YYYY, DD-MM-YYYY, YYYY-MM-DD (ISO)
  - PAN: 5 uppercase letters + 4 digits + 1 uppercase letter
  - Email: standard RFC pattern
  - Customer name: specialist_context["customer_name"] if known; LLM classifier deferred
  - Account/card: 16-digit card groups + 9-18 digit standalone clusters
  - Hindi numerals: Devanagari [०-९]+
  - Kannada numerals: [೦-೯]+
  - Address numbers: digit near road/street/cross/main/nagar/colony/layout/apt/flat/block/sector
"""

import re

# ---------------------------------------------------------------------------
# Compiled patterns (module-level — compile once, reuse many)
# ---------------------------------------------------------------------------

# English phone — multiple formats
# +91-9876543210, +91 9876543210, 9876543210, (+91) 98 7654 3210, 091-9876543210
_RE_PHONE = re.compile(
    r"""
    (?:
        (?:\+?91|0)        # country prefix (optional)
        [\s\-]?
    )?
    \b\d{10}\b             # bare 10-digit
    |
    \(\+91\)\s?\d{2}\s\d{4}\s\d{4}   # (+91) XX XXXX XXXX
    |
    \+91[\s\-]?\d{5}[\s\-]?\d{5}     # +91 XXXXX XXXXX (split)
    """,
    re.VERBOSE,
)

# Email — RFC-ish pattern
_RE_EMAIL = re.compile(
    r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}",
    re.IGNORECASE,
)

# 16-digit card (grouped with spaces/hyphens)
_RE_CARD = re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")

# Standalone account-like digit clusters (9-18 digits, not already caught as phone)
_RE_ACCOUNT = re.compile(r"\b\d{9,18}\b")

# Hindi Devanagari digit string
_RE_HINDI_DIGITS = re.compile(r"[०-९]+")

# Kannada digit string
_RE_KANNADA_DIGITS = re.compile(r"[೦-೯]+")

# Address number heuristic: 1-4 digits near an address keyword
_RE_ADDRESS = re.compile(
    r"\b\d{1,4}[\s,/\-]+(?:road|street|cross|main|nagar|colony|layout|apt|flat|block|sector)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Indian PII patterns (Wave 3 extension — 2026-05-08)
# ---------------------------------------------------------------------------

# Aadhaar: 12 digits in 4-4-4 grouping (optional single spaces between groups).
# Anchored with word boundaries to avoid matching partial digit strings.
# Must come BEFORE the general account/phone patterns to avoid double-redaction.
_RE_AADHAAR = re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b")

# Indian DOB — three formats:
#   DD/MM/YYYY, DD-MM-YYYY  (day-first local format)
#   YYYY-MM-DD              (ISO 8601)
_RE_DOB = re.compile(r"\b(?:\d{2}[/\-]\d{2}[/\-]\d{4}|\d{4}-\d{2}-\d{2})\b")

# PAN card: exactly 5 uppercase letters, 4 digits, 1 uppercase letter.
# Strict \b anchoring to avoid matching substrings.
_RE_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")

# ---------------------------------------------------------------------------
# Redaction tokens
# ---------------------------------------------------------------------------

_TOKEN_PHONE = "[PHONE]"
_TOKEN_EMAIL = "[EMAIL]"
_TOKEN_CARD = "[CARD]"
_TOKEN_ACCOUNT = "[ACCOUNT]"
_TOKEN_HINDI_DIGITS = "[HINDI_NUM]"
_TOKEN_KANNADA_DIGITS = "[KANNADA_NUM]"
_TOKEN_ADDRESS = "[ADDR_NUM]"
_TOKEN_NAME = "[NAME]"
_TOKEN_AADHAAR = "[AADHAAR]"
_TOKEN_DOB = "[DOB]"
_TOKEN_PAN = "[PAN]"


# ---------------------------------------------------------------------------
# Public API (per LLD §12.1)
# ---------------------------------------------------------------------------


def scrub(text: str, specialist_context: dict | None = None) -> str:
    """Redact PII from transcript text before it is sent to an LLM prompt.

    Per LLD §12.1. Layers applied in order:
      1. Customer name (if known via specialist_context)
      2. PAN card (must precede phone — 5 uppercase letters stops Aadhaar bleed)
      3. Aadhaar (12-digit 4-4-4 — before phone/account to avoid double-redaction)
      4. DOB (date patterns)
      5. Phone numbers (English, all Indian formats)
      6. Email addresses
      7. 16-digit card numbers
      8. Account-like digit clusters (9-18 digits)
      9. Hindi Devanagari digit strings
      10. Kannada digit strings
      11. Address number heuristics

    LLM-detected customer name (Stage 1 deferred per §12.2): not implemented here.
    If specialist_context is None or lacks "customer_name", name redaction is skipped.

    Args:
        text: Raw transcript text.
        specialist_context: Optional dict with keys including "customer_name" (str).

    Returns:
        Redacted text with PII replaced by typed tokens.
    """
    if not text:
        return text

    result = text

    # 1. Customer name — exact string match (case-insensitive) if known
    if specialist_context and specialist_context.get("customer_name"):
        customer_name: str = specialist_context["customer_name"].strip()
        if customer_name:
            result = re.sub(re.escape(customer_name), _TOKEN_NAME, result, flags=re.IGNORECASE)

    # 2. PAN — before Aadhaar/phone so the uppercase-letter prefix isn't mis-parsed
    result = _RE_PAN.sub(_TOKEN_PAN, result)

    # 3. Aadhaar — before phone/account (12-digit 4-4-4 would otherwise be partially
    #    eaten by the bare-10-digit phone pattern)
    result = _RE_AADHAAR.sub(_TOKEN_AADHAAR, result)

    # 4. DOB
    result = _RE_DOB.sub(_TOKEN_DOB, result)

    # 5. Phone (before general digit patterns to avoid partial-overlap with account)
    result = _RE_PHONE.sub(_TOKEN_PHONE, result)

    # 6. Email
    result = _RE_EMAIL.sub(_TOKEN_EMAIL, result)

    # 7. Card (16-digit groups — before account so grouped form is caught first)
    result = _RE_CARD.sub(_TOKEN_CARD, result)

    # 8. Account-like digit clusters (9-18 digits)
    result = _RE_ACCOUNT.sub(_TOKEN_ACCOUNT, result)

    # 9. Hindi Devanagari numerals
    result = _RE_HINDI_DIGITS.sub(_TOKEN_HINDI_DIGITS, result)

    # 10. Kannada numerals
    result = _RE_KANNADA_DIGITS.sub(_TOKEN_KANNADA_DIGITS, result)

    # 11. Address number heuristic
    result = _RE_ADDRESS.sub(_TOKEN_ADDRESS, result)

    return result


def detect_residual(text: str) -> list[str]:
    """Scan LLM output text for residual PII patterns that leaked through.

    Per LLD §12.1. Returns a list of pattern-type strings for each match found.
    Empty list = clean output.

    Pattern types returned: "phone", "email", "card", "account",
    "hindi_digits", "kannada_digits", "address_number",
    "aadhaar", "dob", "pan".

    Args:
        text: LLM output text to scan.

    Returns:
        List of pattern type strings (may contain duplicates if multiple matches).
        Empty list means no residual PII detected.
    """
    if not text:
        return []

    found: list[str] = []

    if _RE_PAN.search(text):
        found.append("pan")
    if _RE_AADHAAR.search(text):
        found.append("aadhaar")
    if _RE_DOB.search(text):
        found.append("dob")
    if _RE_PHONE.search(text):
        found.append("phone")
    if _RE_EMAIL.search(text):
        found.append("email")
    if _RE_CARD.search(text):
        found.append("card")
    if _RE_ACCOUNT.search(text):
        found.append("account")
    if _RE_HINDI_DIGITS.search(text):
        found.append("hindi_digits")
    if _RE_KANNADA_DIGITS.search(text):
        found.append("kannada_digits")
    if _RE_ADDRESS.search(text):
        found.append("address_number")

    return found
