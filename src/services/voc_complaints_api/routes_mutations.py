"""voc_complaints_api mutation routes — M16 Phase 1b.

13 endpoints (12 mutations + 0 reads — reads live in routes.py). All
gated by X-Internal-Key. Connects as `voc_orchestrator` (column-level
UPDATE allowlist granted by mig 076 lines 348-372).

Invariants (every mutation):
- SAME TX for case UPDATE + case_action INSERT (rollback together).
- SELECT ... FOR UPDATE on the case row to serialize concurrent edits.
- 404 if voc_case_id not found; 409 on transition violation; 422 on
  bad body.
- Human audit actors come from the authenticated AccessContext. Internal
  service callers may supply X-Actor-Email; otherwise they use the system
  identity.
- Idempotent assign: re-assigning same actor is a no-op (no duplicate
  action row, no 409).

Spec: docs/plans/m16-voc-complaints-stage1.md §7 + §7.1a + §7.2.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response
from prometheus_client import Counter, Histogram
from psycopg.types.json import Jsonb

from src.lib.capa_wizard_client import bridge_enabled as capa_bridge_enabled
from src.lib.ozonetel_agent_id import resolve_agent_id_db
from src.services.voc_complaints_api.audit import emit_action
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes import _CASE_COLS, _row_to_dict
from src.services.voc_complaints_api.schemas import Case
from src.services.voc_complaints_api.schemas_mutations import (
    ALLOWED_CLARITY_VALUES,
    ALLOWED_CUSTOMER_SENTIMENTS,
    ALLOWED_PENALTY_TYPES,
    AssignRequest,
    AttachTelephonyProviderRequest,
    CallAttemptRequest,
    CallCompleteRequest,
    ClickToCallRequest,
    CloseRequest,
    FinalizeVerdictRequest,
    LaunchCapaRequest,
    LinkCustomerRequest,
    LinkSpecialistRequest,
    LinkRequestIdRequest,
    LlmRerunRequest,
    ResolveRequest,
    TransitionRequest,
    UnassignRequest,
)
from src.services.voc_complaints_api.state_machine import (
    ALLOWED_STATUSES,
    assert_assignable,
    assert_capa_launchable,
    assert_closable,
    assert_resolvable,
    assert_transition_allowed,
)
from src.shared.auth_gate import AccessContext, mask_pii_for_tier, require_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_mutations"])
logger = logging.getLogger("voc-complaints-api.mutations")

# --------------------------------------------------------------------------- #
# PATCH allowlist                                                               #
# --------------------------------------------------------------------------- #
# Source of truth: db/migrations/076_voc_complaints_init.sql lines 348-372
# (GRANT UPDATE column list on voc_complaints.case TO voc_orchestrator).
# DB will reject anything outside this list anyway — this frozenset is the
# fail-fast 422 surface at the API boundary so callers get a useful error.
PATCH_ALLOWLIST: frozenset[str] = frozenset(
    {
        # Classification + sentiment + summary
        "pipeline_status",
        "voc_category",
        "voc_subcategory",
        "voc_category_source",
        "voc_category_confidence",
        "summary",
        "sentiment",
        "corrective_action",
        "preventive_action",
        "immediate_corrective_action",
        "customer_sentiment_post_call",
        "customer_promised",
        "investigation_notes",
        "fatal_flag",
        "error_flag",
        "ticket_id",
        # Manual ID linking
        "request_id",
        "customer_id",
        "specialist_id",
        "manual_request_id_entered_at",
        "manual_customer_id_entered_at",
        "manual_specialist_id_entered_at",
        # Manual TelephonyProvider S3 paste
        "manual_TelephonyProvider_s3_url",
        # Clarity verdict + customer-promise + LLM telemetry + capture-issue + undo
        "clarity_verdict",
        "clarity_decided_at",
        "clarity_decided_by",
        "customer_promise_items",
        "llm_cost_usd_total",
        "llm_model",
        "llm_provider",
        "capture_issue_flag",
        "capture_issue_reasons",
        "email_send_undo_until",
        # Assignment + lifecycle
        "assigned_to",
        "assigned_at",
        "pre_call_enrichment_at",
        "call_attempted_at",
        "call_completed_at",
        "resolved_at",
        "closed_at",
        "capa_handoff_id",
        "capa_handoff_at",
        "capa_completed_at",
        "capa_summary",
        "email_sent_at",
        "last_human_edit_at",
        "last_action_at",
        "sheet_appended_at",
        "sheet_appended_row",
        "refreshed_at",
        "version",
    }
)

_JSONB_PATCH_COLUMNS = frozenset({"customer_promise_items", "capture_issue_reasons"})

# Map of PATCH column → preferred action_type (per spec §7.1a). Columns
# not listed here fall through to 'external_custom' with notes.
PATCH_COLUMN_TO_ACTION: dict[str, str] = {
    "voc_category": "classification_edited",
    "voc_subcategory": "classification_edited",
    "voc_category_source": "classification_edited",
    "voc_category_confidence": "classification_edited",
    "summary": "summary_edited",
    "corrective_action": "corrective_action_edited",
    "preventive_action": "preventive_action_edited",
    "immediate_corrective_action": "immediate_corrective_action_edited",
    "investigation_notes": "investigation_notes_edited",
}

# Notes-debounce window (spec §7.1a — one row per 60s window).
NOTES_DEBOUNCE_SECONDS = 60

# LLM rerun throttle (spec §7 / Stage-10 — 3 reruns / 24h).
LLM_RERUN_CAP = 3
LLM_RERUN_WINDOW_HOURS = 24


# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

MUT_COUNTER = Counter(
    "voc_complaints_api_mutations_total",
    "Mutation count by endpoint + status",
    ["endpoint", "status"],
)

MUT_LATENCY = Histogram(
    "voc_complaints_api_mutation_latency_seconds",
    "Mutation latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Dep — actor identity from X-Actor-Email header                                #
# --------------------------------------------------------------------------- #


def actor_identity(
    request: Request,
    x_actor_email: Optional[str] = Header(default=None, alias="X-Actor-Email"),
) -> tuple[str, str]:
    """Return a non-spoofable human actor or an explicit service actor."""

    ctx: Optional[AccessContext] = getattr(request.state, "access_context", None)
    claimed_actor = x_actor_email.strip().lower() if x_actor_email and x_actor_email.strip() else None

    # Browser requests have a real auth-gate identity. Never let the optional
    # audit header override it; reject mismatches so spoof attempts are visible.
    if ctx is not None and ctx.email != "voc-complaints-api-internal":
        authenticated_actor = ctx.email.strip().lower()
        if claimed_actor is not None and claimed_actor != authenticated_actor:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "actor_identity_mismatch",
                    "message": "X-Actor-Email must match the authenticated user",
                },
            )
        return authenticated_actor, "associate"

    # Internal-key callers have no end-user auth identity. They may attribute
    # an action explicitly; absent that, use the stable system principal.
    if claimed_actor is not None:
        return claimed_actor, "associate"
    return "voc_orchestrator", "system"


# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _lock_case_or_404(cur, voc_case_id: int) -> dict[str, Any]:
    """SELECT ... FOR UPDATE on a case row, returning full _CASE_COLS dict.

    Caller is inside an open TX. Raises 404 if row not found.
    """
    cur.execute(
        f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE voc_case_id = %s FOR UPDATE",
        (voc_case_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"voc_case_id={voc_case_id} not found in voc_complaints.case",
        )
    return _row_to_dict(cur, row)


def _read_case(cur, voc_case_id: int) -> dict[str, Any]:
    """Re-read the case AFTER an UPDATE so the response reflects new values."""
    cur.execute(
        f"SELECT {_CASE_COLS} FROM voc_complaints.case " "WHERE voc_case_id = %s",
        (voc_case_id,),
    )
    row = cur.fetchone()
    if row is None:
        # Should never happen — we just locked it. Defensive.
        raise HTTPException(
            status_code=404,
            detail=f"voc_case_id={voc_case_id} disappeared mid-TX",
        )
    return _row_to_dict(cur, row)


def _record_metric(endpoint: str, status: str) -> None:
    MUT_COUNTER.labels(endpoint=endpoint, status=status).inc()


# --------------------------------------------------------------------------- #
# POST /assign                                                                  #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/assign",
    summary="Assign case to an associate",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_assign(
    body: AssignRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity
    new_assignee = body.actor_email.strip()

    with MUT_LATENCY.labels(endpoint="assign").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_status = case["pipeline_status"]
                    curr_assignee = case["assigned_to"]

                    # Idempotent: same actor already assigned → no-op, no audit row.
                    if curr_assignee == new_assignee:
                        _record_metric("assign", "200_noop")
                        return mask_pii_for_tier(case, actor_role)

                    assert_assignable(curr_status, curr_assignee)

                    # Determine new status: bump new/reopened → triaged
                    new_status = curr_status
                    if curr_status in {"new", "reopened"}:
                        assert_transition_allowed(curr_status, "triaged")
                        new_status = "triaged"

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET assigned_to = %s,
                               assigned_at = NOW(),
                               pipeline_status = %s,
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (new_assignee, new_status, voc_case_id),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="assigned",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"assigned_to": curr_assignee},
                        to_value={
                            "assigned_to": new_assignee,
                            "pipeline_status": new_status,
                        },
                    )

                    if new_status != curr_status:
                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type="status_changed",
                            actor=actor,
                            actor_role=actor_role,
                            from_value={"pipeline_status": curr_status},
                            to_value={"pipeline_status": new_status},
                        )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("assign", "4xx")
                raise

    _record_metric("assign", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /transition — generic state-machine-guarded status change                #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/transition",
    summary="Transition pipeline_status (state_machine-guarded; powers S1 drag-to-lane)",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_transition(
    body: TransitionRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    """Generic transition — runs through assert_transition_allowed.

    Distinct from /assign (which forces new/reopened → triaged) and
    from /resolve / /close (which carry side-state like corrective_action).
    Use this for lane shuffles that don't have dedicated mutations —
    e.g. drag-back-to-triaged, manual mark-duplicate, force-reopen.
    """
    actor, actor_role = identity
    target = body.target_status.strip()

    if target in {"resolved", "closed"}:
        _record_metric("transition", "409")
        endpoint = "/resolve" if target == "resolved" else "/close"
        raise HTTPException(
            status_code=409,
            detail=f"Set {target} via POST {endpoint} — required side-state gate applies.",
        )

    if target not in ALLOWED_STATUSES:
        _record_metric("transition", "422")
        raise HTTPException(
            status_code=422,
            detail=(f"target_status={target!r} not in ALLOWED_STATUSES. " f"Allowed: {sorted(ALLOWED_STATUSES)}"),
        )

    with MUT_LATENCY.labels(endpoint="transition").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_status = case["pipeline_status"]

                    # Idempotent: target == current → no-op, no audit row.
                    if curr_status == target:
                        _record_metric("transition", "200_noop")
                        return mask_pii_for_tier(case, actor_role)

                    assert_transition_allowed(curr_status, target)

                    # Surgical UPDATE — only pipeline_status. last_action_at
                    # tracks the touch; specific timestamps (resolved_at,
                    # closed_at) are set by their dedicated routes — keep
                    # this generic path free of side-state writes.
                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET pipeline_status = %s,
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (target, voc_case_id),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="status_changed",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"pipeline_status": curr_status},
                        to_value={"pipeline_status": target},
                        notes=body.note,
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("transition", "4xx")
                raise

    _record_metric("transition", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /unassign                                                                #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/unassign",
    summary="Clear the assigned_to on a case",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_unassign(
    body: UnassignRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="unassign").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_assignee = case["assigned_to"]

                    if curr_assignee is None:
                        _record_metric("unassign", "200_noop")
                        return mask_pii_for_tier(case, actor_role)

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET assigned_to = NULL,
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (voc_case_id,),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="unassigned",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"assigned_to": curr_assignee},
                        to_value={"assigned_to": None},
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("unassign", "4xx")
                raise

    _record_metric("unassign", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# PATCH /case/{id}                                                              #
# --------------------------------------------------------------------------- #


@router.patch(
    "/case/{voc_case_id}",
    summary="Generic partial PATCH — server-side allowlist enforced",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
async def case_patch(
    request: Request,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    # Parse raw JSON (Pydantic model would accept anything via extra=allow).
    try:
        body = await request.json()
    except Exception:
        _record_metric("patch", "422")
        raise HTTPException(status_code=422, detail="Body must be valid JSON object")

    if not isinstance(body, dict):
        _record_metric("patch", "422")
        raise HTTPException(status_code=422, detail="Body must be a JSON object")

    if not body:
        _record_metric("patch", "422")
        raise HTTPException(status_code=422, detail="PATCH body must contain at least one field")

    # Allowlist check: every key must be in PATCH_ALLOWLIST (which mirrors mig 076).
    unknown_keys = [k for k in body.keys() if k not in PATCH_ALLOWLIST]
    if unknown_keys:
        _record_metric("patch", "422")
        raise HTTPException(
            status_code=422,
            detail=(
                f"Disallowed PATCH columns: {sorted(unknown_keys)}. "
                f"Allowlist size: {len(PATCH_ALLOWLIST)} cols (see mig 076 §grants)."
            ),
        )

    terminal_status = body.get("pipeline_status")
    if terminal_status in {"resolved", "closed"}:
        _record_metric("patch", "409")
        endpoint = "/resolve" if terminal_status == "resolved" else "/close"
        raise HTTPException(
            status_code=409,
            detail=(f"Set {terminal_status} via POST {endpoint} — " "required side-state gate applies."),
        )

    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="patch").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)

                    # Build UPDATE SET ... — only columns that actually change.
                    changed: dict[str, tuple[Any, Any]] = {}
                    for col, new_val in body.items():
                        old_val = case.get(col)
                        if old_val != new_val:
                            changed[col] = (old_val, new_val)

                    if not changed:
                        # No-op PATCH — return current row without audit.
                        _record_metric("patch", "200_noop")
                        return mask_pii_for_tier(case, actor_role)

                    # If pipeline_status is in the changeset, verify the transition.
                    if "pipeline_status" in changed:
                        assert_transition_allowed(
                            changed["pipeline_status"][0],
                            changed["pipeline_status"][1],
                        )

                    set_clauses = ", ".join(f"{c} = %s" for c in changed.keys())
                    params: list[Any] = [
                        Jsonb(value) if column in _JSONB_PATCH_COLUMNS else value
                        for column, (_, value) in changed.items()
                    ]
                    params.extend([voc_case_id])
                    cur.execute(
                        f"""
                        UPDATE voc_complaints.case
                           SET {set_clauses},
                               last_human_edit_at = NOW(),
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        params,
                    )

                    # Emit one audit row per changed column.
                    for col, (old_val, new_val) in changed.items():
                        action_type = PATCH_COLUMN_TO_ACTION.get(col, "external_custom")
                        notes: Optional[str] = None
                        if action_type == "external_custom":
                            notes = f"PATCH column={col}"

                        # Notes-debounce: investigation_notes_edited only one row per 60s.
                        if action_type == "investigation_notes_edited":
                            cur.execute(
                                """
                                SELECT 1
                                  FROM voc_complaints.case_action
                                 WHERE voc_case_id = %s
                                   AND action_type = 'investigation_notes_edited'
                                   AND action_at > NOW() - make_interval(secs => %s)
                                 LIMIT 1
                                """,
                                (voc_case_id, NOTES_DEBOUNCE_SECONDS),
                            )
                            if cur.fetchone() is not None:
                                # Within debounce window — skip this audit row.
                                continue

                        if col == "pipeline_status":
                            # Status changes get the dedicated action_type.
                            emit_action(
                                cur,
                                voc_case_id=voc_case_id,
                                action_type="status_changed",
                                actor=actor,
                                actor_role=actor_role,
                                from_value={"pipeline_status": old_val},
                                to_value={"pipeline_status": new_val},
                            )
                            continue

                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type=action_type,
                            actor=actor,
                            actor_role=actor_role,
                            from_value={col: _json_safe(old_val)},
                            to_value={col: _json_safe(new_val)},
                            notes=notes,
                        )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("patch", "4xx")
                raise

    _record_metric("patch", "200")
    return mask_pii_for_tier(updated, actor_role)


