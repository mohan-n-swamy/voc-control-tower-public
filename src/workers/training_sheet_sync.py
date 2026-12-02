"""
training-sheet-sync worker — M5 Sheet → training.event ingest.

Reads the 4 main tabs of the "FieldSpecialist Training Tracker" Google Sheet
(workbook 1EXAMPLE_SHEET_ID_00000000000000000000000000) and UPSERTs
into training.event. Sister worker to mple_sync (CSV path); same
schema target. Mple API path remains separate (mple_sync.py).

4 tabs ingested (each = a distinct event kind per FieldSpecialist):
  - "Induction Session Tracker"   → course_kind='induction'    (ONCE per FieldSpecialist)
  - "Refresher Tracker"           → course_kind='refresher'    (periodic)
  - "Recertification tracker"     → course_kind='recertification' (annual; next_refresher_at populated)
  - "Deroster Tracker"            → variable kind (deroster / deroster_preeval / deroster_retraining)

Bridge: specialist EMP ID (sheet) → specialist_360.identity.specialist_id (SCD-2; latest active).
        Canonical active filter: status='active' AND is_deleted=FALSE, ORDER BY ingested_at DESC LIMIT 1.

Upsert conflict key: UNIQUE (specialist_id, course_id, COALESCE(started_at, assigned_at)).
course_id is stable per source row: "sheet:<tab>:r<row_num>".

Two modes:
  backfill — read ALL tabs end-to-end.
  refresh  — read ALL tabs but only persist rows whose training date falls in the
             last 30 days (default). Idempotent — same row keys, UPSERT semantics.

Sheet read path:
  - PROD: Service Account → OAuth2 → Sheets REST (src.lib.sheets_sa_client).
    Triggered when VOC_CT_SA_PATH or GOOGLE_SA_PATH points at a readable SA keyfile.
  - DEV/fallback: gws sheets +read subprocess (work-account keyring), per
    ~/.claude/rules/skill-routing.md. Kept so local-laptop dev path stays working.

Pagination: 500 rows per fetch (both paths) to stay well under cell limits.

Strict-header check (default ON): if normalized leading headers don't match,
abort. Override with --no-strict-header for emergency sync against a drifted tab.
Normalization: lowercase + collapse whitespace (incl. internal newlines).
Parentheticals preserved (they disambiguate Soft Skills vs Technical).

Default dry-run unless EXECUTE_M5_INGEST=1 in env (write-guard for prod safety).

Exit codes (LLD §Conventions):
  0 = ok | 1 = upstream-error (Sheets) | 2 = data-error (header drift) | 3 = config-error

Last stdout line = {"summary": {...}} (TrainingSheetSyncSummary).
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import TrainingSheetSyncSummary
from src.workers._training_shared import _gws_read_range as _gws_read_range_shared

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Locked workbook ID — "FieldSpecialist Training Tracker" (Mohan 2026-05-14).
TRAINING_SHEET_WORKBOOK_ID = "YOUR_GOOGLE_SHEET_ID"

# Override env var (tests + emergency sync)
_SHEET_ID_ENV_VAR = "TRAINING_SHEET_WORKBOOK_ID"

# Pagination size per gws read (rows). 500 × ~43 cols = ~22K cells, well under
# Sheets API per-call limits, even on the 35-col Refresher tab (3,111 rows = 7 pages).
_PAGE_SIZE = 500

# Run source label written into training.ingest_run.source.
_RUN_SOURCE = "training_sheet:v1"


# IST → UTC offset for date parsing (no DST in India).
_IST_OFFSET_SECONDS = 5 * 3600 + 30 * 60


# ---------------------------------------------------------------------------
# Tab specifications — strict header check anchors on the first N columns.
# Header strings copied verbatim from the live sheet (Mohan 2026-05-14).
# ---------------------------------------------------------------------------


@dataclass
class _TabSpec:
    """One sheet tab + its row mapper."""

    tab_name: str
    expected_first_headers: list[str]  # leading columns — drift check
    course_kind_default: str  # may be overridden per-row (deroster)
    a1_range: str  # "A:Z" (28 cols) etc.


# expected_first_headers stored in NORMALIZED form (lowercase, whitespace
# collapsed, newlines → space). Verified live 2026-05-14 via SA fetch.

_TAB_INDUCTION = _TabSpec(
    tab_name="Induction Session Tracker",
    expected_first_headers=[
        "type of intervention",
        "city",
        "training location",
        "trainer name (soft skills)",
        "trainer name (technical)",
        "specialist emp id",
        "specialist name",
        "date of joining (double tap for calender)",
    ],
    course_kind_default="induction",
    a1_range="A:AQ",  # 43 cols
)

_TAB_REFRESHER = _TabSpec(
    tab_name="Refresher Tracker",
    expected_first_headers=[
        "type of intervention",
        "city",
        "trainer name (soft skills)",
        "trainer name (technical)",
        "specialist name",
        "specialist emp id",
        "date of joining (double tap for calender)",
    ],
    course_kind_default="refresher",
    a1_range="A:AI",  # 35 cols
)

_TAB_RECERTIFICATION = _TabSpec(
    tab_name="Recertification tracker",
    expected_first_headers=[
        "type of intervention",
        "city",
        "trainer name",
        "specialist name",
        "specialist emp id",
        "date of joining (double tap for calender)",
    ],
    course_kind_default="recertification",
    a1_range="A:AD",  # 30 cols
)

_TAB_DEROSTER = _TabSpec(
    tab_name="Deroster Tracker",
    expected_first_headers=[
        "type of intervention",
        "city",
        "trainer name",
        "specialist name",
        "specialist emp id",
        "date of joining (double tap for calender)",
    ],
    course_kind_default="deroster",  # overridden per-row from "Type of intervention"
    a1_range="A:CB",  # 80 cols
)

_ALL_TABS = [_TAB_INDUCTION, _TAB_REFRESHER, _TAB_RECERTIFICATION, _TAB_DEROSTER]


# Course-kind normalization map (col 0 raw → canonical lowercase).
_COURSE_KIND_MAP: dict[str, str] = {
    "induction": "induction",
    "refresher training": "refresher",
    "refresher": "refresher",
    "recertification": "recertification",
    "deroster": "deroster",
    "pre-evaluation": "deroster_preeval",
    "pre evaluation": "deroster_preeval",
    "preevaluation": "deroster_preeval",
    "retraining": "deroster_retraining",
}


# ---------------------------------------------------------------------------
# DB connection — voc_training writer role
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_training via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


# ---------------------------------------------------------------------------
# training.ingest_run + training.sync_run helpers
# ---------------------------------------------------------------------------


def _insert_ingest_run(conn, mode: str) -> Optional[int]:
    """INSERT training.ingest_run row in 'running' state; return run_id."""
    now = datetime.now(tz=timezone.utc)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO training.ingest_run (source, mode, started_at, status)
                VALUES (%s, %s, %s, 'running')
                RETURNING run_id
                """,
                (_RUN_SOURCE, mode, now),
            )
            row = cur.fetchone()
        conn.commit()
        return int(row[0]) if row else None
    except Exception:
        conn.rollback()
        return None


