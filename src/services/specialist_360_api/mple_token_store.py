"""
Mple JWT token store for specialist-360-api.

Persists the Mple AI Bearer JWT to a local JSON file so that any service call
that proxies Mple can read the current token without asking an operator.

Token lifecycle:
  - 24h TTL (Mple Cognito IdToken).  Operator must rotate manually via the
    POST /v1/admin/mple-token endpoint.
  - read_token() returns None when the file is absent OR when expires_at has
    passed, so callers treat None as "no usable token" and surface a 503/412.
  - write_token() decodes the JWT exp claim WITHOUT signature verification —
    Mple controls the signing key; we only need the expiry to track freshness.

File schema (JSON, chmod 600):
  {
    "token":      "<jwt string>",
    "saved_at":   "<UTC ISO8601>",
    "saved_by":   "<email string>",
    "expires_at": "<UTC ISO8601>"
  }

File path: MPLE_TOKEN_FILE env (default /opt/voc-control-tower/secrets/mple-token.json).

Manual base64 decode is used instead of PyJWT because pyjwt is not in
requirements.txt.  JWT payload is the second segment of the dot-separated
string, base64url-encoded, padded to a multiple of 4 before decoding.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Tuple

# --------------------------------------------------------------------------- #
# Config                                                                        #
# --------------------------------------------------------------------------- #

_DEFAULT_TOKEN_FILE = "/opt/voc-control-tower/secrets/mple-token.json"  # noqa: S105 — token file path, not a credential


def _token_path() -> Path:
    return Path(os.getenv("MPLE_TOKEN_FILE", _DEFAULT_TOKEN_FILE))


# --------------------------------------------------------------------------- #
# JWT helpers (no signature verification — Mple controls the key)              #
# --------------------------------------------------------------------------- #


def _decode_jwt_exp(jwt_str: str) -> int:
    """
    Return the 'exp' Unix timestamp from a JWT without verifying the signature.

    Raises ValueError if the string is not a parseable JWT or lacks 'exp'.
    """
    parts = jwt_str.strip().split(".")
    if len(parts) != 3:
        raise ValueError(f"Not a valid JWT: expected 3 dot-separated segments, got {len(parts)}.")

    # Base64url → standard base64; pad to multiple of 4
    payload_b64 = parts[1]
    padding = (4 - len(payload_b64) % 4) % 4
    try:
        payload_bytes = base64.urlsafe_b64decode(payload_b64 + "=" * padding)
    except Exception as exc:
        raise ValueError(f"JWT payload base64 decode failed: {exc}") from exc

    try:
        payload = json.loads(payload_bytes)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JWT payload is not valid JSON: {exc}") from exc

    if "exp" not in payload:
        raise ValueError("JWT payload has no 'exp' claim.")

    return int(payload["exp"])


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_from_ts(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)


# --------------------------------------------------------------------------- #
# Public API                                                                    #
# --------------------------------------------------------------------------- #


def read_token() -> Optional[Tuple[str, str, str]]:
    """
    Return (token_str, saved_at_iso, expires_at_iso) if a non-expired token exists.

    Returns None when:
      - MPLE_TOKEN_FILE does not exist.
      - File is malformed (not valid JSON or missing required keys).
      - expires_at <= now (UTC).

    Callers must treat None as "no usable token".
    """
    path = _token_path()
    if not path.exists():
        return None

    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None

    token = data.get("token", "")
    saved_at = data.get("saved_at", "")
    expires_at_str = data.get("expires_at", "")

    if not token or not expires_at_str:
        return None

    try:
        expires_at_dt = datetime.fromisoformat(expires_at_str)
    except ValueError:
        return None

    if expires_at_dt <= _utc_now():
        return None

    return token, saved_at, expires_at_str


def write_token(jwt: str, saved_by: str) -> dict:
    """
    Decode the JWT exp claim, persist the token to disk, and return status dict.

    Writes atomically (tmpfile in same dir + os.replace) so a SIGKILL mid-write
    cannot leave a corrupt file.  File is chmod 600 after write.

    Args:
        jwt:      The raw Mple JWT string.
        saved_by: Email or identifier of the operator who injected the token.

    Returns:
        {"saved_at": <ISO8601>, "expires_at": <ISO8601>}

    Raises:
        ValueError: if jwt is empty, unparseable, or missing 'exp'.
        OSError:    if the file cannot be written (permissions, disk full, etc.)
    """
    if not jwt or not jwt.strip():
        raise ValueError("Token string is empty.")

    exp_ts = _decode_jwt_exp(jwt)  # raises ValueError on bad JWT
    now = _utc_now()
    saved_at = now.isoformat()
    expires_at = _utc_from_ts(exp_ts).isoformat()

    data = {
        "token": jwt.strip(),
        "saved_at": saved_at,
        "saved_by": saved_by,
        "expires_at": expires_at,
    }

    path = _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write: write to tmpfile in same directory, then os.replace
    fd, tmp_path_str = tempfile.mkstemp(dir=str(path.parent), suffix=".mple-tmp")
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        # chmod 600 before rename so the file is never world-readable
        os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(tmp_path, path)
    except Exception:
        # Clean up temp file if anything goes wrong
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise

    return {"saved_at": saved_at, "expires_at": expires_at}


def status() -> dict:
    """
    Return token metadata without the token value itself.

    Shape:
      {
        "has_token":       bool,
        "saved_at":        str | None,
        "expires_at":      str | None,
        "hours_remaining": float | None,
        "source_path":     str,
        "expired":         bool   (True when file present but token is past expiry)
      }

    'expired' is True only when a file exists and the token inside it is past
    its expiry.  When the file is absent, both has_token and expired are False.
    """
    path = _token_path()
    source_path = str(path)

    if not path.exists():
        return {
            "has_token": False,
            "saved_at": None,
            "expires_at": None,
            "hours_remaining": None,
            "source_path": source_path,
            "expired": False,
        }

    # Try to read raw data even if expired (to report expired=True)
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {
            "has_token": False,
            "saved_at": None,
            "expires_at": None,
            "hours_remaining": None,
            "source_path": source_path,
            "expired": False,
        }

    saved_at = data.get("saved_at")
    expires_at_str = data.get("expires_at")
    token = data.get("token", "")

    if not token or not expires_at_str:
        return {
            "has_token": False,
            "saved_at": saved_at,
            "expires_at": expires_at_str,
            "hours_remaining": None,
            "source_path": source_path,
            "expired": False,
        }

    try:
        expires_at_dt = datetime.fromisoformat(expires_at_str)
    except ValueError:
        return {
            "has_token": False,
            "saved_at": saved_at,
            "expires_at": expires_at_str,
            "hours_remaining": None,
            "source_path": source_path,
            "expired": False,
        }

    now = _utc_now()
    if expires_at_dt <= now:
        return {
            "has_token": False,
            "saved_at": saved_at,
            "expires_at": expires_at_str,
            "hours_remaining": 0.0,
            "source_path": source_path,
            "expired": True,
        }

    hours_remaining = (expires_at_dt - now).total_seconds() / 3600

    return {
        "has_token": True,
        "saved_at": saved_at,
        "expires_at": expires_at_str,
        "hours_remaining": round(hours_remaining, 2),
        "source_path": source_path,
        "expired": False,
    }
