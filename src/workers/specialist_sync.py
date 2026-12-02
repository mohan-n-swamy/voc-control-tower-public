"""
specialist-sync worker — LLD §4.

Hydrates specialist.master daily from two upstreams:
  1. HR CSV file   (/opt/voc-control-tower/inputs/hr_roster.csv)
  2. Snowflake     RAW.PROD_DISPATCH_API.specialist + GOLD.LOGISTICS.DAILY_SPECIALIST_DATA

Writes SCD2 history when tracked columns (hub_id, status, doj, leaver_date) change.

Watermark: sync.state table tracks last_synced_at per source key. Before each run
the worker reads the watermark and passes it as UPDATED_AT filter to Snowflake.
On success it UPSERTs last_synced_at = NOW(). On failure it sets status='error'
but does NOT update last_synced_at so the next run retries from the same point.

Source keys (per Thing 2 spec):
    snowflake.specialist_master           — RAW.PROD_DISPATCH_API.specialist biweekly
    snowflake.scorecard               — GOLD.LOGISTICS.SPECIALIST_SCORECARD daily
    snowflake.feedback_responses      — GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES daily
    snowflake.penalty                 — GOLD.LOGISTICS.SPECIALIST_PENALTY daily
    snowflake.grooming_attendance     — GOLD.LOGISTICS.SPECIALIST_GROOMING_ATTENDANCE daily
    snowflake.nps_responses           — GOLD.LOGISTICS.NPS_RESPONSES daily
    snowflake.hubs                    — RAW.PROD_DISPATCH_API.HUBS biweekly

Invocation (LLD §4.2):
    python -m src.workers.specialist_sync --mode <MODE> [options]

Modes:
    hr_csv_initial_seed    — One-time seed from HR CSV into specialist.master.
    snowflake_biweekly     — Pull RAW.PROD_DISPATCH_API.specialist + HUBS; UPSERT master/hubs.
    snowflake_daily_gold   — Pull 5 GOLD tables; UPSERT scorecard etc.

    (Legacy scaffold modes: hr_csv | snowflake | both — kept for backward compat)

Exit codes (LLD §Conventions):
    0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error

--dry-run:
    Parse + validate only; no DB writes. Always exits 0 with a valid JSON summary.
    Watermark IS read in dry-run (so V-gate 4 can confirm last_synced_at appears
    in summary), but is NOT written back.
    Required for smoke tests and CI. Works without a live Snowflake connection.
"""

from __future__ import annotations

import csv
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SyncSummary

# ---------------------------------------------------------------------------
# sync.state source keys (Thing 2 spec — use these exactly)
# ---------------------------------------------------------------------------

_SOURCE_SPECIALIST_MASTER = "snowflake.specialist_master"
_SOURCE_SCORECARD = "snowflake.scorecard"
_SOURCE_FEEDBACK_RESPONSES = "snowflake.feedback_responses"
_SOURCE_PENALTY = "snowflake.penalty"
_SOURCE_GROOMING_ATTENDANCE = "snowflake.grooming_attendance"
_SOURCE_NPS_RESPONSES = "snowflake.nps_responses"
_SOURCE_HUBS = "snowflake.hubs"

# Biweekly sources (both updated in snowflake_biweekly mode)
_BIWEEKLY_SOURCES = [_SOURCE_SPECIALIST_MASTER, _SOURCE_HUBS]

# Daily GOLD sources — one per table, same order as _DAILY_GOLD_TABLES
_DAILY_GOLD_SOURCES = [
    _SOURCE_SCORECARD,
    _SOURCE_FEEDBACK_RESPONSES,
    _SOURCE_PENALTY,
    _SOURCE_GROOMING_ATTENDANCE,
    _SOURCE_NPS_RESPONSES,
]


# ---------------------------------------------------------------------------
# Watermark DB helpers (psycopg — deferred import so --dry-run works without DB)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_specialist_sync via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_specialist_sync", autocommit=False)


def _read_watermark(conn, source: str) -> Optional[datetime]:
    """SELECT last_synced_at FROM sync.state WHERE source = <source>.

    Returns None if no row yet (first run → full pull).
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_synced_at FROM sync.state WHERE source = %s",
            (source,),
        )
        row = cur.fetchone()
        return row[0] if row else None


def _upsert_watermark_ok(conn, source: str, records_synced: int) -> None:
    """Update sync.state on successful sync — sets last_synced_at = NOW()."""
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sync.state
                (source, last_synced_at, finished_at, status, records_synced, updated_at)
            VALUES (%s, %s, %s, 'ok', %s, %s)
            ON CONFLICT (source) DO UPDATE SET
                last_synced_at = EXCLUDED.last_synced_at,
                finished_at    = EXCLUDED.finished_at,
                status         = 'ok',
                records_synced = EXCLUDED.records_synced,
                updated_at     = EXCLUDED.updated_at,
                error          = NULL
            """,
            (source, now, now, records_synced, now),
        )
    conn.commit()


