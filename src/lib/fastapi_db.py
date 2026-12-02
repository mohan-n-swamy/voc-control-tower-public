"""
src/lib/fastapi_db.py

Shared sync-psycopg connection factory for voc-control-tower FastAPI services.

Sister substrate to `src/lib/sync_db.py` (workers + scripts + tools).
Where `sync_db.py` serves long-running batch processes that own a connection
for a full job, `fastapi_db.py` serves per-request HTTP handlers that open
+ close a fresh sync psycopg connection inside a `@contextmanager` block —
the dominant pattern across 14 of 19 module-API services.

Why a sister module (not a single file):
  - `sync_db.py` callers are workers + tools — they call `get_sync_conn(role)`
    once per job and hold the connection. They surface `WORKER_DATABASE_URL`
    as a single override.
  - FastAPI services use connect-per-request — fresh psycopg conn for every
    HTTP call, auto-closed via `with pg_conn() as conn:`. They surface
    `DATABASE_URL` (compose-internal) as the primary override and only
    fall back to per-service PG_* + VOC_PG_<ROLE>_PASSWORD env vars.
  - DSN precedence differs: services rank DATABASE_URL > per-service PG_*,
    while workers rank WORKER_DATABASE_URL > role-specific > composed > DATABASE_URL.
  - Splitting keeps each module's contract narrow + each module's tests
    targeted at the right surface (worker mocks vs HTTP route mocks).

Why centralize at all (per memory/feedback_shared_lib_substrate.md, 2026-05-16):
  - 14+ services duplicate the same 10-25-line `pg_conn()` helper. Each diverged
    on user defaults (voc_orchestrator / voc_coc_catalog / voc_hub_org / etc.),
    on env-var fallbacks (PG_PASSWORD vs VOC_PG_<ROLE>_PASSWORD), and on
    edge cases (driver-suffix stripping in specialist_360_api/ctx.py;
    VOC_ORCHESTRATOR_DATABASE_URL pre-check in voc_complaints_api +
    adhoc_api + social_media_api). Refactoring any single dep — say the
    PG_PORT default — required touching all 14. Now one module + per-service
    thunks.

Test-monkey-patch contract preserved:
  - The substrate keeps each service's `deps.pg_conn` as a thin
    `@contextmanager` thunk that calls into `fastapi_sync_conn(role=...)`.
    Existing `patch("src.services.<svc>.deps.pg_conn", ...)` calls in
    400+ tests continue to resolve. No test refactor required.
  - The `make_access_context_dep(lambda: pg_conn())` late-bound closure
    still resolves the service-local `pg_conn` symbol at call time, so
    tests that monkey-patch the symbol still intercept the RBAC tier lookup.

API:
  - `fastapi_sync_conn(role, *, dsn_override) -> psycopg.Connection`
    Open a fresh sync psycopg connection. Caller owns lifecycle (close it).
  - `@contextmanager fastapi_sync_conn_ctx(role, ...) -> Iterator[Connection]`
    The canonical FastAPI shape — `with fastapi_sync_conn_ctx("voc_orchestrator") as conn:`.
    Auto-closes on exit.

DSN precedence (services):
  1. `DATABASE_URL` if set (compose-internal hostname / dev .env). This is
     the default path on the VPS for every module-API service.
  2. `VOC_<ROLE_SHORT>_DATABASE_URL` for the dual-DSN services (adhoc,
     voc_complaints, social_media). Pass `extra_dsn_envs=("VOC_ORCHESTRATOR_DATABASE_URL",)`
     to override the first-class env-var check order.
  3. Composed DSN from `PG_HOST` + `PG_PORT` + `PG_DB` + per-role `PG_USER`
     default + per-role `VOC_PG_<ROLE>_PASSWORD` (falls back to `PG_PASSWORD`).

Driver-suffix stripping: any DSN containing `+asyncpg` or `+psycopg` has
that suffix removed (parity with `src/services/specialist_360_api/ctx.py`).
Tolerates accidental asyncpg-format leaks (Mohan caught this 2 separate
sessions; codified here so it can't recur).

Out of scope (Phase 2 deferred):
  - Async pool-backed services (freshdesk_webhook, voc_orchestrator,
    specialist_360_api/deps.py): different lifecycle (lifespan-init pool,
    pool-acquire per request). The pool module IS the substrate today;
    the deps file is a 5-line acquire shim. Substrate ROI is low —
    deferred until pool patterns themselves diverge enough to warrant
    consolidation.

Doctrine references:
  - memory/feedback_shared_lib_substrate.md (substrate first-instance rule)
  - memory/feedback_grep_all_call_sites_before_fix.md (probe-all-callers)
  - src/lib/sync_db.py (sister substrate — workers + tools)
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Optional

import psycopg
from psycopg_pool import ConnectionPool

# Global pool registry keyed by service role.
# Pools are created lazily on first _pool_for(role) call
# and closed by the app's lifespan hook.
_POOLS: dict[str, ConnectionPool] = {}


# Role → conventional per-service env-var defaults.
#
# Each entry encodes the FastAPI-service variant of the DSN-compose path:
# what user to default to, what password env-var to read, and any
# service-specific DSN env-var that pre-empts DATABASE_URL.
#
# Keys match the 14 sync-psycopg services. Adding a new module-API is one
# entry + a one-line thunk in its deps.py.
_SERVICE_REGISTRY: dict[str, dict[str, Any]] = {
    # Default role: voc_orchestrator (reader on most schemas).
    # Single DATABASE_URL override; PG_USER default = voc_orchestrator;
    # password = VOC_PG_ORCHESTRATOR_PASSWORD.
    "voc_orchestrator": {
        "pg_user_default": "voc_orchestrator",
        "role_password_env": "VOC_PG_ORCHESTRATOR_PASSWORD",
        "extra_dsn_envs": (),
    },
    # Module-API services with their own per-role grants. PG_USER default
    # reflects the role granted SELECT on that schema (per migrations).
    "voc_coc_catalog": {
        "pg_user_default": "voc_coc_catalog",
        "role_password_env": "VOC_PG_COC_CATALOG_PASSWORD",
        "extra_dsn_envs": (),
    },
    "voc_hub_org": {
        "pg_user_default": "voc_hub_org",
        "role_password_env": "VOC_PG_HUB_ORG_PASSWORD",
        "extra_dsn_envs": (),
    },
    "voc_request_journey": {
        "pg_user_default": "voc_request_journey",
        "role_password_env": "VOC_PG_REQUEST_JOURNEY_PASSWORD",
        "extra_dsn_envs": (),
    },
    "voc_telephony": {
        "pg_user_default": "voc_telephony",
        "role_password_env": "VOC_PG_TELEPHONY_PASSWORD",
        "extra_dsn_envs": (),
    },
    "voc_case_summary": {
        "pg_user_default": "voc_case_summary",
        "role_password_env": "VOC_PG_CASE_SUMMARY_PASSWORD",
        "extra_dsn_envs": (),
    },
    # Phone Book people-api (spec 210 / C3). voc_people LOGIN role — mig 195
    # grants: full DML on people_profile.*, column-scoped SELECT on
    # people.employee, SELECT on people.hierarchy_v + rbac.user_role.
    "voc_people": {
        "pg_user_default": "voc_people",
        "role_password_env": "VOC_PG_PEOPLE_PASSWORD",
        "extra_dsn_envs": (),
    },
    "voc_adhoc": {
        "pg_user_default": "voc_adhoc",
        "role_password_env": "VOC_PG_ADHOC_PASSWORD",
        # WORKER_DATABASE_URL is the explicit override for adhoc writer-path
        # (matches adhoc_api.deps._adhoc_dsn precedence).
        "extra_dsn_envs": ("WORKER_DATABASE_URL",),
        # adhoc uses PG_ADHOC_USER for the writer DSN user override.
        "pg_user_env": "PG_ADHOC_USER",
    },
    # Services that connect AS voc_orchestrator (their reader role) but
    # pre-check a service-specific URL override env var first. Listed by
    # the service NAME so deps.py thunks read naturally
    # (`fastapi_sync_conn("voc_complaints_reader")`).
    "voc_complaints_reader": {
        "pg_user_default": "voc_orchestrator",
        "role_password_env": "VOC_PG_ORCHESTRATOR_PASSWORD",
        "extra_dsn_envs": ("VOC_ORCHESTRATOR_DATABASE_URL",),
    },
    "voc_social_reader": {
        "pg_user_default": "voc_orchestrator",
        "role_password_env": "VOC_PG_ORCHESTRATOR_PASSWORD",
        "extra_dsn_envs": ("VOC_ORCHESTRATOR_DATABASE_URL",),
    },
    # TrainingAcademy v1 SEE reader (C10). Registry key is semantic; login user is
    # voc_orchestrator because mig-148 voc_academy is NOLOGIN (privilege group
    # only). voc_orchestrator holds SELECT on TrainingAcademy.* + training.* via C1
    # reader fan-out.
    "voc_academy_reader": {
        "pg_user_default": "voc_orchestrator",
        "role_password_env": "VOC_PG_ORCHESTRATOR_PASSWORD",
        "extra_dsn_envs": (),
    },
    # C11 alias: deps.py routes.py imports expect "voc_academy" (v1 contract).
    "voc_academy": {
        "pg_user_default": "voc_orchestrator",
        "role_password_env": "VOC_PG_ORCHESTRATOR_PASSWORD",
        "extra_dsn_envs": (),
    },
}


def _strip_driver_suffix(dsn: str) -> str:
    """Strip asyncpg / psycopg driver markers.

    Mirrors `src/services/specialist_360_api/ctx.py:_strip_driver_suffix`. Some
    .env templates accidentally carry `postgresql+asyncpg://...` because of
    SQLAlchemy-tutorial copy-paste. psycopg parses these as malformed.
    Strip them defensively so we never 500 on a salvageable DSN.
    """
    for suffix in ("+asyncpg", "+psycopg"):
        if suffix in dsn:
            return dsn.replace(suffix, "", 1)
    return dsn


def _resolve_service_dsn(
    role: str,
    *,
    extra_dsn_envs: Iterable[str] = (),
) -> Optional[str]:
    """Resolve the DSN for a FastAPI-service role.

    Precedence (services — differs from sync_db's worker precedence):
      1. Any env var listed in `extra_dsn_envs` (e.g. VOC_ORCHESTRATOR_DATABASE_URL
         for dual-DSN services that pre-empt DATABASE_URL).
      2. `DATABASE_URL` (compose-internal; primary override).
      3. Composed DSN from PG_HOST / PG_PORT / PG_DB / per-role user + password.

    Returns None when no credentials surface; caller raises.
    """
    cfg = _SERVICE_REGISTRY.get(role, {})

    # 1. Service-specific override envs (checked in declared order).
    candidates: tuple[str, ...] = tuple(extra_dsn_envs) or tuple(cfg.get("extra_dsn_envs", ()))
    for env_name in candidates:
        val = os.environ.get(env_name, "").strip()
        if val:
            return _strip_driver_suffix(val)

    # 2. DATABASE_URL (the default for all 14 services on VPS).
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url:
        return _strip_driver_suffix(db_url)

    # 3. Composed DSN. Per-service PG_USER + VOC_PG_<ROLE>_PASSWORD,
    #    falling back to generic PG_PASSWORD (matches every existing helper).
    pg_user_env = cfg.get("pg_user_env") or "PG_USER"
    pg_user_default = cfg.get("pg_user_default") or "voc_orchestrator"
    role_password_env = cfg.get("role_password_env") or "VOC_PG_ORCHESTRATOR_PASSWORD"

    user = os.environ.get(pg_user_env, pg_user_default)
    password = os.environ.get("PG_PASSWORD", "").strip() or os.environ.get(role_password_env, "").strip()
    host = os.environ.get("PG_HOST", "localhost")
    port = os.environ.get("PG_PORT", "5434")
    db = os.environ.get("PG_DB", "voc_control_tower")

    # Only emit a composed DSN if at minimum a password surfaces — otherwise
    # libpq will block on a password prompt in dev. Empty password is
    # acceptable in test/CI with trust auth.
    return f"host={host} port={port} dbname={db} user={user} password={password}"


def _pool_for(role: str) -> ConnectionPool:
    """
    Lazily create and cache a connection pool for the given service role.

    Each pool has:
      - min_size=1: Keep at least one idle connection ready.
      - max_size=env(VOC_CT_POOL_MAX, default 8): Limit concurrent connections.

    Args:
        role: Service role (e.g., 'voc_complaints', 'voc_orchestrator').

    Returns:
        A ConnectionPool instance bound to the role's DSN.
    """
    if role not in _POOLS:
        dsn = _resolve_service_dsn(role)
        if not dsn:
            raise RuntimeError(
                f"Cannot create pool for role={role!r}: no DSN resolved. "
                f"Set DATABASE_URL or VOC_PG_<ROLE>_PASSWORD (+ PG_HOST/PORT/DB)."
            )

        pool_max = int(os.environ.get("VOC_CT_POOL_MAX", "8"))
        pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=pool_max,
            open=True,  # Explicitly open the pool at creation
        )
        _POOLS[role] = pool

    return _POOLS[role]


def fastapi_sync_conn(
    role: str,
    *,
    dsn_override: Optional[str] = None,
    extra_dsn_envs: Iterable[str] = (),
    connect_kwargs: Optional[dict[str, Any]] = None,
) -> Any:
    """Open a fresh sync psycopg connection for a FastAPI service role.

    Args:
        role: One of the keys in `_SERVICE_REGISTRY` (e.g. 'voc_orchestrator',
            'voc_coc_catalog', 'voc_adhoc'). Unknown roles fall back to the
            voc_orchestrator default — but the caller's PG_USER env overrides
            the registry default if set.
        dsn_override: Skip env-var lookups and use this DSN directly. Used
            by unit tests + special-case callers.
        extra_dsn_envs: Override the per-role list of pre-empt env vars.
            Mostly useful in tests or for ad-hoc tooling.
        connect_kwargs: Extra kwargs forwarded to `psycopg.connect()`
            (e.g. `autocommit=True`). Default is `psycopg`'s default.

    Returns:
        psycopg.Connection — caller owns the lifecycle (must call `.close()`
        or use the `fastapi_sync_conn_ctx()` context-manager wrapper below).

    Raises:
        RuntimeError: when DSN resolution yields nothing useful.
    """
    import psycopg  # type: ignore[import]

    dsn = dsn_override if dsn_override is not None else _resolve_service_dsn(role, extra_dsn_envs=extra_dsn_envs)
    if not dsn:
        raise RuntimeError(
            f"No DB credentials resolved for role={role!r} — set DATABASE_URL "
            f"or VOC_PG_<ROLE>_PASSWORD (+ PG_HOST/PORT/DB)."
        )

    kwargs: dict[str, Any] = dict(connect_kwargs) if connect_kwargs else {}
    return psycopg.connect(dsn, **kwargs)


@contextmanager
def fastapi_sync_conn_ctx(
    role: str,
    *,
    dsn_override: Optional[str] = None,
    extra_dsn_envs: Iterable[str] = (),
    connect_kwargs: Optional[dict[str, Any]] = None,
) -> Iterator[psycopg.Connection]:
    """Context-manager wrapper that acquires a connection from the pool and auto-closes it.

    If dsn_override is provided, falls back to creating a bare connection
    (not pooled) for that specific request — useful for tests or special cases.

    This is the canonical shape callers should use. Mirrors the
    `@contextmanager pg_conn():` pattern that every service's deps.py
    currently exposes — so the per-service thunk is a one-liner:

        @contextmanager
        def pg_conn():
            with fastapi_sync_conn_ctx("voc_coc_catalog") as conn:
                yield conn

    Args:
        role: Service role (e.g., 'voc_orchestrator').
        dsn_override: Optional DSN to use instead of looking up the role's DSN.
        extra_dsn_envs: Extra env var names to check (see fastapi_sync_conn).
        connect_kwargs: Additional kwargs to pass to psycopg.connect().

    Yields:
        A psycopg.Connection instance from the pool (or from bare connect if override).
    """
    # If dsn_override is provided, bypass pooling for this request
    # (allows test isolation or special single-shot connections).
    if dsn_override is not None:
        conn = fastapi_sync_conn(
            role,
            dsn_override=dsn_override,
            extra_dsn_envs=extra_dsn_envs,
            connect_kwargs=connect_kwargs,
        )
        try:
            yield conn
        finally:
            try:
                conn.close()
            except Exception:  # pragma: no cover - defensive close
                pass
    elif role in _POOLS:
        # Pool is pre-warmed (app lifespan): acquire from pool.
        with _POOLS[role].connection() as conn:
            yield conn
    else:
        # No pool yet (tests, one-shot scripts): direct connect + manage lifecycle.
        conn = fastapi_sync_conn(
            role,
            extra_dsn_envs=extra_dsn_envs,
            connect_kwargs=connect_kwargs,
        )
        try:
            yield conn
        finally:
            try:
                conn.close()
            except Exception:  # pragma: no cover - defensive close
                pass


def register_service_role(
    role: str,
    *,
    pg_user_default: str,
    role_password_env: str,
    extra_dsn_envs: Iterable[str] = (),
    pg_user_env: str = "PG_USER",
) -> None:
    """Register a new service role at runtime. Useful for tools that
    introduce a new role outside the canonical 14-service registry. Idempotent.
    """
    _SERVICE_REGISTRY[role] = {
        "pg_user_default": pg_user_default,
        "role_password_env": role_password_env,
        "extra_dsn_envs": tuple(extra_dsn_envs),
        "pg_user_env": pg_user_env,
    }


def list_known_service_roles() -> list[str]:
    """Return registered service-role names (for debug + lint tooling)."""
    return sorted(_SERVICE_REGISTRY.keys())


__all__ = [
    "fastapi_sync_conn",
    "fastapi_sync_conn_ctx",
    "register_service_role",
    "list_known_service_roles",
]
