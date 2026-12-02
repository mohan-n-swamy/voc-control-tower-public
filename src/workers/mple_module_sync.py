"""
mple_module_sync worker — M5 v1.1 per-module training detail ingest.

Pulls Mple's /users/user-training-detail/{userId} for every active FieldSpecialist
with a mple_user_id, flattens the response into per-module rows, and
UPSERTs into training.mple_module_event.

Source: GET https://api.mple.ai/users/user-training-detail/{userId}
        Header: x-api-key: ${MPLE_API_KEY}
        Sample response (verbatim from LMS vendor API documentation):
          {
            "success": true,
            "data": {
              "trainings": [
                {
                  "trainingName": "...",
                  "publishedAt": "2026-...Z",
                  "modules": [
                    {
                      "moduleName": "...",
                      "type": "roleplay" | "video" | ...,
                      "completed": false,
                      "assignedAt": "2026-...Z",
                      "completedAt": null
                    }
                  ]
                }
              ]
            }
          }

Bridge: mple_user_id (Mongo ObjectId) -> training.user_registry.employee_code
        -> specialist_360.identity.emp_id -> specialist_id (BIGINT).

Idempotency: Mple supplies no module id.  The ordered modules[] array is
captured as a 1-based curriculum position and the conflict identity is
(mple_user_id, training_name, assigned_at, position).  Historic rows without
position retain an exact-name fallback until refreshed from source.

Visibility: all per-user reconciliations share one database transaction. A
partial run rolls back every event change, then records non-zero terminal run
telemetry separately. Readers therefore keep the last successful snapshot.
A clean full-scope run also rebuilds TrainingAcademy.learner_course_snapshot (mig 166,
the followups/capability read surface) inside that same finalize transaction,
so the snapshot's synced_at equals the run's freshness watermark.

Cadence: daily 05:00 UTC via systemd timer (~734 active FieldSpecialist * 1 GET =
manageable load; hourly was rejected in stress-test for rate-limit risk).

Exit codes (per src/workers/_cli.py):
  0 = OK
  1 = UPSTREAM (Mple repeatedly 429 / 5xx; abort)
  2 = DATA (bridge query returned 0 rows; abort)
  3 = CONFIG (missing MPLE_API_KEY, 401 auth; abort)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import typer

from src.lib.mple_activity_sync import sync_activity_for_books
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import MpleModuleSyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_BASE_URL = "https://api.mple.ai"
_ENDPOINT_FMT = "/users/user-training-detail/{user_id}"
_HTTP_TIMEOUT_S = 10.0
_RATE_LIMIT_SLEEP_S = 30.0
_SERVER_ERROR_SLEEP_S = 5.0
_MAX_RATE_LIMIT_RETRIES = 1
_MAX_SERVER_ERROR_RETRIES = 1

_SCHEDULE_IST = "10:30"  # daily; corresponds to 05:00 UTC


# ---------------------------------------------------------------------------
# DB helpers (psycopg sync — mirrors mple_sync.py pattern)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_training via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


def _insert_run(
    conn,
    mode: str,
    *,
    run_scope: str,
    users_expected: int,
) -> Optional[int]:
    """INSERT a new training.sync_run row; return run_id (None on failure)."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO training.sync_run (
                    mode,
                    started_at,
                    run_scope,
                    users_expected
                )
                VALUES (%s, NOW(), %s, %s)
                RETURNING run_id
                """,
                (mode, run_scope, users_expected),
            )
            run_id: int = cur.fetchone()[0]
        conn.commit()
        return run_id
    except Exception:
        conn.rollback()
        return None


def _finalize_run(
    conn,
    run_id: Optional[int],
    *,
    users_pulled: int,
    users_succeeded: int,
    users_not_found: int,
    snapshots_upserted: int,
    errors: int,
    error_message: Optional[str],
    exit_code: int,
    refresh_snapshot: bool = False,
) -> bool:
    """Commit event changes and terminal run telemetry together.

    When refresh_snapshot is set (a clean full-scope run), the TrainingAcademy
    learner-course snapshot (mig 166) is rebuilt in the SAME transaction
    between the sync_run UPDATE and the commit: the run's own row then
    satisfies the freshness watermark, so the snapshot's synced_at equals the
    watermark the API reports. A rebuild failure rolls back events, telemetry
    and snapshot together — the watermark never advances without the snapshot.
    """
    if conn is None or run_id is None:
        return False
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE training.sync_run
                   SET ended_at           = NOW(),
                       users_pulled       = %s,
                       users_succeeded    = %s,
                       users_not_found    = %s,
                       snapshots_upserted = %s,
                       errors             = %s,
                       error_message      = %s,
                       exit_code          = %s
                 WHERE run_id = %s
                """,
                (
                    users_pulled,
                    users_succeeded,
                    users_not_found,
                    snapshots_upserted,
                    errors,
                    error_message,
                    exit_code,
                    run_id,
                ),
            )
        if refresh_snapshot:
            # Lazy import: keeps this worker's import graph free of the API
            # service layer (and fastapi) unless a qualifying run finalizes.
            from src.workers.academy_snapshot_refresh import refresh_learner_course_snapshot

            refresh_learner_course_snapshot(conn)
        conn.commit()
        return True
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return False


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Bridge: mple_user_id -> (specialist_id, employee_code)
# ---------------------------------------------------------------------------


