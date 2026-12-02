"""freshdesk_recent_api routes — /v1/* read endpoints over
`freshdesk_recent.interaction` + `freshdesk_recent.fetch_log` (M12 W3).

All /v1/* gated by X-Internal-Key. Read-only. The W3 worker
(`voc_freshdesk_recent`) is the sole writer; this API only reads.

Spec: docs/plans/freshdesk-recent-spec.md §6.
Window doctrine (per spec §11 #2): 10 days fixed for v0.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.freshdesk_recent_api.deps import (
    get_ctx,
    pg_conn,
    require_internal_key,
)
from src.shared.auth_gate import AccessContext, mask_pii_for_tier

router = APIRouter(prefix="/v1", tags=["freshdesk_recent"])

# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

# Fixed 10-day window per spec §11 #2 (locked decision, Mohan 2026-05-14).
# Defence-in-depth — writer enforces, reads still filter explicitly so a
# misbehaving writer can never leak older rows into a consumer.
WINDOW_DAYS = 10

# Spec §4 + Freshdesk status vocabulary. Used to validate ?status_in=.
_ALLOWED_STATUSES: set[str] = {
    "open",
    "pending",
    "resolved",
    "closed",
    "waiting on customer",
    "waiting on third party",
}

# "Open" semantics for the _stats endpoint (spec §6 stats row).
_OPEN_STATUSES: tuple[str, ...] = ("open", "pending")

# Column set for /v1/customer/.../recent-tickets list responses.
# Order matches `FreshdeskInteraction` Pydantic model.
_INTERACTION_COLS = """
    ticket_id, triggered_by_queue_id,
    fd_group_name, fd_status, fd_priority, fd_source,
    fd_subject, fd_type, fd_intent,
    fd_created_at, fd_updated_at, fd_first_response_at,
    fd_resolved_at, fd_closed_at,
    fetched_at, snapshot_at
"""

# Column set for /v1/customer/.../fetch-log responses.
_FETCH_LOG_COLS = """
    log_id, customer_id, triggered_by_queue_id, mode,
    pass1_count, pass2_count, pass2_rejected_count, final_count,
    skipped_reason, error_detail, took_ms, fetched_at
