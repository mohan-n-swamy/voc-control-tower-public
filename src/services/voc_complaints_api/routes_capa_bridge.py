"""Durable VoC -> CAPA Wizard export intent and read-only echo routes.

The request transaction never calls CAPA Wizard.  Workers deliver the frozen
payload later, so closure capture and export intent commit or roll back together.
"""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from psycopg.types.json import Jsonb

from src.lib.capa_wizard_client import canonical_payload_hash, idempotency_key_for_case
from src.services.voc_complaints_api.audit import emit_action
from src.services.voc_complaints_api.deps import get_strict_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes import _row_to_dict
from src.services.voc_complaints_api.schemas_capa import (
    CapaExportRequest,
    CapaExportResponse,
    CapaFallbackResponse,
    CapaLifecycleResponse,
    CapaReadResponse,
    CapaRetryResponse,
)
from src.services.voc_complaints_api.state_machine import assert_capa_launchable
from src.shared.auth_gate import AccessContext, mask_pii_for_tier, require_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_capa_bridge"])

_SNAPSHOT_STALE_AFTER_SECONDS = 60
_INTERNAL_EMAIL_SUFFIXES = ("@ops.example.org", "@priority_pass.in")
_BUSINESS_TIMEZONE = ZoneInfo("Asia/Kolkata")


def bridge_enabled() -> bool:
    """Fail-closed feature flag. Missing/unknown values are disabled."""

    return os.environ.get("CAPA_BRIDGE_ENABLED", "0").strip() == "1"


def snapshot_stale_after_seconds() -> int:
    """Configured read-model freshness threshold with a safe bounded fallback."""

    raw = os.environ.get("CAPA_BRIDGE_SYNC_STALE_SECONDS", str(_SNAPSHOT_STALE_AFTER_SECONDS))
    try:
        value = int(raw)
    except ValueError:
        return _SNAPSHOT_STALE_AFTER_SECONDS
    return min(3600, max(30, value))


def _delivery_message(enabled: bool) -> str:
    if enabled:
        return "CAPA bridge delivery enabled; durable worker delivery pending"
    return "CAPA bridge delivery disabled by CAPA_BRIDGE_ENABLED=0; use Pending CAPA Sheet fallback"


def _require_bridge_enabled() -> None:
    """Reject new delivery state while the bridge is intentionally off."""

    if not bridge_enabled():
        raise HTTPException(
            status_code=503,
            detail={
                "code": "bridge_disabled",
                "message": "CAPA bridge is disabled; use the Pending CAPA Sheet fallback",
            },
        )