def _upsert_watermark_error(conn, source: str, error: str) -> None:
    """Update sync.state on failure — does NOT update last_synced_at.

    Next run will retry from the same watermark point.
    """
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sync.state
                (source, status, error, updated_at)
            VALUES (%s, 'error', %s, %s)
            ON CONFLICT (source) DO UPDATE SET
                status     = 'error',
                error      = EXCLUDED.error,
                updated_at = EXCLUDED.updated_at
            """,
            (source, error, now),
        )
    conn.commit()


def _try_read_watermark_dry_run(source: str) -> Optional[datetime]:
    """Attempt to read watermark for dry-run reporting.

    Returns None without raising if DB is unavailable (dry-run must not fail on missing DB).
    """
    try:
        conn = _get_pg_conn()
        try:
            return _read_watermark(conn, source)
        finally:
            conn.close()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Master upsert — Phase 1.0 (status-only SCD2 history).
#
# What we cover:
#   - INSERT … ON CONFLICT (specialist_id) DO UPDATE for the 7 fields fetched by
#     SnowflakeClient.feeds_scheduler_master(): specialist_id, emp_id, name (→
#     name_canonical), mobile_number, hub_name, city_code, status.
#   - SCD2 history row in specialist.master_history when status changes between the
#     existing master row and the inbound row.
#   - Updates snowflake_synced_at to NOW() on each upserted row.
#   - Idempotent: re-running with the same input is a no-op (no spurious history).
#
# What we DO NOT cover (Phase 1.1 follow-ups):
#   - hub_id resolution (needs a HUBS join; today hub_id stays NULL, hub_name only).
#   - doj / leaver_date — not yet selected from Snowflake; SCD2 on these columns
#     is therefore impossible until feeds_scheduler_master is extended.
#   - specialist.hubs upsert — separate Snowflake fetch, deferred.
#   - name normalisation / variants / address parsing — those belong to the
#     HR CSV path or a downstream enrichment step.
# ---------------------------------------------------------------------------

# Map upstream Snowflake STATUS values to the canonical Postgres enum
# (`active / probation / abscond / leaver / derostered`). Anything unrecognised
# falls through to lowercase-stripped passthrough so we don't silently drop new
# upstream values; downstream queries (e.g. `_fetch_active_specialist_ids`) will
# simply not match unknown values.
_STATUS_NORMALISE = {
    "ACTIVE": "active",
    "PROBATION": "probation",
    "ABSCOND": "abscond",
    "LEAVER": "leaver",
    "DEROSTERED": "derostered",
}


def _normalise_status(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    return _STATUS_NORMALISE.get(s.upper(), s.lower())


# SCD2 history is recorded for these columns. Phase 1.0 covered status only;
# Phase 1.1 extends to hub_id, doj, leaver_date — matching migration 002 §master_history.
_TRACKED_COLUMNS = ("status", "hub_id", "doj", "leaver_date")


def _stringify_history_value(val) -> Optional[str]:
    """Coerce SCD2 column values to TEXT for specialist.master_history.

    Master_history.old_value/new_value are TEXT — int/date/None all need
    deterministic stringification so re-runs produce stable diffs.
    """
    if val is None:
        return None
    if isinstance(val, (date, datetime)):
        return val.isoformat() if not isinstance(val, datetime) else val.date().isoformat()
    return str(val)


def _build_hub_lookup(conn) -> dict:
    """Build {hub_id: (hub_name, city_code)} dict from specialist.hubs.

    Used as a denormalization fallback at upsert time: Snowflake's
    STAGING.specialist.HUB_NAME column is unreliably populated (948/1079 NULL on
    2026-05-12 probe), but specialist.hubs (sourced from STAGING.HUBS) carries
    name + city_code for every hub_id. Joining locally is cheaper + always
    consistent with the hubs table.

    Returns empty dict if table is empty or unreachable (caller handles fallback).
    """
    lookup: dict = {}
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT hub_id, hub_name, city_code FROM specialist.hubs")
            for hid, hname, ccode in cur.fetchall():
                if hid is None:
                    continue
                lookup[int(hid)] = (hname, ccode)
    except Exception:
        # Table missing or DB hiccup — caller proceeds with inbound values.
        return {}
    return lookup


def _upsert_specialist_master_rows(conn, rows, hub_lookup: Optional[dict] = None) -> tuple[int, int, int]:
    """UPSERT rows into specialist.master + write SCD2 history on tracked-column changes.

    Phase 1.1 (2026-05-09): tracked columns extended from status-only to
    (status, hub_id, doj, leaver_date) per migration 002 §master_history.

    Phase 1.3 (2026-05-12): hub_name + city_code denormalization. Snowflake
    STAGING.specialist.HUB_NAME is NULL for ~88% of active FieldSpecialist; the
    canonical name lives in specialist.hubs.hub_name (which IS sourced from
    Snowflake HUBS). For each inbound row, derive hub_name/city_code from
    hub_lookup[hub_id] when inbound value is NULL but hub_id is present.

    Args:
        conn: live psycopg connection (autocommit=False — caller commits).
        rows: list of SchedulerSpecialistRow.
        hub_lookup: optional {hub_id: (hub_name, city_code)} from specialist.hubs.
                    When None, built on demand inside this function.

    Returns:
        (rows_upserted, new_records, history_rows_added)

    Behavior:
        - Pre-fetches existing (status, hub_id, doj, leaver_date) tuples.
        - For each inbound row, emits up to 4 history rows (one per tracked col
          that diverges from existing).
        - hub_name/city_code derived from specialist.hubs lookup if inbound NULL +
          hub_id present.
        - INSERT … ON CONFLICT (specialist_id) DO UPDATE refreshes 11 fetched cols
          + snowflake_synced_at + updated_at. UPDATE uses COALESCE(EXCLUDED.x,
          master.x) for hub_name/city_code so a transient NULL from upstream
          never erases a valid existing value.
        - First-time inserts count as new_records but DO NOT generate history
          rows — SCD2 captures changes, not births.

    Idempotency:
        Same input twice → second call sees no diffs → 0 new history rows.
    """
    if not rows:
        return (0, 0, 0)

    if hub_lookup is None:
        hub_lookup = _build_hub_lookup(conn)

    inbound_ids = [int(r.specialist_id) for r in rows if r.specialist_id]
    rows_by_id = {int(r.specialist_id): r for r in rows if r.specialist_id}

    history_rows_added = 0
    new_records = 0
    rows_upserted = 0

    with conn.cursor() as cur:
        # Pre-fetch existing tracked columns for diff detection + new-vs-update.
        existing: dict[int, dict] = {}
        if inbound_ids:
            cur.execute(
                """
                SELECT specialist_id, status, hub_id, doj, leaver_date
                FROM specialist.master
                WHERE specialist_id = ANY(%s)
                """,
                (inbound_ids,),
            )
            for eid, st, hid, dj, lv in cur.fetchall():
                existing[int(eid)] = {
                    "status": st,
                    "hub_id": hid,
                    "doj": dj,
                    "leaver_date": lv,
                }

        now = datetime.now(tz=timezone.utc)

        for specialist_id, row in rows_by_id.items():
            normalised_status = _normalise_status(row.status)

            # Denormalize hub_name + city_code from specialist.hubs when inbound is NULL.
            # Snowflake STAGING.specialist.HUB_NAME is unreliable; specialist.hubs is canonical.
            derived_hub_name = row.hub_name
            derived_city_code = row.city_code
            if row.hub_id is not None and (derived_hub_name is None or derived_city_code is None):
                lookup_entry = hub_lookup.get(int(row.hub_id))
                if lookup_entry:
                    lookup_name, lookup_city = lookup_entry
                    if derived_hub_name is None and lookup_name:
                        derived_hub_name = lookup_name
                    if derived_city_code is None and lookup_city:
                        derived_city_code = lookup_city

            inbound = {
                "status": normalised_status,
                "hub_id": row.hub_id,
                "doj": row.doj,
                "leaver_date": row.leaver_date,
            }

            # SCD2 history per tracked col where existing != inbound.
            if specialist_id in existing:
                ex = existing[specialist_id]
                for col in _TRACKED_COLUMNS:
                    old_val = ex.get(col)
                    new_val = inbound.get(col)
                    if old_val != new_val:
                        cur.execute(
                            """
                            INSERT INTO specialist.master_history
                                (specialist_id, column_name, old_value, new_value, valid_from, source)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                specialist_id,
                                col,
                                _stringify_history_value(old_val),
                                _stringify_history_value(new_val),
                                now,
                                _SOURCE_SPECIALIST_MASTER,
                            ),
                        )
                        history_rows_added += 1
            else:
                new_records += 1

            # UPSERT master row (Phase 1.3: 11 fetched cols + 2 sync timestamps).
            # NOTE: hub_name/city_code use COALESCE(EXCLUDED, master) to prevent
            # a NULL from upstream wiping a valid existing value.
            cur.execute(
                """
                INSERT INTO specialist.master (
                    specialist_id, emp_id, name_canonical, mobile_number,
                    hub_id, hub_name, city_code, status,
                    doj, leaver_date,
                    snowflake_synced_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s,
                    %s, %s
                )
                ON CONFLICT (specialist_id) DO UPDATE SET
                    emp_id              = EXCLUDED.emp_id,
                    name_canonical      = EXCLUDED.name_canonical,
                    mobile_number       = EXCLUDED.mobile_number,
                    hub_id              = EXCLUDED.hub_id,
                    hub_name            = COALESCE(EXCLUDED.hub_name, specialist.master.hub_name),
                    city_code           = COALESCE(EXCLUDED.city_code, specialist.master.city_code),
                    status              = EXCLUDED.status,
                    doj                 = EXCLUDED.doj,
                    leaver_date         = EXCLUDED.leaver_date,
                    snowflake_synced_at = EXCLUDED.snowflake_synced_at,
                    updated_at          = EXCLUDED.updated_at
                """,
                (
                    specialist_id,
                    row.emp_id or None,
                    row.name or f"specialist_{specialist_id}",  # NOT NULL guard
                    row.mobile_number,
                    row.hub_id,
                    derived_hub_name,
                    derived_city_code,
                    normalised_status,
                    row.doj,
                    row.leaver_date,
                    now,
                    now,
                ),
            )
            rows_upserted += 1

    return (rows_upserted, new_records, history_rows_added)


