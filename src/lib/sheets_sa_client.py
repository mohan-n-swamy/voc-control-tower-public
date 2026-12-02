"""
Google Sheets read-only client via Service Account (SA) JWT → OAuth2.

Replaces the `gws sheets +read` subprocess path on prod. Stdlib-only;
JWT signing via `cryptography` (already a transitive dep). No `gws` CLI,
no googleapiclient dependency.

Pattern ported from voc-dashboard/sheets_sync.py:get_sheets_token (locked
2026-05-14). Same scope: spreadsheets.readonly.

Path discovery (in order):
  1. VOC_CT_SA_PATH  — project-specific override
  2. GOOGLE_SA_PATH  — existing biweekly-synthesis convention
  3. ValueError      — caller must supply.

Token cache: in-memory, 50min margin under the 1h OAuth TTL.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

# ---- scope + endpoints (locked) -------------------------------------------

_SCOPE_READONLY = "https://www.googleapis.com/auth/spreadsheets.readonly"
# Read-write scope — required for values.update + addSheet (build_wbr_city sheet
# refresh). Callers that only read MUST keep the readonly default below; the
# write scope is granted per-call via get_sheets_token(scope=SCOPE_READWRITE).
SCOPE_READWRITE = "https://www.googleapis.com/auth/spreadsheets"
_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 — OAuth token endpoint URL, not a credential
_SHEETS_BASE = "https://sheets.googleapis.com/v4/spreadsheets"

# Refresh at 50min — well under the 60min OAuth2 TTL
_TOKEN_REFRESH_SECONDS = 50 * 60

# Module-level cache; one SA path => one token.
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


# ---- helpers --------------------------------------------------------------


def resolve_sa_path() -> Optional[str]:
    """Pick SA keyfile path from env; None if neither var set or file missing."""
    candidates = [
        os.environ.get("VOC_CT_SA_PATH"),
        os.environ.get("GOOGLE_SA_PATH"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


def _b64url(data: bytes) -> bytes:
    """URL-safe base64 with '=' padding stripped (JWT canon)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _sign_jwt(sa: dict, scope: str) -> str:
    """Build + RS256-sign a JWT assertion for SA → OAuth2 exchange."""
    # JWT header
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())

    # JWT payload — iat/exp window is 1h max per Google
    now = int(time.time())
    payload = _b64url(
        json.dumps(
            {
                "iss": sa["client_email"],
                "scope": scope,
                "aud": _TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            }
        ).encode()
    )

    # RS256 sign with the SA private key
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    msg = header + b"." + payload
    sig = _b64url(key.sign(msg, padding.PKCS1v15(), hashes.SHA256()))
    return (msg + b"." + sig).decode()


# ---- public API -----------------------------------------------------------


def get_sheets_token(
    sa_path: Optional[str] = None,
    force_refresh: bool = False,
    scope: str = _SCOPE_READONLY,
) -> str:
    """JWT-bearer flow → OAuth2 access token.

    Defaults to the readonly scope (existing read callers unchanged). Pass
    scope=SCOPE_READWRITE for values.update / addSheet. Cached in-process under
    (resolved SA path, scope) — read and write tokens never collide. Pass
    force_refresh=True to bypass cache (e.g. on a 401 retry).
    """
    if sa_path is None:
        sa_path = resolve_sa_path()
        if sa_path is None:
            raise ValueError("No SA keyfile found. Set VOC_CT_SA_PATH or GOOGLE_SA_PATH.")

    cache_key = f"{sa_path}|{scope}"
    cached = _TOKEN_CACHE.get(cache_key)
    now_ts = time.time()
    if cached and not force_refresh and (now_ts - cached[1]) < _TOKEN_REFRESH_SECONDS:
        return cached[0]

    with open(sa_path) as f:
        sa = json.load(f)

    jwt_token = _sign_jwt(sa, scope)

    data = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": jwt_token,
        }
    ).encode()
    req = urllib.request.Request(_TOKEN_URL, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read())
    access_token = body.get("access_token")
    if not access_token:
        raise RuntimeError(f"OAuth2 exchange returned no access_token: {body}")

    _TOKEN_CACHE[cache_key] = (access_token, now_ts)
    return access_token


def _build_values_url(spreadsheet_id: str, tab_name: str, a1_range: str) -> str:
    """Build /values/{tab!range} URL with proper URL-encoding.

    2026-05-17 B44 — DO NOT strip whitespace from tab_name. Tab titles in real
    sheets can legitimately have leading/trailing spaces (e.g. FieldSpecialist Scorecard
    has tabs literally named ' BLR FieldSpecialist Audit Score AuditorSouth' and
    'BLR FieldSpecialist Audit Score AuditorA '). Stripping renames the lookup to a tab
    that doesn't exist → Sheets API silently returns an empty range. Caused
    the original penalty_sheet_sync to miss ~20K audit rows from 4 BLR tabs.
    """
    a1 = a1_range.strip()
    # Strip apostrophes only — these are sometimes added as gws-style quoting.
    # Whitespace inside / around the tab name must be preserved verbatim.
    tab_clean = tab_name.strip("'")
    if a1:
        range_token = f"'{tab_clean}'!{a1}"
    else:
        range_token = f"'{tab_clean}'"
    encoded = urllib.parse.quote(range_token, safe="")
    return f"{_SHEETS_BASE}/{spreadsheet_id}/values/{encoded}"


