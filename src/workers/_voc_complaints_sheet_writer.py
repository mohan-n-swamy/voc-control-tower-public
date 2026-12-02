"""M16 Phase 1c — Customer VOC sheet writer (flush-sheet-queue).

Pulls voc_complaints.sheet_write_queue rows WHERE appended_at IS NULL ORDER
BY enqueued_at LIMIT 30 (LLD §9.2 30/min cap), builds the 28-header payload
per spec §6 + docs/voc-sheet-schema.md, and (gated by env) appends to the
Customer VOC Google Sheet via the gws CLI (work account).

CRITICAL DRY-RUN GATE (Mohan 2026-05-15 09:45 IST):
    > "build it but not write in the sheet till we are done with qa and the
    > process replaces manual entry"

The sheet write path NEVER fires when VOC_CT_SHEET_WRITER_DRY_RUN=1 (default).
DRY_RUN=1 means:
    - log [DRY-RUN] line per queue row + Prometheus dry-run counter
    - DO NOT touch sheet_write_queue (queue stays pending forever until env flip)
    - DO NOT touch case.sheet_appended_at
    - subprocess.run is NEVER invoked

Env flip post-QA: edit the systemd unit's Environment=VOC_CT_SHEET_WRITER_DRY_RUN=1
→ 0, daemon-reload, restart timer. Documented in ops/deploy-m16-phase1c.md.

PII redaction (spec §6):
    - Customer Name  → "[CUSTOMER]"
    - Customer Contact → "***XXXX" (last-4) when known via customer_360._safe;
                                    "[REDACTED]" if unknown.

Author: Agent A — M16 Phase 1c fleet (2026-05-15).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]

from src.services.voc_complaints_api.audit import emit_action

# ---------------------------------------------------------------------------
# Constants — locked in LLD §9 and spec §6
# ---------------------------------------------------------------------------

# Locked Customer VOC workbook (docs/voc-sheet-schema.md verified 2026-05-07).
VOC_SHEET_WORKBOOK_ID = "YOUR_GOOGLE_SHEET_ID"
VOC_SHEET_TAB_NAME = "Customer VOC"

# Per-pass cap — LLD §9.2 hard limit to stay under Sheets quotas.
SHEET_FLUSH_BATCH_LIMIT = 30

# 5-attempt cap before loud-fail counter (queue row stays for next pass).
SHEET_MAX_ATTEMPTS = 5

# Advisory-lock key — different from refresh(816), reflect(817), gap-bf(819).
ADVISORY_LOCK_KEY_FLUSH = 818

# Dry-run gate env var name (locked).
DRY_RUN_ENV_VAR = "VOC_CT_SHEET_WRITER_DRY_RUN"

# Canonical 28-header order (subset of voc_sheet_sync.py — same canonical
# columns; reproduced here so the writer is self-contained).
CUSTOMER_VOC_HEADERS = [
    "Date",
    "Complaint Source",
    "Ticket ID",
    "Ticket Link",
    "Request ID",
    "Request Link ",  # trailing space (canonical)
    "Channel",
    "Order Source",
    "Customer Name",  # PII — always written as [CUSTOMER]
    "Customer Contact",  # PII — masked
    "Date of Connect",
    "Month",
    "Resolution Date",  # col 12 — canonical
    "Resolution Date",  # col 13 — duplicate header (per canonical schema)
    "Complaint Summary",
    "Complaint Details",
    "Complaint Identifier",
    "VOC Category",
    "VOC Sub category ",  # trailing space (canonical)
    "Fatal?",
    "Issue Identified",
    "Error?",
    "Corrective Action",
    "Status",
    "City",
    "Week Start",
    "Subcategory",
    "RCA Categories",
]


# ---------------------------------------------------------------------------
# Prometheus counters
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_APPENDED = Counter(
        "voc_complaints_sheet_writer_appended_total",
        "Sheet rows appended (live path)",
    )
    _M_DRY_RUN = Counter(
        "voc_complaints_sheet_writer_dry_run_total",
        "Sheet rows that WOULD have been appended (dry-run gate active)",
    )
    _M_FAILED = Counter(
        "voc_complaints_sheet_writer_failed_total",
        "Sheet append attempts that failed",
    )
    _M_EXHAUSTED = Counter(
        "voc_complaints_sheet_writer_attempts_exhausted_total",
        "Queue rows that hit the 5-attempt retry cap",
    )
else:  # pragma: no cover
    _M_APPENDED = _M_DRY_RUN = _M_FAILED = _M_EXHAUSTED = None


def _metric_inc(metric, n: int = 1) -> None:
    if metric is None or n == 0:
        return
    try:
        metric.inc(n)
    except Exception:  # pragma: no cover
        pass


def is_dry_run() -> bool:
    """Read env once per call.

    Fail-safe: ONLY the literal string '0' enables the live path. Any other
    value (including unset, empty string, '1', 'true', garbage) keeps the
    gate closed. Mohan's pilot canon — defense in depth against accidental
    flips.
    """
    return os.environ.get(DRY_RUN_ENV_VAR, "1").strip() != "0"


# ---------------------------------------------------------------------------
# Queue + case row SELECTs
# ---------------------------------------------------------------------------


_QUEUE_SELECT_SQL = """
SELECT q.queue_id, q.voc_case_id, q.attempt_count, q.enqueued_at, q.target_tab
  FROM voc_complaints.sheet_write_queue q
 WHERE q.appended_at IS NULL
 ORDER BY q.enqueued_at ASC
 LIMIT %s