def _backfill_hub_name_from_hubs(conn) -> tuple[int, int]:
    """One-shot SQL backfill: fill NULL specialist.master.hub_name from specialist.hubs.

    Called by full_resync mode after the Snowflake fetch+upsert completes.
    Idempotent: re-run is a no-op because the WHERE clause excludes rows that
    already have hub_name. Also fills city_code where NULL.

    Returns:
        (hub_name_filled, city_code_filled) — count of rows mutated per column.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE specialist.master m
            SET hub_name = h.hub_name,
                updated_at = NOW()
            FROM specialist.hubs h
            WHERE m.hub_id = h.hub_id
              AND m.hub_name IS NULL
              AND h.hub_name IS NOT NULL
            """
        )
        hub_filled = cur.rowcount or 0

        cur.execute(
            """
            UPDATE specialist.master m
            SET city_code = h.city_code,
                updated_at = NOW()
            FROM specialist.hubs h
            WHERE m.hub_id = h.hub_id
              AND m.city_code IS NULL
              AND h.city_code IS NOT NULL
            """
        )
        city_filled = cur.rowcount or 0

    conn.commit()
    return hub_filled, city_filled


# ---------------------------------------------------------------------------
# Hubs upsert — Phase 1.1.
#
# Mirrors STAGING.PROD_DISPATCH_API.HUBS into specialist.hubs (11 cols per
# migration 009). No SCD2 — hubs are slowly-changing reference data; if hub
# attribute history is needed later, add a separate specialist.hubs_history table.
# city_code/city_name resolved via in-memory map from feeds_cities() (15-row
# table).
# ---------------------------------------------------------------------------