def _finalize_ingest_run(
    conn,
    run_id: int,
    status: str,
    rows_read: int,
    rows_upserted: int,
    rows_skipped: int,
    rows_unresolved: int,
    error: Optional[str] = None,
) -> None:
    """UPDATE training.ingest_run to final state."""
    now = datetime.now(tz=timezone.utc)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE training.ingest_run
                   SET finished_at     = %s,
                       status          = %s,
                       rows_read       = %s,
                       rows_upserted   = %s,
                       rows_skipped    = %s,
                       rows_unresolved = %s,
                       error           = %s
                 WHERE run_id = %s
                """,
                (now, status, rows_read, rows_upserted, rows_skipped, rows_unresolved, error, run_id),
            )
        conn.commit()
    except Exception:
        conn.rollback()


def _insert_sync_run(conn, run_id: Optional[int], pull_id: str, status: str) -> None:
    """Log a sync-run header row (one per backfill invocation)."""
    if not run_id:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO training.sync_run (ingest_run_id, source_pull_id, status, finished_at)
                VALUES (%s, %s, %s, NOW())
                """,
                (run_id, pull_id, status),
            )
        conn.commit()
    except Exception:
        conn.rollback()


# ---------------------------------------------------------------------------
# specialist_360.identity bridge — emp_id → specialist_id (SCD-2-aware)
# ---------------------------------------------------------------------------


def _build_active_bridge(conn) -> dict[str, int]:
    """Load the training-attribution bridge: emp_id (normalized) → specialist_id.

    LEAVER-INCLUSIVE (Mohan 2026-05-29). Training is HISTORICAL — a leaver's
    induction/refresher/deroster records still belong to them, so attribution must
    span ALL identity rows, not just the canonical active set. Previously this filtered
    `status='active' AND is_deleted=FALSE`, which silently dropped ~2065 leaver medics
    (they have valid specialist_ids in identity) → their training never landed.

    The canonical active definition (feedback_active_specialist_definition.md) is UNCHANGED
    for current-roster surfaces; this bridge is training-specific.

    Re-joiners (same emp_id, multiple specialist_ids): prefer the ACTIVE row, then the
    latest specialist_id — so live medics still resolve to their active specialist_id.
    """
    sql = """
    SELECT DISTINCT ON (UPPER(BTRIM(emp_id)))
           UPPER(BTRIM(emp_id)) AS emp_id_key,
           specialist_id
      FROM specialist_360.identity
     WHERE emp_id IS NOT NULL
     ORDER BY UPPER(BTRIM(emp_id)),
              (status = 'active' AND is_deleted = FALSE) DESC,
              specialist_id DESC
    """
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
    return {str(emp_key): int(specialist_id) for emp_key, specialist_id in rows if emp_key}


def _resolve_specialist_id(emp_id: str, bridge: dict[str, int]) -> Optional[int]:
    """Normalize emp_id (strip + upper) and return specialist_id or None."""
    if not emp_id:
        return None
    key = str(emp_id).strip().upper()
    return bridge.get(key)


# ---------------------------------------------------------------------------
# gws CLI helpers — work-account, +read paginated
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# SA-path read — preferred when VOC_CT_SA_PATH/GOOGLE_SA_PATH is set
# ---------------------------------------------------------------------------

# Lazy module-level token cache to avoid re-signing JWT for every page
_SA_TOKEN: Optional[str] = None


def _sa_path_active() -> bool:
    """Cheap check — does a usable SA keyfile exist? Used to pick read path."""
    from src.lib.sheets_sa_client import is_sa_path_configured

    return is_sa_path_configured()


def _sa_token(log: logging.Logger, force: bool = False) -> Optional[str]:
    """Fetch (and cache) an OAuth2 access token for the configured SA. None on failure."""
    global _SA_TOKEN
    if _SA_TOKEN is not None and not force:
        return _SA_TOKEN
    try:
        from src.lib.sheets_sa_client import get_sheets_token

        _SA_TOKEN = get_sheets_token(force_refresh=force)
        return _SA_TOKEN
    except Exception as exc:
        log.error("sa_token_failed", extra={"reason": str(exc)})
        return None