def _json_safe(v: Any) -> Any:
    """Coerce non-JSON types (datetime etc.) to str for from_value/to_value JSONB."""
    if v is None or isinstance(v, (str, int, float, bool, list, dict)):
        return v
    return str(v)


# --------------------------------------------------------------------------- #
# POST /call-attempt                                                            #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/call-attempt",
    summary="Record a call attempt on the customer",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_call_attempt(
    body: CallAttemptRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="call_attempt").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_status = case["pipeline_status"]
                    curr_call_attempted = case["call_attempted_at"]

                    # Bump status triaged → investigating if applicable.
                    new_status = curr_status
                    if curr_status == "triaged":
                        assert_transition_allowed("triaged", "investigating")
                        new_status = "investigating"

                    # Only stamp call_attempted_at if not already set.
                    if curr_call_attempted is None:
                        cur.execute(
                            """
                            UPDATE voc_complaints.case
                               SET call_attempted_at = NOW(),
                                   pipeline_status = %s,
                                   last_action_at = NOW()
                             WHERE voc_case_id = %s
                            """,
                            (new_status, voc_case_id),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE voc_complaints.case
                               SET pipeline_status = %s,
                                   last_action_at = NOW()
                             WHERE voc_case_id = %s
                            """,
                            (new_status, voc_case_id),
                        )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="call_attempted",
                        actor=actor,
                        actor_role=actor_role,
                        notes=body.notes,
                    )

                    if new_status != curr_status:
                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type="status_changed",
                            actor=actor,
                            actor_role=actor_role,
                            from_value={"pipeline_status": curr_status},
                            to_value={"pipeline_status": new_status},
                        )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("call_attempt", "4xx")
                raise

    _record_metric("call_attempt", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /call-complete                                                           #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/call-complete",
    summary="Record call completion + post-call customer sentiment + promise",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_call_complete(
    body: CallCompleteRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    if body.customer_sentiment_post_call not in ALLOWED_CUSTOMER_SENTIMENTS:
        _record_metric("call_complete", "422")
        raise HTTPException(
            status_code=422,
            detail=(
                f"Unknown customer_sentiment_post_call="
                f"{body.customer_sentiment_post_call!r}. "
                f"Allowed: {ALLOWED_CUSTOMER_SENTIMENTS}"
            ),
        )

    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="call_complete").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    _lock_case_or_404(cur, voc_case_id)

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET call_completed_at = NOW(),
                               customer_sentiment_post_call = %s,
                               customer_promised = COALESCE(%s, customer_promised),
                               last_action_at = NOW(),
                               last_human_edit_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (
                            body.customer_sentiment_post_call,
                            body.customer_promised,
                            voc_case_id,
                        ),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="call_completed",
                        actor=actor,
                        actor_role=actor_role,
                        notes=body.notes,
                    )
                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="customer_sentiment_recorded",
                        actor=actor,
                        actor_role=actor_role,
                        to_value={
                            "customer_sentiment_post_call": body.customer_sentiment_post_call,
                        },
                    )
                    if body.customer_promised is not None and body.customer_promised.strip():
                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type="customer_promised",
                            actor=actor,
                            actor_role=actor_role,
                            to_value={"customer_promised": body.customer_promised},
                        )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("call_complete", "4xx")
                raise

    _record_metric("call_complete", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /click-to-call                                                          #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/click-to-call",
    summary="TelephonyProvider AgentManualDial (EXECUTE_TelephonyProvider_PUSH-gated)",
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_click_to_call(
    body: ClickToCallRequest,
    response: Response,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity
    # Identity check: the body agent_id must match the caller's OWN identity
    # (email local-part) — this is "are you who you say you are", unchanged.
    agent_id = body.agent_id.strip()
    if agent_id != actor.split("@", 1)[0]:
        raise HTTPException(status_code=403, detail="agent_id must match authenticated actor")
    # Dial identity: resolve the caller to their TelephonyProvider agentID. Order:
    # voc_complaints.TelephonyProvider_agent (mig 170, admin-maintained) →
    # TelephonyProvider_AGENT_ID_MAP env override → email-prefix default. This is what
    # AgentManualDial receives — decoupled from the identity check so a mapped
    # agent isn't 403'd (found by §9.6 adversarial-verify 2026-07-22).
    try:
        with pg_conn() as agent_conn:
            agent_cur = agent_conn.cursor()
            dial_agent_id, agent_id_source = resolve_agent_id_db(agent_cur, actor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"cannot resolve TelephonyProvider agentID: {exc}") from exc
    logger.info(
        "click_to_call_agent_resolved",
        extra={"actor": actor, "dial_agent_id": dial_agent_id, "agent_id_source": agent_id_source},
    )

    phone: str
    campaign: str
    with MUT_LATENCY.labels(endpoint="click_to_call").time():
        with pg_conn() as conn:
            with conn.transaction():
                cur = conn.cursor()
                case = _lock_case_or_404(cur, voc_case_id)
                request_id = case.get("request_id")
                if not request_id:
                    return {"dialable": False}

                cur.execute(
                    """
                    SELECT customer_phone
                      FROM nps.callback_queue
                     WHERE request_id = %s
                       AND customer_phone IS NOT NULL
                  ORDER BY inserted_at DESC, queue_id DESC
                     LIMIT 1
                    """,
                    (request_id,),
                )
                phone_row = cur.fetchone()
                if not phone_row or not phone_row[0]:
                    return {"dialable": False}
                phone = str(phone_row[0])

                if os.environ.get("EXECUTE_TelephonyProvider_PUSH", "0") != "1":
                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="click_to_call_requested",
                        actor=actor,
                        actor_role=actor_role,
                        notes="dry_run",
                    )
                    response.status_code = 202
                    return {"dry_run": True, "dialable": True}

                campaign = os.environ.get("TelephonyProvider_CAMPAIGN_ID", "").strip()
                if not campaign:
                    raise HTTPException(status_code=503, detail="TelephonyProvider_CAMPAIGN_ID not set")

                cur.execute(
                    """
                    SELECT to_value ->> 'status'
                      FROM voc_complaints.case_action
                     WHERE voc_case_id = %s
                       AND action_type = 'click_to_call_requested'
                       AND action_at > NOW() - INTERVAL '60 seconds'
                  ORDER BY action_id DESC
                     LIMIT 1
                    """,
                    (voc_case_id,),
                )
                recent = cur.fetchone()
                if recent is not None and recent[0] != "failed":
                    raise HTTPException(status_code=409, detail="TelephonyProvider dial already requested recently")

                # Commit intent before the non-transactional external side effect.
                # If the provider succeeds but outcome-audit fails, retries remain
                # blocked for 60s instead of double-dialing the customer.
                emit_action(
                    cur,
                    voc_case_id=voc_case_id,
                    action_type="click_to_call_requested",
                    actor=actor,
                    actor_role=actor_role,
                    to_value={
                        "agent_id": agent_id,
                        "status": "dispatching",
                        "agent_id_source": agent_id_source,
                    },
                )

        def scrub_provider_value(value: object) -> Optional[str]:
            if value is None:
                return None
            scrubbed = mask_pii_for_tier({"text": str(value)[:200]}, actor_role)["text"]
            return str(scrubbed)

        def emit_outcome(to_value: dict[str, Any]) -> None:
            with pg_conn() as outcome_conn:
                with outcome_conn.transaction():
                    outcome_cur = outcome_conn.cursor()
                    emit_action(
                        outcome_cur,
                        voc_case_id=voc_case_id,
                        action_type="click_to_call_requested",
                        actor=actor,
                        actor_role=actor_role,
                        to_value=to_value,
                    )

        from src.lib.ozonetel_client import (
            TelephonyProviderAgentUnavailable,
            TelephonyProviderInvalidNumber,
            agent_manual_dial,
        )

        def _audit_and_return(reason: str, message: str) -> dict[str, Any]:
            outcome: dict[str, Any] = {"agent_id": agent_id, "status": reason}
            # Record the ACTUAL agentID TelephonyProvider was dialed with when it differs from
            # the caller's identity (mapped agents) — else the audit blames the wrong id
            # (§9.6, 2026-07-22).
            if dial_agent_id != agent_id:
                outcome["dialed_as"] = dial_agent_id
            try:
                emit_outcome(outcome)
            except Exception:  # noqa: BLE001
                logger.exception("click_to_call_failure_audit_failed", extra={"voc_case_id": voc_case_id})
            return {"error": reason, "message": message}

        try:
            dial_response = agent_manual_dial(dial_agent_id, phone, campaign=campaign)
        except TelephonyProviderAgentUnavailable:
            return _audit_and_return(
                "agent_not_available",
                "Open the TelephonyProvider CloudAgent toolbar and set yourself Available, then retry.",
            )
        except TelephonyProviderInvalidNumber:
            return _audit_and_return("invalid_number", "The customer number was rejected by TelephonyProvider.")
        except Exception as exc:  # noqa: BLE001 — external provider boundary
            failure = {"agent_id": agent_id, "status": "dial_failed", "error_type": type(exc).__name__}
            try:
                emit_outcome(failure)
            except Exception:  # noqa: BLE001
                logger.exception("click_to_call_failure_audit_failed", extra={"voc_case_id": voc_case_id})
            raise HTTPException(status_code=502, detail="TelephonyProvider dial request failed") from exc

        result: dict[str, Any] = {
            "ucid": scrub_provider_value(dial_response.get("ucid")),
            "status": scrub_provider_value(dial_response.get("status")),
        }
        status_key = str(dial_response.get("status") or "").strip().lower()
        explicit_failure = status_key in {"false", "failed", "failure", "error", "rejected"}
        if explicit_failure or (result["ucid"] is None and status_key not in {"ok", "queued", "success", "true"}):
            failure = {
                "agent_id": agent_id,
                "status": "failed" if explicit_failure else "unknown",
                "provider_status": result["status"],
                "provider_message": scrub_provider_value(dial_response.get("message")),
            }
            try:
                emit_outcome(failure)
            except Exception:  # noqa: BLE001
                logger.exception("click_to_call_failure_audit_failed", extra={"voc_case_id": voc_case_id})
            raise HTTPException(status_code=502, detail="TelephonyProvider rejected dial request")

        try:
            success_audit: dict[str, Any] = dict(result)
            # Same dialed_as convention as the failure paths — the audit must
            # name the ACTUAL agentID TelephonyProvider dialed with when it differs
            # from the caller's identity (DB/env-mapped agents).
            if dial_agent_id != agent_id:
                success_audit["dialed_as"] = dial_agent_id
            emit_outcome(success_audit)
        except Exception:  # noqa: BLE001
            # Provider side effect already succeeded. Returning 5xx would invite
            # a duplicate customer dial; preserve success and surface audit debt.
            logger.exception("click_to_call_outcome_audit_failed", extra={"voc_case_id": voc_case_id})
            result["audit_recorded"] = False
        return result


# --------------------------------------------------------------------------- #
# POST /resolve                                                                 #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/resolve",
    summary="Transition to resolved with corrective action recorded",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_resolve(
    body: ResolveRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="resolve").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_status = case["pipeline_status"]

                    assert_resolvable(curr_status, body.corrective_action)
                    assert_transition_allowed(curr_status, "resolved")

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET pipeline_status = 'resolved',
                               resolved_at = NOW(),
                               corrective_action = %s,
                               preventive_action = COALESCE(%s, preventive_action),
                               immediate_corrective_action = COALESCE(%s, immediate_corrective_action),
                               summary = COALESCE(%s, summary),
                               last_human_edit_at = NOW(),
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (
                            body.corrective_action,
                            body.preventive_action,
                            body.immediate_corrective_action,
                            body.summary,
                            voc_case_id,
                        ),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="status_changed",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"pipeline_status": curr_status},
                        to_value={"pipeline_status": "resolved"},
                    )
                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="corrective_action_edited",
                        actor=actor,
                        actor_role=actor_role,
                        to_value={"corrective_action": body.corrective_action},
                    )
                    if body.preventive_action is not None and body.preventive_action.strip():
                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type="preventive_action_edited",
                            actor=actor,
                            actor_role=actor_role,
                            to_value={"preventive_action": body.preventive_action},
                        )
                    if body.immediate_corrective_action is not None and body.immediate_corrective_action.strip():
                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type="immediate_corrective_action_edited",
                            actor=actor,
                            actor_role=actor_role,
                            to_value={
                                "immediate_corrective_action": body.immediate_corrective_action,
                            },
                        )
                    if body.summary is not None and body.summary.strip():
                        emit_action(
                            cur,
                            voc_case_id=voc_case_id,
                            action_type="summary_edited",
                            actor=actor,
                            actor_role=actor_role,
                            to_value={"summary": body.summary},
                        )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("resolve", "4xx")
                raise

    _record_metric("resolve", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /close                                                                   #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/close",
    summary="Close case, enqueue sheet write, set 30s undo window",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_close(
    body: CloseRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="close").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_status = case["pipeline_status"]

                    assert_closable(
                        curr_status,
                        case.get("corrective_action"),
                        case.get("rca_complete_at"),
                        case.get("rca_disposition"),
                        body.skip_rca_reason,
                    )
                    assert_transition_allowed(curr_status, "closed")

                    # Compute capture_issue_flag BEFORE flipping to closed.
                    missing_reasons: list[str] = []
                    if case.get("call_attempted_at") is None:
                        missing_reasons.append("call_attempted_at_missing")
                    if case.get("call_completed_at") is None:
                        missing_reasons.append("call_completed_at_missing")
                    if case.get("customer_sentiment_post_call") is None:
                        missing_reasons.append("customer_sentiment_post_call_missing")
                    capture_flag = bool(missing_reasons)

                    skip_rca_reason = (body.skip_rca_reason or "").strip() or None
                    skip_rca_set = ", rca_skip_reason = %s" if skip_rca_reason else ""
                    close_params: list[Any] = [capture_flag, Jsonb(missing_reasons)]
                    if skip_rca_reason:
                        close_params.append(skip_rca_reason)
                    close_params.append(voc_case_id)
                    cur.execute(
                        f"""
                        UPDATE voc_complaints.case
                           SET pipeline_status = 'closed',
                               closed_at = NOW(),
                               email_send_undo_until = NOW() + INTERVAL '30 seconds',
                               capture_issue_flag = %s,
                               capture_issue_reasons = %s,
                               {skip_rca_set.lstrip(', ') + ',' if skip_rca_set else ''}
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        tuple(close_params),
                    )

                    # Enqueue sheet_write_queue row — idempotent via partial-unique
                    # index UNIQUE(voc_case_id) WHERE appended_at IS NULL.
                    cur.execute(
                        """
                        INSERT INTO voc_complaints.sheet_write_queue (voc_case_id, enqueued_at)
                        VALUES (%s, NOW())
                        ON CONFLICT (voc_case_id) WHERE appended_at IS NULL
                        DO NOTHING
                        """,
                        (voc_case_id,),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="status_changed",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"pipeline_status": curr_status},
                        to_value={"pipeline_status": "closed"},
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("close", "4xx")
                raise

    _record_metric("close", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /launch-capa                                                             #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — deprecated route always returns a fixed 410 error
@router.post(
    "/case/{voc_case_id}/launch-capa",
    summary="Deprecated: use the durable /capa-export route",
    deprecated=True,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_launch_capa(
    body: LaunchCapaRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    _ = (body, voc_case_id, identity)
    _record_metric("launch_capa", "410")
    raise HTTPException(
        status_code=410,
        detail={
            "code": "capa_export_route_required",
            "message": "Use POST /v1/voc/case/{id}/capa-export with closure inputs",
        },
    )


# --------------------------------------------------------------------------- #
# POST /llm-rerun                                                               #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/llm-rerun",
    summary="Record intent to re-run LLM classification (throttled 3/24h)",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_llm_rerun(
    body: LlmRerunRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="llm_rerun").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    _lock_case_or_404(cur, voc_case_id)

                    # Throttle: count llm_rerun actions in last 24h.
                    cur.execute(
                        """
                        SELECT COUNT(*)
                          FROM voc_complaints.case_action
                         WHERE voc_case_id = %s
                           AND action_type = 'llm_rerun'
                           AND action_at > NOW() - make_interval(hours => %s)
                        """,
                        (voc_case_id, LLM_RERUN_WINDOW_HOURS),
                    )
                    count_row = cur.fetchone()
                    cnt = int(count_row[0]) if count_row else 0
                    if cnt >= LLM_RERUN_CAP:
                        raise HTTPException(
                            status_code=429,
                            detail=f"llm_rerun cap ({LLM_RERUN_CAP}/{LLM_RERUN_WINDOW_HOURS}h) reached",
                        )

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (voc_case_id,),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="llm_rerun",
                        actor=actor,
                        actor_role=actor_role,
                        notes=body.reason,
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("llm_rerun", "4xx")
                raise

    _record_metric("llm_rerun", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /attach-TelephonyProvider                                                         #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/attach-TelephonyProvider",
    summary="Attach TelephonyProvider S3 URL (M11 transcribe-from-s3 forward = Phase 1c)",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_attach_TelephonyProvider(
    body: AttachTelephonyProviderRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    if not body.s3_url.startswith("https://"):
        _record_metric("attach_TelephonyProvider", "422")
        raise HTTPException(
            status_code=422,
            detail="s3_url must start with 'https://'",
        )

    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="attach_TelephonyProvider").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    _lock_case_or_404(cur, voc_case_id)

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET manual_TelephonyProvider_s3_url = %s,
                               last_human_edit_at = NOW(),
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (body.s3_url, voc_case_id),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="TelephonyProvider_s3_attached",
                        actor=actor,
                        actor_role=actor_role,
                        to_value={"s3_url": body.s3_url},
                        notes=("Phase 1b: URL stashed, M11 /transcribe-from-s3 forward " "is Phase 1c worker concern"),
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("attach_TelephonyProvider", "4xx")
                raise

    _record_metric("attach_TelephonyProvider", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /link-request-id                                                         #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/link-request-id",
    summary="Manually link a request_id (for FD/social cases)",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_link_request_id(
    body: LinkRequestIdRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="link_request_id").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    old_request_id = case.get("request_id")

                    # Social cards begin without a request ID. Linking one must
                    # update the spine and the Konnect source together; otherwise
                    # the next aggregator run would overwrite the case with NULL
                    # and leave the source triage queue stale.
                    if case.get("source") == "social":
                        cur.execute(
                            "SELECT customer_id FROM customer_360.order_patient " "WHERE request_id = %s LIMIT 1",
                            (body.request_id,),
                        )
                        order_row = cur.fetchone()
                        if order_row is None:
                            raise HTTPException(status_code=422, detail="request_id not found in customer_360")
                        customer_id = int(order_row[0])

                        cur.execute(
                            """
                            UPDATE social.post
                               SET matched_request_id = %s,
                                   matched_customer_id = %s,
                                   match_method = 'manual_associate_input',
                                   matched_by = %s,
                                   matched_at = NOW()
                             WHERE message_id = %s
                               AND match_method IS DISTINCT FROM 'manual_dismissed'
                            RETURNING matched_request_id
                            """,
                            (body.request_id, customer_id, actor, case["source_pk"]),
                        )
                        if cur.fetchone() is None:
                            raise HTTPException(
                                status_code=409,
                                detail="social source post missing or dismissed; request ID was not linked",
                            )

                        cur.execute(
                            """
                            UPDATE voc_complaints.case
                               SET request_id = %s,
                                   customer_id = %s,
                                   manual_request_id_entered_at = NOW(),
                                   last_action_at = NOW()
                             WHERE voc_case_id = %s
                            """,
                            (body.request_id, customer_id, voc_case_id),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE voc_complaints.case
                               SET request_id = %s,
                                   manual_request_id_entered_at = NOW(),
                                   last_action_at = NOW()
                             WHERE voc_case_id = %s
                            """,
                            (body.request_id, voc_case_id),
                        )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="request_id_linked",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"request_id": old_request_id},
                        to_value={"request_id": body.request_id},
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("link_request_id", "4xx")
                raise

    _record_metric("link_request_id", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /link-customer                                                           #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/link-customer",
    summary="Manually link a customer_id",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_link_customer(
    body: LinkCustomerRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="link_customer").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    old_customer_id = case.get("customer_id")

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET customer_id = %s,
                               manual_customer_id_entered_at = NOW(),
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (body.customer_id, voc_case_id),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="customer_linked",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"customer_id": old_customer_id},
                        to_value={"customer_id": body.customer_id},
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("link_customer", "4xx")
                raise

    _record_metric("link_customer", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /link-specialist                                                             #
# --------------------------------------------------------------------------- #


@router.post(
    "/case/{voc_case_id}/link-specialist",
    summary="Manually link an specialist_id",
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_link_specialist(
    body: LinkSpecialistRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity

    with MUT_LATENCY.labels(endpoint="link_specialist").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    old_specialist_id = case.get("specialist_id")

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET specialist_id = %s,
                               manual_specialist_id_entered_at = NOW(),
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (body.specialist_id, voc_case_id),
                    )

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type="specialist_linked",
                        actor=actor,
                        actor_role=actor_role,
                        from_value={"specialist_id": old_specialist_id},
                        to_value={"specialist_id": body.specialist_id},
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("link_specialist", "4xx")
                raise

    _record_metric("link_specialist", "200")
    return mask_pii_for_tier(updated, actor_role)


# --------------------------------------------------------------------------- #
# POST /finalize-verdict — persist final verdict; legacy Sheet fallback         #
# --------------------------------------------------------------------------- #
# Finalize is step 1 of the manual two-step CAPA flow. With the bridge enabled, #
# it only persists verdict truth; the investigator explicitly exports later.    #
# With the bridge disabled, it retains the legacy Pending CAPA Sheet fallback.  #
#                                                                               #
# State-machine: this endpoint does NOT flip pipeline_status — that happens     #
# via /resolve and /close. /finalize-verdict captures the clarity verdict +     #
# verdict summary + penalty/evidence truth. The fallback path alone stashes a   #
# capa_handoff_id and enqueues the row.                                         #
#                                                                               #
# Allowed from pipeline_status IN (investigating, resolved, closed) — same      #
# gate as /launch-capa per assert_capa_launchable.                              #
# --------------------------------------------------------------------------- #


# Prometheus counter for enqueue events (separate from flush-side append).
FINALIZE_VERDICT_ENQUEUED = Counter(
    "voc_complaints_pending_capa_enqueued_via_api_total",
    "Pending CAPA Sheet fallback decisions via /finalize-verdict endpoint",
    ["status"],  # 'inserted' | 'idempotent_noop' | 'bridge_enabled_skip'
)


@router.post(
    "/case/{voc_case_id}/finalize-verdict",
    summary=(
        "Finalize investigator verdict — persist clarity, summary, penalty, "
        "and evidence; Sheet fallback only when the CAPA bridge is disabled"
    ),
    response_model=Case,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def case_finalize_verdict(
    body: FinalizeVerdictRequest,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> dict[str, Any]:
    actor, actor_role = identity
    use_sheet_fallback = not capa_bridge_enabled()

    # Validate clarity + penalty_type against the locked enums (422 fast-path).
    if body.clarity not in ALLOWED_CLARITY_VALUES:
        _record_metric("finalize_verdict", "422")
        raise HTTPException(
            status_code=422,
            detail=(f"Invalid clarity={body.clarity!r}. " f"Allowed: {list(ALLOWED_CLARITY_VALUES)}"),
        )
    if body.penalty_type is not None and body.penalty_type not in ALLOWED_PENALTY_TYPES:
        _record_metric("finalize_verdict", "422")
        raise HTTPException(
            status_code=422,
            detail=(f"Invalid penalty_type={body.penalty_type!r}. " f"Allowed: {list(ALLOWED_PENALTY_TYPES)} or null"),
        )

    with MUT_LATENCY.labels(endpoint="finalize_verdict").time():
        with pg_conn() as conn:
            try:
                with conn.transaction():
                    cur = conn.cursor()
                    case = _lock_case_or_404(cur, voc_case_id)
                    curr_status = case["pipeline_status"]

                    # Same gate as /launch-capa: investigating, resolved, closed.
                    assert_capa_launchable(curr_status)

                    if use_sheet_fallback:
                        # A rolling restart or rollback may leave a canonical
                        # outbox/link while another API process already sees
                        # the disabled flag. Never dual-route that case into
                        # the legacy Sheet path.
                        cur.execute(
                            """
                            SELECT EXISTS (
                                SELECT 1
                                FROM voc_complaints.capa_export_outbox
                                WHERE voc_case_id = %s
                                UNION ALL
                                SELECT 1
                                FROM voc_complaints.capa_link
                                WHERE voc_case_id = %s
                            )
                            """,
                            (voc_case_id, voc_case_id),
                        )
                        canonical_row = cur.fetchone()
                        if canonical_row and canonical_row[0]:
                            raise HTTPException(
                                status_code=409,
                                detail={
                                    "code": "canonical_capa_exists",
                                    "message": (
                                        "Canonical CAPA export/link already owns this case; "
                                        "Pending CAPA Sheet fallback refused"
                                    ),
                                },
                            )

                    # Only the legacy Sheet fallback owns this synthetic
                    # handoff marker. Bridge mode remains an explicit second
                    # step through /capa-export and must not imply export.
                    existing_handoff = case.get("capa_handoff_id")
                    if use_sheet_fallback and existing_handoff:
                        cur.execute(
                            """
                            SELECT EXISTS (
                                SELECT 1
                                FROM voc_complaints.sheet_write_queue
                                WHERE voc_case_id = %s
                                  AND target_tab = 'pending_capa'
                            )
                            """,
                            (voc_case_id,),
                        )
                        sheet_row = cur.fetchone()
                        if not sheet_row or not sheet_row[0]:
                            raise HTTPException(
                                status_code=409,
                                detail={
                                    "code": "legacy_capa_reconciliation_required",
                                    "message": (
                                        "Legacy CAPA handoff exists without a recorded Sheet "
                                        "queue row; manual reconciliation required"
                                    ),
                                },
                            )
                    handoff_id = existing_handoff or f"CAPA-{voc_case_id}-sheet"

                    cur.execute(
                        """
                        UPDATE voc_complaints.case
                           SET clarity_verdict = %s,
                               clarity_decided_at = NOW(),
                               clarity_decided_by = %s,
                               capa_summary = %s,
                               capa_penalty_type = %s,
                               capa_penalty_amount_inr = %s,
                               capa_penalty_points_applied = %s,
                               capa_evidence_excerpt = %s,
                               capa_handoff_id = CASE
                                   WHEN %s THEN COALESCE(capa_handoff_id, %s)
                                   ELSE capa_handoff_id
                               END,
                               capa_handoff_at = CASE
                                   WHEN %s THEN COALESCE(capa_handoff_at, NOW())
                                   ELSE capa_handoff_at
                               END,
                               last_human_edit_at = NOW(),
                               last_action_at = NOW()
                         WHERE voc_case_id = %s
                        """,
                        (
                            body.clarity,
                            actor,
                            body.verdict_summary,
                            body.penalty_type,
                            body.penalty_amount_inr,
                            body.penalty_points,
                            body.evidence_excerpt,
                            use_sheet_fallback,
                            handoff_id,
                            use_sheet_fallback,
                            voc_case_id,
                        ),
                    )

                    enqueued = False
                    if use_sheet_fallback:
                        # Legacy fallback is idempotent via the existing
                        # partial unique index on the pending queue.
                        cur.execute(
                            """
                            INSERT INTO voc_complaints.sheet_write_queue
                                (voc_case_id, enqueued_at, target_tab)
                            SELECT %s, NOW(), 'pending_capa'
                            WHERE NOT EXISTS (
                                SELECT 1
                                FROM voc_complaints.sheet_write_queue
                                WHERE voc_case_id = %s
                                  AND target_tab = 'pending_capa'
                            )
                            ON CONFLICT (voc_case_id, target_tab)
                                WHERE appended_at IS NULL
                            DO NOTHING
                            RETURNING queue_id
                            """,
                            (voc_case_id, voc_case_id),
                        )
                        queue_row = cur.fetchone()
                        enqueued = queue_row is not None
                        metric_status = "inserted" if enqueued else "idempotent_noop"
                    else:
                        metric_status = "bridge_enabled_skip"
                    FINALIZE_VERDICT_ENQUEUED.labels(status=metric_status).inc()

                    emit_action(
                        cur,
                        voc_case_id=voc_case_id,
                        action_type=("capa_handoff_started" if use_sheet_fallback else "external_custom"),
                        actor=actor,
                        actor_role=actor_role,
                        to_value={
                            "capa_handoff_id": handoff_id if use_sheet_fallback else existing_handoff,
                            "clarity": body.clarity,
                            "penalty_type": body.penalty_type,
                            "penalty_amount_inr": body.penalty_amount_inr,
                            "penalty_points": body.penalty_points,
                            "evidence_excerpt_len": (len(body.evidence_excerpt) if body.evidence_excerpt else 0),
                            "sheet_enqueued": enqueued,
                            "target_tab": "pending_capa" if use_sheet_fallback else None,
                            "manual_capa_export_required": not use_sheet_fallback,
                        },
                        notes=(
                            (
                                "Legacy Pending CAPA Sheet fallback "
                                f"{'enqueued' if enqueued else 'already pending (idempotent)'}"
                                if use_sheet_fallback
                                else "Verdict finalized; manual CAPA export remains required"
                            )
                            + f" for clarity={body.clarity}"
                        ),
                    )

                    updated = _read_case(cur, voc_case_id)
            except HTTPException:
                _record_metric("finalize_verdict", "4xx")
                raise

    _record_metric("finalize_verdict", "200")
    return mask_pii_for_tier(updated, actor_role)


__all__ = ["router", "PATCH_ALLOWLIST", "FINALIZE_VERDICT_ENQUEUED"]