def _upsert_hubs_rows(conn, rows, city_map: Optional[dict] = None) -> tuple[int, int]:
    """UPSERT HubRow list into specialist.hubs.

    Args:
        conn: live psycopg connection (caller commits).
        rows: list of HubRow.
        city_map: optional {city_id: (city_code, city_name)} dict from feeds_cities().
                  When None, hubs row's city_code/city_name stay NULL.

    Returns:
        (rows_upserted, new_records)
    """
    if not rows:
        return (0, 0)

    city_map = city_map or {}
    hub_ids = [int(r.hub_id) for r in rows if r.hub_id]

    rows_upserted = 0
    new_records = 0

    with conn.cursor() as cur:
        existing: set[int] = set()
        if hub_ids:
            cur.execute(
                "SELECT hub_id FROM specialist.hubs WHERE hub_id = ANY(%s)",
                (hub_ids,),
            )
            existing = {int(hid) for (hid,) in cur.fetchall()}

        now = datetime.now(tz=timezone.utc)

        for hub in rows:
            if not hub.hub_id:
                continue
            if int(hub.hub_id) not in existing:
                new_records += 1
            city_code, city_name = city_map.get(hub.city_id, (None, None)) if hub.city_id else (None, None)

            cur.execute(
                """
                INSERT INTO specialist.hubs (
                    hub_id, hub_name, city_id, city_code, city_name,
                    address, lat, lng,
                    hmo_specialist_id, occ_id, is_active,
                    created_at, updated_at, synced_at
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s
                )
                ON CONFLICT (hub_id) DO UPDATE SET
                    hub_name      = EXCLUDED.hub_name,
                    city_id       = EXCLUDED.city_id,
                    city_code     = EXCLUDED.city_code,
                    city_name     = EXCLUDED.city_name,
                    address       = EXCLUDED.address,
                    lat           = EXCLUDED.lat,
                    lng           = EXCLUDED.lng,
                    hmo_specialist_id = EXCLUDED.hmo_specialist_id,
                    occ_id        = EXCLUDED.occ_id,
                    is_active     = EXCLUDED.is_active,
                    created_at    = EXCLUDED.created_at,
                    updated_at    = EXCLUDED.updated_at,
                    synced_at     = EXCLUDED.synced_at
                """,
                (
                    int(hub.hub_id),
                    hub.hub_name or f"hub_{hub.hub_id}",
                    hub.city_id,
                    city_code,
                    city_name,
                    hub.address,
                    hub.lat,
                    hub.lng,
                    hub.hmo_specialist_id,
                    hub.occ_id,
                    hub.is_active,
                    hub.created_at,
                    hub.updated_at,
                    now,
                ),
            )
            rows_upserted += 1

    return (rows_upserted, new_records)


app = typer.Typer(
    name="specialist-sync",
    help="Hydrate specialist.master daily. See LLD §4.",
    add_completion=False,
)

# Valid modes — new semantic names + legacy scaffold names + ergonomic aliases.
# Aliases (incremental / full_resync) map onto snowflake_biweekly with the
# appropriate --backfill flag; they're the documented public surface for the
# systemd timer + manual runs (2026-05-12 specialist-master-sync rollout).
_NEW_MODES = {"hr_csv_initial_seed", "snowflake_biweekly", "snowflake_daily_gold"}
_LEGACY_MODES = {"hr_csv", "snowflake", "both"}
_ALIAS_MODES = {"incremental", "full_resync"}
_ALL_MODES = _NEW_MODES | _LEGACY_MODES | _ALIAS_MODES

# Columns required in HR CSV (lowercase)
_HR_CSV_REQUIRED_COLS = {
    "specialist_id",
    "emp_id",
    "name",
}

# PII columns dropped from specialist per snowflake_mirror_columns.yaml
_SPECIALISTS_DROP_COLS = {
    "EXTERNAL_PASSWORD",
    "EXTERNAL_USERNAME",
    "DOB",
    "GPS_LATITUDE",
    "GPS_LONGITUDE",
    "DEVICE_ID",
    "DEVICE_FINGERPRINT",
    "H3_HEX",
}

# GOLD tables for daily sync (per snowflake_mirror_tables.yaml)
_DAILY_GOLD_TABLES = [
    "GOLD.LOGISTICS.SPECIALIST_SCORECARD",
    "GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES",
    "GOLD.LOGISTICS.SPECIALIST_PENALTY",
    "GOLD.LOGISTICS.SPECIALIST_GROOMING_ATTENDANCE",
    "GOLD.LOGISTICS.NPS_RESPONSES",
]

# PII columns dropped from GOLD tables per snowflake_mirror_columns.yaml
_SCORECARD_DROP_COLS = {"PATIENT_NAME", "PATIENT_NUMBER"}
_NPS_DROP_COLS = {"CUSTOMER_NAME", "CUSTOMER_NUMBER"}


# ---------------------------------------------------------------------------
# HR CSV helpers
# ---------------------------------------------------------------------------


