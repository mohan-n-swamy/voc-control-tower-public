"""
penalty_sheet_sync — ingest the FieldSpecialist Scorecard Google Sheet into penalty.event.

Why this exists (2026-05-17 audit, SampleSpecialist E592):
  PG penalty.event has ZERO rows from any Google Sheet source — only
  scheduler:SPECIALIST_PENALTY (8,259 rows since 2024-11-02). The FieldSpecialist Scorecard
  sheet holds two missing categories of penalty data:

  1. Pre-cutover historical penalties (everything before 2024-11-02 lives only
     in sheet — scheduler API didn't exist yet).
  2. Sheet-only audit failures (grooming criteria scored 0) and form-submitted
     non-grooming penalties that the scheduler never picked up.

  Sheet ID YOUR_GOOGLE_SHEET_ID — "FieldSpecialist Scorecard 2025-26".

Two tab types this worker ingests:

  A. Form-submission tabs (1 row = 1 penalty)
     - "Non Grooming Penalties"               (~749 rows; collection/behavioural/inventory)
     - "Non Grooming Penalties before 10th Nov" (~713 rows; pre-cutover historical)

  B. Audit-score tabs (1 row = 0..9 penalties depending on how many criteria scored 0)
     - "BLR FieldSpecialist Audit Score QualityVP/AuditorSouth/AuditorA/AuditorB/AuditorC" + GGN/HYD/MUM/NOIDA
     - Each row has 9 grooming criteria: photo upload (0/1/2 — special, fatal if 0)
       plus 8 binary pass(1)/fail(0) criteria (Nails/Hair/Shave/Uniform×2/Jewellery/Shoes×2).

Idempotent + de-duplicated.
  Within sheet: (source, source_natural_id) UNIQUE on penalty.event handles re-runs.
    source            = 'gsheet:audit_score' OR 'gsheet:form_submission'
    source_natural_id = '<CODE>:<criterion_slug>' for audit (BLR1002365:hair)
                      | '<tab_name>:<row_num>'    for form submission

  Cross-source (sheet ↔ scheduler): pre-load existing scheduler rows for the
  penalty_date range covered by sheet entries; drop any sheet entry whose
  (specialist_id, penalty_date, reason) matches a scheduler row. Scheduler is the
  canonical post-2024-11-02 source; sheet ingest fills the historical gap +
  any scheduler misses.

Run inside the voc-ct-penalty container (has SNOWFLAKE_* env unused, DATABASE_URL
for voc_penalty role with INSERT on penalty.event):

  docker exec voc-ct-penalty python -m src.workers.penalty_sheet_sync \\
      --dry-run --emp-id 2365   # SampleSpecialist smoke

  docker exec voc-ct-penalty python -m src.workers.penalty_sheet_sync   # full ingest

Daily cron (future): once-a-day re-run is safe because UPSERT semantics.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, datetime
from typing import Any, Optional

import psycopg

from src.lib.sheets_sa_client import fetch_range, get_sheets_token, resolve_sa_path

# ────────────────────────────────────────────────────────────────────────────
# Config
# ────────────────────────────────────────────────────────────────────────────

# 2026-05-17 — switched from the original sheet to the unlocked copy Mohan
# provided after he removed all per-tab locks. Same 22-tab structure.
SHEET_ID = "YOUR_GOOGLE_SHEET_ID"

# Audit-score tabs — verified 2026-05-17 via spreadsheets.get metadata pull.
# Each row: 1 daily inspection × 1 FieldSpecialist. Cols: CODE, Date, Month, City, DIR,
# emp_id, then 9 grooming criteria, then Scored/Required/%.
AUDIT_TABS: list[str] = [
    "NOA FieldSpecialist Audit Score AuditorNorth",
    "GGN FieldSpecialist Audit Score AuditorNorth",
    "MUM FieldSpecialist Audit Score AuditorNorth",
    "HYD FieldSpecialist Audit Score QualityVP",
    "BLR FieldSpecialist Audit Score QualityVP",
    " BLR FieldSpecialist Audit Score AuditorSouth",  # NB: leading space — sheet titles are sloppy
    "BLR FieldSpecialist Audit Score AuditorA ",  # trailing space
    "BLR FieldSpecialist Audit Score AuditorB ",
    "BLR FieldSpecialist Audit Score AuditorC ",
    "GGN FieldSpecialist Audit Score",
    "NOIDA FieldSpecialist Audit Score AuditorD",
    "MUM FieldSpecialist Audit Score AuditorE",
    "HYD FieldSpecialist Audit Score ",
]

FORM_TABS: list[str] = [
    "Non Grooming Penalties",
    "Non Grooming Penalties before 10th Nov",
]

# Two-layer mapping to handle the audit-score tab schema drift:
#   layer 1 (HEADER_TO_KEY):   sheet column header → canonical penalty key
#   layer 2 (PENALTY_KEY_MAP): canonical key → (label, category, issue_type, pts, ₹)
#
# Why two layers: QualityVP/AuditorNorth tabs use "S1/P1 Uploaded"; AuditorSouth/AuditorA/
# AuditorB/AuditorC tabs use bare "Uploaded" for the same photo criterion. Also
# AuditorSouth et al have a "Belt" criterion not present in QualityVP tabs.
HEADER_TO_KEY: dict[str, str] = {
    # photo upload (0/1/2 scale; FATAL when 0)
    "s1/p1 uploaded": "photo_upload",
    "uploaded": "photo_upload",
    # binary grooming criteria (NON_FATAL when 0)
    "nail trimmed": "nails",
    "hair well groomed": "hair",
    "clean shave": "shave",
    "neat uf": "uniform_neat",
    "uf ironed": "uniform_ironed",
    "unwanted jewellery": "jewellery",
    "shoes": "shoes",
    "shoe polished": "shoes_polished",
    "belt": "belt",
}

PENALTY_KEY_MAP: dict[str, tuple[str, str, str, int, int]] = {
    "photo_upload": ("Grooming Picture Not Uploaded", "grooming", "FATAL", 5, 500),
    "nails": ("Long nails / Nail Polish", "grooming", "NON_FATAL", 1, 100),
    "hair": ("Unkempt hair", "grooming", "NON_FATAL", 1, 100),
    "shave": ("Untrimmed beard", "grooming", "NON_FATAL", 1, 100),
    "uniform_neat": ("Untidy Uniform", "grooming", "NON_FATAL", 1, 100),
    "uniform_ironed": ("Uniform Not Ironed", "grooming", "NON_FATAL", 1, 100),
    "jewellery": ("Unwanted jewellery", "grooming", "NON_FATAL", 1, 100),
    "shoes": ("Casual Shoes", "grooming", "NON_FATAL", 1, 100),
    "shoes_polished": ("Dirty Shoes", "grooming", "NON_FATAL", 1, 100),
    "belt": ("Grooming Accessories Missing", "grooming", "NON_FATAL", 1, 100),
}

# Form-tab "Choose Penalty Category" → (category slug, reason_col_index).
# Form-tab columns (verified via header inspection 2026-05-17):
#   A Timestamp · B Email · C Date · D Emp_ID · E Name · F City · G Category
#   H Pts · I Score · J GroomingReason · K CollectionReason · L BehaviouralReason
#   M InventoryReason · N Type · O OrderID · P Final Pts · Q Degree · R Voc Issue
FORM_CATEGORY_MAP: dict[str, tuple[str, int]] = {
    "Grooming Violation": ("grooming", 9),  # col J
    "Collection Violation": ("collection_sop", 10),  # col K
    "Behavioural Violation": ("behavioural", 11),  # col L
    "Inventory Violation": ("inventory", 12),  # col M
}

# Column indices are now header-driven (see detect_audit_columns) because the
# 4 BLR AuditorSouth/AuditorA/AuditorB/AuditorC tabs have a different schema:
#   QualityVP:    CODE Date MOnth City DIR emp_id S1/P1 Uploaded ... (emp_id col 5)
#   AuditorSouth:  CODE Date       City Name Emp ID Uploaded ...     (emp_id col 4)
# Auto-detection by header name handles both transparently.

# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────


def get_pg_conn():
    """Open writer connection.

    Honors DATABASE_URL env first (lets the worker run from any container that
    has connectivity, including ad-hoc shells with the admin URL). Falls back
    to the canonical voc_penalty role via src.lib.sync_db when DATABASE_URL is
    not set. Either way the role must have INSERT/UPDATE on penalty.event.
    """
    url = os.environ.get("DATABASE_URL")
    if url:
        return psycopg.connect(url)
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_penalty")


def parse_date(s: str) -> Optional[date]:
    """Parse 'DD/MM/YYYY' (the sheet's canonical format)."""
    if not s:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def build_empid_lookup(conn) -> dict[str, int]:
    """Build emp_id → specialist_id map from specialist.master (cached in-process)."""
    with conn.cursor() as cur:
        cur.execute("SELECT emp_id, specialist_id FROM specialist.master " "WHERE emp_id IS NOT NULL AND emp_id <> ''")
        return {emp_id.strip(): specialist_id for emp_id, specialist_id in cur.fetchall()}


_TOKEN_CACHE: list[str] = []  # 1-slot cache; token refreshes itself internally


def _token() -> str:
    if not _TOKEN_CACHE:
        sa = resolve_sa_path()
        if not sa:
            raise RuntimeError("Service account not configured (set VOC_CT_SA_PATH or GOOGLE_SA_PATH)")
        _TOKEN_CACHE.append(get_sheets_token(sa))
    return _TOKEN_CACHE[0]


def fetch_tab(tab: str) -> list[list[str]]:
    """Fetch all rows from a tab; returns raw values (first row = headers)."""
    return fetch_range(
        token=_token(),
        spreadsheet_id=SHEET_ID,
        tab_name=tab,
        a1_range="A1:AZ",
    )


def slugify(crit: str) -> str:
    return crit.lower().replace(" ", "_").replace("/", "_").strip("_")


# ────────────────────────────────────────────────────────────────────────────
# Audit-score tab parser
# ────────────────────────────────────────────────────────────────────────────


import re as _re


def _norm_header(h: str) -> str:
    """Lowercase + collapse internal whitespace.

    HYD-QualityVP tab uses 'S1/ P1 Uploaded' (extra space between / and P1);
    others use 'S1/P1 Uploaded'. Normalize before matching HEADER_TO_KEY.
    """
    if not h:
        return ""
    return _re.sub(r"\s+", " ", h).strip().lower()


def detect_audit_columns(headers: list[str]) -> dict[str, Any]:
    """Map header row → {logical_name: col_idx, criteria: {col_idx: penalty_key}}.

    Handles schema drift across audit tabs:
      QualityVP/AuditorNorth: CODE Date MOnth City DIR  emp_id ...
      AuditorSouth et al:   CODE Date      City Name Emp ID ...
      HYD-QualityVP:       F    Date Month City Name Emp ID 'S1/ P1 Uploaded' ...

    Code-column is named 'CODE' on most tabs but 'F' on HYD-QualityVP; both serve
    the same role (composite city+excel_date+emp_id natural key).
    """
    cols: dict[str, Any] = {"criteria": {}}
    for i, h in enumerate(headers):
        hn = _norm_header(h)
        if not hn:
            continue
        if hn in ("code", "f"):
            cols["code"] = i
        elif hn == "date":
            cols["date"] = i
        elif hn == "city":
            cols["city"] = i
        elif hn in ("name", "dir"):
            cols["name"] = i
        elif hn in ("emp id", "emp_id", "empid"):
            cols["emp_id"] = i
        elif hn in HEADER_TO_KEY:
            cols["criteria"][i] = HEADER_TO_KEY[hn]
    return cols


def parse_audit_tab(
    rows: list[list[str]],
    tab_name: str,
    empid_lookup: dict[str, int],
    emp_id_filter: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Convert audit-score rows into penalty entries (one per failed criterion)."""
    if not rows:
        return []
    cols = detect_audit_columns(rows[0])
    if "emp_id" not in cols or "date" not in cols or "code" not in cols:
        # Schema doesn't have the minimum keys — skip tab quietly.
        return []
    crit_cols: dict[int, str] = cols["criteria"]

    out: list[dict[str, Any]] = []
    for ri, r in enumerate(rows[1:], start=2):
        if len(r) <= cols["emp_id"]:
            continue
        emp_id = (r[cols["emp_id"]] or "").strip()
        if not emp_id:
            continue
        if emp_id_filter and emp_id != emp_id_filter:
            continue
        specialist_id = empid_lookup.get(emp_id)
        if not specialist_id:
            continue  # unmapped emp_id — skip silently
        code = (r[cols["code"]] or "").strip() if cols.get("code") is not None else ""
        if not code:
            continue
        pdate = parse_date(r[cols["date"]]) if len(r) > cols["date"] else None
        if not pdate:
            continue
        city_val = r[cols["city"]] if "city" in cols and len(r) > cols["city"] else None
        name_val = r[cols["name"]] if "name" in cols and len(r) > cols["name"] else None
        for ci, pkey in crit_cols.items():
            if ci >= len(r):
                continue
            val = (r[ci] or "").strip()
            # 0 = fail (binary criteria + photo upload 0/1/2 alike). For photo,
            # raw 1 is a rare edge (1 row in 68K); treat strictly: only 0 = fail.
            if val != "0":
                continue
            label, category, issue_type, points, penalty_rs = PENALTY_KEY_MAP[pkey]
            out.append(
                {
                    "specialist_id": specialist_id,
                    "penalty_date": pdate,
                    "category": category,
                    "issue_type": issue_type,
                    "reason": label,
                    "points": points,
                    "penalty_rs": penalty_rs,
                    "request_id": None,
                    "source": "gsheet:audit_score",
                    "source_natural_id": f"{code}:{pkey}",
                    "raw_payload": {
                        "tab": tab_name,
                        "row_num": ri,
                        "code": code,
                        "criterion_key": pkey,
                        "raw_score": val,
                        "city": city_val,
                        "specialist_name": name_val,
                    },
                }
            )
    return out


# ────────────────────────────────────────────────────────────────────────────
# Form-submission tab parser
# ────────────────────────────────────────────────────────────────────────────


def parse_form_tab(
    rows: list[list[str]],
    tab_name: str,
    empid_lookup: dict[str, int],
    emp_id_filter: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Convert form-submission rows into penalty entries (1 row = 1 penalty)."""
    if not rows:
        return []
    # Sub-script: header row stays at 0, data from row 1
    out: list[dict[str, Any]] = []
    for ri, r in enumerate(rows[1:], start=2):
        if len(r) <= 6:
            continue
        emp_id = (r[3] or "").strip() if len(r) > 3 else ""
        if not emp_id:
            continue
        if emp_id_filter and emp_id != emp_id_filter:
            continue
        specialist_id = empid_lookup.get(emp_id)
        if not specialist_id:
            continue
        pdate = parse_date(r[2]) if len(r) > 2 else None
        if not pdate:
            continue
        category_label = (r[6] or "").strip() if len(r) > 6 else ""
        # Find which category the row falls into. The category label is the
        # sheet's "Choose Penalty Category" enum — match prefix loosely.
        cat_key = None
        for k in FORM_CATEGORY_MAP:
            if k.lower() in category_label.lower():
                cat_key = k
                break
        if cat_key is None:
            # Fallback: still emit with a synthetic category from the raw label
            cat_slug = "other"
            reason = category_label or "(unknown form-submission reason)"
        else:
            cat_slug, reason_col = FORM_CATEGORY_MAP[cat_key]
            reason = (r[reason_col] if len(r) > reason_col else "") or category_label
        # Degree (col Q, index 16): "Fatal" / "Non-Fatal" / "Integrity" / "Attitude"
        degree_raw = (r[16] if len(r) > 16 else "").strip().upper().replace("-", "_")
        issue_type = degree_raw if degree_raw in {"FATAL", "NON_FATAL", "ATTITUDE", "INTEGRITY"} else "NON_FATAL"
        # Final penalty pts (col P, index 15), fallback to col H (index 7)
        pts_raw = (r[15] if len(r) > 15 else "") or (r[7] if len(r) > 7 else "")
        try:
            points = int(float(pts_raw)) if pts_raw else 1
        except (TypeError, ValueError):
            points = 1
        # Rupee penalty: column AE (index 30) "Rs. Penalty" sometimes; fallback by issue_type.
        rs_raw = (r[30] if len(r) > 30 else "").strip().lower().replace("rs.", "").replace("rs", "").strip()
        try:
            penalty_rs = int(float(rs_raw)) if rs_raw and rs_raw[0].isdigit() else None
        except (TypeError, ValueError):
            penalty_rs = None
        if penalty_rs is None:
            penalty_rs = 500 if issue_type == "FATAL" else 100
        order_id = (r[14] if len(r) > 14 else "").strip() or None

        out.append(
            {
                "specialist_id": specialist_id,
                "penalty_date": pdate,
                "category": cat_slug,
                "issue_type": issue_type,
                "reason": reason,
                "points": points,
                "penalty_rs": penalty_rs,
                "request_id": order_id,
                "source": "gsheet:form_submission",
                "source_natural_id": f"{tab_name}:{ri}",
                "raw_payload": {
                    "tab": tab_name,
                    "row_num": ri,
                    "form_category": category_label,
                    "degree_raw": r[16] if len(r) > 16 else None,
                    "specialist_name": r[4] if len(r) > 4 else None,
                },
            }
        )
    return out


# ────────────────────────────────────────────────────────────────────────────
# UPSERT
# ────────────────────────────────────────────────────────────────────────────


UPSERT_SQL = """
INSERT INTO penalty.event (
    specialist_id, penalty_date, category, issue_type, reason,
    points, penalty_rs, request_id, is_active,
    source, source_natural_id, raw_payload,
    inserted_at, updated_at
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, TRUE,
    %s, %s, %s::jsonb,
    NOW(), NOW()
)
-- Post-mig-111: dedupe key is (specialist_id, penalty_date, category, reason).
-- Sheet NEVER wins (Mohan rule 2026-05-17 Option A) — if a row exists for the
-- same violation (from any source) we skip. This is correct because scheduler
-- is the source-of-truth; sheet is an early-warning manual audit signal.
ON CONFLICT (specialist_id, penalty_date, category, reason) DO NOTHING
"""


def upsert_batch(conn, entries: list[dict[str, Any]]) -> int:
    if not entries:
        return 0
    import json as _json

    with conn.cursor() as cur:
        for e in entries:
            cur.execute(
                UPSERT_SQL,
                (
                    e["specialist_id"],
                    e["penalty_date"],
                    e["category"],
                    e["issue_type"],
                    e["reason"],
                    e["points"],
                    e["penalty_rs"],
                    e["request_id"],
                    e["source"],
                    e["source_natural_id"],
                    _json.dumps(e["raw_payload"]),
                ),
            )
    return len(entries)


def load_scheduler_keys(conn, since: Optional[date] = None) -> set[tuple[int, date, str]]:
    """Pre-load (specialist_id, penalty_date, reason) keys for scheduler-source rows
    in the relevant date range. Used to skip cross-source duplicates: scheduler
    is canonical post-cutover; if a sheet row matches a scheduler row on these
    3 fields, we skip the sheet row.

    Reason match is case-insensitive + whitespace-trimmed to absorb small
    differences in casing/spacing between the form label and scheduler label.
    """
    where = "WHERE source = 'scheduler:SPECIALIST_PENALTY'"
    params: list[Any] = []
    if since is not None:
        where += " AND penalty_date >= %s"
        params.append(since)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT specialist_id, penalty_date, LOWER(TRIM(reason)) FROM penalty.event {where}",
            params,
        )
        return {(emid, dt, rsn) for emid, dt, rsn in cur.fetchall()}


def filter_scheduler_dupes(
    entries: list[dict[str, Any]],
    scheduler_keys: set[tuple[int, date, str]],
) -> tuple[list[dict[str, Any]], int]:
    """Drop entries that match a scheduler-source row on (specialist, date, reason)."""
    kept: list[dict[str, Any]] = []
    dropped = 0
    for e in entries:
        key = (e["specialist_id"], e["penalty_date"], (e["reason"] or "").lower().strip())
        if key in scheduler_keys:
            dropped += 1
            continue
        kept.append(e)
    return kept, dropped


def deactivate_all_dupes(conn) -> int:
    """Keep ONE active row per (specialist_id, penalty_date, reason) regardless of source.

    Handles all 3 duplicate patterns observed in prod:
      1. sheet ↔ sheet: same penalty entered multi-reviewer (form) or
         multi-auditor (audit-score) — 4× / 3× / 2× repetition.
      2. scheduler ↔ scheduler: scheduler glitch — same penalty re-ingested
         under different scheduler IDs (76 such groups found 2026-05-17).
      3. scheduler ↔ sheet: cross-source overlap from the cutover-post period.

    Strategy: ROW_NUMBER over the logical key, with deterministic tie-breaks:
      - scheduler PREFERRED over sheet (scheduler is canonical for post-cutover)
      - within same source, lowest source_natural_id wins
    Keep rn=1, deactivate the rest.

    Idempotent: re-running ranks only is_active=TRUE rows, so already-dedupe'd
    groups have a single row left and rn=1 stays.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH ranked AS (
              SELECT penalty_event_id,
                     ROW_NUMBER() OVER (
                       PARTITION BY specialist_id, penalty_date, LOWER(TRIM(reason))
                       ORDER BY
                         CASE WHEN source = 'scheduler:SPECIALIST_PENALTY' THEN 0 ELSE 1 END,
                         source, source_natural_id
                     ) AS rn
                FROM penalty.event
               WHERE is_active = TRUE
            )
            UPDATE penalty.event
               SET is_active = FALSE, updated_at = NOW()
             WHERE penalty_event_id IN (SELECT penalty_event_id FROM ranked WHERE rn > 1)
            """
        )
        return cur.rowcount


