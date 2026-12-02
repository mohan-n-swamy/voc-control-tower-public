"""M16 Phase 1c — HMAC-SHA256 verifier for the CAPA-Wizard inbound webhook.

Shared-secret authentication between the CAPA Wizard service and
voc-complaints-api `/v1/voc/webhook/capa-completed`. X-Internal-Key
is not used here because CAPA Wizard runs outside the trust zone of
the internal-API-key fleet.

Constant-time comparison via hmac.compare_digest (defeats timing
side-channels on signature mismatch).

Spec: docs/plans/m16-voc-complaints-stage1.md §7 line 512 + §7.1a
(capa_completed auto-emission). Env: CAPA_WEBHOOK_HMAC_SECRET.
"""

from __future__ import annotations

import hashlib
import hmac
import os


def verify_capa_signature(body_bytes: bytes, signature_header: str | None) -> bool:
    """Return True iff `signature_header` is a valid HMAC-SHA256 of
    `body_bytes` under the shared secret CAPA_WEBHOOK_HMAC_SECRET.

    Expected header format: "sha256=<hex-digest>" (GitHub-style).

    Returns False (never raises) on any of: secret env missing, header
    missing/empty, prefix missing, digest mismatch.
    """
    secret = os.environ.get("CAPA_WEBHOOK_HMAC_SECRET", "")
    if not secret:
        return False
    if not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False
    received = signature_header[len("sha256=") :]
    expected = hmac.new(
        secret.encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()
    # Constant-time comparison — guards against signature-timing attacks.
    return hmac.compare_digest(expected, received)


__all__ = ["verify_capa_signature"]