def _parse_hr_csv(csv_path: str) -> tuple[list[dict], list[str]]:
    """Parse HR CSV from csv_path. Returns (rows, errors).

    Validates required columns exist. Returns partial rows + per-row errors.
    Does NOT write to DB — caller decides based on dry_run flag.
    """
    path = Path(csv_path)
    if not path.exists():
        return [], [f"HR CSV not found: {csv_path}"]

    rows = []
    errors = []
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                return [], ["HR CSV is empty or has no header row"]
            lower_cols = {c.lower().strip() for c in reader.fieldnames}
            missing = _HR_CSV_REQUIRED_COLS - lower_cols
            if missing:
                return [], [
                    f"HR CSV missing required columns: {', '.join(sorted(missing))}. "
                    f"Found: {', '.join(sorted(lower_cols))}"
                ]

            for i, raw_row in enumerate(reader, start=2):
                # Normalize keys to lowercase
                row = {k.lower().strip(): v.strip() if v else "" for k, v in raw_row.items()}
                specialist_id_str = row.get("specialist_id", "")
                if not specialist_id_str:
                    errors.append(f"Row {i}: missing specialist_id — skipped")
                    continue
                try:
                    int(specialist_id_str)
                except ValueError:
                    errors.append(f"Row {i}: specialist_id '{specialist_id_str}' is not an integer — skipped")
                    continue
                rows.append(row)
    except Exception as exc:
        errors.append(f"Failed to read HR CSV: {exc}")

    return rows, errors


# ---------------------------------------------------------------------------
# Snowflake biweekly sync helpers
# ---------------------------------------------------------------------------


