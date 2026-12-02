"""M16 Phase 1c — Customer VOC sheet gap backfill.

READ of Customer VOC sheet rows whose `Date` falls in the gap window (hourly; default
2026-04-01 → today), INSERT the ones voc.complaint does not hold yet. Identity is the
ticket id, or for a row without one the content key (date, request id, summary) — never
the sheet row number (T-25, 2026-10-22: rows deleted above shifted every later row onto a
number an older complaint held, so ~2,000 complaints were skipped for five weeks). The newly
inserted voc.complaint rows are then picked up by the existing backfill-legacy
subcommand on its next pass — this module does NOT chain into backfill-legacy
directly; it just lands the rows in voc.complaint.

READ path: src.lib.sheets_sa_client (SA-auth, no OAuth keyring; proven by
training_sheet_sync.py / wow_complaints_sync.py / vpp_mp_sync.py). The locked
workbook ID is verified against docs/voc-sheet-schema.md.

Grant probe: voc_aggregator currently has SELECT on voc.complaint (mig 076 §8)
but NOT INSERT/UPDATE. This subcommand probes by attempting one INSERT inside
a SAVEPOINT — if 'permission denied for table complaint' fires, we log a
clear warning + skip the write phase with `voc_complaint_grant_ok=False` in
the summary, flagging Mig 080 as a candidate to GRANT INSERT, UPDATE ON
voc.complaint TO voc_aggregator.

Author: Agent A — M16 Phase 1c fleet (2026-05-15).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Customer VOC workbook (canonical — verified docs/voc-sheet-schema.md).
VOC_SHEET_WORKBOOK_ID = "YOUR_GOOGLE_SHEET_ID"
VOC_SHEET_TAB_NAME = "Customer VOC"

# Gap window (spec §10): post-legacy-backfill (2026-03-31) → pre-Phase-1a-live (2026-05-13).
DEFAULT_GAP_START = date(2026, 4, 1)
DEFAULT_GAP_END = date(2026, 5, 13)

# Read range — 28-col schema lives within A:AB, fetch generously.
SHEET_READ_RANGE = "A1:BB20000"

# Advisory lock — separate from refresh(816), reflect(817), flush(818).
ADVISORY_LOCK_KEY_SHEET_GAP = 819

# `sheet_source` value for rows written via this backfill — distinct from
# voc_sheet_sync's 'vsheet' marker so reconcile can tell them apart.
SHEET_SOURCE_TAG = "m16_phase1c_gap_backfill"


# ---------------------------------------------------------------------------
# Prometheus counters
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_INSERTED = Counter(
        "voc_complaints_sheet_gap_inserted_total",
        "voc.complaint rows inserted by sheet-gap backfill",
    )
    _M_SKIPPED_DUP = Counter(
        "voc_complaints_sheet_gap_skipped_dup_total",
        "voc.complaint rows skipped (already present)",
    )
    _M_SKIPPED_OUT_OF_RANGE = Counter(
        "voc_complaints_sheet_gap_skipped_out_of_range_total",
        "sheet rows skipped (Date outside gap window)",
    )
    _M_GRANT_DENIED = Counter(
        "voc_complaints_sheet_gap_grant_denied_total",
        "Times voc_aggregator was denied INSERT on voc.complaint",
    )
else:  # pragma: no cover
    _M_INSERTED = _M_SKIPPED_DUP = _M_SKIPPED_OUT_OF_RANGE = _M_GRANT_DENIED = None


def _metric_inc(metric, n: int = 1) -> None:
    if metric is None or n == 0:
        return
    try:
        metric.inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class _GapResult:
    rows_read: int = 0
    rows_inserted: int = 0
    rows_skipped_dup: int = 0
    rows_skipped_outside_range: int = 0
    voc_complaint_grant_ok: bool = True
    # T-25 guard: in-window sheet tickets still absent from voc.complaint after the run.
    # Non-zero fails the run, so a silent skip like the row-number one cannot recur unseen.
    tickets_missing_after: int = 0
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Date parsing — Sheet uses "dd/mm/yyyy, hh:mm am/pm" but rows can be sparse
# ---------------------------------------------------------------------------


def _parse_sheet_date(cell: str) -> Optional[date]:
    """Best-effort parse — empty/garbage → None. Sheet dates are 'dd/mm/yyyy, ...'."""
    if not cell:
        return None
    cell = cell.strip()
    if not cell:
        return None
    # Strip everything after the first comma.
    head = cell.split(",", 1)[0].strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(head, fmt).date()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# Header resolution (header-name-resolved, NOT positional)
# ---------------------------------------------------------------------------


# Map canonical header → voc.complaint column name. Trailing spaces preserved.
HEADER_TO_COL: dict[str, str] = {
    "Date": "date",
    "Complaint Source": "source",
    "Ticket ID": "ticket_id",
    "Request ID": "request_id",
    "Channel": "channel",
    "Complaint Summary": "complaint_summary",
    "Complaint Details": "complaint_details",
    "Complaint Identifier": "test_identifier",
    "VOC Category": "category",
    "VOC Sub category ": "subcategory",
    "Fatal?": "fatal",
    "Issue Identified": "issue_identified",
    "Error?": "error_flag",
    "Corrective Action": "corrective_action",
    "Status": "status",
    "City": "city",
    "RCA Categories": "rca_categories",
}


def _normalize_header(header: str) -> str:
    """Normalize a sheet header for matching: strip + casefold.

    The live sheet uses ALL-CAPS headers (e.g. 'DATE', 'VOC SUB CATEGORY')
    while HEADER_TO_COL keys are the canonical mixed-case spellings (some
    with trailing space). Normalizing both sides makes matching
    case-insensitive and whitespace-tolerant while _build_header_index still
    returns the canonical HEADER_TO_COL keys that _build_row_params expects.
    """
    return header.strip().casefold() if isinstance(header, str) else ""


_NORMALIZED_TO_CANONICAL: dict[str, str] = {_normalize_header(canonical): canonical for canonical in HEADER_TO_COL}


def _build_header_index(headers: list[str]) -> dict[str, int]:
    """Map canonical-header → first matching column index.

    Matching is case-insensitive and tolerates surrounding whitespace; the
    returned keys are always the canonical HEADER_TO_COL spellings (including
    the trailing space in 'VOC Sub category ') so _build_row_params is
    unaffected. Duplicate equivalent headers resolve first-column-wins.
    Unknown headers are ignored.
    """
    out: dict[str, int] = {}
    for idx, h in enumerate(headers):
        canonical = _NORMALIZED_TO_CANONICAL.get(_normalize_header(h))
        if canonical is not None and canonical not in out:
            out[canonical] = idx
    return out


# ---------------------------------------------------------------------------
# INSERT SQL — identity is the ticket id, else the content key (T-25)
# ---------------------------------------------------------------------------

# sheet_row_num is stored for reference only: it is a position, and positions move when
# rows above are deleted. Mig 242 dropped UNIQUE(sheet_source, sheet_row_num).
# Rows WITH a ticket id: the UNIQUE(ticket_id) constraint is the conflict target.
_INSERT_COLS = """
    request_id, ticket_id, date, channel, category, subcategory, city,
    source, test_identifier, sheet_source, sheet_row_num,
    complaint_summary, complaint_details, issue_identified,
    error_flag, fatal, corrective_action, status, rca_categories
