"""GET /v1/voc/case/{id}/customer-history — prior cases and contributors."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Path

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_customer_history"])
logger = logging.getLogger("voc-complaints-api.customer-history")

_SERVICE = "voc-complaints-api"


def _rows(cur) -> list[dict[str, Any]]:
    cols = [d.name for d in cur.description]
    return [
        {c: (v.isoformat() if hasattr(v, "isoformat") else v) for c, v in zip(cols, row, strict=False)}
        for row in cur.fetchall()
    ]


def _emit_access_log(
    *, ctx: AccessContext, endpoint: str, notes: str, voc_case_id: int, status_code: int = 200
) -> None:
    """Write both read-audit sinks; audit failure never blocks the response."""
    pii_revealed = ctx.tier != "org_viewer"
    reason = f"customer-history read: case={voc_case_id} tier={ctx.tier}" + (
        " (pii_masked)" if not pii_revealed else ""
    )
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method="GET",
                    status_code=status_code,
                    pii_revealed=pii_revealed,
                    notes=notes,
                )
                cur.execute(
                    """
                    SELECT audit.log_reveal(
                        %s, %s, %s,
                        NULL, NULL, NULL,
                        %s, NULL, %s
                    )
                    """,
                    (
                        "customer_id",
                        ctx.email,
                        ctx.tier,
                        f"voc_case_id:{voc_case_id}",
                        reason,
                    ),
                )
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "access_log_insert_failed",
            extra={"endpoint": endpoint, "error": str(exc)[:200]},
        )


def _fetch_customer_history(voc_case_id: int) -> dict[str, Any]:
    degraded: list[str] = []
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT customer_id, request_id FROM voc_complaints.case WHERE voc_case_id = %s",
                (voc_case_id,),
            )
            case = cur.fetchone()
            customer_id, request_id = case if case else (None, None)

            history_customer_id = customer_id

            if customer_id is not None:
                cur.execute(
                    """
                    SELECT voc_case_id, received_at, source, voc_category, pipeline_status
                    FROM voc_complaints.case
                    WHERE customer_id = %s AND voc_case_id <> %s
                    ORDER BY received_at DESC
                    LIMIT 20
                    """,
                    (customer_id, voc_case_id),
                )
                prior_cases = _rows(cur)
            elif request_id is not None:
                # Fallback uses callback_queue's phone only as an internal join key;
                # the phone is never selected or returned.
                cur.execute(
                    """
                    SELECT other.voc_case_id, other.received_at, other.source,
                           other.voc_category, other.pipeline_status
                    FROM nps.callback_queue current_q
                    JOIN nps.callback_queue other_q
                      ON other_q.customer_phone = current_q.customer_phone
                    JOIN voc_complaints.case other
                      ON other.request_id = other_q.request_id
                    WHERE current_q.request_id = %s
                      AND other.voc_case_id <> %s
                    ORDER BY other.received_at DESC
                    LIMIT 20
                    """,
                    (request_id, voc_case_id),
                )
                prior_cases = _rows(cur)
            else:
                prior_cases = []

            fd_tickets: list[dict[str, Any]] | None = []
            try:
                cur.execute("SAVEPOINT customer_history_fd")
                try:
                    if history_customer_id is None and request_id is not None:
                        # NPS cases can pre-date the case-table customer_id
                        # backfill. Resolve inside the optional FD boundary so
                        # identity-table failures cannot take down the panel.
                        cur.execute(
                            """
                            SELECT customer.customer_id
                            FROM nps.callback_queue queue
                            JOIN customer_360.customer customer
                              ON customer.customer_mobile_e164 = queue.customer_phone
                            WHERE queue.request_id = %s
                              AND queue.customer_phone LIKE '+91%%'
                            ORDER BY queue.inserted_at DESC
                            LIMIT 1
                            """,
                            (request_id,),
                        )
                        resolved = cur.fetchone()
                        history_customer_id = resolved[0] if resolved else None

                    if history_customer_id is not None:
                        cur.execute(
                            """
                            SELECT ticket_id AS freshdesk_ticket_id,
                                   fd_subject,
                                   fd_status AS status,
                                   fd_created_at
                            FROM freshdesk_recent.interaction
                            WHERE customer_id = %s
                              AND fd_updated_at >= NOW() - INTERVAL '10 days'
                            ORDER BY fd_updated_at DESC, ticket_id DESC
                            LIMIT 20
                            """,
                            (history_customer_id,),
                        )
                        fd_tickets = _rows(cur)
                        if not fd_tickets:
                            cur.execute(
                                """
                                SELECT 1
                                FROM freshdesk_recent.fetch_log
                                WHERE customer_id = %s
                                LIMIT 1
                                """,
                                (history_customer_id,),
                            )
                            if cur.fetchone() is None:
                                fd_tickets = None
                                degraded.append("fd_tickets")
                    cur.execute("RELEASE SAVEPOINT customer_history_fd")
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT customer_history_fd")
                    raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "customer_history_panel_degraded",
                    extra={"panel": "fd_tickets", "voc_case_id": voc_case_id, "error": str(exc)[:200]},
                )
                fd_tickets = None
                if "fd_tickets" not in degraded:
                    degraded.append("fd_tickets")

            cur.execute(
                """
                SELECT actor, COUNT(*) AS actions, MAX(action_at) AS last_touch
                FROM voc_complaints.case_action
                WHERE voc_case_id = %s
                  AND actor_role IN ('associate', 'reviewer', 'approver', 'hmo')
                GROUP BY actor
                ORDER BY last_touch DESC
                """,
                (voc_case_id,),
            )
            contributors = _rows(cur)

    return {
        "customer_id": history_customer_id,
        "prior_cases": prior_cases,
        "fd_tickets": fd_tickets,
        "contributors": contributors,
        "counts": {
            "prior_cases": len(prior_cases),
            "fd_tickets": None if fd_tickets is None else len(fd_tickets),
            "contributors": len(contributors),
        },
        "degraded": degraded,
    }


@router.get(
    "/case/{voc_case_id}/customer-history",
    summary="Prior customer cases, Freshdesk tickets, and human contributors",
    dependencies=[Depends(require_internal_key)],
)
def customer_history(
    voc_case_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    payload = _fetch_customer_history(voc_case_id)
    _emit_access_log(
        ctx=ctx,
        endpoint=f"/v1/voc/case/{voc_case_id}/customer-history",
        notes=f"customer.history:{voc_case_id}",
        voc_case_id=voc_case_id,
    )
    return mask_pii_for_tier(payload, ctx.tier)


__all__ = ["customer_history", "router"]