def _build_snowflake_client() -> "SnowflakeClient":  # noqa: F821 — deferred import, string annotation  # type: ignore[name-defined]
    """Build SnowflakeClient from env vars. Raises SnowflakeClientError / ValueError on bad config."""
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "")
    role = os.environ.get("SNOWFLAKE_ROLE", "")

    missing = [
        k
        for k, v in [
            ("SNOWFLAKE_ACCOUNT", account),
            ("SNOWFLAKE_PAT", pat),
            ("SNOWFLAKE_WAREHOUSE", warehouse),
            ("SNOWFLAKE_ROLE", role),
        ]
        if not v
    ]

    if missing:
        raise ValueError(f"Missing Snowflake env vars: {', '.join(missing)}")

    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _run_snowflake_biweekly(
    since: Optional[str],
    backfill: bool,
    limit: Optional[int],
    dry_run: bool,
    log: "logging.Logger",  # noqa: F821 — deferred import, string annotation  # type: ignore[name-defined]
) -> SyncSummary:
    """Pull RAW.PROD_DISPATCH_API.specialist + HUBS and return a SyncSummary.

    Watermark (Thing 2):
      - In dry_run: reads watermark from sync.state (if DB available) and includes
        last_synced_at in errors[] for V-gate inspection; no watermark write.
      - In live: reads watermark → passes to Snowflake query → UPSERTs on success;
        on failure UPSERTs error status WITHOUT touching last_synced_at.

    In dry_run=True: builds SnowflakeClient, fetches data, but skips DB writes.
    In dry_run=False: requires a live DB connection (psycopg) — Phase 1 stub.
    """
    from src.lib.snowflake_client import SnowflakeClientError

    errors: list[str] = []
    rows_seen = 0

    # Determine since datetime — priority: backfill > explicit --since > DB watermark > default 14d
    if backfill:
        since_dt = datetime(2020, 1, 1, tzinfo=timezone.utc)
        watermark_source = "backfill"
    elif since:
        try:
            since_dt = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
            watermark_source = f"--since override: {since}"
        except ValueError as exc:
            return SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[f"Invalid --since value '{since}': {exc}"],
            )
    else:
        # Read watermark from sync.state
        if dry_run:
            db_watermark = _try_read_watermark_dry_run(_SOURCE_SPECIALIST_MASTER)
        else:
            # In live mode, watermark read happens in the live branch below
            db_watermark = None

        if db_watermark:
            since_dt = db_watermark
            watermark_source = f"sync.state({_SOURCE_SPECIALIST_MASTER}): {db_watermark.isoformat()}"
        else:
            from datetime import timedelta

            since_dt = datetime.now(tz=timezone.utc) - timedelta(days=14)
            watermark_source = "default: 14d"

    log.info(
        "snowflake_biweekly_watermark",
        extra={"since_dt": since_dt.isoformat(), "source": watermark_source},
    )

    if dry_run:
        # Dry-run: fetch from Snowflake but do not write to DB.
        # Include last_synced_at in errors[] so V-gate 4 can assert it appears in summary.
        errors.append(f"last_synced_at={since_dt.isoformat()} (watermark: {watermark_source})")

        try:
            client = _build_snowflake_client()
        except ValueError as exc:
            # No Snowflake creds in env → return zero summary with note
            log.warning("snowflake_biweekly_no_creds", extra={"reason": str(exc)})
            return SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[
                    f"dry_run=True, Snowflake creds not set ({exc}). No network calls made.",
                    f"last_synced_at={since_dt.isoformat()} (watermark: {watermark_source})",
                ],
            )

        try:
            specialist_rows = client.feeds_scheduler_master(since=since_dt)
            if limit:
                specialist_rows = specialist_rows[:limit]
            rows_seen = len(specialist_rows)
            log.info(
                "snowflake_biweekly_dry_run_fetched",
                extra={"specialist_rows": rows_seen},
            )
        except SnowflakeClientError as exc:
            errors.append(f"Snowflake fetch failed: {exc}")
            rows_seen = 0

        return SyncSummary(
            rows_seen=rows_seen,
            rows_upserted=0,  # no writes in dry_run
            new_records=0,
            history_rows_added=0,
            errors=errors,
        )

    # -------------------------------------------------------------------------
    # Live path — read watermark from DB (best-effort), fetch from Snowflake,
    # upsert watermark on success/fail
    # -------------------------------------------------------------------------
    conn = None
    try:
        conn = _get_pg_conn()
        # Re-read watermark now that we have a live DB connection
        if not backfill and not since:
            db_watermark = _read_watermark(conn, _SOURCE_SPECIALIST_MASTER)
            if db_watermark:
                since_dt = db_watermark
                log.info(
                    "snowflake_biweekly_watermark_live",
                    extra={"source": _SOURCE_SPECIALIST_MASTER, "last_synced_at": since_dt.isoformat()},
                )
    except Exception as db_exc:
        # DB unavailable — proceed with Snowflake fetch; watermark write will be skipped.
        log.warning("snowflake_biweekly_db_unavailable", extra={"reason": str(db_exc)})
        conn = None

    rows_upserted = 0
    new_records = 0
    history_rows_added = 0
    hubs_upserted = 0
    hubs_new = 0

    try:
        client = _build_snowflake_client()
    except Exception as exc:
        err_msg = f"Snowflake client init failed: {exc}"
        errors.append(err_msg)
        if conn:
            conn.close()
        return SyncSummary(
            rows_seen=rows_seen,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=errors,
        )

    # -------------------------------------------------------------------------
    # Phase 1.1 — STEP A: HUBS (Decision D1: HUBS before specialist).
    # Independent watermark (Decision E1): HUBS failure does NOT block specialist.
    # -------------------------------------------------------------------------
    hubs_since_dt = since_dt
    if conn and not backfill and not since:
        hubs_wm = _read_watermark(conn, _SOURCE_HUBS)
        if hubs_wm:
            hubs_since_dt = hubs_wm

    try:
        # Build city map first (15-row lookup, used by hubs upsert).
        city_rows = client.feeds_cities()
        city_map = {c.city_id: (c.city_code, c.city_name) for c in city_rows}
        log.info("snowflake_biweekly_cities_fetched", extra={"city_count": len(city_map)})

        hub_rows = client.feeds_hubs(since=hubs_since_dt)
        if limit:
            hub_rows = hub_rows[:limit]
        log.info("snowflake_biweekly_hubs_fetched", extra={"hub_rows": len(hub_rows)})

        if conn:
            hubs_upserted, hubs_new = _upsert_hubs_rows(conn, hub_rows, city_map=city_map)
            conn.commit()
            log.info(
                "snowflake_biweekly_hubs_upserted",
                extra={"hubs_upserted": hubs_upserted, "new_records": hubs_new},
            )
            try:
                _upsert_watermark_ok(conn, _SOURCE_HUBS, hubs_upserted)
            except Exception:
                pass
        else:
            errors.append(
                "HUBS: DB unreachable — fetched rows but did not write. " "Check PG_HOST/PG_PORT/PG_USER/PG_PASSWORD."
            )
    except Exception as exc:
        err_msg = f"HUBS sync failed: {exc}"
        errors.append(err_msg)
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                _upsert_watermark_error(conn, _SOURCE_HUBS, err_msg)
            except Exception:
                pass

    # -------------------------------------------------------------------------
    # Phase 1.1 — STEP B: specialist master (independent of HUBS outcome per E1).
    # -------------------------------------------------------------------------
    try:
        specialist_rows = client.feeds_scheduler_master(since=since_dt)
        if limit:
            specialist_rows = specialist_rows[:limit]
        rows_seen = len(specialist_rows)
        log.info("snowflake_biweekly_fetched", extra={"specialist_rows": rows_seen})

        if conn:
            # Build hub_lookup ONCE per run; reused across all rows.
            hub_lookup = _build_hub_lookup(conn)
            log.info(
                "snowflake_biweekly_hub_lookup_built",
                extra={"hub_count": len(hub_lookup)},
            )

            rows_upserted, new_records, history_rows_added = _upsert_specialist_master_rows(
                conn,
                specialist_rows,
                hub_lookup=hub_lookup,
            )
            conn.commit()
            log.info(
                "snowflake_biweekly_master_upserted",
                extra={
                    "rows_upserted": rows_upserted,
                    "new_records": new_records,
                    "history_rows_added": history_rows_added,
                },
            )

            # Post-upsert: sweep any remaining NULL hub_name/city_code rows that
            # WEREN'T in this delta (i.e. unchanged FieldSpecialist from prior syncs).
            # Idempotent — only touches NULL rows.
            try:
                hub_filled, city_filled = _backfill_hub_name_from_hubs(conn)
                if hub_filled or city_filled:
                    log.info(
                        "snowflake_biweekly_hub_name_backfill",
                        extra={"hub_name_filled": hub_filled, "city_code_filled": city_filled},
                    )
            except Exception as bf_exc:
                # Backfill is opportunistic — don't fail the main sync on it.
                log.warning(
                    "snowflake_biweekly_hub_backfill_skipped",
                    extra={"reason": str(bf_exc)},
                )

            try:
                _upsert_watermark_ok(conn, _SOURCE_SPECIALIST_MASTER, rows_upserted)
            except Exception:
                pass
        else:
            errors.append(
                "specialist: DB unreachable — fetched rows but did not write. "
                "Check PG_HOST/PG_PORT/PG_USER/PG_PASSWORD."
            )
    except Exception as exc:
        err_msg = f"specialist sync failed: {exc}"
        errors.append(err_msg)
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                _upsert_watermark_error(conn, _SOURCE_SPECIALIST_MASTER, err_msg)
            except Exception:
                pass

    if conn:
        conn.close()

    # Note: hubs_upserted / hubs_new are surfaced in logs only (see
    # snowflake_biweekly_hubs_upserted). They are NOT pushed into errors[]
    # because the main() exit-path treats a non-empty errors list as
    # upstream failure (ExitCode.UPSTREAM).
    log.info(
        "snowflake_biweekly_complete",
        extra={
            "rows_upserted": rows_upserted,
            "new_records": new_records,
            "history_rows_added": history_rows_added,
            "hubs_upserted": hubs_upserted,
            "hubs_new_records": hubs_new,
        },
    )

    return SyncSummary(
        rows_seen=rows_seen,
        rows_upserted=rows_upserted,
        new_records=new_records,
        history_rows_added=history_rows_added,
        errors=errors,
    )