@dataclass
class _BridgeRow:
    mple_user_id: str
    employee_code: str
    specialist_id: Optional[int]  # None for non-FieldSpecialist learners (spec 206 — no active identity row)


def _build_bridge(conn, log: logging.Logger) -> list[_BridgeRow]:
    """All ACTIVE MPLE users with a mple_user_id — the learner spine (spec 206).

    Spine = training.user_registry WHERE is_active (the MPLE platform's own
    active flag) — every department, not just FieldSpecialist. Before spec 206 this
    inner-JOINed specialist_360.identity and filtered active FieldSpecialist, silently
    dropping 282 non-FieldSpecialist learners (CRM Agent, B2C, ops, trainers) so their
    training detail was never pulled. FieldSpecialist identity is now a LEFT JOIN used
    only to carry specialist_id for FieldSpecialist enrichment; a non-FieldSpecialist learner has
    specialist_id = None and is still pulled.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT ur.mple_user_id,
                   ur.employee_code,
                   ei.specialist_id
              FROM training.user_registry ur
              LEFT JOIN specialist_360.identity ei
                ON ur.employee_code = ei.emp_id
               AND ei.status = 'active'
               AND ei.is_deleted = FALSE
             WHERE ur.mple_user_id IS NOT NULL
               AND ur.mple_user_id != ''
               AND ur.is_active = TRUE
            """
        )
        rows = cur.fetchall()
    bridge = [
        _BridgeRow(
            mple_user_id=str(r[0]),
            employee_code=str(r[1]),
            # specialist_id is None for non-FieldSpecialist learners (no active identity row).
            specialist_id=int(r[2]) if r[2] is not None else None,
        )
        for r in rows
    ]
    log.info("bridge_built", extra={"bridge_size": len(bridge)})
    return bridge


# ---------------------------------------------------------------------------
# HTTP fetch (httpx)
# ---------------------------------------------------------------------------


_HTTP_STATUS_OK = 200
_HTTP_STATUS_RATE_LIMIT = 429
_HTTP_STATUS_NOT_FOUND = 404


@dataclass
class _FetchResult:
    """Outcome of a single GET /users/user-training-detail/{user_id} call."""

    status_code: int = 0
    payload: Optional[dict] = None
    error: Optional[str] = (
        None  # one of: "auth", "not_found", "rate_limit", "server_5xx", "timeout", "decode_error", "unknown"
    )


def _build_http_client(timeout_s: float = _HTTP_TIMEOUT_S):
    """Defer httpx import so --help works without the dep installed."""
    import httpx  # type: ignore[import]

    return httpx.Client(timeout=timeout_s)