# ────────────────────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────────────────────


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="Parse + count, no DB writes")
    ap.add_argument("--tab", type=str, default=None, help="Limit to one specific tab name")
    ap.add_argument("--emp-id", type=str, default=None, help="Smoke filter: only this emp_id")
    ap.add_argument("--skip-audit", action="store_true", help="Skip audit-score tabs")
    ap.add_argument("--skip-form", action="store_true", help="Skip form-submission tabs")
    args = ap.parse_args()

    print(f"[penalty_sheet_sync] starting; dry={args.dry_run} tab={args.tab} emp={args.emp_id}", flush=True)

    # Bootstrap empid lookup + scheduler dedupe set once.
    with get_pg_conn() as conn:
        empid_lookup = build_empid_lookup(conn)
        # Sheet penalties pre-dating the scheduler cutover (2024-11-02) have
        # nothing to dedupe against — load only post-cutover scheduler keys.
        scheduler_keys = load_scheduler_keys(conn, since=date(2024, 11, 1))
    print(f"[penalty_sheet_sync] emp_id lookup loaded: {len(empid_lookup)} entries", flush=True)
    print(f"[penalty_sheet_sync] scheduler dedupe set: {len(scheduler_keys)} keys", flush=True)

    tabs_to_run: list[tuple[str, str]] = []  # (tab_name, kind)
    if not args.skip_audit:
        for t in AUDIT_TABS:
            if args.tab and t != args.tab:
                continue
            tabs_to_run.append((t, "audit"))
    if not args.skip_form:
        for t in FORM_TABS:
            if args.tab and t != args.tab:
                continue
            tabs_to_run.append((t, "form"))

    if not tabs_to_run:
        print("[penalty_sheet_sync] no tabs matched filter", flush=True)
        return 0

    total_parsed = 0
    total_upserted = 0
    t0 = time.time()

    for tab_name, kind in tabs_to_run:
        ts = time.time()
        try:
            rows = fetch_tab(tab_name)
        except Exception as e:
            print(f"  [{tab_name}] FETCH FAILED: {e}", flush=True)
            continue

        if kind == "audit":
            entries = parse_audit_tab(rows, tab_name, empid_lookup, args.emp_id)
        else:
            entries = parse_form_tab(rows, tab_name, empid_lookup, args.emp_id)

        # Cross-source dedupe: drop sheet rows that match a scheduler row.
        entries, dropped = filter_scheduler_dupes(entries, scheduler_keys)
        total_parsed += len(entries)

        if args.dry_run:
            print(
                f"  [{tab_name}] rows={len(rows)} parsed_penalties={len(entries)} "
                f"dedupe_dropped={dropped} in {time.time() - ts:.1f}s (dry-run)",
                flush=True,
            )
            continue

        with get_pg_conn() as conn:
            n = upsert_batch(conn, entries)
            conn.commit()
        total_upserted += n
        print(
            f"  [{tab_name}] rows={len(rows)} parsed={len(entries)} upserted={n} "
            f"dedupe_dropped={dropped} in {time.time() - ts:.1f}s",
            flush=True,
        )

    # General-purpose dedupe — handles sheet↔sheet, scheduler↔scheduler, and
    # cross-source duplicates in one pass. Scheduler preferred on ties.
    # Idempotent + safe to run every cycle.
    if not args.dry_run:
        with get_pg_conn() as conn:
            deactivated = deactivate_all_dupes(conn)
            conn.commit()
        print(f"[penalty_sheet_sync] global dedupe deactivated {deactivated} rows", flush=True)

    print(
        f"[penalty_sheet_sync] DONE — parsed={total_parsed} upserted={total_upserted} " f"in {time.time() - t0:.0f}s",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
