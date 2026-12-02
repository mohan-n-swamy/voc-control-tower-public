"""
mple_user_registry_sync worker — M5 bridge populator.

Pulls Mple's POST /users/organization-users (paginated ~8 pages × 100 users
= 763 total per training-spec.md:46) and UPSERTs into
training.user_registry. This is the PREREQUISITE for the M5 v1.1 worker
(`mple_module_sync`) — without rows in user_registry, the bridge JOIN
returns 0 and module-sync no-ops.

Source: POST https://api.mple.ai/users/organization-users
        Header: x-api-key: ${MPLE_API_KEY}
        Body: {"page": N, "limit": 100}

Response shape (verbatim per LMS vendor API documentation + spec §2):
  {
    "success": true,
    "data": {
      "users": [
        {
          "id":            "67a3...",        // Mongo ObjectId — the M5 v1.1 join key
          "name":          "Rajesh Kumar",
          "email":         "...",
          "phoneNumber":   "...",
          "employeeCode":  "EH12345",         // 1:1 to specialist_360.identity.emp_id
          "role":          "user",            // user | manager | admin
          "designation":   "ServiceHub - FieldSpecialist",
          "headQtr":       "Bangalore",
          "zone":          "Southern",
          "region":        "",
          "dept":          "ServiceHub",             // NOT "department" (live API field)
          "reportingToEmail": "manager@example.com",  // manager's email; absent/empty → NULL (PRD DG1: never guessed)
          "reportingToName":  "Manager Name"          // manager's name (informational only)
        }
      ]
    }
  }

UPSERT contract: ON CONFLICT (employee_code) DO UPDATE.
History contract: per changed-tracked-field, INSERT one row into
training.user_registry_history (SCD2 append-only).

Cadence: daily 23:30 UTC via systemd timer. M5 v1.1 module-sync runs at
05:00 UTC — 5h gap ensures registry is fresh before module-sync's bridge
JOIN.

Exit codes (per src/workers/_cli.py):
  0 = OK
  1 = UPSTREAM (Mple repeatedly 429 / 5xx / unreachable; abort)
  2 = DATA (Mple top-level success=false repeatedly; abort)
  3 = CONFIG (missing MPLE_API_KEY, 401 auth; abort)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import MpleUserRegistrySyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_BASE_URL = "https://api.mple.ai"
_ENDPOINT = "/users/organization-users"
_HTTP_TIMEOUT_S = 15.0
_RATE_LIMIT_SLEEP_S = 30.0
_SERVER_ERROR_SLEEP_S = 5.0
_MAX_RATE_LIMIT_RETRIES = 1
_MAX_SERVER_ERROR_RETRIES = 1

_DEFAULT_PAGE_LIMIT = 100
_DEFAULT_MAX_PAGES = 50  # safety cap — 5000 users (well above 763 reality)

# Tracked fields for SCD2 user_registry_history append (mig 060 CHECK)
_TRACKED_FIELDS = (
    "role",
    "designation",
    "department",  # DB/dataclass column name (NOT the Mple API key "dept") — must match _diff_tracked_fields.new_map
    "zone",
    "head_qtr",
    "region",
    "phone_number",
    "email",
    "name",
    "mple_user_id",
    "reporting_manager_id",
)


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_training via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_training", autocommit=False)


def _insert_run(conn, mode: str) -> Optional[int]:
    """INSERT a new training.sync_run row; return run_id (None on failure).

    Uses mode='full' for the worker (mig 060 CHECK constraint allows
    'full','incremental','csv','progress_only','module_detail').
    Registry sync is effectively a full re-scan every day (Mple has no
    since-watermark).
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO training.sync_run (mode, started_at)
                VALUES (%s, NOW())
                RETURNING run_id
                """,
                (mode,),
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
    registry_upserted: int,
    errors: int,
    error_message: Optional[str],
    exit_code: int,
) -> None:
    """UPDATE training.sync_run terminal state. Best-effort; never raises."""
    if conn is None or run_id is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE training.sync_run
                   SET ended_at          = NOW(),
                       users_pulled      = %s,
                       registry_upserted = %s,
                       errors            = %s,
                       error_message     = %s,
                       exit_code         = %s
                 WHERE run_id = %s
                """,
                (users_pulled, registry_upserted, errors, error_message, exit_code, run_id),
            )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Mple user row shape
# ---------------------------------------------------------------------------


@dataclass
class _MpleUser:
    """Normalized representation of one user from Mple's /organization-users response.

    Fields map 1:1 to training.user_registry columns (mig 060 lines 50-70).

    NOTE: reporting_manager_id stores the manager's EMAIL string (from Mple's
    reportingToEmail field), NOT a manager ObjectId — since Mple has no stable manager ID.
    This is the natural join key for downstream identity resolution.
    """

    employee_code: str
    mple_user_id: str
    name: Optional[str]
    email: Optional[str]
    phone_number: Optional[str]
    role: Optional[str]
    designation: Optional[str]
    head_qtr: Optional[str]
    zone: Optional[str]
    region: Optional[str]
    department: Optional[str]
    reporting_manager_id: Optional[str]  # Stores manager's email (reportingToEmail from Mple API)
    is_active: bool  # MPLE isActive; /organization-users is active-only so True for every parsed row (spec 206)


