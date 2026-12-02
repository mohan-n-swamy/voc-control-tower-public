"""GET /v1/metrics/root-cause-trends — live H1 heatmap JSON from WBR + orders."""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from src.lib.rc_heatmap import (
    DPMO_FACTOR,
    WBR_ID,
    aggregate,
    ist_today,
    orders_from_db,
    pull_wbr_tickets,
)
from src.services.voc_complaints_api.deps import pg_conn, require_internal_key

router = APIRouter(prefix="/v1/metrics", tags=["root-cause-trends"])
log = logging.getLogger("voc-complaints-api.rc-heatmap")

_TTL_S = 30 * 60
_cache: dict[str, Any] = {"payload": None, "ts": 0.0}


def _orders() -> dict[str, int]:
    try:
        with pg_conn() as conn:
            return orders_from_db(conn)
    except Exception:
        log.exception("voc_metrics orders_count unavailable — using fallback months")
        return {}


def build_live() -> dict[str, Any]:
    tickets = pull_wbr_tickets(spreadsheet_id=WBR_ID)
    today = ist_today()
    payload = aggregate(tickets, today, orders_by_month=_orders())
    payload["refreshed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    payload["ticket_n"] = len(tickets)
    payload["dpmoFactor"] = DPMO_FACTOR
    return payload


@router.get("/root-cause-trends", dependencies=[Depends(require_internal_key)])
def root_cause_trends() -> dict[str, Any]:
    now = time.time()
    hit = _cache["payload"]
    if hit is not None and now - float(_cache["ts"]) < _TTL_S:
        return hit
    try:
        payload = build_live()
    except Exception as exc:
        log.exception("root-cause-trends pull failed")
        if hit is not None:
            return hit
        raise HTTPException(503, f"WBR pull failed: {exc}") from exc
    _cache["payload"] = payload
    _cache["ts"] = now
    return payload
