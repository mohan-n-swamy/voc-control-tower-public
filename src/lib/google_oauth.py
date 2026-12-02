"""
Google OAuth — service-account JWT-bearer flow with optional DWD impersonation.

Mirrors the pattern from voc-dashboard/sheets_sync.py:get_sheets_token() but
parameterizes (a) the scope and (b) the optional `sub` claim used for
domain-wide-delegation impersonation (required for Gmail send).

Why service account (not user OAuth):
  - Headless cron-friendly (no interactive consent step).
  - Matches voc-dashboard precedent (same SA file already deployed on VPS).
  - DWD lets the SA act on behalf of operator@ops.example.org for Gmail send.

Usage:
    token = get_access_token(
        sa_path="/opt/app-secrets/service-account.json",
        scope="https://www.googleapis.com/auth/gmail.send",
        sub="operator@ops.example.org",  # impersonation target (DWD)
    )

DWD prerequisite:
  Google Workspace admin must grant the SA's client_id permission for the
  required scopes. If missing → token endpoint returns 401 with
  unauthorized_client. Surface the error explicitly.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 — OAuth token endpoint URL, not a credential


def get_access_token(
    sa_path: str,
    scope: str,
    sub: Optional[str] = None,
    timeout_s: int = 30,
) -> str:
    """Exchange a JWT signed by the service-account private key for an access token.

    Args:
        sa_path: Path to the service-account JSON keyfile.
        scope:   Single OAuth scope (e.g. 'https://www.googleapis.com/auth/gmail.send').
                 Multiple scopes may be space-separated.
        sub:     Optional. The user the SA is impersonating via domain-wide-delegation.
                 Required for Gmail send (SA itself has no inbox).
        timeout_s: HTTP timeout for the token endpoint.

    Returns:
        Access token string (Bearer).

    Raises:
        FileNotFoundError: SA file missing.
        ValueError: SA file malformed (no client_email / no private_key).
        urllib.error.HTTPError: Google rejected the JWT (check DWD scopes).
    """
    with open(sa_path) as f:
        sa = json.load(f)

    if "client_email" not in sa or "private_key" not in sa:
        raise ValueError(f"Service-account file missing required fields (client_email, private_key): {sa_path}")

    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).rstrip(b"=")

    now = int(time.time())
    claims = {
        "iss": sa["client_email"],
        "scope": scope,
        "aud": _TOKEN_URL,
        "iat": now,
        "exp": now + 3600,
    }
    if sub:
        claims["sub"] = sub

    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    msg = header + b"." + payload
    sig = key.sign(msg, padding.PKCS1v15(), hashes.SHA256())
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=")
    jwt_token = (msg + b"." + sig_b64).decode()

    data = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": jwt_token,
        }
    ).encode()
    req = urllib.request.Request(_TOKEN_URL, data=data, method="POST")

    try:
        resp_bytes = urllib.request.urlopen(req, timeout=timeout_s).read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:400]
        raise urllib.error.HTTPError(
            e.url,
            e.code,
            f"{e.reason} — body: {body} "
            f"(common cause: DWD not configured for scope={scope!r} on SA {sa['client_email']})",
            e.headers,
            None,
        ) from None

    return json.loads(resp_bytes)["access_token"]


def send_gmail_message(
    access_token: str,
    raw_rfc2822_b64url: str,
    user_id: str = "me",
    timeout_s: int = 30,
) -> dict:
    """POST a base64url-encoded RFC2822 message to Gmail API users.messages.send.

    Args:
        access_token: Bearer token from get_access_token() with gmail.send scope.
        raw_rfc2822_b64url: base64url-encoded RFC2822 message bytes (no padding).
        user_id: Gmail user — 'me' = whoever the access token was issued for
                 (the impersonation target if DWD).
        timeout_s: HTTP timeout.

    Returns:
        Gmail API response dict (contains id, threadId, labelIds).

    Raises:
        urllib.error.HTTPError: API rejected the send.
    """
    url = f"https://gmail.googleapis.com/gmail/v1/users/{urllib.parse.quote(user_id)}/messages/send"
    body = json.dumps({"raw": raw_rfc2822_b64url}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
    )

    try:
        resp_bytes = urllib.request.urlopen(req, timeout=timeout_s).read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:400]
        raise urllib.error.HTTPError(
            e.url,
            e.code,
            f"{e.reason} — body: {body}",
            e.headers,
            None,
        ) from None

    return json.loads(resp_bytes)