def _normalize_user(raw: dict) -> Optional[_MpleUser]:
    """Coerce one entry from Mple's data.users into a _MpleUser.

    Returns None when the user is skip-worthy:
      - missing employeeCode (PK violation otherwise)
      - missing id (NOT NULL UNIQUE violation otherwise)
    Empty-string is also treated as missing per the schema CHECK.
    """
    if not isinstance(raw, dict):
        return None

    def _opt(key: str) -> Optional[str]:
        v = raw.get(key)
        if v is None:
            return None
        if isinstance(v, str):
            v = v.strip()
            return v if v else None
        return str(v)

    employee_code = _opt("employeeCode")
    mple_user_id = _opt("id")
    if not employee_code or not mple_user_id:
        return None

    role = _opt("role")
    # Schema CHECK: role IN ('user','manager','admin') OR NULL.
    # Coerce out-of-set values to NULL rather than failing the row.
    if role is not None and role not in ("user", "manager", "admin"):
        role = None

    own_email = _opt("email")

    # TRUST BOUNDARY (sec-review 2026-07-18): reporting_manager_id stores the
    # manager's EMAIL from Mple's reportingToEmail, and it is used as a RECURSIVE
    # JOIN KEY in /my-team. External data → validate + normalize before persist:
    #  - must be a well-formed email (else NULL — never a join key we can't trust)
    #  - store LOWERCASE (the CTE joins case-insensitively; normalize at source)
    #  - reject self-reference (own email == manager email → 1-cycle) → NULL
    # floor: shape check only (no MX lookup — YAGNI); resolve-to-employee_code
    # deferred (email is the only stable Mple key today; CTE cycle-guard covers safety).
    mgr_email = _normalize_manager_email(_opt("reportingToEmail"), own_email)

    return _MpleUser(
        employee_code=employee_code,
        mple_user_id=mple_user_id,
        name=_opt("name"),
        email=own_email,
        phone_number=_opt("phoneNumber"),
        role=role,
        designation=_opt("designation"),
        head_qtr=_opt("headQtr"),
        zone=_opt("zone"),
        region=_opt("region"),
        department=_opt("dept"),  # Live API field is "dept", not "department"
        reporting_manager_id=mgr_email,  # validated+lowercased manager email (NOT reportingManagerId)
        # /organization-users returns active users only (probed 2026-07-30). Default
        # True when absent; honour an explicit false if the roster ever returns it.
        is_active=bool(raw.get("isActive", True)),
    )


# Minimal RFC-5322-ish shape check — good enough to reject garbage before it
# becomes a recursive-CTE join key. Not a full validator (YAGNI).
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _normalize_manager_email(mgr: Optional[str], own_email: Optional[str]) -> Optional[str]:
    """Validate + lowercase a manager email; drop garbage + self-references.

    Returns None (→ null manager, PRD DG1 "never guessed") when the value is
    missing, malformed, or equals the row's own email (1-cycle self-report).
    """
    if not mgr:
        return None
    mgr = mgr.strip().lower()
    if not _EMAIL_RE.match(mgr):
        return None
    if own_email and mgr == own_email.strip().lower():
        return None  # self-reference — a person cannot report to themselves
    return mgr


def _normalize_department(raw: Optional[str]) -> Optional[str]:
    """Whitespace-collapse + trim. Source case is KEPT.

    mig 174 used INITCAP here, which mangled every acronym (CCS -> "Ccs").
    Since mig 198 the canonical spelling comes from
    training.canonical_department(); this is only the offline fallback and
    must agree with that function's fallback branch.
    """
    if not raw:
        return None
    return re.sub(r"\s+", " ", raw.strip()) or None


def _resolve_department_canonical(cur, raw: Optional[str]) -> Optional[str]:
    """Canonical department via training.canonical_department() (mig 198).

    One SQL function is the single source for alias lookup + fallback, so the
    worker, the attribution view and the policy arrays cannot drift apart.
    """
    if not raw:
        return None
    cur.execute("SELECT training.canonical_department(%s)", (raw,))
    row = cur.fetchone()
    if row and row[0]:
        return row[0]
    return _normalize_department(raw)


# ---------------------------------------------------------------------------
# HTTP fetch
# ---------------------------------------------------------------------------


_HTTP_STATUS_OK = 200
_HTTP_STATUS_UNAUTHORIZED = 401
_HTTP_STATUS_FORBIDDEN = 403
_HTTP_STATUS_RATE_LIMIT = 429


@dataclass
class _FetchResult:
    """Outcome of a single POST /users/organization-users call."""

    status_code: int = 0
    payload: Optional[dict] = None
    error: Optional[str] = None  # 'auth' | 'rate_limit' | 'server_5xx' | 'timeout' | 'decode_error' | 'unknown'


def _build_http_client(timeout_s: float = _HTTP_TIMEOUT_S):
    """Defer httpx import so --help works without the dep installed."""
    import httpx  # type: ignore[import]

    return httpx.Client(timeout=timeout_s)


