"""Notify the badge admin that a request is waiting.

Mail does not grant. Failure is logged and the request row stays pending
so the admin UI remains the source of truth.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger("people-api.badges.mail")

DEFAULT_ADMIN = "operator@ops.example.org"


def admin_email() -> str:
    return os.getenv("PEOPLE_BADGE_ADMIN_EMAIL", DEFAULT_ADMIN).strip().lower()


def notify_badge_admin(subject: str, body: str) -> bool:
    """Best-effort ping. Returns True only when a configured dispatcher accepts.

    PEOPLE_BADGE_MAIL_URL, when set, is POSTed JSON {to, subject, body}.
    Unset (the default) logs the ping and returns False — the queue still
    holds the request.
    """
    to = admin_email()
    url = (os.getenv("PEOPLE_BADGE_MAIL_URL") or "").strip()
    if not url:
        logger.info("badge request queued for %s (no PEOPLE_BADGE_MAIL_URL): %s", to, subject)
        return False
    payload = json.dumps({"to": to, "subject": subject, "body": body}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            ok = 200 <= getattr(resp, "status", 200) < 300
            if not ok:
                logger.warning("badge mail dispatcher returned %s", getattr(resp, "status", "?"))
            return ok
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("badge mail ping failed: %s", exc)
        return False