def _sa_read_range(
    sheet_id: str, tab_name: str, a1_range: str, log: logging.Logger
) -> tuple[list[list[str]], Optional[str]]:
    """Read one A1 range via SA → Sheets REST. Returns (rows, error)."""
    from src.lib.sheets_sa_client import fetch_range

    token = _sa_token(log)
    if not token:
        return [], "SA token fetch failed"
    try:
        rows = fetch_range(token, sheet_id, tab_name, a1_range)
        return rows, None
    except RuntimeError as exc:
        # One retry with token refresh on 401-ish errors
        if "401" in str(exc) or "403" in str(exc):
            token2 = _sa_token(log, force=True)
            if token2:
                try:
                    return fetch_range(token2, sheet_id, tab_name, a1_range), None
                except Exception as exc2:
                    return [], f"SA retry failed: {exc2}"
        return [], f"SA fetch failed: {exc}"
    except Exception as exc:
        return [], f"SA fetch exception: {exc}"


def _gws_read_range(sheet_id: str, a1_range: str, log: logging.Logger) -> tuple[list[list[str]], Optional[str]]:
    """Canonical gws read — imported from _training_shared."""
    return _gws_read_range_shared(sheet_id, a1_range, log)


def _parse_a1_cols(a1_range: str) -> str:
    """Extract the column-span portion of an A1 range (e.g. 'A:AQ' from 'A:AQ')."""
    # Already in col-only form like "A:AQ"
    if re.fullmatch(r"[A-Z]+:[A-Z]+", a1_range):
        return a1_range
    return a1_range


def _read_range_dispatch(
    sheet_id: str,
    tab_name: str,
    a1_range_with_tab: str,
    bare_a1_range: str,
    log: logging.Logger,
) -> tuple[list[list[str]], Optional[str]]:
    """Route to SA path when configured; else gws subprocess.

    `a1_range_with_tab` is the gws-style "'Tab'!A1:Z9999" (subprocess input).
    `bare_a1_range` is the "A1:Z9999" portion (SA REST input — tab passed separate).
    """
    if _sa_path_active():
        return _sa_read_range(sheet_id, tab_name, bare_a1_range, log)
    return _gws_read_range(sheet_id, a1_range_with_tab, log)


def _read_tab_paginated(
    sheet_id: str,
    tab: _TabSpec,
    log: logging.Logger,
) -> tuple[list[str], list[list[str]], Optional[str]]:
    """Read all rows for a tab via paginated SA/gws calls.

    Returns (headers, data_rows, error).
    First call reads row 1 (headers); subsequent calls read rows 2..end in pages.
    """
    col_span = _parse_a1_cols(tab.a1_range)
    left_col, right_col = col_span.split(":")

    # Header row
    header_range_gws = f"'{tab.tab_name}'!{left_col}1:{right_col}1"
    header_range_sa = f"{left_col}1:{right_col}1"
    header_rows, err = _read_range_dispatch(
        sheet_id,
        tab.tab_name,
        header_range_gws,
        header_range_sa,
        log,
    )
    if err:
        return [], [], err
    headers = header_rows[0] if header_rows else []
    if not headers:
        return [], [], f"empty header row for tab '{tab.tab_name}'"

    # Paginated data rows. Stop when a page returns < _PAGE_SIZE rows (or empty).
    all_data: list[list[str]] = []
    page = 0
    while True:
        start_row = 2 + page * _PAGE_SIZE
        end_row = start_row + _PAGE_SIZE - 1
        page_range_gws = f"'{tab.tab_name}'!{left_col}{start_row}:{right_col}{end_row}"
        page_range_sa = f"{left_col}{start_row}:{right_col}{end_row}"
        rows, err = _read_range_dispatch(
            sheet_id,
            tab.tab_name,
            page_range_gws,
            page_range_sa,
            log,
        )
        if err:
            log.warning("page_read_failed", extra={"tab": tab.tab_name, "page": page, "error": err})
            return headers, all_data, err
        if not rows:
            break
        all_data.extend(rows)
        if len(rows) < _PAGE_SIZE:
            break
        page += 1
        # Safety guard: cap pages at 20 (10K rows / tab).
        if page > 20:
            log.warning("page_cap_reached", extra={"tab": tab.tab_name, "pages": page})
            break

    return headers, all_data, None


# ---------------------------------------------------------------------------
# Row parsing — dates, scores, status, course_kind
# ---------------------------------------------------------------------------


