"""M22 pilot MVP CAPA handoff — Pending CAPA sheet payload builder.

Pilot decision 2026-05-16 (Mohan): M22 (full auto-CAPA module) deferred
3-4 weeks. The case-page verdict-finalize button enqueues a row into the
existing voc_complaints.sheet_write_queue with target_tab='pending_capa'.
The flush-sheet-queue worker dispatches by target_tab; this module owns
the pending_capa-tab schema + payload builder.

12-col schema (locked 2026-05-16, project_m22_pilot_handoff_row.md):
   1. voc_case_id
   2. request_id              (city-prefixed TEXT; never strip at spine)
   3. specialist_id
   4. customer_id
   5. voc_category
   6. voc_subcategory
   7. verdict_summary         (investigator-locked 1-2 line summary)
   8. clarity                 (clear/unclear)
   9. penalty_type            (Integrity/Attitude/Fatal/Non-Fatal/null)
  10. penalty_amount_inr
  11. penalty_points
  12. evidence_excerpt        (1-3 representative quotes)
  13. created_at_ist
  14. status                  ('pending' on first enqueue)

Reuses the gws_sheets_append + dry-run gate from
src/workers/_voc_complaints_sheet_writer.py — no parallel worker, just a
new builder + tab constant.

Author: 2026-05-16 pilot MVP CAPA handoff agent.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

try:  # pragma: no cover
    from prometheus_client import Counter, Gauge
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]
    Gauge = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants — locked 2026-05-16 per project_m22_pilot_handoff_row.md
# ---------------------------------------------------------------------------

# Locked Customer VOC workbook (same workbook as the legacy 28-col tab;
# Pending CAPA is a NEW tab in the same workbook so ops staff land in one
# place). Tab name is locked here — ops MUST create the tab before flipping
# DRY_RUN=0 (documented in deploy notes).
PENDING_CAPA_SHEET_TAB_NAME = "Pending CAPA"

# Pilot status sentinel — investigator dropdown lives in the sheet, defaults
# to 'pending' on every fresh enqueue. The POST /webhook/capa-completed
# endpoint flips status to 'completed' downstream.
PENDING_CAPA_INITIAL_STATUS = "pending"

# 14-column canonical order. The first 12 are spec; cols 13-14 are bookkeeping
# (created_at_ist + status) so the manual workflow can sort + filter.
PENDING_CAPA_HEADERS = [
    "VOC Case ID",
    "Request ID",
    "FieldSpecialist ID",
    "Customer ID",
    "VOC Category",
    "VOC Subcategory",
    "Verdict Summary",
    "Clarity",
    "Penalty Type",
    "Penalty Amount INR",
    "Penalty Points",
    "Evidence Excerpt",
    "Created (IST)",
    "Status",
]


# ---------------------------------------------------------------------------
# Prometheus counters
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_APPENDED = Counter(
        "voc_complaints_pending_capa_appended_total",
        "Pending CAPA sheet rows appended (live path)",
    )
    _M_DRY_RUN = Counter(
        "voc_complaints_pending_capa_dry_run_total",
        "Pending CAPA rows that WOULD have been appended (dry-run active)",
    )
    _M_ENQUEUED = Counter(
        "voc_complaints_pending_capa_enqueued_total",
        "Pending CAPA sheet_write_queue rows enqueued on verdict-finalize",
    )
else:  # pragma: no cover
    _M_APPENDED = _M_DRY_RUN = _M_ENQUEUED = None


if Gauge is not None:  # pragma: no cover
    _G_QUEUE_DEPTH = Gauge(
        "voc_complaints_pending_capa_queue_depth",
        "Current depth of pending_capa rows in sheet_write_queue (gauge)",
    )
else:  # pragma: no cover
    _G_QUEUE_DEPTH = None


def _metric_inc(metric, n: int = 1) -> None:
    if metric is None or n == 0:
        return
    try:
        metric.inc(n)
    except Exception:  # pragma: no cover
        pass


def _gauge_set(metric, n: int) -> None:
    if metric is None:
        return
    try:
        metric.set(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_IST = timezone(timedelta(hours=5, minutes=30))


def _ist_str(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    try:
        return dt.astimezone(_IST).strftime("%d/%m/%Y, %I:%M %p").lower()
    except Exception:  # pragma: no cover
        return str(dt)


def _coerce_str(value: Any, max_len: int = 8000) -> str:
    if value is None:
        return ""
    s = str(value)
    return s[:max_len]


def _coerce_inr(value: Any) -> str:
    if value is None:
        return ""
    try:
        # Accept Decimal / int / float — normalize to INR with no decimals
        # (penalties are whole rupees in the CoC).
        return str(int(round(float(value))))
    except (TypeError, ValueError):  # pragma: no cover
        return str(value)


def _coerce_points(value: Any) -> str:
    if value is None:
        return ""
    try:
        return str(int(value))
    except (TypeError, ValueError):  # pragma: no cover
        return str(value)


# ---------------------------------------------------------------------------
# Payload builder — 14-col row in PENDING_CAPA_HEADERS order
# ---------------------------------------------------------------------------


def build_pending_capa_row(case: dict) -> list[str]:
    """Build the 14-cell row for the Pending CAPA tab.

    Args:
        case: dict with keys matching the SELECT in the flush worker.
              Required: voc_case_id, request_id, specialist_id, customer_id,
              voc_category, voc_subcategory, capa_summary (verdict_summary),
              clarity_verdict (clarity), penalty_type, penalty_amount_inr,
              penalty_points, capa_handoff_at (created_at_ist), summary
              (fallback evidence excerpt).

    Returns:
        14-element list of stringified cells in PENDING_CAPA_HEADERS order.
    """
    voc_case_id = case.get("voc_case_id")
    request_id = case.get("request_id")
    specialist_id = case.get("specialist_id")
    customer_id = case.get("customer_id")
    voc_category = case.get("voc_category")
    voc_subcategory = case.get("voc_subcategory")

    # verdict_summary canonical source: case.capa_summary (set by finalize-verdict).
    # Fall back to case.summary (LLM-extracted complaint summary) if not set.
    verdict_summary = case.get("capa_summary") or case.get("summary")

    # clarity canonical source: case.clarity_verdict (clear/unclear/dropped).
    clarity = case.get("clarity_verdict")

    # penalty fields live as ad-hoc columns or in jsonb; the finalize-verdict
    # endpoint stashes them into capa_summary's JSONB sibling if present.
    # For pilot, the endpoint writes them directly into case columns
    # penalty_type / penalty_amount_inr / penalty_points (added piecewise as
    # the case-page wires).
    penalty_type = case.get("penalty_type")
    penalty_amount_inr = case.get("penalty_amount_inr")
    penalty_points = case.get("penalty_points")

    # evidence_excerpt — 1-3 quotes from the LLM transcript. Phase-1 fallback
    # is to use the LLM-extracted complaint summary (case.summary) until the
    # transcript-quote extraction is built.
    evidence_excerpt = case.get("evidence_excerpt") or case.get("summary")

    created_at_ist = case.get("capa_handoff_at") or case.get("received_at")

    row = [
        _coerce_str(voc_case_id, 32),
        _coerce_str(request_id, 64),
        _coerce_str(specialist_id, 32),
        _coerce_str(customer_id, 32),
        _coerce_str(voc_category, 256),
        _coerce_str(voc_subcategory, 256),
        _coerce_str(verdict_summary, 4000),
        _coerce_str(clarity, 32),
        _coerce_str(penalty_type, 64),
        _coerce_inr(penalty_amount_inr),
        _coerce_points(penalty_points),
        _coerce_str(evidence_excerpt, 4000),
        _ist_str(created_at_ist),
        PENDING_CAPA_INITIAL_STATUS,
    ]

    if len(row) != len(PENDING_CAPA_HEADERS):  # pragma: no cover
        raise RuntimeError(
            f"build_pending_capa_row produced {len(row)} cells, " f"expected {len(PENDING_CAPA_HEADERS)}"
        )
    return row


# ---------------------------------------------------------------------------
# DB select — case row for pending_capa payload
# ---------------------------------------------------------------------------


_PENDING_CAPA_CASE_SQL = """
SELECT
    c.voc_case_id,
    c.request_id,
    c.specialist_id,
    c.customer_id,
    c.voc_category,
    c.voc_subcategory,
    c.capa_summary,
    c.summary,
    c.clarity_verdict,
    c.received_at,
    c.capa_handoff_at
  FROM voc_complaints.case c
 WHERE c.voc_case_id = %s
