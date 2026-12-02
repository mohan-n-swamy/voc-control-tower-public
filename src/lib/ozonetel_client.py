"""TelephonyProvider CloudAgent API client — CDR pull + click-to-call.

Verified live 2026-07-13 (memory/project_TelephonyProvider_api_verified.md):
base https://in1-ccaas-api.ozonetel.com · BASIC_AUTH tenant · userName=NorthstarOps.
Constraints: fetchCDRDetails = ONE day per call, last 15 days, 2 req/min.
All HTTP knowledge lives HERE — callers never build TelephonyProvider URLs.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import date
from typing import Any

_MIN_SPACING_S = 31.0  # 2 req/min hard limit → ≥31s between calls
_last_call_monotonic: float = 0.0


class TelephonyProviderError(RuntimeError): ...


class TelephonyProviderAuthError(TelephonyProviderError): ...


class TelephonyProviderRateLimited(TelephonyProviderError): ...


class TelephonyProviderAgentUnavailable(TelephonyProviderError):
    """Agent is not logged into the CloudAgent toolbar / not Available.
    AgentManualDial requires the agent logged-in + available (TelephonyProvider docs)."""


class TelephonyProviderInvalidNumber(TelephonyProviderError):
    """Customer number rejected by TelephonyProvider."""


def _base() -> str:
    return (os.environ.get("TelephonyProvider_API_URL") or "https://in1-ccaas-api.ozonetel.com").rstrip("/")


def _key() -> str:
    k = os.environ.get("TelephonyProvider_API_KEY", "").strip()
    if not k:
        raise TelephonyProviderAuthError("TelephonyProvider_API_KEY not set")
    return k


def _username() -> str:
    return os.environ.get("TelephonyProvider_USERNAME", "NorthstarOps").strip()


def _pace() -> None:
    global _last_call_monotonic
    now = time.monotonic()
    wait = _MIN_SPACING_S - (now - _last_call_monotonic)
    if _last_call_monotonic > 0 and wait > 0:
        time.sleep(wait)
    _last_call_monotonic = time.monotonic()


def _classify_message(payload: dict) -> None:
    """Raise the typed exception matching TelephonyProvider's response `message`, if any.

    TelephonyProvider signals errors BOTH as HTTP 200 with {"status":"false","message":...}
    AND as HTTP 4xx with the same JSON body (verified 2026-07-22: /ca_apis/* return
    401 for bad input). This runs for both paths — see _post_json's HTTPError branch.
    Match order matters: auth + rate-limit first, then the more specific agent /
    number reasons. Substrings target TelephonyProvider's known error phrasings.

    Success guard (§9.6, 2026-07-22): a SUCCESS response (status true/ok/queued/
    success, or a present ucid) is NEVER reclassified as an error even if its
    `message` happens to contain an error substring — a queued call must not be
    reported as agent_not_available. Only non-success payloads are message-matched.
    """
    status = str(payload.get("status", "")).strip().lower()
    if status in ("true", "success", "ok", "queued", "queued successfully") or payload.get("ucid"):
        return
    msg = str(payload.get("message", "")).lower()
    if "apikey is invalid" in msg or "username or apikey" in msg:
        raise TelephonyProviderAuthError(payload.get("message", "auth failed"))
    if "rate limit" in msg:
        raise TelephonyProviderRateLimited(payload.get("message", "rate limited"))
    # Order: MOST-SPECIFIC first (§9.6 pass-3). Auth + rate-limit already handled
    # above. invalid-number BEFORE agent-unavailable — a message naming a bad number
    # AND an agent should classify as the number problem (the actionable root cause),
    # not send the agent to re-check their toolbar login.
    if any(
        s in msg for s in ("invalid customernumber", "invalid customer number", "invalid number", "number is invalid")
    ):
        raise TelephonyProviderInvalidNumber(payload.get("message", "invalid customer number"))
    # not-logged-in / unavailable → typed so the route can map it (TelephonyProvider prereq:
    # AgentManualDial works only if the agent is logged into the CloudAgent toolbar
    # & Available). Anchored phrasings (agent-scoped) — NOT a bare "not available".
    if any(
        s in msg
        for s in (
            "agent not logged in",
            "agent is not logged",
            "agent not available",
            "agent is not available",
            "agent not ready",
            "no agent logged in",
            "agent unavailable",
        )
    ):
        raise TelephonyProviderAgentUnavailable(payload.get("message", "agent not available"))


def _post_json(url: str, body: dict, method: str = "GET", timeout: int = 60) -> dict:
    _pace()
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"apiKey": _key(), "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — fixed https base
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as http_exc:
        # TelephonyProvider returns errors as HTTP 4xx WITH the same JSON body. Parse it and
        # classify by message so a not-logged-in 4xx becomes TelephonyProviderAgentUnavailable,
        # not a generic failure (found by §9.6 adversarial-verify 2026-07-22).
        try:
            err_payload = json.loads(http_exc.read())
        except Exception:  # noqa: BLE001 — non-JSON error body
            err_payload = {}
        # HTTP 401/403 IS an auth/credential failure regardless of message wording —
        # decide by status BEFORE message-classify so a 401 whose body happens to say
        # "agent not available" isn't mis-routed to TelephonyProviderAgentUnavailable (§9.6 pass-3).
        if http_exc.code in (401, 403):
            detail = err_payload.get("message") if isinstance(err_payload, dict) else None
            raise TelephonyProviderAuthError(detail or f"HTTP {http_exc.code} unauthorized") from http_exc
        if isinstance(err_payload, dict):
            _classify_message(err_payload)  # raises a typed exc if it matches
        raise TelephonyProviderError(f"HTTP {http_exc.code}: {err_payload or http_exc.reason}") from http_exc
    if not isinstance(payload, dict):
        raise TelephonyProviderError(f"non-dict response: {type(payload).__name__}")
    _classify_message(payload)
    return payload


def fetch_cdr_day(day: date, *, timeout: int = 60) -> list[dict[str, Any]]:
    """One day of CDR detail rows. Retries ONCE after 65s on rate-limit."""
    body = {"fromDate": f"{day:%Y-%m-%d} 00:00:00", "toDate": f"{day:%Y-%m-%d} 23:59:59", "userName": _username()}
    url = f"{_base()}/ca_reports/fetchCDRDetails"
    try:
        payload = _post_json(url, body)
    except TelephonyProviderRateLimited:
        time.sleep(65)
        payload = _post_json(url, body)
    details = payload.get("details")
    return details if isinstance(details, list) else []


def agent_manual_dial(agent_id: str, customer_number: str, *, campaign: str) -> dict:
    """Click-to-call. Caller must gate on EXECUTE_TelephonyProvider_PUSH; asserted here too."""
    if os.environ.get("EXECUTE_TelephonyProvider_PUSH", "0") != "1":
        raise TelephonyProviderError("EXECUTE_TelephonyProvider_PUSH != 1 — dial blocked (dry-run tier)")
    body = {
        "userName": _username(),
        "agentID": agent_id,
        "campaignName": campaign,
        "customerNumber": customer_number,
        "UCID": "true",
    }
    return _post_json(f"{_base()}/ca_apis/AgentManualDial", body, method="POST")