"""
_INSERT_VALUES = """
    %(request_id)s, %(ticket_id)s, %(date)s::date, %(channel)s, %(category)s,
    %(subcategory)s, %(city)s, %(source)s, %(test_identifier)s,
    %(sheet_source)s, %(sheet_row_num)s::int,
    %(complaint_summary)s, %(complaint_details)s, %(issue_identified)s,
    %(error_flag)s, %(fatal)s, %(corrective_action)s, %(status)s,
    %(rca_categories)s
"""
_INSERT_BY_TICKET_SQL = f"""
INSERT INTO voc.complaint ({_INSERT_COLS})
VALUES ({_INSERT_VALUES})
ON CONFLICT (ticket_id) DO NOTHING
RETURNING complaint_id
"""

# Rows WITHOUT a ticket id: NULLs never conflict, so the content key is checked explicitly.
# Safe against concurrent writers because the run holds advisory lock 819.
_NO_TICKET_KEY_SQL = """
    c.ticket_id IS NULL
    AND c.date IS NOT DISTINCT FROM %(date)s::date
    AND c.request_id IS NOT DISTINCT FROM %(request_id)s::text
    AND c.complaint_summary IS NOT DISTINCT FROM %(complaint_summary)s::text
"""
_INSERT_NO_TICKET_SQL = f"""
INSERT INTO voc.complaint ({_INSERT_COLS})
SELECT {_INSERT_VALUES}
WHERE NOT EXISTS (SELECT 1 FROM voc.complaint c WHERE {_NO_TICKET_KEY_SQL})
RETURNING complaint_id
"""

_EXISTING_TICKETS_SQL = "SELECT ticket_id FROM voc.complaint WHERE ticket_id = ANY(%s)"
_EXISTING_NO_TICKET_KEYS_SQL = "SELECT date, request_id, complaint_summary FROM voc.complaint WHERE ticket_id IS NULL"


def _content_key(params: dict[str, Any]) -> tuple:
    return (params["date"], params["request_id"], params["complaint_summary"])


def _existing_keys(conn, params_list: list[dict[str, Any]]) -> tuple[set[str], set[tuple]]:
    """Ticket ids and no-ticket content keys already in voc.complaint (any sheet_source)."""
    tickets = sorted({p["ticket_id"] for p in params_list if p["ticket_id"]})
    with conn.cursor() as cur:
        cur.execute(_EXISTING_TICKETS_SQL, (tickets,))
        have_tickets = {r[0] for r in cur.fetchall()}
        cur.execute(_EXISTING_NO_TICKET_KEYS_SQL)
        have_content = {tuple(r) for r in cur.fetchall()}
    return have_tickets, have_content


def _build_row_params(
    raw_row: list[str],
    header_idx: dict[str, int],
    sheet_row_num: int,
) -> dict[str, Any]:
    """Map one raw sheet row (using header_idx) → voc.complaint params dict."""

    def cell(header: str) -> Optional[str]:
        idx = header_idx.get(header)
        if idx is None or idx >= len(raw_row):
            return None
        v = raw_row[idx]
        if isinstance(v, str):
            v = v.strip()
        return v or None

    date_str = cell("Date") or ""
    parsed_date = _parse_sheet_date(date_str)

    return {
        "request_id": cell("Request ID"),
        "ticket_id": cell("Ticket ID"),
        "date": parsed_date,
        "channel": cell("Channel"),
        "category": cell("VOC Category"),
        "subcategory": cell("VOC Sub category "),
        "city": cell("City"),
        "source": cell("Complaint Source"),
        "test_identifier": cell("Complaint Identifier"),
        "sheet_source": SHEET_SOURCE_TAG,
        "sheet_row_num": sheet_row_num,
        "complaint_summary": cell("Complaint Summary"),
        "complaint_details": cell("Complaint Details"),
        "issue_identified": cell("Issue Identified"),
        "error_flag": cell("Error?"),
        "fatal": cell("Fatal?"),
        "corrective_action": cell("Corrective Action"),
        "status": cell("Status"),
        "rca_categories": cell("RCA Categories"),
    }


# ---------------------------------------------------------------------------
# Grant probe — attempt one INSERT in a SAVEPOINT; bail clean if denied
# ---------------------------------------------------------------------------


def _probe_voc_complaint_insert_grant(conn, log: logging.Logger) -> bool:
    """Probe by attempting a single throw-away INSERT (which will conflict)
    inside a SAVEPOINT, then rolling back. Returns True if SQL was accepted
    by the planner; False if 'permission denied' fires."""
    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT grant_probe")
            cur.execute(
                """
                INSERT INTO voc.complaint
                    (ticket_id, sheet_source, sheet_row_num, source, status)
                VALUES ('m16_phase1c_grant_probe', 'm16_phase1c_grant_probe', -1, 'probe', 'probe')
                ON CONFLICT (ticket_id) DO NOTHING
                """,
            )
            cur.execute("ROLLBACK TO SAVEPOINT grant_probe")
            cur.execute("RELEASE SAVEPOINT grant_probe")
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        text = str(exc).lower()
        denied = "permission denied" in text or "must be owner" in text
        if denied:
            log.error(
                "sheet_gap_grant_denied",
                extra={
                    "reason": str(exc)[:200],
                    "mig_080_candidate": ("GRANT INSERT, UPDATE ON voc.complaint TO voc_aggregator;"),
                },
            )
            _metric_inc(_M_GRANT_DENIED)
            return False
        # Other errors (table missing, etc.) — surface as denied too so we
        # skip the write phase cleanly.
        log.error(
            "sheet_gap_grant_probe_failed",
            extra={"reason": str(exc)[:200]},
        )
        return False


# ---------------------------------------------------------------------------
# Sheet read — paginated + retry via shared module
# ---------------------------------------------------------------------------


def _read_sheet_values(log: logging.Logger) -> tuple[list[list[str]], Optional[str]]:
    """Pull the Customer VOC tab via paginated read with retry.

    Paginated to avoid oversized-range errors. Retries up to 3 times with
    exponential backoff (1s, 2s, 4s) to tolerate transient Sheets API flakes.
    Returns (values, err).
    """
    try:
        from src.workers._training_shared import _read_range_paginated
    except ImportError as exc:
        return [], f"_training_shared unavailable: {exc}"

    # Extract column span from read range (e.g., "A1:BB20000" → "A:BB").
    # Safe to assume the format since it's a constant we control.
    range_parts = SHEET_READ_RANGE.split(":")
    if len(range_parts) != 2:
        return [], f"invalid SHEET_READ_RANGE format: {SHEET_READ_RANGE}"

    left_col = range_parts[0].rstrip("0123456789")  # "A1" → "A"
    right_col = range_parts[1].rstrip("0123456789")  # "BB20000" → "BB"
    a1_cols = f"{left_col}:{right_col}"

    values, err = _read_range_paginated(
        VOC_SHEET_WORKBOOK_ID,
        VOC_SHEET_TAB_NAME,
        a1_cols,
        log,
    )
    return values, err


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------


def run_sheet_gap_backfill(
    conn,
    dry_run: bool,
    gap_start: date,
    gap_end: date,
    log: logging.Logger,
) -> _GapResult:
    """One-shot fill of voc.complaint for the gap_start..gap_end window.

    Returns _GapResult. On grant-denied, returns voc_complaint_grant_ok=False
    AND rows_inserted=0 (caller's summary reflects this; the operator sees
    Mig 080 candidate in the log warning).
    """
    result = _GapResult()

    values, err = _read_sheet_values(log)
    if err:
        result.errors.append(err)
        log.error("sheet_gap_read_failed", extra={"reason": err[:200]})
        return result
    if not values or len(values) < 2:
        log.warning("sheet_gap_empty_sheet", extra={"rows": len(values)})
        return result

    headers = values[0]
    header_idx = _build_header_index(headers)
    if "Date" not in header_idx:
        result.errors.append("missing 'Date' header in Customer VOC tab")
        log.error(
            "sheet_gap_no_date_header",
            extra={"headers_seen": headers[:30]},
        )
        return result

    data_rows = values[1:]
    log.info(
        "sheet_gap_read_done",
        extra={
            "rows": len(data_rows),
            "gap_start": str(gap_start),
            "gap_end": str(gap_end),
        },
    )

    # In-range filter
    in_range_rows: list[tuple[int, list[str]]] = []
    for i, raw in enumerate(data_rows, start=2):  # row 1 = header
        date_idx = header_idx.get("Date")
        cell = raw[date_idx] if date_idx is not None and date_idx < len(raw) else ""
        d = _parse_sheet_date(cell)
        if d is None or d < gap_start or d > gap_end:
            result.rows_skipped_outside_range += 1
            _metric_inc(_M_SKIPPED_OUT_OF_RANGE)
            continue
        in_range_rows.append((i, raw))

    result.rows_read = len(in_range_rows)
    log.info(
        "sheet_gap_in_range",
        extra={
            "in_range": len(in_range_rows),
            "outside_range": result.rows_skipped_outside_range,
        },
    )

    mapped: list[dict[str, Any]] = []
    for sheet_row_num, raw in in_range_rows:
        try:
            mapped.append(_build_row_params(raw, header_idx, sheet_row_num))
        except Exception as exc:  # noqa: BLE001
            result.errors.append(f"row {sheet_row_num} map failed: {str(exc)[:160]}")

    if dry_run:
        # Exact would-insert count: rows whose ticket id (or content key) the DB lacks,
        # counted once per key as the live pass would. Reads only.
        have_tickets, have_content = _existing_keys(conn, mapped)
        seen_t: set[str] = set()
        seen_c: set[tuple] = set()
        for params in mapped:
            t = params["ticket_id"]
            if t:
                new = t not in have_tickets and t not in seen_t
                seen_t.add(t)
            else:
                key = _content_key(params)
                new = key not in have_content and key not in seen_c
                seen_c.add(key)
            if new:
                result.rows_inserted += 1  # "would insert"
            else:
                result.rows_skipped_dup += 1
        return result

    # Probe grant before writing.
    if not _probe_voc_complaint_insert_grant(conn, log):
        result.voc_complaint_grant_ok = False
        result.errors.append(
            "voc_aggregator lacks INSERT on voc.complaint — Mig 080 candidate: "
            "GRANT INSERT, UPDATE ON voc.complaint TO voc_aggregator;"
        )
        return result

    # Live INSERT loop — per-row SAVEPOINT (same pattern as legacy backfill).
    for params in mapped:
        sheet_row_num = params["sheet_row_num"]
        sql = _INSERT_BY_TICKET_SQL if params["ticket_id"] else _INSERT_NO_TICKET_SQL
        try:
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT gap_sp")
                cur.execute(sql, params)
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT gap_sp")
            if row is None:
                # ON CONFLICT swallowed — already present.
                result.rows_skipped_dup += 1
                _metric_inc(_M_SKIPPED_DUP)
            else:
                result.rows_inserted += 1
                _metric_inc(_M_INSERTED)
            # Commit per-row so partial progress is durable.
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT gap_sp")
                    cur_rb.execute("RELEASE SAVEPOINT gap_sp")
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            result.errors.append(f"row {sheet_row_num} INSERT failed: {str(exc)[:200]}")
            log.warning(
                "sheet_gap_insert_failed",
                extra={
                    "sheet_row_num": sheet_row_num,
                    "reason": str(exc)[:200],
                },
            )

    # T-25 guard: every in-window sheet ticket must now be in voc.complaint.
    tickets = {p["ticket_id"] for p in mapped if p["ticket_id"]}
    have_tickets, _ = _existing_keys(conn, mapped)
    missing = tickets - have_tickets
    result.tickets_missing_after = len(missing)
    if missing:
        result.errors.append(
            f"{len(missing)} sheet tickets still missing from voc.complaint after the run "
            f"(e.g. {sorted(missing)[:3]})"
        )
        log.error("sheet_gap_tickets_missing_after", extra={"missing": len(missing)})
    return result


__all__ = [
    "ADVISORY_LOCK_KEY_SHEET_GAP",
    "DEFAULT_GAP_END",
    "DEFAULT_GAP_START",
    "HEADER_TO_COL",
    "SHEET_SOURCE_TAG",
    "VOC_SHEET_TAB_NAME",
    "VOC_SHEET_WORKBOOK_ID",
    "_GapResult",
    "_build_header_index",
    "_build_row_params",
    "_parse_sheet_date",
    "_probe_voc_complaint_insert_grant",
    "run_sheet_gap_backfill",
]