def _fetch_page(
    client,
    base_url: str,
    api_key: str,
    page: int,
    limit: int,
    log: logging.Logger,
) -> _FetchResult:
    """Single POST with retry policy per spec §2."""
    import httpx  # type: ignore[import]

    url = base_url.rstrip("/") + _ENDPOINT
    # x-api-key ONLY — POST /users/organization-users is documented
    # server-to-server (Tech Integration Guide v1.0 §3) and takes the api-key
    # alone. Verified 200 key-only on 2026-07-29.
    headers = {
        "x-api-key": api_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    body = {"page": page, "limit": limit}

    rate_limit_retries = 0
    server_error_retries = 0

    while True:
        try:
            resp = client.post(url, headers=headers, json=body)
        except httpx.TimeoutException:
            log.warning("mple_timeout", extra={"page": page})
            return _FetchResult(error="timeout")
        except httpx.HTTPError as exc:
            log.warning("mple_http_error", extra={"page": page, "reason": str(exc)[:160]})
            return _FetchResult(error="unknown")

        status = resp.status_code

        if (
            status == _HTTP_STATUS_OK or status == 201
        ):  # Mple returns 201 for /organization-users (verified live 2026-05-15)
            try:
                payload = resp.json()
            except (json.JSONDecodeError, ValueError):
                log.warning(
                    "mple_decode_error",
                    extra={"page": page, "body_prefix": resp.text[:120] if resp.text else ""},
                )
                return _FetchResult(status_code=status, error="decode_error")
            return _FetchResult(status_code=status, payload=payload)

        if status in (_HTTP_STATUS_UNAUTHORIZED, _HTTP_STATUS_FORBIDDEN):
            log.error("mple_auth_failed", extra={"page": page, "status": status})
            return _FetchResult(status_code=status, error="auth")

        if status == _HTTP_STATUS_RATE_LIMIT:
            if rate_limit_retries < _MAX_RATE_LIMIT_RETRIES:
                rate_limit_retries += 1
                log.warning(
                    "mple_rate_limited_retry",
                    extra={"page": page, "sleep_s": _RATE_LIMIT_SLEEP_S, "retry": rate_limit_retries},
                )
                time.sleep(_RATE_LIMIT_SLEEP_S)
                continue
            log.error("mple_rate_limited_exhausted", extra={"page": page})
            return _FetchResult(status_code=status, error="rate_limit")

        if 500 <= status < 600:
            if server_error_retries < _MAX_SERVER_ERROR_RETRIES:
                server_error_retries += 1
                log.warning(
                    "mple_server_error_retry",
                    extra={"page": page, "status": status, "retry": server_error_retries},
                )
                time.sleep(_SERVER_ERROR_SLEEP_S)
                continue
            log.warning("mple_server_error_exhausted", extra={"page": page, "status": status})
            return _FetchResult(status_code=status, error="server_5xx")

        log.warning("mple_unexpected_status", extra={"page": page, "status": status})
        return _FetchResult(status_code=status, error="unknown")


def _extract_users(payload: Optional[dict]) -> list[dict]:
    """Pull data.users[] safely from a Mple response."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    users = data.get("users")
    return users if isinstance(users, list) else []


# ---------------------------------------------------------------------------
# UPSERT + history
# ---------------------------------------------------------------------------


# Dynamic SQL to handle the migration-order race: reporting_manager_id added by migration 152.
# If the column doesn't exist yet (between mig 151 and 152), fall back to the old query.
# This is set at module load time once.
def _get_select_prior_sql(conn) -> str:
    """Check if reporting_manager_id column exists; use it only if present."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1 FROM information_schema.columns
                 WHERE table_schema = 'training'
                   AND table_name = 'user_registry'
                   AND column_name = 'reporting_manager_id'
                 LIMIT 1
                """
            )
            has_reporting_manager = cur.fetchone() is not None
    except Exception:
        # On query failure, assume the column doesn't exist (older schema)
        has_reporting_manager = False

    if has_reporting_manager:
        return """
        SELECT mple_user_id, name, email, phone_number, role, designation,
               head_qtr, zone, region, department, reporting_manager_id
          FROM training.user_registry
         WHERE employee_code = %s
        """
    else:
        # Fallback: column not yet added; NULL for reporting_manager_id in the tuple
        return """
        SELECT mple_user_id, name, email, phone_number, role, designation,
               head_qtr, zone, region, department, NULL::text as reporting_manager_id
          FROM training.user_registry
         WHERE employee_code = %s
        """


_SELECT_PRIOR_SQL = None  # Initialized at first use

_DETECT_USER_ID_COLLISION_SQL = """
SELECT employee_code
  FROM training.user_registry
 WHERE mple_user_id = %s
   AND employee_code != %s
"""

# Employee-code migration (2026-08-05): MPLE occasionally changes a user's
# employeeCode while keeping the stable mple_user_id (490→0490, 627→0627,
# 1490→1355). Before this, the collision guard skipped such rows every run and
# the full-sync sweep then deactivated them — the user silently vanished from
# the TrainingAcademy learner spine. mple_user_id is the stable identity, so a
# same-id/different-code pull is a code CHANGE, not a conflict — unless the
# incoming code is already owned by a different person (true conflict, still
# skipped + logged for human review).
#
# Tables keyed by employee_code that must be re-keyed atomically with the
# registry row (FK'd: training.snapshot, TrainingAcademy.learner_photo; join-keyed:
# the rest). Order matters: sentinel the old row's mple_user_id (unique
# index), insert the copy under the new code, move children onto it, drop the
# old row.
_CODE_MIGRATION_CHILD_TABLES = (
    "training.snapshot",
    "TrainingAcademy.learner_photo",
    "training.mple_module_event",
    "TrainingAcademy.learner_course_snapshot",
    "TrainingAcademy.learner_exclusion_list",
    "training.user_registry_history",
)


def _try_migrate_employee_code(cur, old_code: str, new_code: str, mple_user_id: str, log: logging.Logger) -> bool:
    """Re-key a registry row (and all child rows) from old_code to new_code.

    Returns True on success; False when the target code is already owned by a
    different person or any step fails (savepoint-rollback keeps the page TX
    alive, and the caller falls back to the old skip+log behavior).
    """
    cur.execute(
        "SELECT 1 FROM training.user_registry WHERE employee_code = %s",
        (new_code,),
    )
    if cur.fetchone() is not None:
        # True conflict: incoming code belongs to someone else already.
        return False

    cur.execute("SAVEPOINT code_migration")
    try:
        # Free the unique mple_user_id slot so the copy can carry the real id.
        cur.execute(
            "UPDATE training.user_registry SET mple_user_id = '__migrating__' || employee_code WHERE employee_code = %s",
            (old_code,),
        )
        # Copy the row under the new code (dynamic column list survives schema drift).
        cur.execute(
            """
            SELECT column_name FROM information_schema.columns
             WHERE table_schema = 'training' AND table_name = 'user_registry'
               AND is_generated = 'NEVER'  -- is_specialist is GENERATED; INSERTing it errors
             ORDER BY ordinal_position
            """
        )
        cols = [r[0] for r in cur.fetchall()]
        exprs = []
        for c in cols:
            if c == "employee_code":
                exprs.append("%(new_code)s")
            elif c == "mple_user_id":
                exprs.append("%(mple_user_id)s")
            else:
                exprs.append(c)
        cur.execute(
            f"""
            INSERT INTO training.user_registry ({', '.join(cols)})
            SELECT {', '.join(exprs)}
              FROM training.user_registry
             WHERE employee_code = %(old_code)s
            """,
            {"new_code": new_code, "mple_user_id": mple_user_id, "old_code": old_code},
        )
        for table in _CODE_MIGRATION_CHILD_TABLES:
            cur.execute(
                f"UPDATE {table} SET employee_code = %s WHERE employee_code = %s",
                (new_code, old_code),
            )
        cur.execute(
            "DELETE FROM training.user_registry WHERE employee_code = %s",
            (old_code,),
        )
        cur.execute(
            _HISTORY_INSERT_SQL,
            (new_code, "employee_code", old_code, new_code),
        )
        cur.execute("RELEASE SAVEPOINT code_migration")
    except Exception as exc:
        cur.execute("ROLLBACK TO SAVEPOINT code_migration")
        log.error(
            "mple_employee_code_migration_failed",
            extra={
                "old_employee_code": old_code,
                "new_employee_code": new_code,
                "reason": str(exc)[:200],
            },
        )
        return False
    log.info(
        "mple_employee_code_migrated",
        extra={
            "mple_user_id": mple_user_id,
            "old_employee_code": old_code,
            "new_employee_code": new_code,
        },
    )
    return True


_UPSERT_SQL = """
INSERT INTO training.user_registry (
    employee_code, mple_user_id, name, email, phone_number,
    role, designation, head_qtr, zone, region, department,
    department_canonical,
    reporting_manager_id,
    is_active,
    source, mple_synced_at, created_at, updated_at
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s,
    %s,
    %s,
    'mple_api', NOW(), NOW(), NOW()
)
ON CONFLICT (employee_code) DO UPDATE SET
    mple_user_id         = EXCLUDED.mple_user_id,
    name                 = EXCLUDED.name,
    email                = EXCLUDED.email,
    phone_number         = EXCLUDED.phone_number,
    role                 = EXCLUDED.role,
    designation          = EXCLUDED.designation,
    head_qtr             = EXCLUDED.head_qtr,
    zone                 = EXCLUDED.zone,
    region               = EXCLUDED.region,
    department           = EXCLUDED.department,
    department_canonical = EXCLUDED.department_canonical,
    reporting_manager_id = EXCLUDED.reporting_manager_id,
    is_active            = EXCLUDED.is_active,  -- reappearing in roster re-activates (spec 206)
    source               = 'mple_api',
    mple_synced_at       = NOW(),
    updated_at           = NOW()
RETURNING (xmax = 0) AS inserted
"""

_HISTORY_INSERT_SQL = """
INSERT INTO training.user_registry_history (
    employee_code, field_changed, old_value, new_value, source
) VALUES (%s, %s, %s, %s, 'mple_sync')
"""

# Spec 206 — deactivation. /organization-users is active-only (probed 2026-07-30:
# 912 active codes vs 1018 registry rows). A row NOT re-stamped this run (its
# mple_synced_at predates the run start) has fallen out of the active roster =
# off-boarded → mark inactive so the learner spine excludes it (SC-004). Only
# runs on a CLEAN full walk (caller guards) so a partial/aborted pull never
# deactivates everyone. Source-scoped to mple_api rows (never touches csv rows).
_DEACTIVATE_STALE_SQL = """
UPDATE training.user_registry
   SET is_active  = FALSE,
       updated_at = NOW()
 WHERE source = 'mple_api'
   AND is_active = TRUE
   AND mple_synced_at < %s
"""


def _deactivate_stale(conn, run_started_at, log: logging.Logger) -> int:
    """Mark inactive every mple_api row not re-stamped this run. Returns count.

    Caller MUST only invoke this after a clean, complete walk — a partial pull
    would strand real active users and deactivate them. Committed by the caller.
    """
    with conn.cursor() as cur:
        cur.execute(_DEACTIVATE_STALE_SQL, (run_started_at,))
        deactivated = cur.rowcount
    log.info("registry_deactivated_stale", extra={"count": deactivated})
    return deactivated


# MPLE users with no employeeCode cannot enter user_registry (PK), so TrainingAcademy never
# shows them. Before 2026-10-23 the only trace was an opaque id in the journal, and
# new joiners sat invisible for days (Learner Alpha 9001, 17–22 Oct). Mig 243 keeps
# who they are for the People Movements identity review. PII lives in the table,
# never in the log line.
_UPSERT_NO_CODE_SQL = """
INSERT INTO training.mple_user_no_code
       (mple_user_id, name, email, phone_number, designation, zone, department)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (mple_user_id) DO UPDATE SET
       name = EXCLUDED.name, email = EXCLUDED.email,
       phone_number = EXCLUDED.phone_number, designation = EXCLUDED.designation,
       zone = EXCLUDED.zone, department = EXCLUDED.department,
       last_seen_at = NOW()
"""

# Same clean-walk rule as _DEACTIVATE_STALE_SQL: a row not re-seen this run got
# its code in MPLE (now in user_registry) or left the roster.
_PRUNE_NO_CODE_SQL = "DELETE FROM training.mple_user_no_code WHERE last_seen_at < %s"


def _record_no_code_user(cur, raw: dict, log: logging.Logger) -> None:
    """Upsert one code-less MPLE user. A failure here must never cost the page
    its registry upserts, so it runs inside its own savepoint."""

    def _s(key: str) -> Optional[str]:
        v = raw.get(key)
        return (str(v).strip() or None) if v is not None else None

    try:
        cur.execute("SAVEPOINT no_code")
        cur.execute(
            _UPSERT_NO_CODE_SQL,
            (_s("id"), _s("name"), _s("email"), _s("phoneNumber"),
             _s("designation"), _s("zone"), _s("dept")),
        )
        cur.execute("RELEASE SAVEPOINT no_code")
    except Exception as exc:
        cur.execute("ROLLBACK TO SAVEPOINT no_code")
        log.warning("no_code_record_failed", extra={"reason": str(exc)[:160]})


def _prune_no_code(conn, run_started_at, log: logging.Logger) -> int:
    """Delete code-less rows not re-seen this run. Caller guards: complete walk only."""
    with conn.cursor() as cur:
        cur.execute(_PRUNE_NO_CODE_SQL, (run_started_at,))
        pruned = cur.rowcount
    log.info("no_code_pruned", extra={"count": pruned})
    return pruned


def _diff_tracked_fields(prior: Optional[dict], new: _MpleUser) -> list[tuple[str, Optional[str], Optional[str]]]:
    """Compute SCD2 history rows for tracked field changes.

    Returns list of (field_changed, old_value, new_value).
    Returns empty list when prior is None (fresh INSERT — nothing to diff).
    """
    if prior is None:
        return []
    new_map = {
        "role": new.role,
        "designation": new.designation,
        "department": new.department,
        "zone": new.zone,
        "head_qtr": new.head_qtr,
        "region": new.region,
        "phone_number": new.phone_number,
        "email": new.email,
        "name": new.name,
        "mple_user_id": new.mple_user_id,
        "reporting_manager_id": new.reporting_manager_id,
    }
    diffs: list[tuple[str, Optional[str], Optional[str]]] = []
    for field_name in _TRACKED_FIELDS:
        old_val = prior.get(field_name)
        new_val = new_map.get(field_name)
        if (old_val or None) != (new_val or None):  # treat "" and None as same
            diffs.append((field_name, old_val, new_val))
    return diffs


@dataclass
class _PageOutcome:
    inserted: int = 0
    updated: int = 0
    skipped_no_id: int = 0
    skipped_no_emp_code: int = 0
    skipped_id_collision: int = 0
    employee_code_migrated: int = 0
    history_rows: int = 0
    upsert_failed: int = 0


def _upsert_page(
    conn,
    users: list[dict],
    log: logging.Logger,
) -> _PageOutcome:
    """UPSERT one page of users in a single transaction.

    On any exception, rolls back the whole page (atomic per page) — but
    individual row-level issues (collision, normalize-reject) are skipped
    not raised.
    """
    outcome = _PageOutcome()
    if not users:
        return outcome

    with conn.cursor() as cur:
        for raw in users:
            normalized = _normalize_user(raw)
            if normalized is None:
                # Distinguish missing employeeCode vs missing id for the log
                raw_emp = (raw or {}).get("employeeCode") if isinstance(raw, dict) else None
                raw_id = (raw or {}).get("id") if isinstance(raw, dict) else None
                if not str(raw_emp or "").strip():
                    outcome.skipped_no_emp_code += 1
                    log.warning(
                        "mple_employee_code_missing",
                        extra={"id": str(raw_id)[:24] if raw_id else None},
                    )
                    if str(raw_id or "").strip():
                        _record_no_code_user(cur, raw, log)
                else:
                    outcome.skipped_no_id += 1
                    log.warning(
                        "mple_id_missing",
                        extra={"employee_code": raw_emp},
                    )
                continue

            # Pre-UPSERT collision check (Q1/F3 — different employee_code already owns this mple_user_id)
            cur.execute(_DETECT_USER_ID_COLLISION_SQL, (normalized.mple_user_id, normalized.employee_code))
            collision = cur.fetchone()
            if collision is not None:
                # Same stable mple_user_id under a different code = MPLE changed
                # the employeeCode. Migrate the row in place; skip only when the
                # incoming code is owned by a different person (true conflict).
                if _try_migrate_employee_code(
                    cur,
                    old_code=collision[0],
                    new_code=normalized.employee_code,
                    mple_user_id=normalized.mple_user_id,
                    log=log,
                ):
                    outcome.employee_code_migrated += 1
                    outcome.history_rows += 1
                else:
                    outcome.skipped_id_collision += 1
                    log.error(
                        "mple_user_id_collision",
                        extra={
                            "mple_user_id": normalized.mple_user_id,
                            "incoming_employee_code": normalized.employee_code,
                            "existing_employee_code": collision[0],
                        },
                    )
                    continue

            # SELECT prior tracked fields for SCD2 diff
            # Use dynamic SQL that handles migration-order race (column may not exist yet)
            select_prior_sql = _get_select_prior_sql(conn)
            cur.execute(select_prior_sql, (normalized.employee_code,))
            prior_row = cur.fetchone()
            prior: Optional[dict] = None
            if prior_row is not None:
                prior = {
                    "mple_user_id": prior_row[0],
                    "name": prior_row[1],
                    "email": prior_row[2],
                    "phone_number": prior_row[3],
                    "role": prior_row[4],
                    "designation": prior_row[5],
                    "head_qtr": prior_row[6],
                    "zone": prior_row[7],
                    "region": prior_row[8],
                    "department": prior_row[9],
                    "reporting_manager_id": prior_row[10],
                }

            # C5: department_canonical via alias lookup + normalize fallback
            dept_canonical = _resolve_department_canonical(cur, normalized.department)

            # UPSERT — RETURNING (xmax=0) lets us distinguish INSERT vs UPDATE
            try:
                cur.execute(
                    _UPSERT_SQL,
                    (
                        normalized.employee_code,
                        normalized.mple_user_id,
                        normalized.name,
                        normalized.email,
                        normalized.phone_number,
                        normalized.role,
                        normalized.designation,
                        normalized.head_qtr,
                        normalized.zone,
                        normalized.region,
                        normalized.department,
                        dept_canonical,
                        normalized.reporting_manager_id,
                        normalized.is_active,
                    ),
                )
                result_row = cur.fetchone()
                was_insert = bool(result_row[0]) if result_row else False
            except Exception as exc:
                outcome.upsert_failed += 1
                log.warning(
                    "upsert_failed",
                    extra={"employee_code": normalized.employee_code, "reason": str(exc)[:200]},
                )
                # Re-raise to roll back the page — caller decides whether to abort.
                raise

            if was_insert:
                outcome.inserted += 1
            else:
                outcome.updated += 1

            # SCD2 history rows
            diffs = _diff_tracked_fields(prior, normalized)
            for field_changed, old_v, new_v in diffs:
                cur.execute(
                    _HISTORY_INSERT_SQL,
                    (normalized.employee_code, field_changed, old_v, new_v),
                )
                outcome.history_rows += 1
                log.info(
                    "history_row_emitted",
                    extra={
                        "employee_code": normalized.employee_code,
                        "field_changed": field_changed,
                    },
                )

    conn.commit()
    return outcome


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


@dataclass
class _RunCounters:
    pages_fetched: int = 0
    users_pulled: int = 0
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_skipped_no_id: int = 0
    rows_skipped_no_emp_code: int = 0
    rows_skipped_id_collision: int = 0
    rows_employee_code_migrated: int = 0
    history_rows: int = 0
    rows_failed: int = 0
    max_pages_hit: bool = False
    warnings: list[str] = field(default_factory=list)


def _run(
    mode: str,
    dry_run: bool,
    max_pages: int,
    log: logging.Logger,
) -> MpleUserRegistrySyncSummary:
    """Core loop — walk pages -> per-user UPSERT + history.

    Mode 'daily' / 'backfill' walk the full universe (Mple has no
    since-watermark). 'sample' walks --max-pages only.
    """
    counters = _RunCounters()

    # --- Config ---
    api_key = os.environ.get("MPLE_API_KEY", "").strip()
    base_url = os.environ.get("MPLE_API_BASE_URL", _DEFAULT_BASE_URL).strip() or _DEFAULT_BASE_URL

    if not api_key:
        log.error("mple_api_key_missing")
        summary = MpleUserRegistrySyncSummary(
            mode=mode,
            status="error",
            error="MPLE_API_KEY not set",
        )
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    # --- DB connection ---
    conn = None
    run_id: Optional[int] = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
        summary = MpleUserRegistrySyncSummary(mode=mode, status="error", error=f"DB connect: {exc}")
        summary.exit_code = int(ExitCode.UPSTREAM)
        return summary

    # --- Sync_run ledger row ---
    if not dry_run:
        run_id = _insert_run(conn, mode="full")
        log.info("run_started", extra={"run_id": run_id, "mode": mode})

    # Spec 206 — deactivation watermark. Read the run's started_at from the DB
    # (single clock, no app/DB skew): rows re-stamped this run get
    # mple_synced_at = NOW() > started_at; rows that fell out of the roster keep
    # an older mple_synced_at and are deactivated after a clean walk.
    run_started_at = None
    if run_id is not None:
        try:
            with conn.cursor() as _cur:
                _cur.execute("SELECT started_at FROM training.sync_run WHERE run_id = %s", (run_id,))
                _row = _cur.fetchone()
                run_started_at = _row[0] if _row else None
        except Exception as exc:  # non-fatal: deactivation just skips this run
            log.warning("deactivation_watermark_read_failed", extra={"reason": str(exc)[:160]})

    # --- HTTP client ---
    try:
        client = _build_http_client()
    except Exception as exc:
        log.error("httpx_init_failed", extra={"reason": str(exc)[:200]})
        _finalize_run(
            conn,
            run_id,
            users_pulled=0,
            registry_upserted=0,
            errors=1,
            error_message=f"httpx init: {exc}",
            exit_code=int(ExitCode.CONFIG),
        )
        _close(conn)
        summary = MpleUserRegistrySyncSummary(mode=mode, status="error", error=f"httpx init: {exc}")
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    abort_reason: Optional[str] = None
    consecutive_data_errors = 0

    try:
        page = 1
        while True:
            if page > max_pages:
                counters.max_pages_hit = True
                log.error("max_pages_reached", extra={"max_pages": max_pages})
                break

            result = _fetch_page(client, base_url, api_key, page, _DEFAULT_PAGE_LIMIT, log)

            if result.error == "auth":
                abort_reason = "auth"
                log.error("auth_abort_global", extra={"page": page})
                break
            if result.error == "rate_limit":
                abort_reason = "rate_limit"
                log.error("rate_limit_abort_global", extra={"page": page})
                break
            if result.error in ("timeout", "server_5xx", "unknown"):
                abort_reason = "upstream"
                log.error("upstream_abort_global", extra={"page": page, "error": result.error})
                break
            if result.error == "decode_error":
                consecutive_data_errors += 1
                if consecutive_data_errors >= 2:
                    abort_reason = "data"
                    log.error("data_abort_global", extra={"page": page})
                    break
                page += 1
                continue

            payload = result.payload or {}
            if payload.get("error") is not None or payload.get("code", 200) != 200:
                consecutive_data_errors += 1
                log.warning(
                    "mple_success_false",
                    extra={"page": page, "body_keys": list(payload.keys())},
                )
                if consecutive_data_errors >= 2:
                    abort_reason = "data"
                    log.error("data_abort_global", extra={"page": page})
                    break
                page += 1
                continue
            consecutive_data_errors = 0

            users = _extract_users(payload)
            counters.pages_fetched += 1

            log.info(
                "page_fetched",
                extra={"page": page, "user_count": len(users)},
            )

            if not users:
                # End-of-pages signal — empty users[] terminates the walk.
                log.info("walk_complete_empty_page", extra={"page": page})
                break

            counters.users_pulled += len(users)

            if dry_run:
                # In dry-run, count normalizations but skip writes
                for raw in users:
                    n = _normalize_user(raw)
                    if n is None:
                        raw_emp = (raw or {}).get("employeeCode") if isinstance(raw, dict) else None
                        if not str(raw_emp or "").strip():
                            counters.rows_skipped_no_emp_code += 1
                        else:
                            counters.rows_skipped_no_id += 1
                    else:
                        # We don't know inserted vs updated without a DB hit; count as updated
                        # (idempotent re-runs are mostly UPDATEs).
                        counters.rows_updated += 1
                page += 1
                continue

            try:
                outcome = _upsert_page(conn, users, log)
            except Exception as exc:
                conn.rollback()
                counters.rows_failed += len(users)
                log.warning(
                    "page_upsert_failed",
                    extra={"page": page, "reason": str(exc)[:200]},
                )
                # Per-page atomicity — page rolled back. Continue walking.
                page += 1
                continue

            counters.rows_inserted += outcome.inserted
            counters.rows_updated += outcome.updated
            counters.rows_skipped_no_id += outcome.skipped_no_id
            counters.rows_skipped_no_emp_code += outcome.skipped_no_emp_code
            counters.rows_skipped_id_collision += outcome.skipped_id_collision
            counters.rows_employee_code_migrated += outcome.employee_code_migrated
            counters.history_rows += outcome.history_rows
            counters.rows_failed += outcome.upsert_failed

            log.info(
                "page_upsert_done",
                extra={
                    "page": page,
                    "inserted": outcome.inserted,
                    "updated": outcome.updated,
                    "skipped_no_id": outcome.skipped_no_id,
                    "skipped_no_emp_code": outcome.skipped_no_emp_code,
                    "skipped_id_collision": outcome.skipped_id_collision,
                    "employee_code_migrated": outcome.employee_code_migrated,
                    "history_rows": outcome.history_rows,
                },
            )

            # If Mple returned fewer than the requested limit, this is the last page.
            if len(users) < _DEFAULT_PAGE_LIMIT:
                log.info("walk_complete_partial_page", extra={"page": page, "count": len(users)})
                break

            page += 1
    finally:
        try:
            client.close()
        except Exception:
            pass

    # --- Status + finalize ---
    registry_upserted = counters.rows_inserted + counters.rows_updated

    if abort_reason == "auth":
        status = "error"
        exit_code = int(ExitCode.CONFIG)
        error_msg = "Mple auth failed (401/403)"
    elif abort_reason == "rate_limit":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "Mple rate-limit exhausted after retry"
    elif abort_reason == "upstream":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "Mple upstream error (5xx/timeout/unknown)"
    elif abort_reason == "data":
        status = "error"
        exit_code = int(ExitCode.DATA)
        error_msg = "Mple success=false / decode_error repeatedly"
    elif dry_run:
        status = "dry_run"
        exit_code = int(ExitCode.OK)
        error_msg = None
    elif counters.max_pages_hit:
        status = "partial"
        exit_code = int(ExitCode.OK)
        error_msg = f"max_pages cap reached ({max_pages}); walk truncated"
    elif counters.rows_failed == 0 and counters.rows_skipped_id_collision == 0:
        status = "ok"
        exit_code = int(ExitCode.OK)
        error_msg = None
    else:
        status = "partial"
        exit_code = int(ExitCode.OK)
        error_msg = f"{counters.rows_failed} failed, " f"{counters.rows_skipped_id_collision} id_collisions"

    # Spec 206 — deactivate stale rows ONLY when the roster walk was COMPLETE:
    # no abort (auth/rate_limit/upstream/data) and no max_pages cap. Per-row
    # collisions/skips do NOT block deactivation — 3 chronic id_collisions are a
    # stable data quirk, not an incomplete roster, and gating on status=='ok'
    # would mean deactivation never fires (every run is 'partial'). What matters
    # for SC-004 vs SC-006 is that we saw the WHOLE active roster, which
    # abort_reason is None + not max_pages_hit proves.
    walk_complete = abort_reason is None and not counters.max_pages_hit
    if walk_complete and not dry_run and run_started_at is not None:
        try:
            deactivated = _deactivate_stale(conn, run_started_at, log)
            conn.commit()
            if deactivated:
                log.info("registry_deactivation_committed", extra={"count": deactivated})
        except Exception as exc:
            conn.rollback()
            log.warning("registry_deactivation_failed", extra={"reason": str(exc)[:200]})
        try:
            _prune_no_code(conn, run_started_at, log)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            log.warning("no_code_prune_failed", extra={"reason": str(exc)[:200]})

    _finalize_run(
        conn,
        run_id,
        users_pulled=counters.users_pulled,
        registry_upserted=registry_upserted,
        errors=counters.rows_failed,
        error_message=error_msg,
        exit_code=exit_code,
    )
    _close(conn)

    log.info(
        "mple_user_registry_sync_completed",
        extra={
            "status": status,
            "pages_fetched": counters.pages_fetched,
            "users_pulled": counters.users_pulled,
            "rows_inserted": counters.rows_inserted,
            "rows_updated": counters.rows_updated,
            "rows_skipped_no_id": counters.rows_skipped_no_id,
            "rows_skipped_no_emp_code": counters.rows_skipped_no_emp_code,
            "rows_skipped_id_collision": counters.rows_skipped_id_collision,
            "rows_employee_code_migrated": counters.rows_employee_code_migrated,
            "history_rows": counters.history_rows,
            "rows_failed": counters.rows_failed,
            "max_pages_hit": counters.max_pages_hit,
            "exit_code": exit_code,
        },
    )

    summary = MpleUserRegistrySyncSummary(
        mode=mode,
        status=status,
        run_id=run_id,
        pages_fetched=counters.pages_fetched,
        users_pulled=counters.users_pulled,
        rows_inserted=counters.rows_inserted,
        rows_updated=counters.rows_updated,
        rows_skipped_no_id=counters.rows_skipped_no_id,
        rows_skipped_no_emp_code=counters.rows_skipped_no_emp_code,
        rows_skipped_id_collision=counters.rows_skipped_id_collision,
        history_rows=counters.history_rows,
        rows_failed=counters.rows_failed,
        max_pages_hit=counters.max_pages_hit,
        error=error_msg,
    )
    summary.exit_code = exit_code
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="mple-user-registry-sync",
    help=(
        "M5 bridge populator — pulls Mple /users/organization-users and "
        "UPSERTs into training.user_registry. Prerequisite for the M5 v1.1 "
        "mple-module-sync worker's bridge JOIN."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "daily",
        "--mode",
        help="daily | backfill | sample (sample needs --max-pages)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Walk + count but do NOT write rows. Exits 0.",
    ),
    max_pages: int = typer.Option(
        _DEFAULT_MAX_PAGES,
        "--max-pages",
        help=f"Safety cap on pagination (default {_DEFAULT_MAX_PAGES} = ~5000 users).",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Daily worker: refresh training.user_registry from Mple."""
    log = setup_worker_logging("mple-user-registry-sync")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"daily", "backfill", "sample"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = MpleUserRegistrySyncSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    if max_pages <= 0:
        log.error("config_error", extra={"reason": f"--max-pages must be > 0 (got {max_pages})"})
        summary = MpleUserRegistrySyncSummary(
            mode=mode,
            status="error",
            error=f"--max-pages must be > 0 (got {max_pages})",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    if mode == "sample" and max_pages >= _DEFAULT_MAX_PAGES:
        log.warning("sample_mode_full_cap", extra={"max_pages": max_pages})

    log.info(
        "mple_user_registry_sync_start",
        extra={"mode": mode, "dry_run": dry_run, "max_pages": max_pages},
    )

    summary = _run(mode=mode, dry_run=dry_run, max_pages=max_pages, log=log)
    exit_code = getattr(summary, "exit_code", int(ExitCode.OK))

    if summary.status == "error":
        log.error("mple_user_registry_sync_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=exit_code)

    emit_summary(summary)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
