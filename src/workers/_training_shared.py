"""
Shared helpers for M5 training-domain workers.

Shared by:
  - src.workers.training_sheet_sync (sister agent A -- 4 training tabs)
  - src.workers.vpp_mp_sync         (VPP & MP tracker tab)
  - src.workers.wow_complaints_sync (WOW Complaints Tracker tab)

Helpers
-------
  parse_dmy_date(s)             -> Optional[date]   DD/MM/YYYY tolerant parse
  resolve_specialist_id(conn, emp)  -> Optional[int]    active-specialist JOIN
  build_specialist_bridge(conn)     -> dict[str, int]   bulk emp_id -> specialist_id map
  gws_work_env()                -> dict             work-account gws env

Active-specialist canon (memory/feedback_active_specialist_definition.md):
    SELECT specialist_id FROM specialist_360.identity
    WHERE emp_id = $1 AND status='active' AND is_deleted=FALSE
    LIMIT 1

Never use `is_active` (phantom column).
"""

from __future__ import annotations

import os
from datetime import date, datetime
from typing import Optional


def gws_work_env() -> dict:
    """Return env dict for gws work-account invocation.

    DEPRECATED for prod sheet reads — workers now prefer the SA path
    via src.lib.sheets_sa_client (works in containers without OAuth keyring).
    Kept as the dev-laptop fallback when VOC_CT_SA_PATH/GOOGLE_SA_PATH unset.
    """
    env = os.environ.copy()
    env["HOME"] = env.get("GWS_WORK_HOME", os.path.expanduser("~/.gws/work"))
    env["GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND"] = "file"
    return env