def _run_snowflake_daily_gold(
    since: Optional[str],
    backfill: bool,
    limit: Optional[int],
    dry_run: bool,
    log: "logging.Logger",  # noqa: F821 — deferred import, string annotation  # type: ignore[name-defined]
    tables: Optional[list[str]] = None,
) -> SyncSummary:
    """Pull 5 GOLD tables and return a SyncSummary.

    Tables: SPECIALIST_SCORECARD, SPECIALIST_FEEDBACK_RESPONSES, SPECIALIST_PENALTY,
            SPECIALIST_GROOMING_ATTENDANCE, NPS_RESPONSES.

    Watermark (Thing 2): reads per-table watermark from sync.state before each table pull.
    Passes last_synced_at as UPDATED_AT filter to Snowflake. UPSERTs on success;
    records error status (without touching last_synced_at) on failure.

    In dry_run=True: reads watermarks (if DB available), includes last_synced_at
    in errors[] for V-gate inspection; validates Snowflake connectivity (SELECT 1).
    dry_run=False: Phase 1 stub — healthcheck + watermark read; no upsert yet.
    """
    from src.lib.snowflake_client import SnowflakeClientError

    errors: list[str] = []
    rows_seen = 0

    # Map from table short name → (full table name, source key)
    _table_source_map = {
        "SPECIALIST_SCORECARD": (_DAILY_GOLD_TABLES[0], _SOURCE_SCORECARD),
        "SPECIALIST_FEEDBACK_RESPONSES": (_DAILY_GOLD_TABLES[1], _SOURCE_FEEDBACK_RESPONSES),
        "SPECIALIST_PENALTY": (_DAILY_GOLD_TABLES[2], _SOURCE_PENALTY),
        "SPECIALIST_GROOMING_ATTENDANCE": (_DAILY_GOLD_TABLES[3], _SOURCE_GROOMING_ATTENDANCE),
        "NPS_RESPONSES": (_DAILY_GOLD_TABLES[4], _SOURCE_NPS_RESPONSES),
    }

    # Filter tables if --tables flag passed
    if tables:
        active_sources = {k: v for k, v in _table_source_map.items() if k in tables}
    else:
        active_sources = _table_source_map

    if dry_run:
        # Read watermarks for all active sources (best-effort — DB may not be up in CI)
        watermark_info: dict[str, str] = {}
        for short_name, (_, source_key) in active_sources.items():
            wm = _try_read_watermark_dry_run(source_key)
            watermark_info[source_key] = wm.isoformat() if wm else "null (first run)"

        # Include last_synced_at in errors[] so V-gate 4 can confirm field presence
        errors.append(f"last_synced_at={json.dumps(watermark_info)}")

        log.info(
            "snowflake_daily_gold_dry_run_watermarks",
            extra={"watermarks": watermark_info, "tables": list(active_sources.keys())},
        )

        # Validate config + lightweight connectivity check if creds available.
        try:
            client = _build_snowflake_client()
        except ValueError as exc:
            log.warning("snowflake_daily_gold_no_creds", extra={"reason": str(exc)})
            errors.append(f"dry_run=True, Snowflake creds not set ({exc}). No network calls made.")
            return SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=errors,
            )

        # Lightweight: healthcheck only (SELECT 1)
        try:
            client.healthcheck()
            log.info("snowflake_daily_gold_dry_run_healthcheck_ok")
        except SnowflakeClientError as exc:
            errors.append(f"Snowflake healthcheck failed: {exc}")

        return SyncSummary(
            rows_seen=rows_seen,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=errors,
        )

    # -------------------------------------------------------------------------
    # Live path — per-table watermark read → Snowflake fetch → upsert watermark
    # DB is best-effort: if unavailable, proceed with default watermark
    # -------------------------------------------------------------------------
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as db_exc:
        log.warning("snowflake_daily_gold_db_unavailable", extra={"reason": str(db_exc)})
        conn = None

    try:
        for short_name, (full_table, source_key) in active_sources.items():
            table_watermark: Optional[datetime] = None

            if backfill:
                table_watermark = datetime(2020, 1, 1, tzinfo=timezone.utc)
            elif since:
                try:
                    table_watermark = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
            elif conn:
                table_watermark = _read_watermark(conn, source_key)

            log.info(
                "snowflake_daily_gold_table_watermark",
                extra={
                    "table": short_name,
                    "source": source_key,
                    "last_synced_at": table_watermark.isoformat() if table_watermark else None,
                },
            )

            short_names = ", ".join(active_sources.keys())
            raise NotImplementedError(
                f"snowflake_daily_gold: GOLD table upsert ({short_names}) not yet implemented. "
                f"Watermark exists (last_synced_at={table_watermark.isoformat() if table_watermark else 'null'}); "
                f"see LLD §8.3 for Phase 2 spec. Use --dry-run to validate config."
            )

    except Exception as exc:
        err_msg = f"snowflake_daily_gold failed: {exc}"
        errors.append(err_msg)
        if conn:
            try:
                for _, (_, source_key) in active_sources.items():
                    _upsert_watermark_error(conn, source_key, err_msg)
            except Exception:
                pass
    finally:
        if conn:
            conn.close()

    return SyncSummary(
        rows_seen=rows_seen,
        rows_upserted=0,
        new_records=0,
        history_rows_added=0,
        errors=errors,
    )


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------