"""


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _parse_status_in(status_in: Optional[str]) -> Optional[list[str]]:
    """Parse `?status_in=open,pending` → ['open','pending']; validate allowlist.

    Returns None when filter not supplied. Raises 400 on any unknown value.
    """
    if status_in is None:
        return None
    raw = [s.strip().lower() for s in status_in.split(",") if s.strip()]
    if not raw:
        return None
    unknown = [s for s in raw if s not in _ALLOWED_STATUSES]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=(f"Unknown status_in values: {sorted(set(unknown))}. " f"Allowed: {sorted(_ALLOWED_STATUSES)}"),
        )
    return raw


# --------------------------------------------------------------------------- #
# Internal: shared list + stats body — used by both /customer/... and        #
# the /case/{queue_id}/... convenience wrapper.                               #
# --------------------------------------------------------------------------- #


def _customer_was_ever_fetched(cur, customer_id: int) -> bool:
    """Distinguish 'fetched, 0 tickets' from 'never fetched'.

    Spec §4 fetch_log doctrine + §6 404 semantics. If the customer has
    zero interaction rows AND zero fetch_log entries → 404.
    """
    cur.execute(
        "SELECT 1 FROM freshdesk_recent.fetch_log " "WHERE customer_id = %s LIMIT 1",
        (customer_id,),
    )
    return cur.fetchone() is not None


def _fetch_recent_tickets(
    customer_id: int,
    status_filter: Optional[list[str]],
) -> dict[str, Any]:
    """Core list query. Raises 404 if never-fetched-and-no-tickets."""
    sql = (
        f"SELECT {_INTERACTION_COLS} FROM freshdesk_recent.interaction "
        "WHERE customer_id = %s "
        f"AND fd_updated_at >= NOW() - INTERVAL '{WINDOW_DAYS} days'"
    )
    params: list[Any] = [customer_id]
    if status_filter:
        sql += " AND lower(fd_status) = ANY(%s)"
        params.append(status_filter)
    sql += " ORDER BY fd_updated_at DESC, ticket_id DESC"

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            if not rows and not _customer_was_ever_fetched(cur, customer_id):
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"customer_id={customer_id} has never been fetched "
                        "by freshdesk_recent worker (no rows, no fetch_log "
                        "entries). Trigger via worker or refresh cron."
                    ),
                )

    most_recent_fetched_at = max((r["fetched_at"] for r in rows), default=None)
    return {
        "customer_id": customer_id,
        "window_days": WINDOW_DAYS,
        "count": len(rows),
        "fetched_at": most_recent_fetched_at,
        "tickets": rows,
    }


def _resolve_queue_to_customer(queue_id: int) -> int:
    """Resolve nps.callback_queue.queue_id → customer_360 customer_id.

    Join path (per Mohan 2026-05-14 pivot — "use phone number of customer"):
        nps.callback_queue(queue_id, customer_phone TEXT bare-10-digit)
          → customer_360.customer(customer_mobile_e164 = '+91' || phone)

    Why phone-based, not request_id-based:
    - callback_queue.request_id is TEXT with mixed formats (e.g. 'BLR1001106')
      and not always resolvable to a customer_id via order_patient.
    - customer_360.customer is the authoritative customer-identity table;
      it has customer_mobile_e164 + mobile_hash for phone-keyed lookup.
    - 95.7% of callback_queue rows (2026-05-07..) match via E.164
      normalisation; the remaining ~4% are NRI / unresolvable and surface
      via the 404 path with a clear detail message.

    Raises 404 if queue_id absent OR the customer_phone doesn't normalise
    to a known customer_mobile_e164.
    """
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT c.customer_id "
                "FROM nps.callback_queue cq "
                "JOIN customer_360.customer c "
                "  ON c.customer_mobile_e164 = cq.customer_phone "
                "WHERE cq.queue_id = %s "
                "  AND cq.customer_phone LIKE '+91%%'",
                (queue_id,),
            )
            row = cur.fetchone()
            if row is None:
                # Could be: queue_id missing OR phone-to-customer
                # lookup missing. Either way the consumer can't proceed.
                cur.execute(
                    "SELECT 1 FROM nps.callback_queue WHERE queue_id = %s",
                    (queue_id,),
                )
                if cur.fetchone() is None:
                    raise HTTPException(
                        status_code=404,
                        detail=f"queue_id={queue_id} not found in nps.callback_queue",
                    )
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"queue_id={queue_id}: could not resolve to "
                        "customer_id via customer_360.customer "
                        "(normalised customer_phone not on file)"
                    ),
                )
            return int(row[0])


# --------------------------------------------------------------------------- #
# GET /v1/customer/{customer_id}/recent-tickets                                #
# --------------------------------------------------------------------------- #


@router.get(
    "/customer/{customer_id}/recent-tickets",
    summary="List 10-day Freshdesk tickets for a customer",
    dependencies=[Depends(require_internal_key)],
)
async def recent_tickets_for_customer(
    customer_id: int,
    status_in: Optional[str] = Query(
        None,
        description=(
            "Comma-separated status allowlist. e.g. `open,pending`. " f"Allowed values: {sorted(_ALLOWED_STATUSES)}"
        ),
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    payload = _fetch_recent_tickets(customer_id, _parse_status_in(status_in))
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/customer/{customer_id}/recent-tickets/_stats                         #
# --------------------------------------------------------------------------- #


@router.get(
    "/customer/{customer_id}/recent-tickets/_stats",
    summary="Aggregate counts: total / open / by-group / by-source / by-status",
    dependencies=[Depends(require_internal_key)],
)
async def recent_tickets_stats(
    customer_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    base_where = "WHERE customer_id = %s " f"AND fd_updated_at >= NOW() - INTERVAL '{WINDOW_DAYS} days'"

    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT COUNT(*) FROM freshdesk_recent.interaction {base_where}",
                (customer_id,),
            )
            total = cur.fetchone()[0]

            cur.execute(
                f"SELECT COUNT(*) FROM freshdesk_recent.interaction {base_where} " "AND lower(fd_status) = ANY(%s)",
                (customer_id, list(_OPEN_STATUSES)),
            )
            open_count = cur.fetchone()[0]

            cur.execute(
                f"SELECT COALESCE(fd_group_name, '(null)') AS k, COUNT(*) "
                f"FROM freshdesk_recent.interaction {base_where} "
                "GROUP BY k ORDER BY COUNT(*) DESC, k ASC",
                (customer_id,),
            )
            by_group = [{"key": r[0], "count": r[1]} for r in cur.fetchall()]

            cur.execute(
                f"SELECT COALESCE(fd_source, '(null)') AS k, COUNT(*) "
                f"FROM freshdesk_recent.interaction {base_where} "
                "GROUP BY k ORDER BY COUNT(*) DESC, k ASC",
                (customer_id,),
            )
            by_source = [{"key": r[0], "count": r[1]} for r in cur.fetchall()]

            cur.execute(
                f"SELECT COALESCE(fd_status, '(null)') AS k, COUNT(*) "
                f"FROM freshdesk_recent.interaction {base_where} "
                "GROUP BY k ORDER BY COUNT(*) DESC, k ASC",
                (customer_id,),
            )
            by_status = [{"key": r[0], "count": r[1]} for r in cur.fetchall()]

            cur.execute(
                f"SELECT MAX(fetched_at) FROM freshdesk_recent.interaction {base_where}",
                (customer_id,),
            )
            last_fetched_at = cur.fetchone()[0]

    payload = {
        "customer_id": customer_id,
        "window_days": WINDOW_DAYS,
        "total": total,
        "open_count": open_count,
        "by_group": by_group,
        "by_source": by_source,
        "by_status": by_status,
        "last_fetched_at": last_fetched_at,
    }
    # Stats are bucketed counters w/o customer free-text; mask still runs as a
    # defence-in-depth no-op (no _FREETEXT_FIELDS keys present).
    return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/case/{queue_id}/recent-tickets                                       #
# --------------------------------------------------------------------------- #


@router.get(
    "/case/{queue_id}/recent-tickets",
    summary="Resolve queue_id → customer_id, then return recent-tickets",
    dependencies=[Depends(require_internal_key)],
)
async def recent_tickets_for_case(
    queue_id: int,
    status_in: Optional[str] = Query(
        None,
        description=(
            "Comma-separated status allowlist. e.g. `open,pending`. " f"Allowed values: {sorted(_ALLOWED_STATUSES)}"
        ),
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    customer_id = _resolve_queue_to_customer(queue_id)
    resp = _fetch_recent_tickets(customer_id, _parse_status_in(status_in))
    # Surface the resolution for consumer debuggability.
    resp["resolved_from_queue_id"] = queue_id
    return mask_pii_for_tier(resp, ctx.tier)


# --------------------------------------------------------------------------- #
# GET /v1/customer/{customer_id}/fetch-log                                     #
# --------------------------------------------------------------------------- #


@router.get(
    "/customer/{customer_id}/fetch-log",
    summary="Debug: recent fetch_log rows for a customer",
    dependencies=[Depends(require_internal_key)],
)
async def fetch_log_for_customer(
    customer_id: int,
    limit: int = Query(50, ge=1, le=500),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {_FETCH_LOG_COLS} FROM freshdesk_recent.fetch_log "
                "WHERE customer_id = %s "
                "ORDER BY fetched_at DESC, log_id DESC "
                "LIMIT %s",
                (customer_id, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    payload = {
        "customer_id": customer_id,
        "count": len(rows),
        "log_rows": rows,
    }
    return mask_pii_for_tier(payload, ctx.tier)