def parse_dmy_date(value: Optional[str]) -> Optional[date]:
    """Parse DD/MM/YYYY to date. Returns None on blank/unparseable."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    # Try DD/MM/YYYY first (the sheet canon)
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def normalize_emp_id(value: Optional[str]) -> Optional[str]:
    """Strip + uppercase emp_id for bridge lookup. Returns None on blank."""
    if value is None:
        return None
    s = str(value).strip().upper()
    return s if s else None


def build_specialist_bridge(conn) -> dict[str, int]:
    """Bulk-fetch active-specialist emp_id -> specialist_id map.

    Active filter: status='active' AND is_deleted=FALSE (canon).
    Returns {normalized_emp_id: specialist_id (BIGINT)}.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT emp_id, specialist_id
            FROM specialist_360.identity
            WHERE emp_id IS NOT NULL
              AND status = 'active'
              AND is_deleted = FALSE
            """
        )
        rows = cur.fetchall()
    bridge: dict[str, int] = {}
    for emp_id, specialist_id in rows:
        key = normalize_emp_id(emp_id)
        if key:
            bridge[key] = int(specialist_id)
    return bridge


def resolve_specialist_id(emp_id_raw: Optional[str], bridge: dict[str, int]) -> Optional[int]:
    """Lookup specialist_id from pre-built bridge map. Returns None on unresolved.

    Caller should NOT skip the row -- the raw emp_id is preserved for later
    resolution. See memory/feedback_active_specialist_definition.md.
    """
    key = normalize_emp_id(emp_id_raw)
    if key is None:
        return None
    return bridge.get(key)


def cell(row: list, col_idx: int) -> Optional[str]:
    """Safe ragged-row cell read. Returns None on missing or blank."""
    if col_idx >= len(row):
        return None
    val = row[col_idx]
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


# ---------------------------------------------------------------------------
# Paginated Google Sheets read with retry — P0.6 backfill (2026-07-21)
# ---------------------------------------------------------------------------
# Lifted from training_sheet_sync.py to support sheet_gap_backfill retry pattern.

import json
import logging as _logging
import re
import subprocess
import time

# Pagination size per read (rows). 500 × ~43 cols = ~22K cells.
PAGE_SIZE = 500

# Pagination safety bound — the controlled caller range is A1:BB20000
# (SHEET_READ_RANGE in _voc_complaints_sheet_gap), i.e. 20,000 rows max.
# Cap pages at exactly ceil(20000 / PAGE_SIZE) = 40 so the loop stays
# bounded yet never truncates inside the controlled range. (P0.6 refuter:
# the old cap of 20 pages stopped at 10,500 rows and silently dropped rows
# 10,501+ — the live Customer VOC tab has 10,669.)
MAX_ROWS = 20_000
MAX_PAGES = -(-MAX_ROWS // PAGE_SIZE)  # ceil(20000/500) = 40

# Retry config: up to 3 attempts, exponential backoff (1s, 2s, 4s).
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 1


# ---------------------------------------------------------------------------
# SA-path read — preferred when VOC_CT_SA_PATH/GOOGLE_SA_PATH is set.
# Prod sheet-gap unit runs with VOC_CT_SA_PATH=/secrets/voc-dashboard-sa.json
# and no gws credentials, so the paginated reader must honor the SA path
# first and only fall back to the gws subprocess when no SA keyfile resolves.
# ---------------------------------------------------------------------------

# Lazy module-level token cache to avoid re-signing JWT for every page
_SA_TOKEN: Optional[str] = None


def _sa_path_active() -> bool:
    """Cheap check — does a usable SA keyfile exist? Used to pick read path."""
    from src.lib.sheets_sa_client import is_sa_path_configured

    return is_sa_path_configured()


def _sa_token(log: _logging.Logger, force: bool = False) -> Optional[str]:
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
    sheet_id: str, tab_name: str, a1_range: str, log: _logging.Logger
) -> tuple[list[list[str]], Optional[str]]:
    """Read one A1 range via SA → Sheets REST. Returns (rows, error).

    `a1_range` is the bare "A1:Z999" portion — tab is passed separately
    (fetch_range builds the quoted "'Tab'!range" token itself). End-of-data
    ('exceeds grid limits') is mapped to [] by fetch_range, same semantics
    as the gws path, so the pagination loop stops cleanly.
    """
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


def _gws_read_range(sheet_id: str, a1_range: str, log: _logging.Logger) -> tuple[list[list[str]], Optional[str]]:
    """Read one A1 range via gws sheets +read; returns (rows, error).

    gws emits a JSON envelope: {"majorDimension":"ROWS","range":"...","values":[[...]]}.
    Sentinel: range past last grid row → rc=1 with "exceeds grid limits" — treated as
    end-of-data (returns ([], None)) so paginated reads can stop cleanly.
    Output may include a leading "Using keyring backend: file" line; strip pre-JSON noise.

    Invokes gws CLI with work-account keyring (HOME=~/.gws/work).
    """
    try:
        cmd = ["gws", "sheets", "+read", "--spreadsheet", sheet_id, "--range", a1_range]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=gws_work_env(),
            timeout=120,
        )
        # End-of-data signal: gws errors when range is past the grid's last row.
        if result.returncode != 0:
            err_text = (result.stderr or "") + (result.stdout or "")
            if "exceeds grid limits" in err_text:
                return [], None
            return [], f"gws sheets +read failed rc={result.returncode}: {err_text.strip()[:300]}"
        raw = (result.stdout or "").strip()
        if not raw:
            return [], None
        # Strip pre-JSON noise (keyring backend banner)
        json_start = raw.find("{")
        bracket_start = raw.find("[")
        if json_start >= 0 and (bracket_start < 0 or json_start < bracket_start):
            raw_json = raw[json_start:]
            try:
                parsed = json.loads(raw_json)
                values = parsed.get("values") if isinstance(parsed, dict) else None
                if isinstance(values, list):
                    return [[str(c) if c is not None else "" for c in (row or [])] for row in values], None
                # Empty values key = zero rows
                if isinstance(parsed, dict):
                    return [], None
            except json.JSONDecodeError:
                pass
        # Bare-array JSON fallback
        if bracket_start >= 0:
            try:
                parsed = json.loads(raw[bracket_start:])
                if isinstance(parsed, list):
                    return [[str(c) if c is not None else "" for c in (row or [])] for row in parsed], None
            except json.JSONDecodeError:
                pass
        # TSV last resort
        rows: list[list[str]] = []
        for line in raw.splitlines():
            if line.lower().startswith("using keyring"):
                continue
            rows.append(line.split("\t"))
        return rows, None
    except FileNotFoundError:
        return [], "gws CLI not found — install gws or run --dry-run"
    except subprocess.TimeoutExpired:
        return [], "gws sheets +read timed out after 120s"
    except Exception as exc:
        return [], f"gws sheets +read exception: {exc}"


def _read_range_paginated(
    sheet_id: str,
    tab_name: str,
    a1_cols: str,
    log: _logging.Logger,
) -> tuple[list[list[str]], Optional[str]]:
    """Read all rows for a tab via paginated gws reads with retry.

    Args:
        sheet_id: Sheets workbook ID
        tab_name: Sheet tab name
        a1_cols: Column span like "A:AQ"
        log: Logger

    Returns:
        (all_rows, error) where all_rows includes all rows if successful,
        or ([], error) on failure. Returns ([], None) for empty sheet.

    Retries up to MAX_RETRIES times with exponential backoff on transient errors.
    Paginates in PAGE_SIZE-row chunks. Stops when a page returns < PAGE_SIZE rows.

    Read path: SA → Sheets REST when VOC_CT_SA_PATH/GOOGLE_SA_PATH resolves
    (prod, no gws keyring); gws subprocess otherwise (dev-laptop fallback).
    """
    col_span = a1_cols
    if not re.fullmatch(r"[A-Z]+:[A-Z]+", col_span):
        col_span = a1_cols

    left_col, right_col = col_span.split(":")

    use_sa = _sa_path_active()

    all_rows: list[list[str]] = []
    page = 0

    while True:
        start_row = 1 + page * PAGE_SIZE
        end_row = start_row + PAGE_SIZE - 1
        bare_range = f"{left_col}{start_row}:{right_col}{end_row}"
        page_range = f"'{tab_name}'!{bare_range}"

        # Retry loop for this page
        rows, err = None, None
        for attempt in range(MAX_RETRIES):
            if use_sa:
                rows, err = _sa_read_range(sheet_id, tab_name, bare_range, log)
            else:
                rows, err = _gws_read_range(sheet_id, page_range, log)
            if err is None:
                break
            if attempt < MAX_RETRIES - 1:
                backoff = RETRY_BACKOFF_SECONDS * (2**attempt)
                log.warning(
                    "page_read_retry",
                    extra={
                        "tab": tab_name,
                        "page": page,
                        "attempt": attempt + 1,
                        "backoff_sec": backoff,
                        "error": err[:100],
                    },
                )
                time.sleep(backoff)

        if err is not None:
            log.warning(
                "page_read_failed_exhausted",
                extra={
                    "tab": tab_name,
                    "page": page,
                    "attempts": MAX_RETRIES,
                    "error": err[:200],
                },
            )
            return all_rows, err

        if not rows:
            break

        all_rows.extend(rows)
        if len(rows) < PAGE_SIZE:
            break

        page += 1
        # Safety guard: cap pages at MAX_PAGES (exactly covers the 20K-row
        # controlled range; the loop can never run unbounded).
        if page >= MAX_PAGES:
            log.warning(
                "page_cap_reached",
                extra={"tab": tab_name, "pages": page},
            )
            break

    return all_rows, None
