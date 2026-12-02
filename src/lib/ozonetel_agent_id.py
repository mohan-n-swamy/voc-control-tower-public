"""VOC-user → TelephonyProvider agentID resolution.

Resolution order (specs/203, mig 170):
  1. DB — active row in voc_complaints.TelephonyProvider_agent (admin-maintained via
     auth_gate /admin/rbac/TelephonyProvider-agents/*). Requires a cursor, so this
     path is only taken by resolve_agent_id_db().
  2. Env — TelephonyProvider_AGENT_ID_MAP (JSON {email: agentID}), kept as an
     emergency escape hatch for agents whose agentID != prefix when the DB
     row is missing/inactive.
  3. Prefix — email local-part (NEEDS_LIVE_WIRE: verify against a real
     agentID per specs/203 prd §2).

The earlier "bounded static map — NOT a DB table" lock (Mohan 2026-07-22)
was REVERSED by Mohan the same day: agent churn demands admin maintenance
without a redeploy, so the map is now the mig-170 table. resolve_agent_id()
stays pure (env + prefix only, no DB) for callers without a connection;
the dial route uses resolve_agent_id_db() and audits which source resolved.
"""

from __future__ import annotations

import json
import os
from typing import Any, Optional


def _agent_id_map() -> dict[str, str]:
    raw = os.environ.get("TelephonyProvider_AGENT_ID_MAP", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"TelephonyProvider_AGENT_ID_MAP is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("TelephonyProvider_AGENT_ID_MAP must be a JSON object {email: agentID}")
    return {str(k): str(v) for k, v in parsed.items()}


def _normalize_email(actor_email: str) -> str:
    email = (actor_email or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError(f"actor_email is not a valid email: {actor_email!r}")
    return email


def _prefix(email: str) -> str:
    local = email.split("@", 1)[0]
    if not local:
        raise ValueError(f"actor_email has empty local-part: {email!r}")
    return local


def resolve_agent_id(actor_email: str) -> str:
    """Resolve a VOC actor email to its TelephonyProvider agentID. Never returns silently-wrong.

    Pure (no DB): env override → email local-part. Callers with a connection
    should prefer resolve_agent_id_db() so the admin-maintained table wins.
    """
    email = _normalize_email(actor_email)
    override = _agent_id_map().get(email)
    if override:
        return override
    return _prefix(email)


def lookup_agent_id_db(cur: Any, actor_email: str) -> Optional[str]:
    """Return the active TelephonyProvider_agent_id for the email, or None.

    `cur` is any DBAPI-ish cursor (execute/fetchone) so tests can fake it.
    """
    email = _normalize_email(actor_email)
    cur.execute(
        """
        SELECT TelephonyProvider_agent_id
          FROM voc_complaints.TelephonyProvider_agent
         WHERE email = %s
           AND active
        """,
        (email,),
    )
    row = cur.fetchone()
    if row and row[0]:
        return str(row[0])
    return None


def resolve_agent_id_db(cur: Any, actor_email: str) -> tuple[str, str]:
    """DB-aware resolution: table → env map → email local-part.

    Returns (agent_id, source) where source is 'db' | 'env' | 'prefix' so the
    caller can log/audit which layer resolved. Raises ValueError on a
    malformed email, same as resolve_agent_id().
    """
    email = _normalize_email(actor_email)
    agent_id = lookup_agent_id_db(cur, email)
    if agent_id:
        return agent_id, "db"
    override = _agent_id_map().get(email)
    if override:
        return override, "env"
    return _prefix(email), "prefix"
