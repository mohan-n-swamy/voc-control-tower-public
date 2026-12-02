"""
Mple AI endpoint families and their authentication — read before adding a call.

There are TWO kinds of Mple endpoint and they do not share auth behaviour.
Getting this wrong cost three days of frozen TrainingAcademy data on 2026-07-29, so the
measurements are recorded here rather than left to be re-derived.

1. DOCUMENTED, server-to-server (mple.ai Tech Integration Guide v1.0)
   Auth: `x-api-key` ONLY. No Authorization header.

     POST /users/sign-in-as-user          §1
     POST /users/organization-users       §3   <- mple_user_registry_sync
     GET  /users/user-training-detail/{userId}  <- mple_module_sync
     GET  /users/user-training-progress/{id}
     POST /users/external/bulk-sign-up    §5
     POST /users/external/bulk-de-board   §6

   These are the supported surface. Vendor confirmed 2026-07-29: "The
   authentication mechanism remains the same using the existing x-api-key."

2. UNDOCUMENTED, SPA-internal (absent from the guide; reverse-engineered from
   the dashboard's own network traffic by the sibling `mple-puller` repo)
   Auth: a Cognito Bearer id_token, and even then not reliably.

     GET /users/get-all-activity          <- src/lib/mple_activity_sync.py
     GET /users?limit=N

   Measured on 2026-07-29 against prod:

     endpoint                        key-only   bearer+key
     /users/user-training-detail/…     200         200
     /users/organization-users         200         200
     /users?limit=1                    401         200
     /users/get-all-activity           401         500

   `/users/get-all-activity` cannot currently succeed by either method. Any
   code depending on it must treat failure as normal and MUST NOT let it affect
   a run's exit code — see the incident note below.

WHAT WENT WRONG (2026-07-29)
----------------------------
mple_module_sync pulled all 657 users fine, then ran activity enrichment
against /users/get-all-activity, which 401'd once per course. Those errors were
folded into `counters.users_failed`, which sets exit_code=2, and
academy_snapshot_refresh (correctly) refuses to rebuild from a non-clean run.

Net effect: a working core sync was reported as a failed run, and
TrainingAcademy.learner_course_snapshot froze at the 26 Jul watermark for three days
while the UI faithfully served it under a "Data as of 26 Jul" stamp. Learners
onboarded after that date were simply missing from every screen, and Course
detail's Module funnel card rendered empty. No alert fired, because from
systemd's perspective the timer ran and the worker exited.

The lesson is not "add a bearer token" — that was my first, wrong reading, from
probing /users?limit=1 and generalising a result that does not hold for the
endpoints we actually call. The lesson is: ENRICHMENT MUST NOT GATE CORE DATA.

A NOTE ON MPLE_JWT
------------------
An MPLE_JWT env var exists on the VPS (added 2026-07-29 while diagnosing this)
and mple-puller uses one for the SPA routes. It is a Cognito id_token with a
nominal 24h TTL and NO refresh endpoint — the vendor's model is manual
rotation. NOTHING in voc-ct's supported path needs it: every documented
endpoint takes the api-key alone. Do not introduce a dependency on it without
first measuring that the specific endpoint actually requires it.

This module intentionally exports no header builder. Each worker builds the
one-line `{"x-api-key": ...}` dict itself, which is honest about how simple the
supported auth is; a shared builder would only invite someone to bolt a bearer
token onto every call again.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timezone
from typing import Optional

# Endpoints known to require the api-key only. Kept as data so a future
# reviewer can see the supported surface at a glance.
DOCUMENTED_ENDPOINTS: tuple[str, ...] = (
    "/users/sign-in-as-user",
    "/users/organization-users",
    "/users/user-training-detail/",
    "/users/user-training-progress/",
    "/users/external/bulk-sign-up",
    "/users/external/bulk-de-board",
    "/users/bulk-upload/status/",
)

# Endpoints that are NOT in the vendor's integration guide. Calls here are
# best-effort by definition: they can change or vanish without notice, and a
# failure must never gate a sync's exit code.
UNDOCUMENTED_ENDPOINTS: tuple[str, ...] = ("/users/get-all-activity",)


def is_documented(path: str) -> bool:
    """True when `path` is part of the vendor-supported API surface."""
    return any(path.startswith(prefix) for prefix in DOCUMENTED_ENDPOINTS)


def jwt_expiry(token: Optional[str]) -> Optional[datetime]:
    """
    Return a JWT's `exp` as an aware UTC datetime, or None if unreadable.

    Decoded WITHOUT signature verification — we do not hold Mple's signing key
    and only need the claim for diagnostics. Any malformed segment yields None
    rather than raising: this is logging sugar and must never be why a sync
    fails to start.
    """
    if not token:
        return None
    parts = token.strip().split(".")
    if len(parts) < 2:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)):
        return None
    return datetime.fromtimestamp(exp, tz=timezone.utc)


def jwt_is_expired(token: Optional[str]) -> Optional[bool]:
    """
    True/False when `exp` is readable, None when it is not.

    ADVISORY ONLY — never gate a request on this. A token whose exp had passed
    was observed authenticating fine on 2026-07-29; refusing to send one
    locally would manufacture an outage the vendor was not causing.
    """
    expiry = jwt_expiry(token)
    if expiry is None:
        return None
    return expiry < datetime.now(timezone.utc)