def _parse_date_ist(value: str) -> Optional[datetime]:
    """Parse DD/MM/YYYY (or DD-MM-YYYY) → UTC-aware datetime at IST 00:00.

    Returns None on parse failure (caller logs as bad_date).
    Accepts trailing whitespace and a few common variants.
    """
    if not value or not value.strip():
        return None
    s = value.strip()
    # Pre-strip stray spaces around separators
    s = s.replace(".", "/").replace("-", "/")
    parts = s.split("/")
    if len(parts) != 3:
        return None
    try:
        d, m, y = parts
        d_i, m_i, y_i = int(d), int(m), int(y)
        if y_i < 100:  # short year — assume 20xx
            y_i += 2000
        # Build IST midnight, then convert to UTC
        ist_naive = datetime(y_i, m_i, d_i, 0, 0, 0)
        ist = ist_naive - timedelta(seconds=0)
        # IST is UTC+5:30 → UTC midnight = previous day 18:30 UTC
        utc_dt = ist - timedelta(seconds=_IST_OFFSET_SECONDS)
        return utc_dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _parse_score(value: str) -> Optional[float]:
    """Parse '87%' / '90' / '29' / 'N/A' / '' / '--' → float or None."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.upper() in {"N/A", "NA", "--", "-", "NULL", "NONE"}:
        return None
    s = s.rstrip("%").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _normalize_status(value: str) -> str:
    """'Certified' / 'Certified ' / 'Not certified' / '' → 'certified' / 'not_certified' / 'unknown'."""
    if not value:
        return "unknown"
    s = value.strip().lower()
    if s == "certified":
        return "certified"
    if s in {"not certified", "notcertified", "non certified", "not_certified"}:
        return "not_certified"
    if not s:
        return "unknown"
    return s.replace(" ", "_")


def _normalize_course_kind(raw_type: str, fallback: str) -> Optional[str]:
    """Map raw 'Type' column → canonical course_kind.

    Returns None for unknown values (caller logs unknown_course_kind + skips).
    """
    if not raw_type:
        return None
    key = raw_type.strip().lower()
    if key in _COURSE_KIND_MAP:
        return _COURSE_KIND_MAP[key]
    # Heuristic: substring match for the common prefixes (e.g. "Refresher Training Week 4")
    for prefix, canonical in _COURSE_KIND_MAP.items():
        if key.startswith(prefix):
            return canonical
    return None


def _normalize_header(h: str) -> str:
    """Aggressive header normalization: lowercase + collapse whitespace + \\n → space.

    Parentheticals preserved (they disambiguate Soft Skills vs Technical).
    Multi-space collapsed to single. Trailing/leading whitespace stripped.
    """
    if not h:
        return ""
    s = h.replace("\n", " ").replace("\r", " ").replace("\t", " ").strip().lower()
    # Collapse internal multi-space runs to single
    while "  " in s:
        s = s.replace("  ", " ")
    return s


def _header_index(headers: list[str]) -> dict[str, int]:
    """Build normalized-header → index map. Preserves first occurrence."""
    idx: dict[str, int] = {}
    for i, h in enumerate(headers):
        key = _normalize_header(h or "")
        if key and key not in idx:
            idx[key] = i
    return idx


def _cell(row: list[str], idx: dict[str, int], header) -> str:
    """Fetch a cell by header. `header` may be str OR list[str] (try each in order).

    First candidate that hits returns. '' on total miss / out-of-range / blank.
    Header strings are normalized via _normalize_header before lookup.
    """
    candidates: list[str]
    if isinstance(header, str):
        candidates = [header]
    else:
        candidates = list(header)
    for cand in candidates:
        key = _normalize_header(cand)
        pos = idx.get(key)
        if pos is None:
            continue
        if pos >= len(row):
            continue
        val = (row[pos] or "").strip()
        if val:
            return val
        # Empty cell — still return '' if this is the only candidate that exists
        if cand is candidates[-1]:
            return ""
    return ""


# ---------------------------------------------------------------------------
# Per-tab row mappers
# ---------------------------------------------------------------------------


@dataclass
class _MappedRow:
    """Row ready for UPSERT into training.event."""

    specialist_id: int
    course_id: str
    course_name: str
    course_kind: str
    assigned_at: Optional[datetime]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    preeval_score: Optional[float]
    posteval_score: Optional[float]
    next_refresher_at: Optional[date]
    status: str
    raw_payload: dict
    source_pull_id: str


@dataclass
class _SkipCounters:
    """Per-tab skip telemetry."""

    bad_date: int = 0
    unresolved_specialist: int = 0
    unknown_course_kind: int = 0
    missing_emp_id: int = 0
    bad_score: int = 0  # currently unused — scores degrade to None silently


def _map_induction_row(
    row: list[str],
    idx: dict[str, int],
    row_num: int,
    bridge: dict[str, int],
    source_pull_id: str,
    log: logging.Logger,
    skip: _SkipCounters,
) -> Optional[_MappedRow]:
    """Map Induction tab row → _MappedRow.

    Header keys are normalized (lowercase + ws-collapse). Multi-candidate
    lookups absorb tab-to-tab spelling variation (Soft Skills vs Technical).
    """
    raw_type = _cell(row, idx, ["type of intervention", "type"])
    course_kind = _normalize_course_kind(raw_type, "induction") or "induction"

    emp_id = _cell(row, idx, "specialist emp id")
    if not emp_id:
        skip.missing_emp_id += 1
        return None

    specialist_id = _resolve_specialist_id(emp_id, bridge)
    if specialist_id is None:
        skip.unresolved_specialist += 1
        log.warning("unresolved_specialist", extra={"tab": "induction", "emp_id": emp_id, "row": row_num})
        return None

    # Training start date (Induction); fall back to Date of Certification.
    raw_date = _cell(
        row,
        idx,
        [
            "training start date (double tap for calender)",
            "training start date",
            "training date (double tap for calender)",
        ],
    )
    completed_at = _parse_date_ist(raw_date) if raw_date else None
    if completed_at is None:
        completed_at = _parse_date_ist(_cell(row, idx, "date of certification"))
    if completed_at is None and raw_date:
        skip.bad_date += 1
        log.warning("bad_date", extra={"tab": "induction", "row": row_num, "value": raw_date})

    # Soft + Tech sum → posteval; Cert% wins if present.
    soft = _parse_score(_cell(row, idx, "certification soft skill score (out of 40)"))
    tech = _parse_score(_cell(row, idx, "certification technical score (out of 30)"))
    cert_pct = _parse_score(_cell(row, idx, "certification % (auto update)"))
    posteval_score = (
        cert_pct
        if cert_pct is not None
        else ((soft or 0) + (tech or 0) if (soft is not None or tech is not None) else None)
    )

    status = _normalize_status(_cell(row, idx, "certified/not certified (auto update)"))
    course_id = f"sheet:induction:r{row_num}"
    course_name = "Induction Onboarding"
    raw_payload = {h: row[i] if i < len(row) else "" for h, i in idx.items()}

    return _MappedRow(
        specialist_id=specialist_id,
        course_id=course_id,
        course_name=course_name,
        course_kind=course_kind,
        assigned_at=None,
        started_at=None,
        completed_at=completed_at,
        preeval_score=None,
        posteval_score=posteval_score,
        next_refresher_at=None,
        status=status,
        raw_payload=raw_payload,
        source_pull_id=source_pull_id,
    )


def _map_refresher_row(
    row: list[str],
    idx: dict[str, int],
    row_num: int,
    bridge: dict[str, int],
    source_pull_id: str,
    log: logging.Logger,
    skip: _SkipCounters,
) -> Optional[_MappedRow]:
    """Map Refresher tab row → _MappedRow."""
    raw_type = _cell(row, idx, ["type of intervention", "type"])
    course_kind = _normalize_course_kind(raw_type, "refresher") or "refresher"

    emp_id = _cell(row, idx, "specialist emp id")
    if not emp_id:
        skip.missing_emp_id += 1
        return None

    specialist_id = _resolve_specialist_id(emp_id, bridge)
    if specialist_id is None:
        skip.unresolved_specialist += 1
        log.warning("unresolved_specialist", extra={"tab": "refresher", "emp_id": emp_id, "row": row_num})
        return None

    raw_date = _cell(
        row,
        idx,
        [
            "training date (double tap for calender)",
            "training date",
        ],
    )
    completed_at = _parse_date_ist(raw_date) if raw_date else None
    if completed_at is None and raw_date:
        skip.bad_date += 1
        log.warning("bad_date", extra={"tab": "refresher", "row": row_num, "value": raw_date})

    # Refresher has a single post-assessment (written) score
    posteval_score = _parse_score(
        _cell(
            row,
            idx,
            [
                "post assessment (written only)",
                "post assessment",
            ],
        )
    )

    status = _normalize_status(
        _cell(
            row,
            idx,
            [
                "certified / not certified minimum.90",
                "certified/not certified (auto update)",
                "certified",
            ],
        )
    )
    topics = _cell(
        row,
        idx,
        [
            "topics covered (only for refresher & retraining)",
            "topics covered",
        ],
    )
    topics_short = (topics or "")[:200]
    course_id = f"sheet:refresher:r{row_num}"
    course_name = f"Refresher: {topics_short}" if topics_short else "Refresher"
    raw_payload = {h: row[i] if i < len(row) else "" for h, i in idx.items()}

    return _MappedRow(
        specialist_id=specialist_id,
        course_id=course_id,
        course_name=course_name,
        course_kind=course_kind,
        assigned_at=None,
        started_at=None,
        completed_at=completed_at,
        preeval_score=None,
        posteval_score=posteval_score,
        next_refresher_at=None,
        status=status,
        raw_payload=raw_payload,
        source_pull_id=source_pull_id,
    )


def _map_recert_row(
    row: list[str],
    idx: dict[str, int],
    row_num: int,
    bridge: dict[str, int],
    source_pull_id: str,
    log: logging.Logger,
    skip: _SkipCounters,
) -> Optional[_MappedRow]:
    """Map Recertification tab row → _MappedRow. Populates next_refresher_at = recert_date + 1y."""
    raw_type = _cell(row, idx, ["type of intervention", "type"])
    course_kind = _normalize_course_kind(raw_type, "recertification") or "recertification"

    emp_id = _cell(row, idx, "specialist emp id")
    if not emp_id:
        skip.missing_emp_id += 1
        return None

    specialist_id = _resolve_specialist_id(emp_id, bridge)
    if specialist_id is None:
        skip.unresolved_specialist += 1
        log.warning("unresolved_specialist", extra={"tab": "recertification", "emp_id": emp_id, "row": row_num})
        return None

    raw_date = _cell(row, idx, "recertification date")
    completed_at = _parse_date_ist(raw_date) if raw_date else None
    if completed_at is None and raw_date:
        skip.bad_date += 1
        log.warning("bad_date", extra={"tab": "recertification", "row": row_num, "value": raw_date})

    posteval_score = _parse_score(_cell(row, idx, "certification % (auto update)"))
    if posteval_score is None:
        soft = _parse_score(_cell(row, idx, "certification soft skill score (out of 40)"))
        tech = _parse_score(_cell(row, idx, "certification technical score (out of 30)"))
        if soft is not None or tech is not None:
            posteval_score = (soft or 0) + (tech or 0)

    status = _normalize_status(
        _cell(
            row,
            idx,
            [
                "certified/not certified (auto update)",
                "certified",
            ],
        )
    )

    # next_refresher_at = recert_date (IST calendar day) + 1 year (annual cadence)
    # completed_at is stored as UTC (= IST midnight - 5h30m → previous-day 18:30
    # UTC). Reconstruct the IST calendar day before adding +1y so the recert
    # anniversary lands on the same DD/MM in IST.
    next_refresher_at: Optional[date] = None
    if completed_at is not None:
        ist_dt = completed_at + timedelta(seconds=_IST_OFFSET_SECONDS)
        try:
            next_refresher_at = ist_dt.date().replace(year=ist_dt.year + 1)
        except ValueError:
            # Feb 29 → fall back to Feb 28
            next_refresher_at = ist_dt.date().replace(month=2, day=28, year=ist_dt.year + 1)

    course_id = f"sheet:recertification:r{row_num}"
    course_name = "Annual Recertification"
    raw_payload = {h: row[i] if i < len(row) else "" for h, i in idx.items()}

    return _MappedRow(
        specialist_id=specialist_id,
        course_id=course_id,
        course_name=course_name,
        course_kind=course_kind,
        assigned_at=None,
        started_at=None,
        completed_at=completed_at,
        preeval_score=None,
        posteval_score=posteval_score,
        next_refresher_at=next_refresher_at,
        status=status,
        raw_payload=raw_payload,
        source_pull_id=source_pull_id,
    )


def _map_deroster_row(
    row: list[str],
    idx: dict[str, int],
    row_num: int,
    bridge: dict[str, int],
    source_pull_id: str,
    log: logging.Logger,
    skip: _SkipCounters,
) -> Optional[_MappedRow]:
    """Map Deroster tab row → _MappedRow. course_kind varies by 'Type of intervention'."""
    raw_type = _cell(row, idx, "type of intervention")
    course_kind = _normalize_course_kind(raw_type, "deroster")
    if course_kind is None:
        skip.unknown_course_kind += 1
        log.warning("unknown_course_kind", extra={"tab": "deroster", "raw_type": raw_type, "row": row_num})
        return None

    emp_id = _cell(row, idx, "specialist emp id")
    if not emp_id:
        skip.missing_emp_id += 1
        return None

    specialist_id = _resolve_specialist_id(emp_id, bridge)
    if specialist_id is None:
        skip.unresolved_specialist += 1
        log.warning("unresolved_specialist", extra={"tab": "deroster", "emp_id": emp_id, "row": row_num})
        return None

    raw_date = _cell(
        row,
        idx,
        [
            "training date (double tap for calender)",
            "training date",
        ],
    )
    completed_at = _parse_date_ist(raw_date) if raw_date else None
    if completed_at is None and raw_date:
        skip.bad_date += 1
        log.warning("bad_date", extra={"tab": "deroster", "row": row_num, "value": raw_date})

    # Deroster has both pre- and post-assessment scores
    preeval_score = _parse_score(
        _cell(
            row,
            idx,
            [
                "pre assessment (written assessment 50)",
                "pre assessment(written 50)",
                "pre assessment",
            ],
        )
    )
    posteval_score = _parse_score(
        _cell(
            row,
            idx,
            [
                "post assessment 50",
                "post assessment",
            ],
        )
    )
    if posteval_score is None:
        posteval_score = _parse_score(_cell(row, idx, "certification % (auto update)"))

    status = _normalize_status(
        _cell(
            row,
            idx,
            [
                "certified/not certified (auto update)",
                "certified",
            ],
        )
    )
    reason = _cell(row, idx, "reason for deroster")
    reason_short = (reason or "")[:200]
    course_id = f"sheet:deroster:r{row_num}"
    course_name = f"Deroster: {reason_short}" if reason_short else f"Deroster ({course_kind})"
    raw_payload = {h: row[i] if i < len(row) else "" for h, i in idx.items()}

    return _MappedRow(
        specialist_id=specialist_id,
        course_id=course_id,
        course_name=course_name,
        course_kind=course_kind,
        assigned_at=None,
        started_at=None,
        completed_at=completed_at,
        preeval_score=preeval_score,
        posteval_score=posteval_score,
        next_refresher_at=None,
        status=status,
        raw_payload=raw_payload,
        source_pull_id=source_pull_id,
    )


_TAB_MAPPERS = {
    "Induction Session Tracker": _map_induction_row,
    "Refresher Tracker": _map_refresher_row,
    "Recertification tracker": _map_recert_row,
    "Deroster Tracker": _map_deroster_row,
}


# ---------------------------------------------------------------------------
# Header drift check
# ---------------------------------------------------------------------------


def _check_header_drift(
    actual: list[str],
    expected: list[str],
    strict: bool,
    log: logging.Logger,
    tab_name: str,
) -> Optional[str]:
    """Compare actual vs expected leading headers using NORMALIZED form.

    `expected` is pre-normalized (lowercase + ws-collapsed) per _TabSpec defaults.
    """
    actual_norm = [_normalize_header(h or "") for h in actual]
    expected_norm = [_normalize_header(h) for h in expected]
    missing = [h for h in expected_norm if h and h not in actual_norm]
    if missing:
        msg = f"tab '{tab_name}' header drift — missing: {missing}"
        if strict:
            log.error("header_drift_strict", extra={"tab": tab_name, "missing": missing})
            return msg
        log.warning("header_drift_warn", extra={"tab": tab_name, "missing": missing})
    return None


# ---------------------------------------------------------------------------
# UPSERT — training.event
# ---------------------------------------------------------------------------


_UPSERT_SQL = """
INSERT INTO training.event (
    specialist_id, course_id, course_name, course_kind,
    assigned_at, started_at, completed_at,
    preeval_score, posteval_score, next_refresher_at,
    status, raw_payload, source_pull_id, inserted_at
) VALUES (
    %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    NOW()
)
{conflict_clause} DO UPDATE SET
    course_name       = EXCLUDED.course_name,
    course_kind       = EXCLUDED.course_kind,
    completed_at      = EXCLUDED.completed_at,
    preeval_score     = EXCLUDED.preeval_score,
    posteval_score    = EXCLUDED.posteval_score,
    next_refresher_at = EXCLUDED.next_refresher_at,
    status            = EXCLUDED.status,
    raw_payload       = EXCLUDED.raw_payload,
    source_pull_id    = EXCLUDED.source_pull_id