def _fetch_user_detail(
    client,
    base_url: str,
    api_key: str,
    user_id: str,
    log: logging.Logger,
) -> _FetchResult:
    """Single GET with the retry policy documented in the spec §6 error matrix.

    Returns _FetchResult. Worker classifies further upstream.
    """
    import httpx  # type: ignore[import]

    url = base_url.rstrip("/") + _ENDPOINT_FMT.format(user_id=user_id)
    # x-api-key ONLY. /users/user-training-detail/{userId} is a DOCUMENTED
    # server-to-server endpoint (mple.ai Tech Integration Guide v1.0 §4) and its
    # auth is the api-key alone — measured 200 with key-only on 2026-07-29.
    # Do not add an Authorization header here: see src/lib/mple_auth.py for why
    # the undocumented SPA routes behave differently.
    headers = {"x-api-key": api_key, "Accept": "application/json"}

    # Retry policy: at most ONE retry for 429 (after 30s) and ONE retry for 5xx (after 5s).
    rate_limit_retries = 0
    server_error_retries = 0

    while True:
        try:
            resp = client.get(url, headers=headers)
        except httpx.TimeoutException:
            log.warning("mple_timeout", extra={"mple_user_id": user_id})
            return _FetchResult(error="timeout")
        except httpx.HTTPError as exc:
            log.warning("mple_http_error", extra={"mple_user_id": user_id, "reason": str(exc)[:160]})
            return _FetchResult(error="unknown")

        status = resp.status_code

        if status == _HTTP_STATUS_OK:
            try:
                payload = resp.json()
            except (json.JSONDecodeError, ValueError):
                log.warning(
                    "mple_decode_error",
                    extra={"mple_user_id": user_id, "body_prefix": resp.text[:120] if resp.text else ""},
                )
                return _FetchResult(status_code=status, error="decode_error")
            return _FetchResult(status_code=status, payload=payload)

        if status in (401, 403):
            log.error("mple_auth_failed", extra={"mple_user_id": user_id, "status": status})
            return _FetchResult(status_code=status, error="auth")

        if status == _HTTP_STATUS_NOT_FOUND:
            log.warning("mple_user_not_found", extra={"mple_user_id": user_id})
            return _FetchResult(status_code=status, error="not_found")

        if status == _HTTP_STATUS_RATE_LIMIT:
            if rate_limit_retries < _MAX_RATE_LIMIT_RETRIES:
                rate_limit_retries += 1
                log.warning(
                    "mple_rate_limited_retry",
                    extra={"mple_user_id": user_id, "sleep_s": _RATE_LIMIT_SLEEP_S, "retry": rate_limit_retries},
                )
                time.sleep(_RATE_LIMIT_SLEEP_S)
                continue
            log.error("mple_rate_limited_exhausted", extra={"mple_user_id": user_id})
            return _FetchResult(status_code=status, error="rate_limit")

        if 500 <= status < 600:
            if server_error_retries < _MAX_SERVER_ERROR_RETRIES:
                server_error_retries += 1
                log.warning(
                    "mple_server_error_retry",
                    extra={"mple_user_id": user_id, "status": status, "retry": server_error_retries},
                )
                time.sleep(_SERVER_ERROR_SLEEP_S)
                continue
            log.warning("mple_server_error_exhausted", extra={"mple_user_id": user_id, "status": status})
            return _FetchResult(status_code=status, error="server_5xx")

        log.warning("mple_unexpected_status", extra={"mple_user_id": user_id, "status": status})
        return _FetchResult(status_code=status, error="unknown")


# ---------------------------------------------------------------------------
# Payload flatten + row mapping
# ---------------------------------------------------------------------------


