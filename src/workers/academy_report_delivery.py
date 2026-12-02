"""Durable delivery state shared by TrainingAcademy report workers.

Slack incoming webhooks do not accept an idempotency key. The safe boundary is
therefore explicit: commit ``posting`` before HTTP, never auto-retry an
unresolved ``posting``/``ambiguous`` row, and persist ``posted`` before writing
the immutable report snapshot. A failed snapshot write can then recover from
the stored payload without another Slack POST.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import Literal, Optional

ReportType = Literal["daily_digest", "weekly_digest", "monthly_bucket"]
DeliveryStatus = Literal["reserved", "posting", "posted", "ambiguous", "complete"]


@dataclass(frozen=True)
class ReportDelivery:
    status: DeliveryStatus
    payload: dict
    snapshot_id: Optional[int]


_INSERT_RESERVATION_SQL = """
INSERT INTO TrainingAcademy.report_delivery (
    report_type, period_date, payload, payload_sha256
)
VALUES (%s, %s, %s::jsonb, %s)
ON CONFLICT (report_type, period_date) DO NOTHING
"""

_SELECT_RESERVATION_SQL = """
SELECT status, payload, payload_sha256, snapshot_id
  FROM TrainingAcademy.report_delivery
 WHERE report_type = %s
   AND period_date = %s
"""


def _rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:
        pass


def _encoded_payload(payload: dict) -> tuple[str, str]:
    encoded = json.dumps(
        payload,
        default=str,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return encoded, sha256(encoded.encode("utf-8")).hexdigest()


def reserve_delivery(
    conn,
    *,
    report_type: ReportType,
    period_date: date,
    payload: dict,
    log: logging.Logger,
) -> Optional[ReportDelivery]:
    """Freeze one payload per report period and commit before any Slack call."""

    if report_type not in {"daily_digest", "weekly_digest", "monthly_bucket"} or not isinstance(payload, dict):
        log.error("report_delivery_reservation_invalid")
        return None
    encoded, payload_hash = _encoded_payload(payload)
    try:
        with conn.cursor() as cur:
            cur.execute(
                _INSERT_RESERVATION_SQL,
                (report_type, period_date, encoded, payload_hash),
            )
            cur.execute(_SELECT_RESERVATION_SQL, (report_type, period_date))
            row = cur.fetchone()
        if row is None:
            raise RuntimeError("report delivery reservation missing after insert")
        status, stored_payload, stored_hash, snapshot_id = row
        if isinstance(stored_payload, str):
            stored_payload = json.loads(stored_payload)
        if status not in {"reserved", "posting", "posted", "ambiguous", "complete"}:
            raise RuntimeError("report delivery status is invalid")
        if not isinstance(stored_payload, dict):
            raise RuntimeError("report delivery payload is invalid")
        if stored_hash != payload_hash:
            log.warning(
                "report_delivery_reusing_frozen_payload",
                extra={"report_type": report_type, "status": status},
            )
        conn.commit()
        return ReportDelivery(
            status=status,
            payload=stored_payload,
            snapshot_id=int(snapshot_id) if snapshot_id is not None else None,
        )
    except Exception as exc:
        _rollback(conn)
        log.error(
            "report_delivery_reservation_failed",
            extra={"exc_class": type(exc).__name__, "report_type": report_type},
        )
        return None


def _transition(
    conn,
    *,
    sql: str,
    params: tuple,
    event: str,
    log: logging.Logger,
) -> bool:
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            changed = cur.rowcount == 1
        if not changed:
            _rollback(conn)
            log.error(f"{event}_state_conflict")
            return False
        conn.commit()
        return True
    except Exception as exc:
        _rollback(conn)
        log.error(event, extra={"exc_class": type(exc).__name__})
        return False


def mark_delivery_posting(
    conn,
    *,
    report_type: ReportType,
    period_date: date,
    log: logging.Logger,
) -> bool:
    """Commit the ambiguous crash boundary before entering webhook code."""

    return _transition(
        conn,
        sql="""
            UPDATE TrainingAcademy.report_delivery
               SET status = 'posting', attempts = attempts + 1,
                   posting_at = NOW(), last_error = NULL, updated_at = NOW()
             WHERE report_type = %s AND period_date = %s AND status = 'reserved'
        """,
        params=(report_type, period_date),
        event="report_delivery_mark_posting_failed",
        log=log,
    )


def mark_delivery_posted(
    conn,
    *,
    report_type: ReportType,
    period_date: date,
    log: logging.Logger,
) -> bool:
    """Persist a confirmed HTTP success before snapshot persistence."""

    return _transition(
        conn,
        sql="""
            UPDATE TrainingAcademy.report_delivery
               SET status = 'posted', posted_at = NOW(), last_error = NULL,
                   updated_at = NOW()
             WHERE report_type = %s AND period_date = %s AND status = 'posting'
        """,
        params=(report_type, period_date),
        event="report_delivery_mark_posted_failed",
        log=log,
    )


def mark_delivery_ambiguous(
    conn,
    *,
    report_type: ReportType,
    period_date: date,
    reason: str,
    log: logging.Logger,
) -> bool:
    """Persist an unresolved webhook outcome; automatic resend stays blocked."""

    return _transition(
        conn,
        sql="""
            UPDATE TrainingAcademy.report_delivery
               SET status = 'ambiguous', last_error = %s, updated_at = NOW()
             WHERE report_type = %s AND period_date = %s AND status = 'posting'
        """,
        params=(reason[:500], report_type, period_date),
        event="report_delivery_mark_ambiguous_failed",
        log=log,
    )


def mark_delivery_complete(
    conn,
    *,
    report_type: ReportType,
    period_date: date,
    snapshot_id: int,
    log: logging.Logger,
) -> bool:
    return _transition(
        conn,
        sql="""
            UPDATE TrainingAcademy.report_delivery
               SET status = 'complete', snapshot_id = %s,
                   completed_at = NOW(), updated_at = NOW()
             WHERE report_type = %s AND period_date = %s AND status = 'posted'
        """,
        params=(snapshot_id, report_type, period_date),
        event="report_delivery_mark_complete_failed",
        log=log,
    )


__all__ = [
    "ReportDelivery",
    "mark_delivery_ambiguous",
    "mark_delivery_complete",
    "mark_delivery_posted",
    "mark_delivery_posting",
    "reserve_delivery",
]