"""

# Conflict targets (mig 137): completed trainings de-dupe on the REAL-WORLD key
# (specialist, course_name, completed_at) — NOT course_id (= volatile sheet row).
# Incomplete (assigned/overdue) rows have NULL completed_at, so they fall back to
# the (specialist_id, course_id) partial unique. Two inference targets, picked per row.
_CONFLICT_NATURAL = "ON CONFLICT (specialist_id, course_name, completed_at) WHERE completed_at IS NOT NULL"
_CONFLICT_COURSE_ID = "ON CONFLICT (specialist_id, course_id) WHERE completed_at IS NULL"


def _upsert_row(conn, row: _MappedRow) -> None:
    """INSERT … ON CONFLICT DO UPDATE into training.event. Caller catches FK + dup.

    Picks the conflict target by lifecycle: completed rows de-dupe on the
    real-world natural key (specialist, course_name, completed_at); incomplete rows
    (NULL completed_at) fall back to (specialist_id, course_id). See mig 137.
    """
    conflict_clause = _CONFLICT_NATURAL if row.completed_at is not None else _CONFLICT_COURSE_ID
    sql = _UPSERT_SQL.format(conflict_clause=conflict_clause)
    with conn.cursor() as cur:
        cur.execute(
            sql,
            (
                row.specialist_id,
                row.course_id,
                row.course_name,
                row.course_kind,
                row.assigned_at,
                row.started_at,
                row.completed_at,
                row.preeval_score,
                row.posteval_score,
                row.next_refresher_at,
                row.status,
                json.dumps(row.raw_payload, default=str),
                row.source_pull_id,
            ),
        )


# ---------------------------------------------------------------------------
# Per-tab processor
# ---------------------------------------------------------------------------


@dataclass
class _TabResult:
    """Per-tab counters."""

    tab_name: str
    rows_read: int = 0
    rows_upserted: int = 0
    rows_skipped: int = 0
    rows_unresolved: int = 0
    skip_counters: _SkipCounters = field(default_factory=_SkipCounters)
    error: Optional[str] = None


def _process_tab(
    tab: _TabSpec,
    sheet_id: str,
    bridge: dict[str, int],
    conn,
    dry_run: bool,
    refresh_window_days: Optional[int],
    source_pull_id: str,
    strict_header: bool,
    log: logging.Logger,
) -> _TabResult:
    """Read + map + upsert one tab. Returns counters."""
    result = _TabResult(tab_name=tab.tab_name)

    headers, data_rows, err = _read_tab_paginated(sheet_id, tab, log)
    if err:
        result.error = err
        log.error("tab_read_failed", extra={"tab": tab.tab_name, "error": err})
        return result

    drift_err = _check_header_drift(
        headers,
        tab.expected_first_headers,
        strict_header,
        log,
        tab.tab_name,
    )
    if drift_err:
        result.error = drift_err
        return result

    idx = _header_index(headers)
    mapper = _TAB_MAPPERS[tab.tab_name]
    skip = result.skip_counters

    # Refresh-window cutoff (UTC). None = backfill (no filter).
    cutoff: Optional[datetime] = None
    if refresh_window_days is not None:
        cutoff = datetime.now(tz=timezone.utc) - timedelta(days=refresh_window_days)

    try:
        import psycopg  # type: ignore[import]

        FKViolation = psycopg.errors.ForeignKeyViolation
    except (ImportError, AttributeError):
        FKViolation = Exception

    for offset, raw in enumerate(data_rows):
        row_num = 2 + offset  # 1-indexed; row 1 = header
        if not any((c or "").strip() for c in raw):
            continue  # blank row
        result.rows_read += 1

        mapped = mapper(raw, idx, row_num, bridge, source_pull_id, log, skip)
        if mapped is None:
            # Reclassify the mapper's reason via skip counters
            if skip.unresolved_specialist > result.rows_unresolved:
                result.rows_unresolved = skip.unresolved_specialist
            else:
                result.rows_skipped += 1
            continue

        # Refresh window filter — only persist recent rows
        if cutoff is not None and mapped.completed_at is not None and mapped.completed_at < cutoff:
            result.rows_skipped += 1
            continue

        if dry_run:
            result.rows_upserted += 1
            continue

        try:
            _upsert_row(conn, mapped)
            conn.commit()
            result.rows_upserted += 1
        except FKViolation:
            conn.rollback()
            result.rows_unresolved += 1
            log.warning(
                "fk_violation",
                extra={
                    "tab": tab.tab_name,
                    "row": row_num,
                    "specialist_id": mapped.specialist_id,
                },
            )
        except Exception as exc:
            conn.rollback()
            result.rows_skipped += 1
            log.warning(
                "upsert_failed",
                extra={
                    "tab": tab.tab_name,
                    "row": row_num,
                    "error": str(exc)[:200],
                },
            )

    # Final reconciliation of unresolved between counter and skip
    if skip.unresolved_specialist > result.rows_unresolved:
        result.rows_unresolved = skip.unresolved_specialist

    log.info(
        "tab_processed",
        extra={
            "tab": tab.tab_name,
            "rows_read": result.rows_read,
            "rows_upserted": result.rows_upserted,
            "rows_skipped": result.rows_skipped,
            "rows_unresolved": result.rows_unresolved,
            "skip_breakdown": {
                "bad_date": skip.bad_date,
                "unknown_course_kind": skip.unknown_course_kind,
                "missing_emp_id": skip.missing_emp_id,
            },
        },
    )
    return result


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


def _run(
    mode: str,
    dry_run: bool,
    strict_header: bool,
    log: logging.Logger,
) -> TrainingSheetSyncSummary:
    """Core sync logic. Reads all 4 tabs, upserts into training.event."""
    sheet_id = os.environ.get(_SHEET_ID_ENV_VAR, TRAINING_SHEET_WORKBOOK_ID)
    source_pull_id = f"sheet-sync:{datetime.now(tz=timezone.utc).strftime('%Y%m%dT%H%M%S')}:{uuid.uuid4().hex[:8]}"

    # Refresh window: 30 days default; backfill = no window.
    refresh_window_days: Optional[int] = None
    if mode == "refresh":
        refresh_window_days = int(os.environ.get("TRAINING_SHEET_REFRESH_DAYS", "30"))

    # Write-guard: in refresh/backfill modes, require EXECUTE_M5_INGEST=1 to actually write.
    execute_env = os.environ.get("EXECUTE_M5_INGEST", "0").strip()
    effective_dry_run = dry_run or (execute_env != "1")
    if effective_dry_run and not dry_run:
        log.warning(
            "execute_guard_dry_run",
            extra={
                "reason": "EXECUTE_M5_INGEST != 1 — forcing dry-run for safety",
            },
        )

    # Build summary skeleton
    per_tab: dict[str, dict] = {}
    total_read = 0
    total_upserted = 0
    total_skipped = 0
    total_unresolved = 0
    errors: list[str] = []

    conn = None
    run_id: Optional[int] = None
    bridge: dict[str, int] = {}

    if not effective_dry_run:
        try:
            conn = _get_pg_conn()
        except Exception as exc:
            log.error("db_connect_failed", extra={"reason": str(exc)})
            return TrainingSheetSyncSummary(
                mode=mode,
                status="error",
                error=f"DB connect failed: {exc}",
            )
        try:
            bridge = _build_active_bridge(conn)
            log.info("bridge_loaded", extra={"bridge_size": len(bridge)})
        except Exception as exc:
            log.error("bridge_build_failed", extra={"reason": str(exc)})
            try:
                conn.close()
            except Exception:
                pass
            return TrainingSheetSyncSummary(
                mode=mode,
                status="error",
                error=f"Bridge build failed: {exc}",
            )
        run_id = _insert_ingest_run(conn, mode)
        if run_id:
            log.info("ingest_run_started", extra={"run_id": run_id, "mode": mode})
    else:
        # Dry-run: build bridge best-effort if DB reachable; else empty (counts will skew)
        try:
            conn = _get_pg_conn()
            bridge = _build_active_bridge(conn)
            log.info("dry_run_bridge_loaded", extra={"bridge_size": len(bridge)})
        except Exception as exc:
            log.warning("dry_run_no_db", extra={"reason": str(exc)})
            bridge = {}
            conn = None

    # Process each tab
    for tab in _ALL_TABS:
        try:
            res = _process_tab(
                tab=tab,
                sheet_id=sheet_id,
                bridge=bridge,
                conn=conn if not effective_dry_run else None,
                dry_run=effective_dry_run,
                refresh_window_days=refresh_window_days,
                source_pull_id=source_pull_id,
                strict_header=strict_header,
                log=log,
            )
        except Exception as exc:
            log.error("tab_processing_exception", extra={"tab": tab.tab_name, "error": str(exc)})
            errors.append(f"{tab.tab_name}: {exc}")
            res = _TabResult(tab_name=tab.tab_name, error=str(exc))

        per_tab[tab.tab_name] = {
            "rows_read": res.rows_read,
            "rows_upserted": res.rows_upserted,
            "rows_skipped": res.rows_skipped,
            "rows_unresolved": res.rows_unresolved,
            "error": res.error,
        }
        if res.error:
            errors.append(f"{tab.tab_name}: {res.error}")
        total_read += res.rows_read
        total_upserted += res.rows_upserted
        total_skipped += res.rows_skipped
        total_unresolved += res.rows_unresolved

    # Finalize
    if conn is not None and not effective_dry_run and run_id is not None:
        final_status = "ok" if not errors else "partial"
        _finalize_ingest_run(
            conn,
            run_id,
            final_status,
            total_read,
            total_upserted,
            total_skipped,
            total_unresolved,
            error=("; ".join(errors)[:1000]) if errors else None,
        )
        _insert_sync_run(conn, run_id, source_pull_id, "ok" if not errors else "partial")

    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass

    # Status: dry_run > error > partial > ok
    if effective_dry_run:
        status = "dry_run"
    elif errors and total_upserted == 0:
        status = "error"
    elif errors:
        status = "partial"
    else:
        status = "ok"

    return TrainingSheetSyncSummary(
        mode=mode,
        status=status,
        run_id=run_id,
        source_pull_id=source_pull_id,
        rows_read=total_read,
        rows_upserted=total_upserted,
        rows_skipped=total_skipped,
        rows_unresolved=total_unresolved,
        per_tab=per_tab,
        bridge_size=len(bridge),
        error=("; ".join(errors)[:500]) if errors else None,
    )


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="training-sheet-sync",
    help=(
        "M5 sheet-driven training-events ingest. Reads 4 tabs of the FieldSpecialist "
        "Training Tracker workbook and UPSERTs into training.event. "
        "Modes: backfill (all rows) | refresh (last 30d default)."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "refresh",
        "--mode",
        help="backfill | refresh (refresh default = last 30d; backfill = all rows)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse + validate only; no DB writes. Always exits 0 on parse success.",
    ),
    strict_header: bool = typer.Option(
        True,
        "--strict-header/--no-strict-header",
        help="Abort on header drift in any tab (default ON).",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """M5 training-sheet → training.event ingest."""
    log = setup_worker_logging("training-sheet-sync")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"backfill", "refresh"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = TrainingSheetSyncSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    log.info(
        "training_sheet_sync_start",
        extra={
            "mode": mode,
            "dry_run": dry_run,
            "strict_header": strict_header,
            "sheet_id": os.environ.get(_SHEET_ID_ENV_VAR, TRAINING_SHEET_WORKBOOK_ID),
        },
    )

    summary = _run(mode=mode, dry_run=dry_run, strict_header=strict_header, log=log)

    if summary.status == "error":
        log.error("training_sheet_sync_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    log.info(
        "training_sheet_sync_ok",
        extra={
            "status": summary.status,
            "rows_read": summary.rows_read,
            "rows_upserted": summary.rows_upserted,
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