def _parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    """Parse ISO-8601 (with or without trailing Z) -> UTC-aware datetime."""
    if not value or not isinstance(value, str):
        return None
    v = value.strip()
    if not v:
        return None
    # Replace trailing Z with +00:00 for fromisoformat
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        # Fallback for older formats
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(value.strip().rstrip("Z"), fmt)
                dt = dt.replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _make_source_pull_id(
    mple_user_id: str,
    training_name: str,
    module_position: int,
    assigned_at_iso: str,
) -> str:
    """Stable hash of the positional UPSERT identity."""
    raw = f"{mple_user_id}|{training_name}|position:{module_position}|{assigned_at_iso}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class _ModuleRow:
    """One ready-to-upsert row in training.mple_module_event."""

    specialist_id: Optional[int]
    mple_user_id: str
    employee_code: Optional[str]
    training_name: str
    training_published_at: Optional[datetime]
    module_position: int
    module_name: str
    module_type: str
    completed: bool
    assigned_at: datetime
    completed_at: Optional[datetime]
    raw_payload: str
    source_pull_id: str


def _flatten_payload(
    bridge_row: _BridgeRow,
    payload: dict,
    log: logging.Logger,
) -> tuple[list[_ModuleRow], list[str]]:
    """Walk payload.data.trainings[].modules[] -> list[_ModuleRow].

    Returns (rows, warnings). Warnings are strings logged at INFO/WARN level
    higher up; not exceptions.
    """
    rows: list[_ModuleRow] = []
    warnings: list[str] = []

    data = (payload or {}).get("data") or {}
    trainings = data.get("trainings") or []
    if not isinstance(trainings, list):
        warnings.append("trainings_not_list")
        return rows, warnings

    for training in trainings:
        if not isinstance(training, dict):
            warnings.append("training_not_dict")
            continue
        training_name = (training.get("trainingName") or "").strip()
        if not training_name:
            warnings.append("training_missing_name")
            continue
        training_pub_at = _parse_iso_dt(training.get("publishedAt"))
        modules = training.get("modules") or []
        if not isinstance(modules, list):
            warnings.append("modules_not_list")
            continue

        for module_position, module in enumerate(modules, start=1):
            if not isinstance(module, dict):
                warnings.append("module_not_dict")
                continue
            module_name = (module.get("moduleName") or "").strip()
            module_type = (module.get("type") or "").strip()
            if not module_type:
                warnings.append("module_missing_type")
                continue
            if not module_name:
                # Position is the identity; an untitled source item is valid
                # and must not silently disappear from ladder totals.
                warnings.append("module_missing_name_position_preserved")
            assigned_at = _parse_iso_dt(module.get("assignedAt"))
            if assigned_at is None:
                # assigned_at is part of the UNIQUE conflict key — cannot be NULL.
                # Skip module rather than fabricate a timestamp.
                warnings.append("module_missing_assigned_at")
                continue
            completed_at = _parse_iso_dt(module.get("completedAt"))
            completed_val = bool(module.get("completed", False))

            # Time-inversion logging (not fatal).
            if completed_at is not None and completed_at < assigned_at:
                log.warning(
                    "module_time_inversion",
                    extra={
                        "mple_user_id": bridge_row.mple_user_id,
                        "training_name": training_name,
                        "module_name": module_name,
                    },
                )

            assigned_at_iso = assigned_at.isoformat()
            source_pull_id = _make_source_pull_id(
                bridge_row.mple_user_id,
                training_name,
                module_position,
                assigned_at_iso,
            )

            rows.append(
                _ModuleRow(
                    specialist_id=bridge_row.specialist_id,
                    mple_user_id=bridge_row.mple_user_id,
                    employee_code=bridge_row.employee_code,
                    training_name=training_name,
                    training_published_at=training_pub_at,
                    module_position=module_position,
                    module_name=module_name,
                    module_type=module_type,
                    completed=completed_val,
                    assigned_at=assigned_at,
                    completed_at=completed_at,
                    raw_payload=json.dumps(module, default=str, ensure_ascii=False),
                    source_pull_id=source_pull_id,
                )
            )

    return rows, warnings


# ---------------------------------------------------------------------------
# UPSERT
# ---------------------------------------------------------------------------