"""


_CASE_FULL_SQL = """
SELECT
    c.voc_case_id, c.source, c.source_pk, c.request_id, c.ticket_id,
    c.received_at, c.voc_category, c.voc_subcategory, c.sentiment,
    c.summary, c.fatal_flag, c.error_flag, c.corrective_action,
    c.city, c.channel, c.complaint_source_label,
    c.pipeline_status, c.resolved_at, c.closed_at,
    c.investigation_notes, c.preventive_action, c.immediate_corrective_action,
    c.customer_sentiment_post_call, c.customer_id, c.specialist_id,
    c.call_attempted_at, c.call_completed_at
  FROM voc_complaints.case c
 WHERE c.voc_case_id = %s
"""


_LAST_ACTIONS_SQL = """
SELECT action_type, action_at, actor, notes, to_value
  FROM voc_complaints.case_action
 WHERE voc_case_id = %s
 ORDER BY action_at DESC
 LIMIT 5
"""


_CUSTOMER_PHONE_LAST4_SQL = """
SELECT mobile_last4
  FROM customer_360._safe
 WHERE customer_id = %s
"""


# ---------------------------------------------------------------------------
# Queue + case data shape
# ---------------------------------------------------------------------------


@dataclass
class _QueueRow:
    queue_id: int
    voc_case_id: int
    attempt_count: int
    enqueued_at: datetime
    target_tab: str = "customer_voc"  # backfill default for pre-mig-101 rows


@dataclass
class _CaseRecord:
    voc_case_id: int
    source: Optional[str]
    source_pk: Optional[str]
    request_id: Optional[str]
    ticket_id: Optional[str]
    received_at: Optional[datetime]
    voc_category: Optional[str]
    voc_subcategory: Optional[str]
    sentiment: Optional[str]
    summary: Optional[str]
    fatal_flag: Optional[bool]
    error_flag: Optional[bool]
    corrective_action: Optional[str]
    city: Optional[str]
    channel: Optional[str]
    complaint_source_label: Optional[str]
    pipeline_status: Optional[str]
    resolved_at: Optional[datetime]
    closed_at: Optional[datetime]
    investigation_notes: Optional[str]
    preventive_action: Optional[str]
    immediate_corrective_action: Optional[str]
    customer_sentiment_post_call: Optional[str]
    customer_id: Optional[int]
    specialist_id: Optional[int]
    call_attempted_at: Optional[datetime]
    call_completed_at: Optional[datetime]
    last_actions: list[dict] = field(default_factory=list)
    mobile_last4: Optional[str] = None


@dataclass
class _FlushResult:
    seen: int = 0
    dry_run_skipped: int = 0
    appended: int = 0
    failed: int = 0
    attempts_exhausted: int = 0
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Payload builder — 28-header row per spec §6 + voc-sheet-schema.md
# ---------------------------------------------------------------------------


def _ist_str(dt: Optional[datetime]) -> str:
    """Format a UTC-tz timestamp as IST 'dd/mm/yyyy, hh:mm AM/PM'.

    NULL → empty string (Sheet uses blank for missing).
    """
    if dt is None:
        return ""
    try:
        ist = dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
        return ist.strftime("%d/%m/%Y, %I:%M %p").lower()
    except Exception:  # pragma: no cover
        return str(dt)


def _ist_date(dt: Optional[datetime]) -> str:
    """'DD MMM YY' format — Week Start column."""
    if dt is None:
        return ""
    try:
        ist = dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
        return ist.strftime("%d %b %y")
    except Exception:  # pragma: no cover
        return ""


def _ist_month(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    try:
        ist = dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
        return ist.strftime("%b")
    except Exception:  # pragma: no cover
        return ""


def _status_label(case: _CaseRecord) -> str:
    """Map internal pipeline_status to legacy Sheet label."""
    p = (case.pipeline_status or "").lower()
    if p == "closed":
        return "Closed (Cust satisfied)"
    if p == "resolved":
        return "Resolved"
    if p == "investigating":
        return "Ongoing"
    if p in ("triaged", "new", "reopened"):
        return "Pending"
    return p or ""


def _date_of_connect(case: _CaseRecord) -> str:
    """First call_attempted_at OR customer_promised case_action timestamp."""
    if case.call_attempted_at:
        return _ist_str(case.call_attempted_at)
    # Fall back to the first matching audit row.
    for a in case.last_actions:
        if a.get("action_type") in ("call_attempted", "customer_promised"):
            ts = a.get("action_at")
            if isinstance(ts, datetime):
                return _ist_str(ts)
    return ""


def _resolution_date(case: _CaseRecord) -> str:
    """closed_at preferred; resolved_at as fallback."""
    return _ist_str(case.closed_at or case.resolved_at)


def _customer_contact_mask(case: _CaseRecord) -> str:
    if case.mobile_last4:
        return f"***{case.mobile_last4}"
    return "[REDACTED]"


def _complaint_details(case: _CaseRecord) -> str:
    """Extended summary — joined investigator notes for downstream visibility."""
    parts = []
    if case.investigation_notes:
        parts.append(case.investigation_notes.strip())
    if case.immediate_corrective_action:
        parts.append(f"Immediate action: {case.immediate_corrective_action.strip()}")
    if case.preventive_action:
        parts.append(f"Preventive: {case.preventive_action.strip()}")
    return "\n\n".join(p for p in parts if p)[:8000]


def build_payload_row(case: _CaseRecord) -> list[str]:
    """Return the 28-cell row (in CUSTOMER_VOC_HEADERS order)."""
    row = [
        _ist_str(case.received_at),  # Date
        case.complaint_source_label or "",  # Complaint Source
        case.ticket_id or "",  # Ticket ID
        case.ticket_id or "",  # Ticket Link (repeat)
        case.request_id or "",  # Request ID
        case.request_id or "",  # Request Link  (trailing-space header)
        case.channel or "",  # Channel
        "",  # Order Source
        "[CUSTOMER]",  # Customer Name (PII)
        _customer_contact_mask(case),  # Customer Contact (PII)
        _date_of_connect(case),  # Date of Connect
        _ist_month(case.received_at),  # Month
        _resolution_date(case),  # Resolution Date (col 12)
        _resolution_date(case),  # Resolution Date (col 13 duplicate)
        case.summary or "",  # Complaint Summary
        _complaint_details(case),  # Complaint Details
        "",  # Complaint Identifier
        case.voc_category or "",  # VOC Category
        case.voc_subcategory or "",  # VOC Sub category
        "Y" if case.fatal_flag else "N",  # Fatal?
        "",  # Issue Identified
        "Yes" if case.error_flag else ("No" if case.error_flag is False else ""),
        case.corrective_action or "",  # Corrective Action
        _status_label(case),  # Status
        case.city or "",  # City
        _ist_date(case.received_at),  # Week Start
        case.voc_subcategory or "",  # Subcategory
        "",  # RCA Categories
    ]
    if len(row) != len(CUSTOMER_VOC_HEADERS):
        raise RuntimeError(f"build_payload_row produced {len(row)} cells, expected {len(CUSTOMER_VOC_HEADERS)}")
    return row


# ---------------------------------------------------------------------------
# gws CLI subprocess wrapper — ONLY called when dry-run gate is OFF
# ---------------------------------------------------------------------------


def _gws_work_env() -> dict:
    """Build env dict for gws work-account invocation (dual-account discipline)."""
    env = os.environ.copy()
    gws_home = env.get("GWS_WORK_HOME", os.path.expanduser("~/.gws/work"))
    env["HOME"] = gws_home
    env["GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND"] = "file"
    return env


def gws_sheets_append(
    sheet_id: str,
    tab_name: str,
    row: list[str],
    timeout: int = 30,
) -> tuple[Optional[int], Optional[str]]:
    """Append one row to the given sheet+tab via gws subprocess.

    Returns (sheet_row_num, error). sheet_row_num is best-effort; gws does
    not always echo it back — falls back to None and the queue row is still
    marked appended (sheet_appended_at gets stamped).

    Matches the subprocess pattern of voc_sheet_sync.py (proven; image has
    gws baked in via Dockerfile).
    """
    try:
        env = _gws_work_env()
        tsv_row = "\t".join(str(v) for v in row)
        result = subprocess.run(
            ["gws", "sheets", "append", sheet_id, "--tab", tab_name],
            input=tsv_row,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        if result.returncode != 0:
            return None, (
                f"gws sheets append failed (rc={result.returncode}): " f"{(result.stderr or '').strip()[:300]}"
            )
        # Try to parse a row number from stdout if present.
        out = (result.stdout or "").strip()
        sheet_row_num: Optional[int] = None
        if out:
            try:
                data = json.loads(out)
                if isinstance(data, dict):
                    rng = data.get("updatedRange") or data.get("updates", {}).get("updatedRange")
                    if isinstance(rng, str) and "!" in rng and ":" in rng:
                        # e.g. "Customer VOC!A12345:AB12345"
                        cell = rng.split("!", 1)[1].split(":", 1)[0]
                        digits = "".join(c for c in cell if c.isdigit())
                        if digits:
                            sheet_row_num = int(digits)
            except Exception:  # noqa: BLE001
                pass
        return sheet_row_num, None
    except FileNotFoundError:
        return None, "gws CLI not found in container"
    except subprocess.TimeoutExpired:
        return None, "gws sheets append timed out after 30s"
    except Exception as exc:  # noqa: BLE001
        return None, f"gws sheets append exception: {str(exc)[:200]}"


# ---------------------------------------------------------------------------
# Per-row processing
# ---------------------------------------------------------------------------


def _load_queue_batch(conn, limit: int) -> list[_QueueRow]:
    with conn.cursor() as cur:
        cur.execute(_QUEUE_SELECT_SQL, (limit,))
        return [
            _QueueRow(
                queue_id=int(r[0]),
                voc_case_id=int(r[1]),
                attempt_count=int(r[2] or 0),
                enqueued_at=r[3],
                target_tab=str(r[4]) if len(r) > 4 and r[4] is not None else "customer_voc",
            )
            for r in cur.fetchall()
        ]


def _load_case_record(conn, voc_case_id: int) -> Optional[_CaseRecord]:
    with conn.cursor() as cur:
        cur.execute(_CASE_FULL_SQL, (voc_case_id,))
        row = cur.fetchone()
        if not row:
            return None
        case = _CaseRecord(
            voc_case_id=int(row[0]),
            source=row[1],
            source_pk=row[2],
            request_id=row[3],
            ticket_id=row[4],
            received_at=row[5],
            voc_category=row[6],
            voc_subcategory=row[7],
            sentiment=row[8],
            summary=row[9],
            fatal_flag=row[10],
            error_flag=row[11],
            corrective_action=row[12],
            city=row[13],
            channel=row[14],
            complaint_source_label=row[15],
            pipeline_status=row[16],
            resolved_at=row[17],
            closed_at=row[18],
            investigation_notes=row[19],
            preventive_action=row[20],
            immediate_corrective_action=row[21],
            customer_sentiment_post_call=row[22],
            customer_id=int(row[23]) if row[23] is not None else None,
            specialist_id=int(row[24]) if row[24] is not None else None,
            call_attempted_at=row[25],
            call_completed_at=row[26],
        )
        cur.execute(_LAST_ACTIONS_SQL, (voc_case_id,))
        case.last_actions = [
            {
                "action_type": r[0],
                "action_at": r[1],
                "actor": r[2],
                "notes": r[3],
                "to_value": r[4],
            }
            for r in cur.fetchall()
        ]
        # mobile_last4 (best-effort — schema may not exist yet).
        if case.customer_id is not None:
            try:
                cur.execute(_CUSTOMER_PHONE_LAST4_SQL, (case.customer_id,))
                last4 = cur.fetchone()
                if last4 and last4[0]:
                    case.mobile_last4 = str(last4[0])
            except Exception:  # noqa: BLE001
                try:
                    conn.rollback()
                except Exception:  # pragma: no cover
                    pass
                # customer_360._safe may not exist or no SELECT — leave None.
    return case


def _update_queue_attempt(
    conn,
    queue_id: int,
    last_error: Optional[str],
) -> None:
    """Bump attempt_count + record last_error (failure path)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc_complaints.sheet_write_queue
               SET attempt_count = attempt_count + 1,
                   last_attempt_at = NOW(),
                   last_error = %s
             WHERE queue_id = %s
            """,
            (last_error[:1000] if last_error else None, queue_id),
        )


def _mark_queue_appended(
    conn,
    queue_id: int,
    voc_case_id: int,
    sheet_row_num: Optional[int],
    target_tab: str = "customer_voc",
) -> None:
    """Success path: queue + case + audit row written atomically.

    For target_tab='customer_voc' (default): stamps voc_complaints.case
    sheet_appended_at + sheet_appended_row so the legacy 28-col tab gets
    its single-write semantics.

    For target_tab='pending_capa': skip the case-row stamp (the
    case-page's capa_handoff_at is already stamped on verdict-finalize).
    Audit notes change to reflect the destination tab.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc_complaints.sheet_write_queue
               SET appended_at = NOW(),
                   sheet_row_num = %s,
                   last_attempt_at = NOW(),
                   last_error = NULL
             WHERE queue_id = %s
            """,
            (sheet_row_num, queue_id),
        )
        if target_tab == "customer_voc":
            cur.execute(
                """
                UPDATE voc_complaints.case
                   SET sheet_appended_at = NOW(),
                       sheet_appended_row = %s,
                       last_action_at = NOW()
                 WHERE voc_case_id = %s
                """,
                (sheet_row_num, voc_case_id),
            )
            audit_notes = f"Customer VOC sheet append row={sheet_row_num}"
        else:
            # pending_capa: bump last_action_at only, no sheet_appended_at touch.
            cur.execute(
                """
                UPDATE voc_complaints.case
                   SET last_action_at = NOW()
                 WHERE voc_case_id = %s
                """,
                (voc_case_id,),
            )
            audit_notes = f"Pending CAPA sheet append row={sheet_row_num} " f"(target_tab={target_tab})"
        emit_action(
            cur,
            voc_case_id=voc_case_id,
            action_type="sheet_appended",
            actor="voc_aggregator",
            actor_role="system",
            to_value={"sheet_row_num": sheet_row_num, "target_tab": target_tab},
            notes=audit_notes,
        )


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------


def run_flush(
    conn,
    log: logging.Logger,
    force_live: bool = False,
) -> _FlushResult:
    """Flush at most SHEET_FLUSH_BATCH_LIMIT queue rows.

    Args:
        force_live: dev-override to bypass env gate (NEVER used in prod;
                    smoke tests pass force_live=False to verify gate works).

    Dry-run gate:
        VOC_CT_SHEET_WRITER_DRY_RUN=1 (default) → subprocess.run NEVER called;
        sheet_write_queue rows untouched; queue stays pending.
    """
    result = _FlushResult()
    dry_run = is_dry_run() and not force_live

    log.info(
        "sheet_flush_start",
        extra={"dry_run": dry_run, "limit": SHEET_FLUSH_BATCH_LIMIT},
    )

    try:
        queue_rows = _load_queue_batch(conn, SHEET_FLUSH_BATCH_LIMIT)
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        result.errors.append(f"queue_select_failed: {str(exc)[:200]}")
        log.error(
            "sheet_flush_queue_select_failed",
            extra={"reason": str(exc)[:200]},
        )
        return result

    result.seen = len(queue_rows)

    # Mig-101 pending_capa dispatch — defer-import to avoid circular deps on
    # the bare-bones worker test environment. Falls back to ImportError → tab
    # treated as customer_voc (safe default, won't crash pre-mig-101 envs).
    try:
        from src.workers._voc_complaints_pending_capa_writer import (
            _M_APPENDED as _PC_APPENDED,
        )
        from src.workers._voc_complaints_pending_capa_writer import (
            _M_DRY_RUN as _PC_DRY_RUN,
        )
        from src.workers._voc_complaints_pending_capa_writer import (
            PENDING_CAPA_SHEET_TAB_NAME,
            build_pending_capa_row,
            load_pending_capa_case,
            update_queue_depth_gauge,
        )

        _PENDING_CAPA_AVAILABLE = True
    except ImportError:  # pragma: no cover
        _PENDING_CAPA_AVAILABLE = False
        PENDING_CAPA_SHEET_TAB_NAME = "Pending CAPA"
        build_pending_capa_row = None  # type: ignore[assignment]
        load_pending_capa_case = None  # type: ignore[assignment]
        update_queue_depth_gauge = None  # type: ignore[assignment]
        _PC_APPENDED = _PC_DRY_RUN = None

    # Queue-depth gauge refresh deferred to after the loop — running it
    # before the loop would consume a fetchone in tests that use the same
    # cursor for advisory lock + case row, and the gauge value is more
    # accurate AFTER the flush pass anyway.

    for qrow in queue_rows:
        target_tab = qrow.target_tab or "customer_voc"
        is_pending_capa = target_tab == "pending_capa"

        # Per-row case load — branch by target_tab.
        try:
            if is_pending_capa and _PENDING_CAPA_AVAILABLE and load_pending_capa_case is not None:
                case_dict = load_pending_capa_case(conn, qrow.voc_case_id)
                case = case_dict  # dict shape for pending_capa builder
                case_missing = case_dict is None
                case_voc_case_id = qrow.voc_case_id
            else:
                case_record = _load_case_record(conn, qrow.voc_case_id)
                case = case_record
                case_missing = case_record is None
                case_voc_case_id = case_record.voc_case_id if case_record is not None else qrow.voc_case_id
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            result.failed += 1
            _metric_inc(_M_FAILED)
            try:
                _update_queue_attempt(conn, qrow.queue_id, f"case_load_failed: {str(exc)[:200]}")
                conn.commit()
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            log.warning(
                "sheet_flush_case_load_failed",
                extra={
                    "queue_id": qrow.queue_id,
                    "voc_case_id": qrow.voc_case_id,
                    "target_tab": target_tab,
                    "reason": str(exc)[:200],
                },
            )
            continue

        if case_missing:
            # Case was deleted — queue row is orphan; bump attempt + skip.
            result.failed += 1
            try:
                _update_queue_attempt(conn, qrow.queue_id, "case_not_found")
                conn.commit()
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            log.warning(
                "sheet_flush_case_missing",
                extra={
                    "queue_id": qrow.queue_id,
                    "voc_case_id": qrow.voc_case_id,
                    "target_tab": target_tab,
                },
            )
            continue

        # Build payload (catch shape mismatches loudly). Dispatch by tab.
        try:
            if is_pending_capa and build_pending_capa_row is not None:
                row_cells = build_pending_capa_row(case)
            else:
                row_cells = build_payload_row(case)
        except Exception as exc:  # noqa: BLE001
            result.failed += 1
            _metric_inc(_M_FAILED)
            try:
                _update_queue_attempt(
                    conn,
                    qrow.queue_id,
                    f"payload_build_failed: {str(exc)[:200]}",
                )
                conn.commit()
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            log.error(
                "sheet_flush_payload_build_failed",
                extra={
                    "voc_case_id": case_voc_case_id,
                    "target_tab": target_tab,
                    "reason": str(exc)[:200],
                },
            )
            continue

        if dry_run:
            result.dry_run_skipped += 1
            _metric_inc(_M_DRY_RUN)
            if is_pending_capa:
                _metric_inc(_PC_DRY_RUN)
            log.info(
                "sheet_flush_dry_run_skip",
                extra={
                    "voc_case_id": case_voc_case_id,
                    "queue_id": qrow.queue_id,
                    "target_tab": target_tab,
                    "preview_cells_first3": row_cells[:3],
                    "gate_env": DRY_RUN_ENV_VAR,
                },
            )
            # DO NOT touch queue or case — stays pending for next session.
            continue

        # LIVE path — only reachable when VOC_CT_SHEET_WRITER_DRY_RUN=0.
        active_tab_name = PENDING_CAPA_SHEET_TAB_NAME if is_pending_capa else VOC_SHEET_TAB_NAME
        sheet_row_num, err = gws_sheets_append(
            VOC_SHEET_WORKBOOK_ID,
            active_tab_name,
            row_cells,
        )

        if err:
            result.failed += 1
            _metric_inc(_M_FAILED)
            try:
                _update_queue_attempt(conn, qrow.queue_id, err)
                conn.commit()
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            new_attempt = qrow.attempt_count + 1
            if new_attempt >= SHEET_MAX_ATTEMPTS:
                result.attempts_exhausted += 1
                _metric_inc(_M_EXHAUSTED)
                log.error(
                    "sheet_flush_attempts_exhausted",
                    extra={
                        "queue_id": qrow.queue_id,
                        "voc_case_id": case_voc_case_id,
                        "target_tab": target_tab,
                        "attempts": new_attempt,
                        "last_error": err[:200],
                    },
                )
            else:
                log.warning(
                    "sheet_flush_append_failed",
                    extra={
                        "queue_id": qrow.queue_id,
                        "voc_case_id": case_voc_case_id,
                        "target_tab": target_tab,
                        "attempts": new_attempt,
                        "reason": err[:200],
                    },
                )
            continue

        # Success — commit queue + case + audit row in one TX.
        try:
            _mark_queue_appended(
                conn,
                qrow.queue_id,
                case_voc_case_id,
                sheet_row_num,
                target_tab=target_tab,
            )
            conn.commit()
            result.appended += 1
            _metric_inc(_M_APPENDED)
            if is_pending_capa and _PC_APPENDED is not None:
                _metric_inc(_PC_APPENDED)
            log.info(
                "sheet_flush_appended",
                extra={
                    "voc_case_id": case_voc_case_id,
                    "target_tab": target_tab,
                    "sheet_row_num": sheet_row_num,
                },
            )
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            # Sheet write succeeded but DB commit failed — known leak risk.
            # Surface loudly; downstream the row will be re-tried, and the
            # gws-side dedup is not strong. Mark as failed for now.
            result.failed += 1
            _metric_inc(_M_FAILED)
            log.error(
                "sheet_flush_post_append_commit_failed",
                extra={
                    "voc_case_id": case_voc_case_id,
                    "target_tab": target_tab,
                    "sheet_row_num": sheet_row_num,
                    "reason": str(exc)[:200],
                },
            )

    # Post-pass gauge refresh — pending_capa queue depth for ops dashboards
    # + G-guard floor. Best-effort; failure is logged not raised.
    if _PENDING_CAPA_AVAILABLE and update_queue_depth_gauge is not None:
        try:
            depth = update_queue_depth_gauge(conn)
            log.info("pending_capa_queue_depth", extra={"depth": depth})
        except Exception as exc:  # pragma: no cover
            try:
                conn.rollback()
            except Exception:
                pass
            log.warning(
                "pending_capa_queue_depth_failed",
                extra={"reason": str(exc)[:200]},
            )

    log.info(
        "sheet_flush_done",
        extra={
            "seen": result.seen,
            "appended": result.appended,
            "dry_run_skipped": result.dry_run_skipped,
            "failed": result.failed,
            "attempts_exhausted": result.attempts_exhausted,
        },
    )
    return result


__all__ = [
    "ADVISORY_LOCK_KEY_FLUSH",
    "CUSTOMER_VOC_HEADERS",
    "DRY_RUN_ENV_VAR",
    "SHEET_FLUSH_BATCH_LIMIT",
    "SHEET_MAX_ATTEMPTS",
    "VOC_SHEET_TAB_NAME",
    "VOC_SHEET_WORKBOOK_ID",
    "build_payload_row",
    "gws_sheets_append",
    "is_dry_run",
    "run_flush",
    "_CaseRecord",
    "_FlushResult",
    "_QueueRow",
]
