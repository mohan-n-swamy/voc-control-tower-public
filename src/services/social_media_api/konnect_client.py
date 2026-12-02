"""Konnect Insights HTTP probe — async healthz Token-Invalid detector.

Mirrors voc-dashboard/konnect_sync.py:_is_token_invalid (sync) via async
httpx. Failure mode: HTTP 200 + body {"docs":[{"StatusId":0,"Status":
"Token Invalid"}]}. Must parse body — status-code check insufficient.

Per docs/audits/2026-05-14-m14-konnect-api-probe.md §1 + §11.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import httpx

KI_BASE_URL = "https://cxapi.konnectinsights.com/v2.1/messages"
HEALTHZ_TIMEOUT_S = 5.0
HEALTHZ_CACHE_TTL_S = 60


@dataclass
class KonnectProbeResult:
    ok: bool
    detail: str  # "ok" | "token_invalid" | "http_error:<code>" | "no_creds" | "exception:<msg>"
    checked_at: float  # epoch sec


# Module-level cache — single-process API service, fine for our scale.
_cache: KonnectProbeResult | None = None


def _is_token_invalid(data: Any) -> bool:
    """Detect Konnect's 200-with-error-body token-invalid sentinel."""
    if not isinstance(data, dict):
        return False
    docs = data.get("docs")
    if isinstance(docs, list):
        for item in docs:
            if isinstance(item, dict) and "StatusId" in item:
                status_val = str(item.get("Status", "")).lower()
                if "token" in status_val and "invalid" in status_val:
                    return True
    for field in ("error", "message", "status"):
        s = str(data.get(field, "")).lower()
        if "token" in s and ("invalid" in s or "expired" in s or "unauthorized" in s):
            return True
    return False


async def probe_konnect_token(*, force: bool = False) -> KonnectProbeResult:
    """Probe Konnect /v2.1/messages with limit=1; cache 60s.

    Returns a KonnectProbeResult; never raises — caller maps to healthz.
    Reads KI_ACCOUNT_TOKEN/KI_USER_TOKEN/KI_GROUP_ID/KI_PROFILE_IDS from env.
    """
    global _cache
    now = time.time()
    if _cache is not None and not force:
        if now - _cache.checked_at < HEALTHZ_CACHE_TTL_S:
            return _cache

    account = os.environ.get("KI_ACCOUNT_TOKEN", "").strip()
    user = os.environ.get("KI_USER_TOKEN", "").strip()
    group = os.environ.get("KI_GROUP_ID", "").strip()
    profiles_raw = os.environ.get("KI_PROFILE_IDS", "").strip()
    profile_id = next(
        (p.strip() for p in profiles_raw.split(",") if p.strip()),
        "",
    )

    if not (account and user and group and profile_id):
        res = KonnectProbeResult(ok=False, detail="no_creds", checked_at=now)
        _cache = res
        return res

    params = {
        "account_token": account,
        "user_token": user,
        "groupid": group,
        "profileid": profile_id,
        "limit": 1,
    }

    try:
        async with httpx.AsyncClient(timeout=HEALTHZ_TIMEOUT_S) as client:
            r = await client.get(
                KI_BASE_URL,
                params=params,
                headers={"Accept": "application/json"},
            )
    except Exception as e:  # noqa: BLE001
        res = KonnectProbeResult(ok=False, detail=f"exception:{str(e)[:120]}", checked_at=now)
        _cache = res
        return res

    if r.status_code != 200:
        res = KonnectProbeResult(ok=False, detail=f"http_error:{r.status_code}", checked_at=now)
        _cache = res
        return res

    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        res = KonnectProbeResult(ok=False, detail="parse_error", checked_at=now)
        _cache = res
        return res

    if _is_token_invalid(body):
        res = KonnectProbeResult(ok=False, detail="konnect_token_invalid", checked_at=now)
        _cache = res
        return res

    res = KonnectProbeResult(ok=True, detail="ok", checked_at=now)
    _cache = res
    return res


def reset_cache() -> None:
    """Reset the healthz cache. Tests use this; not part of public API."""
    global _cache
    _cache = None