_UPSERT_SQL = """
INSERT INTO training.mple_module_event (
    specialist_id,
    mple_user_id,
    employee_code,
    training_name,
    training_published_at,
    module_position,
    module_name,
    module_type,
    completed,
    assigned_at,
    completed_at,
    raw_payload,
    sync_run_id,
    source_pull_id,
    ingested_at,
    refreshed_at
) VALUES (
    %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s,
    %s::jsonb,
    %s, %s, NOW(), NOW()
)
ON CONFLICT ON CONSTRAINT uq_mple_module_event_curriculum_identity DO UPDATE SET
    specialist_id             = EXCLUDED.specialist_id,
    employee_code         = EXCLUDED.employee_code,
    training_published_at = EXCLUDED.training_published_at,
    module_name           = EXCLUDED.module_name,
    module_type           = EXCLUDED.module_type,
    completed             = EXCLUDED.completed,
    completed_at          = EXCLUDED.completed_at,
    raw_payload           = EXCLUDED.raw_payload,
    sync_run_id           = EXCLUDED.sync_run_id,
    is_current_curriculum = TRUE,
    source_pull_id         = EXCLUDED.source_pull_id,
    refreshed_at          = NOW()
"""


def _upsert_rows_for_user(
    conn,
    run_id: Optional[int],
    mple_user_id: str,
    rows: list[_ModuleRow],
) -> int:
    """Stage one user's reconciliation in the full-sweep transaction.

    A valid empty source array clears the current marker but retains historical
    rows.  Legacy name-keyed rows are upgraded in place where exact name and
    wave match, avoiding duplicate history on first positional refresh.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE training.mple_module_event
               SET is_current_curriculum = FALSE
             WHERE mple_user_id = %s
               AND is_current_curriculum = TRUE
            """,
            (mple_user_id,),
        )
        for r in rows:
            cur.execute(
                """
                UPDATE training.mple_module_event legacy
                   SET module_position = %s
                 WHERE legacy.mple_user_id = %s
                   AND legacy.training_name = %s
                   AND legacy.assigned_at = %s
                   AND legacy.module_name = %s
                   AND legacy.module_position IS NULL
                   AND NOT EXISTS (
                       SELECT 1
                         FROM training.mple_module_event positional
                        WHERE positional.mple_user_id = %s
                          AND positional.training_name = %s
                          AND positional.assigned_at = %s
                          AND positional.module_identity = %s
                   )
                """,
                (
                    r.module_position,
                    r.mple_user_id,
                    r.training_name,
                    r.assigned_at,
                    r.module_name,
                    r.mple_user_id,
                    r.training_name,
                    r.assigned_at,
                    f"position:{r.module_position}",
                ),
            )
            cur.execute(
                _UPSERT_SQL,
                (
                    r.specialist_id,
                    r.mple_user_id,
                    r.employee_code,
                    r.training_name,
                    r.training_published_at,
                    r.module_position,
                    r.module_name,
                    r.module_type,
                    r.completed,
                    r.assigned_at,
                    r.completed_at,
                    r.raw_payload,
                    run_id,
                    r.source_pull_id,
                ),
            )
    return len(rows)


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


@dataclass
class _RunCounters:
    users_total: int = 0
    users_processed: int = 0
    users_succeeded: int = 0
    users_no_trainings: int = 0
    users_not_found: int = 0
    users_failed: int = 0
    upstream_failures: int = 0
    data_failures: int = 0
    rows_upserted: int = 0
    bridge_size: int = 0
    warnings: list[str] = field(default_factory=list)