def fetch_range(
    token: str,
    spreadsheet_id: str,
    tab_name: str,
    a1_range: str,
    timeout: int = 60,
) -> list[list[str]]:
    """GET /v4/spreadsheets/{id}/values/{tab!range} → parsed values array.

    Returns [] for an empty range. Raises RuntimeError on HTTP error
    (callers translate to per-tab error counters). 'exceeds grid limits'
    is mapped to [] (end-of-data, same semantics as the gws path).
    """
    url = _build_values_url(spreadsheet_id, tab_name, a1_range)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        # End-of-data sentinel — caller's pagination loop stops cleanly
        if "exceeds grid limits" in body.lower() or "unable to parse range" in body.lower():
            return []
        raise RuntimeError(f"Sheets HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Sheets network error: {exc.reason}") from exc

    values = payload.get("values") if isinstance(payload, dict) else None
    if not isinstance(values, list):
        return []
    # Coerce every cell to str (Sheets API returns strings already, but defensive)
    return [[str(c) if c is not None else "" for c in (row or [])] for row in values]


def fetch_spreadsheet_meta(
    token: str,
    spreadsheet_id: str,
    timeout: int = 30,
) -> dict:
    """GET /v4/spreadsheets/{id} — sheet list + properties for tab enumeration."""
    url = f"{_SHEETS_BASE}/{spreadsheet_id}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise RuntimeError(f"Sheets HTTP {exc.code}: {body}") from exc


def update_values(
    token: str,
    spreadsheet_id: str,
    tab_name: str,
    a1_range: str,
    values: list[list],
    value_input_option: str = "RAW",
    timeout: int = 60,
) -> int:
    """PUT /v4/spreadsheets/{id}/values/{tab!range} — overwrite a cell block.

    Requires a SCOPE_READWRITE token. `values` is a 2-D array written starting
    at a1_range's top-left (e.g. 'A1'). Returns the updatedCells count reported
    by the API. Raises RuntimeError on HTTP error (caller maps to counters).
    """
    url = (
        _build_values_url(spreadsheet_id, tab_name, a1_range)
        + f"?valueInputOption={urllib.parse.quote(value_input_option)}"
    )
    body = json.dumps({"values": values}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="PUT",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise RuntimeError(f"Sheets values.update HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Sheets network error: {exc.reason}") from exc
    return int(payload.get("updatedCells", 0)) if isinstance(payload, dict) else 0


def add_sheet(
    token: str,
    spreadsheet_id: str,
    title: str,
    index: Optional[int] = None,
    timeout: int = 30,
) -> bool:
    """POST /v4/spreadsheets/{id}:batchUpdate addSheet — create a tab.

    Requires a SCOPE_READWRITE token. Idempotent: returns True if the tab was
    created, False if it already existed (Google's 400 'already exists' is
    swallowed). Any other HTTP error raises RuntimeError.
    """
    url = f"{_SHEETS_BASE}/{spreadsheet_id}:batchUpdate"
    props: dict = {"title": title}
    if index is not None:
        props["index"] = index
    body = json.dumps({"requests": [{"addSheet": {"properties": props}}]}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
        return True
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        if "already exists" in detail.lower():
            return False
        raise RuntimeError(f"Sheets addSheet HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Sheets network error: {exc.reason}") from exc


def delete_sheet(
    token: str,
    spreadsheet_id: str,
    title: str,
    timeout: int = 30,
) -> bool:
    """POST /v4/spreadsheets/{id}:batchUpdate deleteSheet — remove a tab by title.

    Requires SCOPE_READWRITE. Looks up the sheetId from spreadsheet meta. Idempotent:
    returns False if the tab doesn't exist; True if deleted. Other HTTP errors raise.
    """
    meta = fetch_spreadsheet_meta(token, spreadsheet_id, timeout=timeout)
    sheet_id = None
    for s in meta.get("sheets", []):
        if s.get("properties", {}).get("title") == title:
            sheet_id = s["properties"]["sheetId"]
            break
    if sheet_id is None:
        return False
    url = f"{_SHEETS_BASE}/{spreadsheet_id}:batchUpdate"
    body = json.dumps({"requests": [{"deleteSheet": {"sheetId": sheet_id}}]}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
        return True
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise RuntimeError(f"Sheets deleteSheet HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Sheets network error: {exc.reason}") from exc


def is_sa_path_configured() -> bool:
    """True iff a usable SA keyfile is resolvable (path discovery succeeds)."""
    return resolve_sa_path() is not None