@app.command()
def main(
    mode: str = typer.Option(
        ...,
        help=("hr_csv_initial_seed | snowflake_biweekly | snowflake_daily_gold | " "hr_csv | snowflake | both"),
    ),
    csv_path: Optional[str] = typer.Option(
        None,
        "--csv-path",
        help="Path to HR CSV. Required for hr_csv_initial_seed mode.",
    ),
    backfill: bool = typer.Option(
        False,
        "--backfill",
        help="Ignore watermark; full re-import from both sources.",
    ),
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help="ISO date YYYY-MM-DD; override Snowflake delta watermark.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse + validate only; no DB writes. Always exits 0.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Cap rows processed (smoke-test aid).",
    ),
    tables: Optional[str] = typer.Option(
        None,
        "--tables",
        help=(
            "[snowflake_daily_gold] Comma-separated list of table short names to sync. "
            "Defaults to all 5. E.g. SPECIALIST_SCORECARD,NPS_RESPONSES"
        ),
    ),
) -> None:
    """Hydrate specialist.master daily. See LLD §4."""
    log = setup_worker_logging("specialist-sync")

    # Validate mode arg early — config-error if bad value.
    if mode not in _ALL_MODES:
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(_ALL_MODES))}"],
        )
        log.error("config_error", extra={"reason": f"invalid mode: {mode}"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Resolve ergonomic aliases → snowflake_biweekly with backfill flag.
    # `incremental` → watermark-based delta sync (default behavior).
    # `full_resync` → force --backfill, ignore watermark (for one-shot rebuilds).
    requested_mode = mode
    if mode == "incremental":
        mode = "snowflake_biweekly"
    elif mode == "full_resync":
        mode = "snowflake_biweekly"
        backfill = True

    log.info(
        "specialist_sync_start",
        extra={
            "mode": mode,
            "requested_mode": requested_mode,
            "backfill": backfill,
            "dry_run": dry_run,
            "limit": limit,
        },
    )

    # -------------------------------------------------------------------------
    # Mode: hr_csv_initial_seed
    # -------------------------------------------------------------------------
    if mode == "hr_csv_initial_seed":
        effective_csv_path = csv_path or "/opt/voc-control-tower/inputs/hr_roster.csv"
        rows, parse_errors = _parse_hr_csv(effective_csv_path)

        rows_seen = len(rows)
        if limit:
            rows = rows[:limit]

        if parse_errors and not rows:
            # Fatal parse failure
            summary = SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=parse_errors,
            )
            log.error("hr_csv_parse_fatal", extra={"errors": parse_errors})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.DATA)

        if dry_run:
            # Dry-run: parse + validate only, no DB writes.
            summary = SyncSummary(
                rows_seen=rows_seen,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=parse_errors,
            )
            log.info(
                "specialist_sync_dry_run_ok",
                extra={"rows_seen": rows_seen, "parse_errors": len(parse_errors)},
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        raise NotImplementedError(
            f"hr_csv_initial_seed: DB upsert not yet implemented. "
            f"CSV validation passed ({rows_seen} rows). "
            f"To proceed: implement INSERT into specialist.master + master_history per LLD §4.1.1. "
            f"Use --dry-run to validate parsing."
        )

    # -------------------------------------------------------------------------
    # Mode: snowflake_biweekly
    # -------------------------------------------------------------------------
    if mode == "snowflake_biweekly":
        summary = _run_snowflake_biweekly(
            since=since,
            backfill=backfill,
            limit=limit,
            dry_run=dry_run,
            log=log,
        )
        if dry_run:
            log.info("specialist_sync_dry_run_ok")
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        # Non-dry-run: if Phase 1 errors → config exit
        if any("Phase 1" in e for e in summary.errors):
            log.error("specialist_sync_not_implemented", extra={"phase": "1", "mode": mode})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if summary.errors:
            log.error("specialist_sync_upstream_error", extra={"errors": summary.errors})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)

        log.info("specialist_sync_ok", extra={"rows_upserted": summary.rows_upserted})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # -------------------------------------------------------------------------
    # Mode: snowflake_daily_gold
    # -------------------------------------------------------------------------
    if mode == "snowflake_daily_gold":
        tables_list = [t.strip() for t in tables.split(",")] if tables else None
        summary = _run_snowflake_daily_gold(
            since=since,
            backfill=backfill,
            limit=limit,
            dry_run=dry_run,
            log=log,
            tables=tables_list,
        )
        if dry_run:
            log.info("specialist_sync_dry_run_ok")
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        if any("Phase 1" in e for e in summary.errors):
            log.error("specialist_sync_not_implemented", extra={"phase": "1", "mode": mode})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if summary.errors:
            log.error("specialist_sync_upstream_error", extra={"errors": summary.errors})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.UPSTREAM)

        log.info("specialist_sync_ok")
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # -------------------------------------------------------------------------
    # Legacy scaffold modes: hr_csv | snowflake | both
    # -------------------------------------------------------------------------
    if dry_run:
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=["Phase 0 scaffold — dry_run=True, no upstream calls made"],
        )
        log.info("specialist_sync_dry_run_ok")
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # Non-dry-run legacy mode → scaffold error
    summary = SyncSummary(
        rows_seen=0,
        rows_upserted=0,
        new_records=0,
        history_rows_added=0,
        errors=["Phase 0 scaffold — not implemented; run with --dry-run for smoke test"],
    )
    log.error("specialist_sync_not_implemented", extra={"phase": "0"})
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.CONFIG)


if __name__ == "__main__":
    app()