def _run(
    mode: str,
    dry_run: bool,
    max_users: Optional[int],
    log: logging.Logger,
) -> MpleModuleSyncSummary:
    """Core loop — bridge -> per-user fetch -> per-user upsert.

    Mode 'daily' walks the full active universe.
    Mode 'sample' walks --max-users only.
    """
    counters = _RunCounters()

    # --- Config ---
    api_key = os.environ.get("MPLE_API_KEY", "").strip()
    base_url = os.environ.get("MPLE_API_BASE_URL", _DEFAULT_BASE_URL).strip() or _DEFAULT_BASE_URL

    if not api_key:
        log.error("mple_api_key_missing")
        summary = MpleModuleSyncSummary(
            mode=mode,
            status="error",
            error="MPLE_API_KEY not set",
        )
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    # --- DB connection + bridge ---
    conn = None
    run_id: Optional[int] = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
        summary = MpleModuleSyncSummary(mode=mode, status="error", error=f"DB connect: {exc}")
        summary.exit_code = int(ExitCode.UPSTREAM)
        return summary

    try:
        bridge = _build_bridge(conn, log)
    except Exception as exc:
        log.error("bridge_build_failed", extra={"reason": str(exc)[:200]})
        _close(conn)
        summary = MpleModuleSyncSummary(mode=mode, status="error", error=f"Bridge: {exc}")
        summary.exit_code = int(ExitCode.DATA)
        return summary

    counters.bridge_size = len(bridge)
    if not bridge:
        log.error("bridge_empty")
        _close(conn)
        summary = MpleModuleSyncSummary(
            mode=mode,
            status="error",
            error="Bridge query returned 0 rows",
            bridge_size=0,
        )
        summary.exit_code = int(ExitCode.DATA)
        return summary

    if max_users is not None and max_users > 0:
        bridge = bridge[:max_users]
        log.info("bridge_truncated_for_sample", extra={"max_users": max_users, "kept": len(bridge)})

    counters.users_total = len(bridge)

    # --- Sync_run ledger row ---
    run_scope = "full" if mode == "daily" and max_users is None else "sample"
    if not dry_run:
        run_id = _insert_run(
            conn,
            mode="module_detail",
            run_scope=run_scope,
            users_expected=counters.users_total,
        )
        log.info("run_started", extra={"run_id": run_id, "mode": mode, "users_total": counters.users_total})
        if run_id is None:
            log.error("run_ledger_insert_failed")
            _close(conn)
            summary = MpleModuleSyncSummary(
                mode=mode,
                status="error",
                error="training.sync_run ledger insert failed",
                bridge_size=counters.bridge_size,
                users_total=counters.users_total,
            )
            summary.exit_code = int(ExitCode.UPSTREAM)
            return summary

    # --- HTTP client (one per process) ---
    try:
        client = _build_http_client()
    except Exception as exc:
        log.error("httpx_init_failed", extra={"reason": str(exc)[:200]})
        _finalize_run(
            conn,
            run_id,
            users_pulled=0,
            users_succeeded=0,
            users_not_found=0,
            snapshots_upserted=0,
            errors=1,
            error_message=f"httpx init: {exc}",
            exit_code=int(ExitCode.CONFIG),
        )
        _close(conn)
        summary = MpleModuleSyncSummary(
            mode=mode, status="error", error=f"httpx init: {exc}", bridge_size=counters.bridge_size
        )
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    abort_reason: Optional[str] = None

    # --- Build bookId inventory (unique training_name per active learner) ---
    # Will be populated as we fetch module-detail; then passed to activity sync.
    book_ids_set: set[str] = set()

    try:
        for bridge_row in bridge:
            counters.users_processed += 1

            result = _fetch_user_detail(client, base_url, api_key, bridge_row.mple_user_id, log)

            if result.error == "auth":
                abort_reason = "auth"
                log.error("auth_abort_global", extra={"mple_user_id": bridge_row.mple_user_id})
                break
            if result.error == "rate_limit":
                abort_reason = "rate_limit"
                log.error("rate_limit_abort_global", extra={"mple_user_id": bridge_row.mple_user_id})
                break
            if result.error == "not_found":
                counters.users_not_found += 1
                continue
            if result.error in ("timeout", "server_5xx", "decode_error", "unknown"):
                counters.users_failed += 1
                counters.upstream_failures += 1
                continue

            payload = result.payload or {}
            if not payload.get("success", False):
                # Mple's success=false on a 200 — treat as soft fail.
                counters.users_failed += 1
                counters.data_failures += 1
                log.warning(
                    "mple_success_false",
                    extra={"mple_user_id": bridge_row.mple_user_id, "body_keys": list(payload.keys())},
                )
                continue

            data = payload.get("data")
            trainings = data.get("trainings") if isinstance(data, dict) else None
            if not isinstance(trainings, list):
                counters.users_failed += 1
                counters.data_failures += 1
                log.warning(
                    "mple_trainings_shape_invalid",
                    extra={"mple_user_id": bridge_row.mple_user_id},
                )
                continue

            rows, warnings = _flatten_payload(bridge_row, payload, log)
            if warnings:
                counters.warnings.extend(warnings)

            # Collect unique training_name (bookId candidates).
            for training in (payload.get("data") or {}).get("trainings") or []:
                training_name = (training.get("trainingName") or "").strip()
                if training_name:
                    book_ids_set.add(training_name)

            counters.users_succeeded += 1
            if not rows:
                counters.users_no_trainings += 1

            if dry_run:
                counters.rows_upserted += len(rows)
                continue

            try:
                inserted = _upsert_rows_for_user(
                    conn,
                    run_id,
                    bridge_row.mple_user_id,
                    rows,
                )
                counters.rows_upserted += inserted
            except Exception as exc:
                conn.rollback()
                counters.users_succeeded -= 1
                counters.users_failed += 1
                counters.data_failures += 1
                log.warning(
                    "upsert_failed_for_user",
                    extra={"mple_user_id": bridge_row.mple_user_id, "reason": str(exc)[:200]},
                )
    finally:
        try:
            client.close()
        except Exception:
            pass

        # --- Activity sync (time_spent_seconds + max_attempts) ---
        # Runs AFTER module-detail pull, in same transaction.
        # Errors do NOT abort the run; they accumulate in sync_run.errors.
        if book_ids_set and not dry_run and conn is not None and run_id is not None:
            try:
                activity_books_total, activity_books_succeeded, activity_errors = sync_activity_for_books(
                    conn,
                    sorted(list(book_ids_set)),
                    api_key,
                    base_url,
                    log,
                )
                # NOT added to counters.users_failed. The comment above has
                # always said activity errors must not abort the run, but
                # folding them into users_failed did exactly that: users_failed
                # drives exit_code=2, and academy_snapshot_refresh refuses to
                # rebuild from a non-clean run. So every activity failure
                # silently froze the whole TrainingAcademy snapshot.
                #
                # That is not hypothetical — /users/get-all-activity is an
                # UNDOCUMENTED SPA-internal route (absent from the mple.ai Tech
                # Integration Guide v1.0) which answers 401 to the api-key and
                # 500 to a bearer token. It cannot currently succeed, so the
                # snapshot could never refresh: frozen at the 26 Jul watermark
                # for three days while the module pull itself was fine (657/657
                # users succeeded). Enrichment must never gate the core sync.
                log.warning(
                    "activity_sync_completed",
                    extra={
                        "books_total": activity_books_total,
                        "books_succeeded": activity_books_succeeded,
                        "errors": activity_errors,
                        "note": (
                            "activity enrichment is best-effort and does not "
                            "affect exit_code; time_spent_seconds/max_attempts "
                            "may be stale"
                        ),
                    },
                )
            except Exception as exc:
                # Same rule as above: enrichment failure is logged, never
                # counted as a user failure, never allowed to set exit_code.
                log.warning(
                    "activity_sync_outer_exception",
                    extra={"reason": str(exc)[:200]},
                )

    # --- Status + finalize ---
    if abort_reason == "auth":
        status = "error"
        exit_code = int(ExitCode.CONFIG)
        error_msg = "Mple auth failed (401/403)"
    elif abort_reason == "rate_limit":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "Mple rate-limit exhausted after retry"
    elif dry_run and counters.users_failed == 0 and counters.users_not_found == 0:
        status = "dry_run"
        exit_code = int(ExitCode.OK)
        error_msg = None
    elif counters.users_failed == 0 and counters.users_not_found == 0:
        status = "ok"
        exit_code = int(ExitCode.OK)
        error_msg = None
    else:
        # A partial sweep must fail the timer/watchdog visibly.  Transport and
        # upstream response failures use UPSTREAM; source-shape, bridge 404,
        # and database reconciliation failures use DATA.
        status = "partial"
        exit_code = int(ExitCode.UPSTREAM if counters.upstream_failures else ExitCode.DATA)
        error_msg = (
            f"{counters.users_failed} users failed and "
            f"{counters.users_not_found} not found of {counters.users_total}"
        )

    rows_staged = counters.rows_upserted
    rows_committed = rows_staged if status == "ok" else 0

    if status not in ("ok", "dry_run"):
        # Per-user reconciliations share one transaction.  A partial sweep must
        # leave the last successful source snapshot untouched.
        conn.rollback()

    if dry_run:
        conn.rollback()
        finalized = True
    else:
        finalized = _finalize_run(
            conn,
            run_id,
            users_pulled=counters.users_processed,
            users_succeeded=counters.users_succeeded,
            users_not_found=counters.users_not_found,
            snapshots_upserted=rows_committed,
            errors=counters.users_failed + counters.users_not_found,
            error_message=error_msg,
            exit_code=exit_code,
            refresh_snapshot=(status == "ok" and run_scope == "full"),
        )
    if not finalized:
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "training.sync_run finalization failed; event changes rolled back"
    _close(conn)

    log.info(
        "mple_module_sync_completed",
        extra={
            "status": status,
            "users_total": counters.users_total,
            "users_processed": counters.users_processed,
            "users_succeeded": counters.users_succeeded,
            "users_no_trainings": counters.users_no_trainings,
            "users_not_found": counters.users_not_found,
            "users_failed": counters.users_failed,
            "rows_upserted": rows_committed,
            "rows_staged": rows_staged,
            "bridge_size": counters.bridge_size,
            "exit_code": exit_code,
        },
    )

    summary = MpleModuleSyncSummary(
        mode=mode,
        status=status,
        run_id=run_id,
        users_total=counters.users_total,
        users_processed=counters.users_processed,
        users_succeeded=counters.users_succeeded,
        users_no_trainings=counters.users_no_trainings,
        users_not_found=counters.users_not_found,
        users_failed=counters.users_failed,
        rows_upserted=(rows_staged if dry_run else rows_committed),
        rows_staged=rows_staged,
        bridge_size=counters.bridge_size,
        error=error_msg,
    )
    summary.exit_code = exit_code  # used by CLI; pydantic-allowed via extra
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="mple-module-sync",
    help=(
        "M5 v1.1 — daily ingest of per-module training detail from Mple "
        "/users/user-training-detail/{userId} into training.mple_module_event."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "daily",
        "--mode",
        help="daily | sample (sample requires --max-users)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch + flatten + count but do NOT write rows. Exits 0.",
    ),
    max_users: Optional[int] = typer.Option(
        None,
        "--max-users",
        help="Limit bridge size to first N users (sample mode).",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Daily worker: fetch Mple per-module training detail per active FieldSpecialist."""
    log = setup_worker_logging("mple-module-sync")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"daily", "sample"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = MpleModuleSyncSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    if mode == "sample" and (max_users is None or max_users <= 0):
        log.error("config_error", extra={"reason": "--mode sample requires --max-users > 0"})
        summary = MpleModuleSyncSummary(
            mode=mode,
            status="error",
            error="--mode sample requires --max-users > 0",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    log.info("mple_module_sync_start", extra={"mode": mode, "dry_run": dry_run, "max_users": max_users})

    summary = _run(mode=mode, dry_run=dry_run, max_users=max_users, log=log)
    exit_code = getattr(summary, "exit_code", int(ExitCode.OK))

    if summary.status == "error":
        log.error("mple_module_sync_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=exit_code)

    emit_summary(summary)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