"""


def load_pending_capa_case(conn, voc_case_id: int) -> Optional[dict]:
    """Read the case row + return a dict shaped for build_pending_capa_row.

    Returns None if the case has been deleted.
    """
    with conn.cursor() as cur:
        cur.execute(_PENDING_CAPA_CASE_SQL, (voc_case_id,))
        row = cur.fetchone()
        if not row:
            return None
        return {
            "voc_case_id": row[0],
            "request_id": row[1],
            "specialist_id": row[2],
            "customer_id": row[3],
            "voc_category": row[4],
            "voc_subcategory": row[5],
            "capa_summary": row[6],
            "summary": row[7],
            "clarity_verdict": row[8],
            "received_at": row[9],
            "capa_handoff_at": row[10],
            # Pilot v1: penalty + evidence_excerpt columns are not yet on
            # voc_complaints.case (they'll land when the case-page UI wires).
            # Until then they pass through as None, which renders as "" in
            # the sheet row.
            "penalty_type": None,
            "penalty_amount_inr": None,
            "penalty_points": None,
            "evidence_excerpt": None,
        }


# ---------------------------------------------------------------------------
# Queue-depth gauge updater (called once per flush pass)
# ---------------------------------------------------------------------------


_PENDING_DEPTH_SQL = """
SELECT COUNT(*)
  FROM voc_complaints.sheet_write_queue
 WHERE target_tab = 'pending_capa'
   AND appended_at IS NULL
"""


def update_queue_depth_gauge(conn) -> int:
    """Read pending pending_capa queue depth and set the Prometheus gauge.

    Returns the depth value for callers that want to log it.
    """
    with conn.cursor() as cur:
        cur.execute(_PENDING_DEPTH_SQL)
        row = cur.fetchone()
        depth = int(row[0]) if row else 0
        _gauge_set(_G_QUEUE_DEPTH, depth)
        return depth


__all__ = [
    "PENDING_CAPA_HEADERS",
    "PENDING_CAPA_INITIAL_STATUS",
    "PENDING_CAPA_SHEET_TAB_NAME",
    "build_pending_capa_row",
    "load_pending_capa_case",
    "update_queue_depth_gauge",
]
