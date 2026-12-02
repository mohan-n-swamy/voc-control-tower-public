"""M16 Phase 1b — auto-action emission helper.

Every mutation endpoint MUST INSERT exactly one `case_action` row inside
the SAME transaction as the case-row UPDATE. If the UPDATE rolls back,
the audit row doesn't exist. Conversely, every accepted mutation
produces exactly one audit row (no partial state).

Spec: docs/plans/m16-voc-complaints-stage1.md §7.1a.

Usage:
    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute("UPDATE voc_complaints.case SET ... WHERE voc_case_id=%s", ...)
            emit_action(
                cur,
                voc_case_id=voc_case_id,
                action_type="status_changed",
                actor=actor_email,
                actor_role="associate",
                from_value={"pipeline_status": old},
                to_value={"pipeline_status": new},
            )
"""

from __future__ import annotations

import json
from typing import Any, Optional

# Mirror CHECK constraint enum from mig 076 + added in subsequent migs.
# Update only when adding to the DB CHECK at the same time.
ALLOWED_ACTION_TYPES: frozenset[str] = frozenset(
    {
        "ingested",
        "status_changed",
        "assigned",
        "unassigned",
        "pre_call_enrichment_viewed",
        "classification_edited",
        "summary_edited",
        "corrective_action_edited",
        "preventive_action_edited",
        "immediate_corrective_action_edited",
        "customer_sentiment_recorded",
        "investigation_notes_edited",
        "sheet_appended",
        "call_attempted",
        "call_completed",
        "email_sent",
        "capa_handoff_started",
        "capa_completed",
        "customer_promised",
        "llm_rerun",
        "transcript_edited",
        "reveal_pii",
        "reopened",
        "penalty_imposed",
        "pip_issued",
        "bip_issued",
        "deroster_triggered",
        "training_assigned",
        "specialist_terminated",
        "freshdesk_status_changed",
        "external_email_dispatched",
        "refund_issued",
        "recollection_scheduled",
        "retest_offered",
        "escalated_to_supervisor",
        "external_custom",
        "request_id_linked",
        "customer_linked",
        "specialist_linked",
        "TelephonyProvider_s3_attached",
        "recording_transcribed",
        "call_summary_generated",
        "rca_edited",
        "rca_completed",
        "sheet_reconciled",
        "click_to_call_requested",
        "request_id_parsed",
        "dossier_synthesized",
        "fetch_calls_auto",
    }
)

ALLOWED_ACTOR_ROLES: frozenset[str] = frozenset(
    {
        "associate",
        "reviewer",
        "approver",
        "hmo",
        "system",
        "reflector",
    }
)


def _to_jsonb(value: Any) -> Optional[str]:
    """Serialize a dict/list to a JSON string for psycopg-jsonb binding.

    psycopg3 binds str→jsonb when the target column is JSONB; explicit
    json.dumps avoids "can't adapt type 'dict'" surprises.
    """
    if value is None:
        return None
    return json.dumps(value, default=str)


def emit_action(
    cur,
    *,
    voc_case_id: int,
    action_type: str,
    actor: str,
    actor_role: Optional[str] = None,
    from_value: Optional[dict[str, Any]] = None,
    to_value: Optional[dict[str, Any]] = None,
    notes: Optional[str] = None,
    external_event_id: Optional[str] = None,
    external_source: Optional[str] = None,
) -> int:
    """Insert one `voc_complaints.case_action` row. Returns action_id.

    MUST be called inside an open transaction (caller controls TX).

    Args:
        cur: psycopg cursor on an open connection.
        voc_case_id: PK of the case being mutated.
        action_type: one of ALLOWED_ACTION_TYPES (server-side guard).
        actor: email or system identity (e.g. 'operator@ops.example.org'
               or 'voc_orchestrator' or 'reflector:penalty').
        actor_role: one of ALLOWED_ACTOR_ROLES (NULL = legacy).
        from_value: column-delta JSONB (before state).
        to_value: column-delta JSONB (after state).
        notes: free-form audit annotation.
        external_event_id: natural-key from source module (Phase 1c
            reflector — UNIQUE-on for idempotency).
        external_source: source-module slug for reflected events.

    Returns:
        Inserted action_id.

    Raises:
        ValueError if action_type or actor_role is not in the allowlist.
    """
    if action_type not in ALLOWED_ACTION_TYPES:
        raise ValueError(
            f"Unknown action_type={action_type!r}. " f"Allowed (sample): {sorted(list(ALLOWED_ACTION_TYPES)[:8])}..."
        )
    if actor_role is not None and actor_role not in ALLOWED_ACTOR_ROLES:
        raise ValueError(f"Unknown actor_role={actor_role!r}. " f"Allowed: {sorted(ALLOWED_ACTOR_ROLES)}")
    if not actor or not actor.strip():
        raise ValueError("actor is required (email or system identity)")

    cur.execute(
        """
        INSERT INTO voc_complaints.case_action
            (voc_case_id, action_type, actor, actor_role,
             from_value, to_value, notes,
             external_event_id, external_source)
        VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
        RETURNING action_id
        """,
        (
            voc_case_id,
            action_type,
            actor,
            actor_role,
            _to_jsonb(from_value),
            _to_jsonb(to_value),
            notes,
            external_event_id,
            external_source,
        ),
    )
    row = cur.fetchone()
    return row[0] if row else 0


def emit_action_idempotent(
    cur,
    *,
    voc_case_id: int,
    action_type: str,
    actor: str,
    external_event_id: str,
    external_source: str,
    actor_role: str = "reflector",
    from_value: Optional[dict[str, Any]] = None,
    to_value: Optional[dict[str, Any]] = None,
    notes: Optional[str] = None,
) -> Optional[int]:
    """Idempotent emit for Phase 1c reflector worker.

    Uses UNIQUE (voc_case_id, action_type, external_event_id) partial
    index → INSERT ... ON CONFLICT DO NOTHING. Returns action_id on
    insert, None if already mirrored.
    """
    if action_type not in ALLOWED_ACTION_TYPES:
        raise ValueError(f"Unknown action_type={action_type!r}")

    cur.execute(
        """
        INSERT INTO voc_complaints.case_action
            (voc_case_id, action_type, actor, actor_role,
             from_value, to_value, notes,
             external_event_id, external_source)
        VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
        ON CONFLICT (voc_case_id, action_type, external_event_id)
        WHERE external_event_id IS NOT NULL
        DO NOTHING
        RETURNING action_id
        """,
        (
            voc_case_id,
            action_type,
            actor,
            actor_role,
            _to_jsonb(from_value),
            _to_jsonb(to_value),
            notes,
            external_event_id,
            external_source,
        ),
    )
    row = cur.fetchone()
    return row[0] if row else None


__all__ = [
    "ALLOWED_ACTION_TYPES",
    "ALLOWED_ACTOR_ROLES",
    "emit_action",
    "emit_action_idempotent",
]
