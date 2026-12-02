"""
src/lib/sync_db.py

Shared psycopg3 sync connection factory for voc-control-tower workers + tools.

Consolidates the 38 bespoke `_get_pg_conn()` helpers scattered across
`src/workers/`, `scripts/`, `tools/` that all follow the same
DSN-precedence pattern (per memory/feedback_shared_lib_substrate.md,
2026-05-16). Second substrate move in `src/lib/`; first was `phone_e164.py`.

Why centralize:
  - Same DSN-precedence pattern duplicated 38 times: WORKER_DATABASE_URL →
    DATABASE_URL_<ROLE> → composed (VOC_PG_<ROLE>_PASSWORD + PG_HOST/PORT/DB) →
    DATABASE_URL fallback. Refactoring any one required updating 38 files.
  - Patterns silently diverged: some defaulted to port 5434 (dev compose),
    others to 5432 (VPS); some used autocommit=False explicitly, others
    relied on the psycopg3 default; some had role-specific user defaults,
    others hard-coded 'voc_orchestrator'.
  - A single sync_db.py kills the drift surface AND makes test monkey-patch
    targets stable: each worker keeps its `_get_pg_conn()` as a one-line
    thunk calling `get_sync_conn(role="X")`, so existing `patch("src.workers.X._get_pg_conn")`
    calls still resolve.

Test mode:
  - Pass `dsn_override` to bypass env-var lookups. Used in unit tests
    that don't want to hit a real DB.

API:
  - `get_sync_conn(role, *, autocommit, dsn_override, ...) -> psycopg.Connection`
    Direct factory. Callers own the lifecycle (call `.close()` themselves).
  - `sync_conn(role, ...)` (context manager)
    Convenience wrapper: opens + closes around a `with` block.

Idempotency:
  - `import src.lib.sync_db` does NOT open a connection. `psycopg` is
    imported lazily inside `get_sync_conn()` so import is side-effect-free.
  - No global state; safe to import in any order.

Doctrine references:
  - memory/feedback_shared_lib_substrate.md (2026-05-16, first instance phone_e164.py)
  - memory/feedback_for_update_per_row_commit_is_honor_system.md (companion claim-and-process pattern)
  - memory/feedback_grep_all_call_sites_before_fix.md (probe-all-callers discipline)
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator, Optional

# Role → conventional env-var names + default PG_USER.
# Each entry encodes the per-role DSN-precedence convention observed across
# the 38 bespoke helpers. Adding a new role is one entry here, not a new helper.
_ROLE_REGISTRY: dict[str, dict[str, str]] = {
    # Workers / services on the VPS use the writer-first precedence
    # (WORKER_DATABASE_URL is the single env override for systemd timer overlay).
    "voc_orchestrator": {
        "role_password": "VOC_PG_ORCHESTRATOR_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_orchestrator",
        "pg_user_env": "PG_USER",
    },
    "voc_darwinbox_sync": {
        "role_password": "VOC_PG_DARWINBOX_SYNC_PASSWORD",
        "role_dsn": "DATABASE_URL_DARWINBOX_SYNC",
        "pg_user_default": "voc_darwinbox_sync",
        "pg_user_env": "PG_USER_DARWINBOX_SYNC",
    },
    "voc_aggregator": {
        "role_password": "VOC_PG_AGGREGATOR_PASSWORD",
        "role_dsn": "DATABASE_URL_AGGREGATOR",
        "pg_user_default": "voc_aggregator",
        "pg_user_env": "PG_USER_AGGREGATOR",
    },
    "voc_routing": {
        "role_password": "VOC_PG_ROUTING_PASSWORD",
        "role_dsn": "DATABASE_URL_ROUTING",
        "pg_user_default": "voc_routing",
        "pg_user_env": "PG_USER_ROUTING",
    },
    "voc_freshdesk_recent": {
        "role_password": "VOC_PG_FRESHDESK_RECENT_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_freshdesk_recent",
        "pg_user_env": "PG_USER",
    },
    "voc_freshdesk_voc": {
        "role_password": "VOC_PG_FRESHDESK_VOC_PASSWORD",
        "role_dsn": "DATABASE_URL_FRESHDESK_VOC",
        "pg_user_default": "voc_freshdesk_voc",
        "pg_user_env": "PG_USER_FRESHDESK_VOC",
    },
    "voc_metrics_writer": {
        "role_password": "VOC_PG_METRICS_WRITER_PASSWORD",
        "role_dsn": "DATABASE_URL_METRICS_WRITER",
        "pg_user_default": "voc_metrics_writer",
        "pg_user_env": "PG_USER_METRICS_WRITER",
    },
    "voc_training": {
        "role_password": "VOC_PG_TRAINING_PASSWORD",
        "role_dsn": "DATABASE_URL_TRAINING",
        "pg_user_default": "voc_training",
        "pg_user_env": "PG_USER_TRAINING",
    },
    "voc_social_ingest": {
        "role_password": "VOC_PG_SOCIAL_INGEST_PASSWORD",
        "role_dsn": "DATABASE_URL_SOCIAL_INGEST",
        "pg_user_default": "voc_social_ingest",
        "pg_user_env": "PG_USER_SOCIAL_INGEST",
    },
    "voc_request_journey": {
        "role_password": "VOC_PG_REQUEST_JOURNEY_PASSWORD",
        "role_dsn": "DATABASE_URL_REQUEST_JOURNEY",
        "pg_user_default": "voc_request_journey",
        "pg_user_env": "PG_USER_REQUEST_JOURNEY",
    },
    "voc_specialist_360": {
        "role_password": "VOC_PG_SPECIALIST_360_PASSWORD",
        "role_dsn": "DATABASE_URL_SPECIALIST_360",
        "pg_user_default": "voc_specialist_360",
        "pg_user_env": "PG_USER_SPECIALIST_360",
    },
    "voc_customer_360": {
        "role_password": "VOC_PG_CUSTOMER_360_PASSWORD",
        "role_dsn": "DATABASE_URL_CUSTOMER_360",
        "pg_user_default": "voc_customer_360",
        "pg_user_env": "PG_USER_CUSTOMER_360",
    },
    "voc_telephony": {
        "role_password": "VOC_PG_TELEPHONY_PASSWORD",
        "role_dsn": "DATABASE_URL_TelephonyProvider",
        "pg_user_default": "voc_telephony",
        "pg_user_env": "PG_USER_TelephonyProvider",
    },
    "voc_audit": {
        "role_password": "VOC_PG_AUDIT_PASSWORD",
        "role_dsn": "DATABASE_URL_AUDIT",
        "pg_user_default": "voc_audit",
        "pg_user_env": "PG_USER_AUDIT",
    },
    "voc_penalty": {
        "role_password": "VOC_PG_PENALTY_PASSWORD",
        "role_dsn": "DATABASE_URL_PENALTY",
        "pg_user_default": "voc_penalty",
        "pg_user_env": "PG_USER_PENALTY",
    },
    "voc_roster": {
        "role_password": "VOC_PG_ROSTER_PASSWORD",
        "role_dsn": "DATABASE_URL_ROSTER",
        "pg_user_default": "voc_roster",
        "pg_user_env": "PG_USER_ROSTER",
    },
    "voc_nps": {
        "role_password": "VOC_PG_NPS_PASSWORD",
        "role_dsn": "DATABASE_URL_NPS",
        "pg_user_default": "voc_nps",
        "pg_user_env": "PG_USER_NPS",
    },
    "voc_hub_org": {
        "role_password": "VOC_PG_HUB_ORG_PASSWORD",
        "role_dsn": "DATABASE_URL_HUB_ORG",
        "pg_user_default": "voc_hub_org",
        "pg_user_env": "PG_USER_HUB_ORG",
    },
    "voc_coc_catalog": {
        "role_password": "VOC_PG_COC_CATALOG_PASSWORD",
        "role_dsn": "DATABASE_URL_COC_CATALOG",
        "pg_user_default": "voc_coc_catalog",
        "pg_user_env": "PG_USER_COC_CATALOG",
    },
    "voc_adhoc": {
        "role_password": "VOC_PG_ADHOC_PASSWORD",
        "role_dsn": "DATABASE_URL_ADHOC",
        "pg_user_default": "voc_adhoc",
        "pg_user_env": "PG_USER_ADHOC",
    },
    "voc_rbac": {
        "role_password": "VOC_PG_RBAC_PASSWORD",
        "role_dsn": "DATABASE_URL_RBAC",
        "pg_user_default": "voc_rbac",
        "pg_user_env": "PG_USER_RBAC",
    },
    "voc_incident_intel": {
        "role_password": "VOC_PG_INCIDENT_INTEL_PASSWORD",
        "role_dsn": "DATABASE_URL_INCIDENT_INTEL",
        "pg_user_default": "voc_incident_intel",
        "pg_user_env": "PG_USER_INCIDENT_INTEL",
    },
    "voc_specialist_sync": {
        "role_password": "VOC_PG_SPECIALIST_SYNC_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_specialist_sync",
        "pg_user_env": "PG_USER",
    },
    "voc_cdr_import": {
        "role_password": "VOC_PG_CDR_IMPORT_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_cdr_import",
        "pg_user_env": "PG_USER",
    },
    "voc_stt_worker": {
        "role_password": "VOC_PG_STT_WORKER_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_stt_worker",
        "pg_user_env": "PG_USER",
    },
    "voc_llm_extract": {
        "role_password": "VOC_PG_LLM_EXTRACT_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_llm_extract",
        "pg_user_env": "PG_USER",
    },
    "voc_sheet_sync": {
        "role_password": "VOC_PG_SHEET_SYNC_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_sheet_sync",
        "pg_user_env": "PG_USER",
    },
    "voc_pattern_detect": {
        "role_password": "VOC_PG_PATTERN_DETECT_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_pattern_detect",
        "pg_user_env": "PG_USER",
    },
    "voc_case_summary": {
        "role_password": "VOC_PG_CASE_SUMMARY_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_case_summary",
        "pg_user_env": "PG_USER",
    },
    # Admin role used by ops/migrate.sh only. Mig-time tools may want it.
    "voc_admin": {
        "role_password": "VOC_PG_ADMIN_PASSWORD",
        "role_dsn": "",
        "pg_user_default": "voc_admin",
        "pg_user_env": "PG_USER_ADMIN",
    },
}


def _pg_host() -> str:
    """Default host. 'voc-ct-db' (docker DNS) on VPS; 'localhost' for dev."""
    return os.environ.get("PG_HOST", "voc-ct-db")


def _pg_port() -> str:
    """Default port. 5432 inside docker / on VPS; 5434 for host-mode dev."""
    return os.environ.get("PG_PORT", "5432")


def _pg_db() -> str:
    return os.environ.get("PG_DB", "voc_control_tower")


def _composed_dsn(role: str, password: str) -> str:
    """Build a libpq key=value DSN string from PG_* env + role lookup.

    User-resolution order (2026-05-20):
      1. Registry's `pg_user_default` (the canonical Postgres role name)
      2. `role` arg itself (fallback for unregistered roles)

    PG_USER env-var override REMOVED — it was poisoning subprocess chains
    where a parent container set PG_USER=voc_orchestrator for itself and
    a child worker (e.g. stt_worker via voc_pipeline_sweeper) inherited
    that env, then tried to authenticate as voc_orchestrator with the
    stt_worker password → auth fail. The registry is the source of truth
    for which Postgres role each abstract role connects as; env-var
    override was an old hack from before the registry existed.
    """
    cfg = _ROLE_REGISTRY.get(role, {})
    user = cfg.get("pg_user_default") or role
    return f"host={_pg_host()} " f"port={_pg_port()} " f"dbname={_pg_db()} " f"user={user} " f"password={password}"


def _resolve_dsn(role: str) -> Optional[str]:
    """Resolve the DSN to use for `role` by walking the standard precedence:
    1. WORKER_DATABASE_URL (single override for systemd timer overlay)
    2. DATABASE_URL_<ROLE> (role-specific override; only if registered)
    3. Composed DSN from PG_HOST/PORT/DB + VOC_PG_<ROLE>_PASSWORD
    4. DATABASE_URL fallback (dev mode / generic)

    Returns None if no credentials surface; caller raises.
    """
    # 1. Explicit worker override
    worker_dsn = os.environ.get("WORKER_DATABASE_URL", "").strip()
    if worker_dsn:
        return worker_dsn

    cfg = _ROLE_REGISTRY.get(role, {})

    # 2. Role-specific DSN env var (if registered for this role)
    role_dsn_key = cfg.get("role_dsn") or ""
    if role_dsn_key:
        role_dsn = os.environ.get(role_dsn_key, "").strip()
        if role_dsn:
            return role_dsn

    # 3. Composed DSN from password + PG_* env
    role_password_key = cfg.get("role_password") or ""
    if role_password_key:
        pwd = os.environ.get(role_password_key, "").strip()
        if pwd:
            return _composed_dsn(role, pwd)

    # 4. DATABASE_URL fallback
    fallback = os.environ.get("DATABASE_URL", "").strip()
    if fallback:
        return fallback

    return None


def get_sync_conn(
    role: str,
    *,
    autocommit: bool = False,
    dsn_override: Optional[str] = None,
    connect_kwargs: Optional[dict[str, Any]] = None,
) -> Any:
    """Open a sync psycopg3 connection for the given role.

    Args:
        role: One of the keys in `_ROLE_REGISTRY` (e.g. 'voc_orchestrator',
            'voc_aggregator', 'voc_freshdesk_recent'). Unknown roles fall
            through to the DATABASE_URL fallback path.
        autocommit: Pass to `psycopg.connect(autocommit=...)`. Default False
            matches every existing helper.
        dsn_override: Skip env-var lookups and use this DSN directly. Used
            in unit tests + special-case callers (e.g. admin migrations).
        connect_kwargs: Extra kwargs forwarded to `psycopg.connect()`.

    Returns:
        psycopg.Connection — caller owns the lifecycle (must call `.close()`
        or use the `sync_conn()` context manager).

    Raises:
        RuntimeError: when no credentials surface for the role and no
            DATABASE_URL fallback is set.
    """
    import psycopg  # type: ignore[import]

    dsn = dsn_override if dsn_override is not None else _resolve_dsn(role)
    if not dsn:
        raise RuntimeError(
            f"No DB credentials for role={role!r} — set WORKER_DATABASE_URL or "
            f"DATABASE_URL_<ROLE> or VOC_PG_<ROLE>_PASSWORD or DATABASE_URL"
        )

    kwargs: dict[str, Any] = {"autocommit": autocommit}
    if connect_kwargs:
        kwargs.update(connect_kwargs)
    return psycopg.connect(dsn, **kwargs)


@contextmanager
def sync_conn(
    role: str,
    *,
    autocommit: bool = False,
    dsn_override: Optional[str] = None,
    connect_kwargs: Optional[dict[str, Any]] = None,
) -> Iterator[Any]:
    """Context-manager wrapper around `get_sync_conn`. Auto-closes on exit.

    Usage:
        with sync_conn("voc_orchestrator") as conn:
            with conn.cursor() as cur:
                cur.execute(...)
    """
    conn = get_sync_conn(
        role,
        autocommit=autocommit,
        dsn_override=dsn_override,
        connect_kwargs=connect_kwargs,
    )
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:  # pragma: no cover
            pass


def register_role(
    role: str,
    *,
    role_password: str,
    role_dsn: str = "",
    pg_user_default: str = "",
    pg_user_env: str = "PG_USER",
) -> None:
    """Register a new role at runtime. Useful for tools that introduce
    a new role outside the canonical registry. Idempotent.
    """
    _ROLE_REGISTRY[role] = {
        "role_password": role_password,
        "role_dsn": role_dsn,
        "pg_user_default": pg_user_default or role,
        "pg_user_env": pg_user_env,
    }


def list_known_roles() -> list[str]:
    """Return the registered role names (for debug + lint tooling)."""
    return sorted(_ROLE_REGISTRY.keys())