def _build_export_payload(
    case: dict[str, Any],
    body: CapaExportRequest,
    actor_email: str,
) -> dict[str, Any]:
    """Map one locked case + closure request to the frozen v1 contract."""

    summary = str(case.get("summary") or case.get("capa_summary") or "").strip()
    received_at = case.get("received_at")
    if not summary:
        raise HTTPException(status_code=422, detail="case summary is required before CAPA export")
    if not isinstance(received_at, datetime):
        raise HTTPException(status_code=422, detail="case received_at is required before CAPA export")

    assigned_to = case.get("assigned_to")
    assigned_email = assigned_to.strip().lower() if isinstance(assigned_to, str) else ""
    author_email = (
        assigned_email
        if (
            assigned_email.count("@") == 1
            and not any(character.isspace() for character in assigned_email)
            and assigned_email.endswith(_INTERNAL_EMAIL_SUFFIXES)
        )
        else actor_email.strip().lower()
    )
    finalized_amount = case.get("capa_penalty_amount_inr")
    if (
        finalized_amount is not None
        and body.monetary_impact is not None
        and float(finalized_amount) != float(body.monetary_impact)
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "finalized_penalty_mismatch",
                "field": "monetary_impact",
                "message": "Export monetary impact differs from finalized verdict truth",
            },
        )
    finalized_points = case.get("capa_penalty_points_applied")
    if (
        finalized_points is not None
        and body.penalty_points_applied is not None
        and finalized_points != body.penalty_points_applied
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "finalized_penalty_mismatch",
                "field": "penalty_points_applied",
                "message": "Export penalty points differ from finalized verdict truth",
            },
        )
    penalty_amount = finalized_amount if finalized_amount is not None else body.monetary_impact
    penalty_points = finalized_points if finalized_points is not None else body.penalty_points_applied
    recording_url = case.get("manual_TelephonyProvider_s3_url") or body.recording_url
    initial_actions: list[dict[str, Any]] = []
    if body.preventive_action_proposed:
        initial_actions.append(
            {
                "type": "PREVENTION",
                "action": body.preventive_action_proposed,
                "owner_email": body.capa_owner_email,
                "due_date": body.capa_due_date.isoformat(),
            }
        )

    five_why = None
    if body.root_cause_draft:
        five_why = {
            "sequence": 1,
            "answer": body.root_cause_draft,
            "depth_assessment": body.root_cause_depth,
        }

    return {
        "contract_version": "voc-capa-bridge.v1",
        "source": "voc-control-tower",
        "voc_case_id": case["voc_case_id"],
        "voc_ticket_ids": [f"VOC-{case['voc_case_id']}"],
        "summary": summary,
        "incident_date": received_at.date().isoformat(),
        "department": body.department,
        "author_email": author_email,
        "customers_affected": body.customers_affected,
        "detection_time": (
            (received_at if received_at.tzinfo else received_at.replace(tzinfo=timezone.utc))
            .astimezone(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        ),
        "monetary_impact": penalty_amount,
        "sla_breaches": body.sla_breaches,
        "review_mode": "GUIDED" if body.is_systemic else "QUICK_FILL",
        "line_head_email": body.capa_owner_email,
        "due_date": body.capa_due_date.isoformat(),
        "source_context": {
            "corrective_action_taken": body.corrective_action_taken,
            "iap_action_applied": body.iap_action_applied,
            "penalty_type": case.get("capa_penalty_type"),
            "penalty_points_applied": penalty_points,
            "evidence_excerpt": case.get("capa_evidence_excerpt"),
            "verdict_summary": str(case.get("capa_summary") or "").strip(),
            "clarity_verdict": str(case.get("clarity_verdict") or "").strip(),
        },
        "initial_action_items": initial_actions,
        "initial_five_why_seed": five_why,
        "evidence": {
            "transcript_url": body.transcript_url,
            "recording_url": recording_url,
            "additional_links": body.supporting_evidence_links,
        },
    }


def _select_case_for_export(cur, voc_case_id: int) -> dict[str, Any]:
    cur.execute(
        """
        SELECT voc_case_id, source_pk, ticket_id, summary, capa_summary,
               received_at, pipeline_status, assigned_to, clarity_verdict,
               capa_penalty_type, capa_penalty_amount_inr,
               capa_penalty_points_applied, capa_evidence_excerpt,
               manual_TelephonyProvider_s3_url, capa_handoff_id
        FROM voc_complaints.case
        WHERE voc_case_id = %s
        FOR UPDATE
        """,
        (voc_case_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")
    return _row_to_dict(cur, row)


def _select_outbox(cur, voc_case_id: int, *, for_update: bool = False) -> Optional[dict[str, Any]]:
    cur.execute(
        """
        SELECT state, idempotency_key, payload_hash,
               attempts, next_attempt_at, last_error,
               requested_at, delivered_at
        FROM voc_complaints.capa_export_outbox
        WHERE voc_case_id = %s
        """
        + (" FOR UPDATE" if for_update else ""),
        (voc_case_id,),
    )
    row = cur.fetchone()
    return _row_to_dict(cur, row) if row is not None else None


def _select_link(cur, voc_case_id: int) -> Optional[dict[str, Any]]:
    cur.execute(
        """
        SELECT capa_id, capa_number, capa_url, linked_at, remote_updated_at
        FROM voc_complaints.capa_link
        WHERE voc_case_id = %s
        """,
        (voc_case_id,),
    )
    row = cur.fetchone()
    return _row_to_dict(cur, row) if row is not None else None


def _select_snapshot(cur, voc_case_id: int) -> Optional[dict[str, Any]]:
    cur.execute(
        """
        SELECT payload, synced_at, last_error, last_error_at
        FROM voc_complaints.capa_snapshot
        WHERE voc_case_id = %s
        """,
        (voc_case_id,),
    )
    row = cur.fetchone()
    return _row_to_dict(cur, row) if row is not None else None


def _select_fallback_queued(cur, voc_case_id: int) -> bool:
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM voc_complaints.sheet_write_queue
            WHERE voc_case_id = %s AND target_tab = 'pending_capa'
        )
        """,
        (voc_case_id,),
    )
    row = cur.fetchone()
    return bool(row and row[0])


def _response_link(link: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    return link


def fetch_capa_read_model(voc_case_id: int, *, ensure_case: bool = True) -> dict[str, Any]:
    """Read the last good local snapshot. Never contacts CAPA Wizard."""

    now = datetime.now(timezone.utc)
    case_state: dict[str, Any] = {}
    fallback_queued = False
    with pg_conn() as conn:
        with conn.cursor() as cur:
            if ensure_case:
                cur.execute(
                    """
                    SELECT clarity_verdict, capa_summary, capa_handoff_id
                    FROM voc_complaints.case
                    WHERE voc_case_id = %s
                    """,
                    (voc_case_id,),
                )
                case_row = cur.fetchone()
                if case_row is None:
                    raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")
                case_state = _row_to_dict(cur, case_row)
                fallback_queued = _select_fallback_queued(cur, voc_case_id)
            export = _select_outbox(cur, voc_case_id)
            link = _select_link(cur, voc_case_id)
            snapshot_row = _select_snapshot(cur, voc_case_id) if link else None

    synced_at = snapshot_row.get("synced_at") if snapshot_row else None
    age_seconds: Optional[int] = None
    stale = False
    if isinstance(synced_at, datetime):
        if synced_at.tzinfo is None:
            synced_at = synced_at.replace(tzinfo=timezone.utc)
        age_seconds = max(0, int((now - synced_at).total_seconds()))
        stale = age_seconds > snapshot_stale_after_seconds()
    elif link is not None:
        stale = True

    enabled = bridge_enabled()
    verdict_ready = bool(case_state.get("clarity_verdict")) and bool(str(case_state.get("capa_summary") or "").strip())
    legacy_reconciliation_required = bool(
        not enabled and export is None and link is None and case_state.get("capa_handoff_id") and not fallback_queued
    )
    return {
        "voc_case_id": voc_case_id,
        "linked": link is not None,
        "delivery_enabled": enabled,
        "delivery_message": _delivery_message(enabled),
        "export": export,
        "link": _response_link(link),
        "snapshot": snapshot_row.get("payload") if snapshot_row else None,
        "snapshot_stale": stale,
        "snapshot_age_seconds": age_seconds,
        "snapshot_synced_at": synced_at,
        "snapshot_error": snapshot_row.get("last_error") if snapshot_row else None,
        "snapshot_error_at": snapshot_row.get("last_error_at") if snapshot_row else None,
        "fallback_available": bool(
            not enabled
            and verdict_ready
            and export is None
            and link is None
            and not case_state.get("capa_handoff_id")
            and not fallback_queued
        ),
        "fallback_queued": fallback_queued,
        "fallback_reconciliation_required": legacy_reconciliation_required,
    }


# pii-mask: not-applicable — response contains CAPA status and internal identifiers only
@router.post(
    "/case/{voc_case_id}/capa-export",
    response_model=CapaExportResponse,
    summary="Atomically capture closure inputs and queue one CAPA export intent",
    dependencies=[
        Depends(require_internal_key),
        Depends(get_strict_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def export_capa(
    body: CapaExportRequest,
    request: Request,
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_strict_ctx),
) -> dict[str, Any]:
    _require_bridge_enabled()
    enabled = True
    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            case = _select_case_for_export(cur, voc_case_id)
            assert_capa_launchable(case["pipeline_status"])
            if not case.get("clarity_verdict") or not str(case.get("capa_summary") or "").strip():
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "verdict_required",
                        "message": "Finalize clarity and verdict summary before CAPA export",
                    },
                )
            payload = _build_export_payload(case, body, ctx.email)
            payload_hash = canonical_payload_hash(payload)
            idempotency_key = idempotency_key_for_case(voc_case_id)
            existing = _select_outbox(cur, voc_case_id, for_update=True)
            link = _select_link(cur, voc_case_id)

            if existing is None and link is not None:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "canonical_capa_exists",
                        "message": "Canonical CAPA link already exists; new export refused",
                    },
                )
            if existing is None and link is None and case.get("capa_handoff_id"):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "legacy_capa_reconciliation_required",
                        "message": (
                            "Legacy CAPA handoff exists without a canonical bridge record; "
                            "reconcile it before export"
                        ),
                    },
                )

            if existing is not None:
                if existing["payload_hash"] != payload_hash:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "idempotency_conflict",
                            "message": "CAPA export already exists with a different canonical payload",
                        },
                    )
                replayed = True
            else:
                cur.execute(
                    """
                    UPDATE voc_complaints.case
                    SET capa_department = %s,
                        capa_is_systemic = %s,
                        corrective_action = %s,
                        preventive_action = %s,
                        capa_root_cause_draft = %s,
                        capa_root_cause_depth = %s,
                        capa_supporting_evidence_links = %s,
                        capa_owner_email = %s,
                        capa_due_date = %s,
                        capa_customers_affected = %s,
                        capa_monetary_impact = %s,
                        capa_sla_breaches = %s,
                        capa_iap_action_applied = %s,
                        capa_penalty_points_applied = %s,
                        capa_auto_export = %s,
                        capa_corrective_action_captured_at = NOW(),
                        last_human_edit_at = NOW(),
                        last_action_at = NOW()
                    WHERE voc_case_id = %s
                    """,
                    (
                        body.department,
                        body.is_systemic,
                        body.corrective_action_taken,
                        body.preventive_action_proposed,
                        body.root_cause_draft,
                        body.root_cause_depth,
                        Jsonb(body.supporting_evidence_links),
                        body.capa_owner_email,
                        body.capa_due_date,
                        body.customers_affected,
                        payload["monetary_impact"],
                        body.sla_breaches,
                        body.iap_action_applied,
                        payload["source_context"]["penalty_points_applied"],
                        False,
                        voc_case_id,
                    ),
                )
                if cur.rowcount != 1:
                    raise RuntimeError("VoC case changed before CAPA export persistence")
                cur.execute(
                    """
                    INSERT INTO voc_complaints.capa_export_outbox
                        (voc_case_id, idempotency_key, payload_hash, payload, state,
                         requested_by, request_id)
                    VALUES (%s, %s, %s, %s, 'pending', %s, %s)
                    """,
                    (
                        voc_case_id,
                        idempotency_key,
                        payload_hash,
                        Jsonb(payload),
                        ctx.email,
                        request.headers.get("X-Request-Id") or str(uuid.uuid4()),
                    ),
                )
                emit_action(
                    cur,
                    voc_case_id=voc_case_id,
                    action_type="capa_handoff_started",
                    actor=ctx.email,
                    actor_role="associate",
                    to_value={
                        "idempotency_key": idempotency_key,
                        "payload_hash": payload_hash,
                        "delivery_enabled": enabled,
                    },
                    notes=_delivery_message(enabled),
                )
                existing = _select_outbox(cur, voc_case_id)
                replayed = False

    return {
        "voc_case_id": voc_case_id,
        "replayed": replayed,
        "delivery_enabled": enabled,
        "delivery_message": _delivery_message(enabled),
        "export": existing,
        "link": _response_link(link),
    }


# pii-mask: not-applicable — mutation returns queue acknowledgement and internal identifiers only
@router.post(
    "/case/{voc_case_id}/capa-fallback",
    response_model=CapaFallbackResponse,
    summary="Queue the legacy Pending CAPA Sheet fallback while bridge delivery is off",
    dependencies=[
        Depends(require_internal_key),
        Depends(get_strict_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def queue_capa_fallback(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_strict_ctx),
) -> dict[str, Any]:
    if bridge_enabled():
        raise HTTPException(
            status_code=409,
            detail={
                "code": "bridge_enabled",
                "message": "Pending CAPA Sheet fallback is disabled while canonical delivery is enabled",
            },
        )

    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            case = _select_case_for_export(cur, voc_case_id)
            assert_capa_launchable(case["pipeline_status"])
            export = _select_outbox(cur, voc_case_id, for_update=True)
            link = _select_link(cur, voc_case_id)
            if export is not None or link is not None:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "canonical_capa_exists",
                        "message": "Canonical CAPA export or link already exists; fallback refused",
                    },
                )

            fallback_queued = _select_fallback_queued(cur, voc_case_id)
            if case.get("capa_handoff_id") and not fallback_queued:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "legacy_capa_reconciliation_required",
                        "message": (
                            "Legacy CAPA handoff exists without a recorded Sheet queue row; "
                            "manual reconciliation required"
                        ),
                    },
                )

            if not case.get("clarity_verdict") or not str(case.get("capa_summary") or "").strip():
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "verdict_required",
                        "message": "Finalize clarity and verdict summary before CAPA fallback",
                    },
                )

            handoff_id = str(case.get("capa_handoff_id") or f"CAPA-{voc_case_id}-sheet")
            cur.execute(
                """
                UPDATE voc_complaints.case
                SET capa_handoff_id = COALESCE(capa_handoff_id, %s),
                    capa_handoff_at = COALESCE(capa_handoff_at, NOW()),
                    last_human_edit_at = NOW(),
                    last_action_at = NOW()
                WHERE voc_case_id = %s
                """,
                (handoff_id, voc_case_id),
            )
            if cur.rowcount != 1:
                raise RuntimeError("VoC case changed before CAPA fallback persistence")

            enqueued = False
            if not fallback_queued:
                cur.execute(
                    """
                    INSERT INTO voc_complaints.sheet_write_queue
                        (voc_case_id, enqueued_at, target_tab)
                    SELECT %s, NOW(), 'pending_capa'
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM voc_complaints.sheet_write_queue
                        WHERE voc_case_id = %s AND target_tab = 'pending_capa'
                    )
                    ON CONFLICT (voc_case_id, target_tab)
                        WHERE appended_at IS NULL
                    DO NOTHING
                    RETURNING queue_id
                    """,
                    (voc_case_id, voc_case_id),
                )
                enqueued = cur.fetchone() is not None
            emit_action(
                cur,
                voc_case_id=voc_case_id,
                action_type="capa_handoff_started",
                actor=ctx.email,
                actor_role="associate",
                to_value={
                    "capa_handoff_id": handoff_id,
                    "sheet_enqueued": enqueued,
                    "target_tab": "pending_capa",
                    "fallback_recovery": True,
                },
                notes=(
                    "Legacy Pending CAPA Sheet fallback queued after bridge rollback"
                    if enqueued
                    else "Legacy Pending CAPA Sheet fallback already recorded"
                ),
            )

    return {
        "voc_case_id": voc_case_id,
        "enqueued": enqueued,
        "fallback_queued": True,
        "capa_handoff_id": handoff_id,
        "target_tab": "pending_capa",
    }


# pii-mask: not-applicable — response contains retry status and internal identifiers only
@router.post(
    "/case/{voc_case_id}/capa-export/retry",
    response_model=CapaRetryResponse,
    summary="Explicitly requeue a retryable or dead CAPA export",
    dependencies=[
        Depends(require_internal_key),
        Depends(get_strict_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def retry_capa_export(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_strict_ctx),
) -> dict[str, Any]:
    _require_bridge_enabled()
    enabled = True
    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            _select_case_for_export(cur, voc_case_id)
            export = _select_outbox(cur, voc_case_id, for_update=True)
            if export is None:
                raise HTTPException(status_code=404, detail="no CAPA export intent exists for this case")
            state = export["state"]
            if state == "delivered":
                raise HTTPException(status_code=409, detail="CAPA export is already delivered")
            if state == "delivering":
                raise HTTPException(status_code=409, detail="CAPA export is currently being delivered")
            retried = state in {"retry", "dead"}
            if retried:
                cur.execute(
                    """
                    UPDATE voc_complaints.capa_export_outbox
                    SET state = 'pending', attempts = 0, next_attempt_at = NOW(),
                        last_error = NULL, locked_at = NULL, locked_by = NULL,
                        updated_at = NOW()
                    WHERE voc_case_id = %s
                    """,
                    (voc_case_id,),
                )
                emit_action(
                    cur,
                    voc_case_id=voc_case_id,
                    action_type="capa_handoff_started",
                    actor=ctx.email,
                    actor_role="associate",
                    to_value={"manual_retry": True, "delivery_enabled": enabled},
                    notes="Manual CAPA export retry requested. " + _delivery_message(enabled),
                )
                export = _select_outbox(cur, voc_case_id)

    return {
        "voc_case_id": voc_case_id,
        "retried": retried,
        "delivery_enabled": enabled,
        "delivery_message": _delivery_message(enabled),
        "export": export,
    }


@router.get(
    "/case/{voc_case_id}/capa",
    response_model=CapaReadResponse,
    summary="Read canonical CAPA link and last good local snapshot",
    dependencies=[Depends(require_internal_key), Depends(get_strict_ctx)],
)
def read_capa(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_strict_ctx),
) -> dict[str, Any]:
    return mask_pii_for_tier(fetch_capa_read_model(voc_case_id), ctx.tier)


def build_lifecycle(
    *,
    voc_case_id: int,
    received_at: Optional[datetime],
    call_completed_at: Optional[datetime],
    corrective_captured_at: Optional[datetime],
    due_date: Optional[date],
    preventive_action_published_at: Optional[datetime],
    all_actions_closed_at: Optional[datetime],
    breached_at: Optional[datetime],
    normalized_status: Optional[str] = None,
) -> dict[str, Any]:
    is_closed = normalized_status == "CLOSED" or (normalized_status is None and all_actions_closed_at is not None)
    if due_date is None:
        due_state = "NOT_APPLICABLE"
    elif is_closed and all_actions_closed_at is not None:
        closed_business_date = all_actions_closed_at.astimezone(_BUSINESS_TIMEZONE).date()
        due_state = "CLOSED_LATE" if closed_business_date > due_date else "CLOSED_ON_TIME"
    elif breached_at is not None:
        due_state = "OPEN_BREACHED"
    else:
        due_state = "OPEN_ON_TRACK"

    return {
        "voc_case_id": voc_case_id,
        "due_date": due_date,
        "due_state": due_state,
        "breached_at": breached_at,
        "milestones": [
            {"key": "complaint_received", "occurred_at": received_at},
            {"key": "customer_call", "occurred_at": call_completed_at},
            {"key": "corrective_action_captured", "occurred_at": corrective_captured_at},
            {"key": "preventive_action_published", "occurred_at": preventive_action_published_at},
            {"key": "all_capa_actions_closed", "occurred_at": all_actions_closed_at},
        ],
    }


@router.get(
    "/case/{voc_case_id}/capa/lifecycle",
    response_model=CapaLifecycleResponse,
    summary="Read minimal complaint-to-CAPA lifecycle and due state",
    dependencies=[Depends(require_internal_key), Depends(get_strict_ctx)],
)
def read_capa_lifecycle(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_strict_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT received_at, call_completed_at,
                       capa_corrective_action_captured_at,
                       CASE
                           WHEN l.voc_case_id IS NULL THEN c.capa_due_date
                           ELSE l.remote_due_date
                       END AS authoritative_due_date,
                       l.remote_status,
                       l.preventive_action_published_at,
                       l.all_actions_closed_at,
                       l.breached_at
                FROM voc_complaints.case AS c
                LEFT JOIN voc_complaints.capa_link AS l USING (voc_case_id)
                WHERE c.voc_case_id = %s
                """,
                (voc_case_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")
            case = _row_to_dict(cur, row)

    payload = build_lifecycle(
        voc_case_id=voc_case_id,
        received_at=case.get("received_at"),
        call_completed_at=case.get("call_completed_at"),
        corrective_captured_at=case.get("capa_corrective_action_captured_at"),
        due_date=case.get("authoritative_due_date"),
        preventive_action_published_at=case.get("preventive_action_published_at"),
        all_actions_closed_at=case.get("all_actions_closed_at"),
        breached_at=case.get("breached_at"),
        normalized_status=case.get("remote_status"),
    )
    return mask_pii_for_tier(payload, ctx.tier)


__all__ = [
    "bridge_enabled",
    "build_lifecycle",
    "export_capa",
    "fetch_capa_read_model",
    "read_capa",
    "read_capa_lifecycle",
    "queue_capa_fallback",
    "retry_capa_export",
    "router",
    "snapshot_stale_after_seconds",
]
