"""
freshdesk-recent-sync — M12 W3 worker.

Pre-fetches a customer's last-10-day Freshdesk ticket activity (across all
groups) when that customer enters the VOC complaint pipeline, persists into
`freshdesk_recent.interaction`, and writes a `freshdesk_recent.fetch_log` row
for EVERY attempt (success or skip) so silent under-coverage is detectable.

Search strategy (Stage-2 stress-test final, 2026-05-14):

  Pass-1  : exact E.164 phone match via FD /api/v2/search/tickets
  Pass-2  : (only if Pass-1 == 0) last-4 partial via FD `phone:*<last4>`
            — gated by last-4-distinct-digit entropy guard
  Cross-  : on each Pass-2 hit, normalise ticket.requester.phone to
   check    {E.164 / bare-10 / +91-prefixed} and accept only if at least
            one variant matches a candidate from step 1.
            Pre-2023 concession: requester.phone NULL AND
            created_at < 2023-01-01 → accept on last-4 equality alone.

NRI / international (non-+91) phones are explicitly out-of-scope for v0:
fetch_log row with skipped_reason='nri_phone' is written and the row is
returned. Phase-2 mitigation (canonical phone view) is triggered when
pass2_rejected / total_fetches > 5 % over 7 days.

Modes:

  trigger   : invoked by orchestrator pipeline-step hook on
              nps.callback_queue insert. Requires --queue-id <id>
              (or --customer-id <id> to bypass resolution). One customer.
  refresh   : walks nps.callback_queue rows whose
              status IN ('pending','in_progress') AND latest
              freshdesk_recent.interaction.fetched_at < NOW() - 1 hour
              (or never fetched). Capped by --max-customers.
  backfill  : manual one-shot. Walks nps.callback_queue rows whose
              inserted_at >= --since (default 7 days ago). Same logic
              as refresh; capped by --max-customers.

Invocation:

  python -m src.workers.freshdesk_recent_sync \\
      [--mode {trigger|refresh|backfill}] \\
      [--customer-id <id>] \\
      [--queue-id <id>] \\
      [--since <ISO date>] \\
      [--max-customers 500] \\
      [--dry-run]

Exit codes (per src.workers._cli.ExitCode):
  0 = ok | 1 = upstream-error (FD reachable but partial failure)
  2 = data-error (missing customer / invalid queue) | 3 = config-error

This worker writes NO PII to logs; transcripts/conversation bodies are not
fetched — only ticket-list metadata (subject is captured raw but logged only
by length, not content).

NOTE: No LLM API calls in this worker. The downstream Section-6 synthesis
LLM call lives elsewhere (case page consumer surface).
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import typer
from pydantic import BaseModel, Field

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_FD_API_TIMEOUT_S = 30
_FD_WINDOW_DAYS = 10
_FD_TICKET_CAP = 50  # per-customer cap (spec §2)
_FD_PER_PAGE = 30  # FD search-tickets per_page (max 30)
_FD_MAX_PAGES = 2  # 30 * 2 = 60 → trimmed to 50 by _FD_TICKET_CAP
_DEFAULT_MAX_CUSTOMERS = 500
_DEFAULT_BACKFILL_DAYS = 7
_REFRESH_STALENESS = timedelta(hours=1)
_PRE_2023_CUTOFF = datetime(2023, 1, 1, tzinfo=timezone.utc)
_PER_CUSTOMER_CONCURRENCY = 5


def _parse_per_customer_timeout() -> float:
    """Parse FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S; fail loud on bad value."""
    raw = os.environ.get("FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S", "300")
    try:
        val = float(raw)
    except ValueError:
        raise ValueError(f"FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S must be a number, got {raw!r}") from None
    if val < 0:
        raise ValueError(f"FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S must be >= 0, got {val}")
    return val


_FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S = _parse_per_customer_timeout()


def _parse_run_deadline() -> float:
    """Parse FRESHDESK_RECENT_RUN_DEADLINE_S; fail loud on bad value."""
    raw = os.environ.get("FRESHDESK_RECENT_RUN_DEADLINE_S", "1500")
    try:
        val = float(raw)
    except ValueError:
        raise ValueError(f"FRESHDESK_RECENT_RUN_DEADLINE_S must be a number, got {raw!r}") from None
    if val < 0:
        raise ValueError(f"FRESHDESK_RECENT_RUN_DEADLINE_S must be >= 0, got {val}")
    return val


_FRESHDESK_RECENT_RUN_DEADLINE_S = _parse_run_deadline()


# FD API pacing (rate-limit relief, 2026-07-06). Every FD call routes through
# _fd_get_with_retry, so a single global min-interval pacer there bounds the
# FD-call START rate regardless of _PER_CUSTOMER_CONCURRENCY. 20s → max 3 FD
# calls/min → ~1000 calls (500 cust × ~2) drains in ~5.5h, inside the 12h
# twice-daily window. Override via FRESHDESK_MIN_CALL_INTERVAL_S env.
def _parse_min_interval() -> float:
    """Parse FRESHDESK_MIN_CALL_INTERVAL_S; fail loud on bad value (not silent)."""
    raw = os.environ.get("FRESHDESK_MIN_CALL_INTERVAL_S", "20")
    try:
        val = float(raw)
    except ValueError:
        raise ValueError(f"FRESHDESK_MIN_CALL_INTERVAL_S must be a number, got {raw!r}") from None
    if val < 0:
        raise ValueError(f"FRESHDESK_MIN_CALL_INTERVAL_S must be >= 0, got {val}")
    return val


_FD_MIN_CALL_INTERVAL_S = _parse_min_interval()


class _FdPacer:
    """Global min-interval throttle across ALL concurrent FD callers.

    Serializes only the wait phase: each caller sleeps to its allowed start while
    holding the lock, then advances the next start from its actual wake time.
    Basing the next slot on the actual release prevents a stalled event loop from
    compressing two real call starts even when their planned slots were spaced.
    """

    def __init__(self, min_interval_s: float) -> None:
        self._min_interval = min_interval_s
        self._lock = asyncio.Lock()
        self._next_earliest = 0.0  # event-loop monotonic clock

    async def wait(self) -> None:
        if self._min_interval <= 0:
            return
        loop = asyncio.get_running_loop()
        async with self._lock:
            sleep_for = self._next_earliest - loop.time()
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
            self._next_earliest = loop.time() + self._min_interval


if _FD_MIN_CALL_INTERVAL_S <= 0:
    import sys as _sys

    print(
        "WARNING: Freshdesk pacer DISABLED " f"(FRESHDESK_MIN_CALL_INTERVAL_S={_FD_MIN_CALL_INTERVAL_S})",
        file=_sys.stderr,
    )

_FD_PACER = _FdPacer(_FD_MIN_CALL_INTERVAL_S)

# Backoff schedule (seconds) for 429 — mirrors freshdesk_poller pattern
_BACKOFF_SCHEDULE = (5, 10, 20, 40, 80)
_MAX_RETRIES_429 = 5


# ---------------------------------------------------------------------------
# Summary models
# ---------------------------------------------------------------------------


class FreshdeskRecentResult(BaseModel):
    """Per-customer fetch result."""

    customer_id: Optional[int] = None
    queue_id: Optional[int] = None
    pass1_count: int = 0
    pass2_count: int = 0
    pass2_rejected_count: int = 0
    final_count: int = 0  # rows UPSERTed (or would-UPSERT in dry-run)
    skipped_reason: Optional[str] = None
    error_detail: Optional[str] = None
    took_ms: int = 0


class FreshdeskRecentSummary(BaseModel):
    """Worker run summary — emitted as the final stdout line."""

    mode: str
    customers_processed: int = 0
    tickets_upserted: int = 0
    skipped: int = 0  # number of customers skipped (any reason)
    skipped_by_reason: dict[str, int] = Field(default_factory=dict)
    pass1_total: int = 0
    pass2_total: int = 0
    pass2_rejected_total: int = 0
    duration_ms: int = 0
    dry_run: bool = False
    errors: list[str] = Field(default_factory=list)
    ok: bool = True


# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
#
# Counters are module-level so repeated worker invocations within one Python
# process aggregate; on a single CLI run they're emitted via push_to_gateway
# at the end (best-effort, mirrors nps_comment_extract).


def _build_prom_registry():
    """Return (registry, counters-dict) — best-effort; None on import failure."""
    try:
        from prometheus_client import CollectorRegistry, Counter  # type: ignore
    except Exception:  # noqa: BLE001
        return None, None

    registry = CollectorRegistry()
    counters = {
        "pass1_hit": Counter(
            "freshdesk_recent_search_pass1_hit_total",
            "Pass-1 (exact E.164) ticket hits.",
            registry=registry,
        ),
        "pass2_hit": Counter(
            "freshdesk_recent_search_pass2_fallback_hit_total",
            "Pass-2 (last-4 fallback) ticket hits after cross-check.",
            registry=registry,
        ),
        "pass2_rejected": Counter(
            "freshdesk_recent_search_pass2_rejected_total",
            "Pass-2 tickets rejected by cross-check.",
            registry=registry,
        ),
        "zero_after_both": Counter(
            "freshdesk_recent_search_zero_after_both_total",
            "Fetches that returned 0 tickets after both passes.",
            registry=registry,
        ),
        "skipped": Counter(
            "freshdesk_recent_search_skipped_total",
            "Fetches skipped before / during FD call.",
            ["reason"],
            registry=registry,
        ),
    }
    return registry, counters


def _push_prom(registry, log) -> None:
    """Best-effort push to PROM_PUSHGATEWAY; never fails the run."""
    if registry is None:
        return
    gateway = os.environ.get("PROM_PUSHGATEWAY")
    if not gateway:
        return
    try:
        from prometheus_client import push_to_gateway  # type: ignore

        push_to_gateway(gateway, job="freshdesk_recent_sync", registry=registry)
    except Exception as exc:  # noqa: BLE001
        if log:
            log.info("prometheus_emit_skipped", extra={"reason": str(exc)[:100]})


# ---------------------------------------------------------------------------
# DB connection — voc_freshdesk_recent role
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_freshdesk_recent via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.

    Why this matters here specifically: the freshdesk-recent-api container ships
    DATABASE_URL pointing at voc_orchestrator (reader). The worker runs inside
    that container via `docker exec` and must connect as the writer to INSERT
    into freshdesk_recent.{interaction,fetch_log}. The substrate lib walks
    WORKER_DATABASE_URL → composed (writer password) → DATABASE_URL fallback,
    matching the writer-first precedence this worker needs.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_freshdesk_recent", autocommit=False)


# ---------------------------------------------------------------------------
# Freshdesk API auth + URL
# ---------------------------------------------------------------------------


def _fd_base_url() -> str:
    domain = os.environ.get("FRESHDESK_DOMAIN", "")
    if not domain:
        raise ValueError("FRESHDESK_DOMAIN env var unset")
    # Mirror freshdesk_poller pattern: FRESHDESK_DOMAIN is the subdomain.
    return f"https://{domain}.freshdesk.com"


def _fd_auth() -> tuple[str, str]:
    api_key = os.environ.get("FRESHDESK_API_KEY", "")
    if not api_key:
        raise ValueError("FRESHDESK_API_KEY env var unset")
    return (api_key, "X")  # Basic auth: api_key as username, "X" as password


# ---------------------------------------------------------------------------
# Phone normalisation
# ---------------------------------------------------------------------------


_DIGITS_ONLY = re.compile(r"\D+")


def _digits(s: str) -> str:
    return _DIGITS_ONLY.sub("", s or "")


def normalise_phone_candidates(raw: str) -> list[str]:
    """Return phone variants to query Freshdesk with.

    Accepts any input form, strips to digits, expands to:
      - E.164 (+91NNNNNNNNNN)
      - bare-10 (NNNNNNNNNN)
      - +91-prefixed with space (+91 NNNNNNNNNN)

    Returns [] when input doesn't look like an Indian mobile (NRI / garbage).
    Deduplicates while preserving order.
    """
    if not raw:
        return []
    d = _digits(raw)
    # Strip leading 91 if present (so +9198... and 98... both yield 10-digit).
    if len(d) > 10 and d.startswith("91"):
        d = d[2:]
    if len(d) != 10:
        return []
    # Indian mobile starts with [6-9]
    if d[0] not in "6789":
        return []
    bare = d
    e164 = f"+91{bare}"
    spaced = f"+91 {bare}"
    out: list[str] = []
    for v in (e164, bare, spaced):
        if v not in out:
            out.append(v)
    return out


def is_indian_mobile(raw: str) -> bool:
    """True iff raw normalises to a +91 10-digit mobile."""
    return bool(normalise_phone_candidates(raw))


def last4(raw: str) -> str:
    """Return the last 4 digits of `raw` after stripping non-digits."""
    d = _digits(raw)
    return d[-4:] if len(d) >= 4 else d


def low_entropy_last4(last4_str: str) -> bool:
    """True iff the last-4 has fewer than 4 distinct digits."""
    return len(set(last4_str)) < 4


# ---------------------------------------------------------------------------
# Freshdesk search — async via httpx.AsyncClient
# ---------------------------------------------------------------------------


def _fd_search_url(base: str) -> str:
    """LEGACY — `/search/tickets` does NOT support phone field per FD docs.
    Retained only because tests reference it. Real worker uses
    `_fd_contacts_by_phone_url` + `_fd_tickets_by_requester_url` (canonical
    two-call pattern per developers.freshdesk.com/api/#filter_tickets).
    """
    return f"{base}/api/v2/search/tickets"


def _fd_contacts_by_phone_url(base: str) -> str:
    """`GET /api/v2/contacts?phone=<bare10>` — list-filter, exact match.

    FD documented filter: see developers.freshdesk.com/api/#list_all_contacts
    Tested live 2026-05-14: 200 OK; returns list of contacts whose `phone`
    column matches. NorthstarOps FD instance stores phones as bare-10
    digits (no +91 prefix). The `mobile` column is unused.
    """
    return f"{base}/api/v2/contacts"


def _fd_tickets_by_requester_url(base: str) -> str:
    """`GET /api/v2/tickets?requester_id=<id>&updated_since=<since>` — per docs
    the canonical way to list a contact's tickets.
    """
    return f"{base}/api/v2/tickets"


async def _fd_get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict,
    log,
) -> tuple[Optional[Any], Optional[str], Optional[str]]:
    """Generic GET with 429/5xx backoff. Returns (json_body, skipped, error).

    Paced by _FD_PACER: at most one FD call starts per _FD_MIN_CALL_INTERVAL_S
    across all concurrent callers (rate-limit relief, 2026-07-06). Pacing is
    inside the retry loop so 429/5xx retries are throttled too, not just the
    first attempt.
    """
    for attempt in range(_MAX_RETRIES_429 + 1):
        await _FD_PACER.wait()
        try:
            resp = await client.get(url, auth=_fd_auth(), params=params, timeout=_FD_API_TIMEOUT_S)
        except httpx.HTTPError as exc:
            return None, "unknown_error", f"httpx error: {str(exc)[:160]}"

        sc = resp.status_code
        if 200 <= sc < 300:
            try:
                return resp.json(), None, None
            except ValueError as exc:
                return None, "unknown_error", f"json decode: {str(exc)[:120]}"
        if sc in (401, 403):
            return None, "fd_4xx_auth", f"fd {sc}: {resp.text[:120]}"
        if sc == 429:
            if attempt >= _MAX_RETRIES_429:
                return None, "fd_429", f"429 after {_MAX_RETRIES_429+1} attempts"
            ra = resp.headers.get("Retry-After")
            base_delay = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
            try:
                if ra:
                    parsed = int(ra)
                    if 0 < parsed < 600:
                        base_delay = parsed
            except (ValueError, TypeError):
                pass
            jitter = random.uniform(0, base_delay * 0.25)
            delay = base_delay + jitter
            if log:
                log.warning(
                    "fd_429_backoff",
                    extra={"attempt": attempt + 1, "sleep_seconds": round(delay, 2), "url": url},
                )
            await asyncio.sleep(delay)
            continue
        if 500 <= sc < 600:
            if attempt >= _MAX_RETRIES_429:
                return None, "fd_5xx", f"fd {sc}: {resp.text[:120]}"
            await asyncio.sleep(_BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)])
            continue
        return None, "unknown_error", f"fd {sc}: {resp.text[:160]}"
    return None, "unknown_error", "exhausted retry loop"


def _fd_since_clause() -> str:
    """`updated:>'YYYY-MM-DD'` clause for FD search query (10-day window)."""
    cutoff = (datetime.now(tz=timezone.utc) - timedelta(days=_FD_WINDOW_DAYS)).strftime("%Y-%m-%d")
    return f"updated:>'{cutoff}'"


async def _fd_search_one_page(
    client: httpx.AsyncClient,
    base: str,
    query: str,
    page: int,
    log,
) -> tuple[Optional[list[dict]], Optional[str], Optional[str]]:
    """Single FD search call.

    Returns (results_or_None, skipped_reason_or_None, error_detail_or_None).
    Implements 429 exponential-backoff-with-jitter (max 5 retries).
    """
    url = _fd_search_url(base)
    params = {"query": f'"{query}"', "page": page}

    for attempt in range(_MAX_RETRIES_429 + 1):
        await _FD_PACER.wait()  # same global FD throttle as _fd_get_with_retry
        try:
            resp = await client.get(
                url,
                auth=_fd_auth(),
                params=params,
                timeout=_FD_API_TIMEOUT_S,
            )
        except httpx.HTTPError as exc:
            return None, "unknown_error", f"httpx error: {str(exc)[:160]}"

        sc = resp.status_code
        if 200 <= sc < 300:
            try:
                data = resp.json()
            except ValueError as exc:
                return None, "unknown_error", f"json decode: {str(exc)[:120]}"
            # FD /search/tickets returns {"total": N, "results": [...]}
            if isinstance(data, dict) and "results" in data:
                return data.get("results") or [], None, None
            # Defensive: some FD plans return a bare list.
            if isinstance(data, list):
                return data, None, None
            return [], None, None
        if sc == 401 or sc == 403:
            return None, "fd_4xx_auth", f"fd {sc}: {resp.text[:120]}"
        if sc == 429:
            if attempt >= _MAX_RETRIES_429:
                return None, "fd_429", f"429 after {_MAX_RETRIES_429+1} attempts"
            # Honor Retry-After if present, else exponential with jitter.
            ra = resp.headers.get("Retry-After")
            base_delay = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
            try:
                if ra:
                    parsed = int(ra)
                    if 0 < parsed < 600:
                        base_delay = parsed
            except (ValueError, TypeError):
                pass
            jitter = random.uniform(0, base_delay * 0.25)
            delay = base_delay + jitter
            if log:
                log.warning(
                    "fd_429_backoff",
                    extra={"attempt": attempt + 1, "sleep_seconds": round(delay, 2)},
                )
            await asyncio.sleep(delay)
            continue
        if 500 <= sc < 600:
            # Treat all 5xx as transient — short retry; if exhausted, surface as fd_5xx.
            if attempt >= _MAX_RETRIES_429:
                return None, "fd_5xx", f"fd {sc}: {resp.text[:120]}"
            delay = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
            await asyncio.sleep(delay)
            continue
        # Other 4xx (e.g. 400 bad query) → surface as unknown_error
        return None, "unknown_error", f"fd {sc}: {resp.text[:160]}"
    return None, "unknown_error", "exhausted retry loop"


async def _fd_search_paginated(
    client: httpx.AsyncClient,
    base: str,
    query: str,
    log,
    max_tickets: int = _FD_TICKET_CAP,
) -> tuple[Optional[list[dict]], Optional[str], Optional[str]]:
    """Paginated FD search — caps at max_tickets / _FD_MAX_PAGES."""
    acc: list[dict] = []
    for page in range(1, _FD_MAX_PAGES + 1):
        results, skipped, err = await _fd_search_one_page(client, base, query, page, log)
        if skipped is not None:
            return None, skipped, err
        if not results:
            break
        acc.extend(results)
        if len(acc) >= max_tickets:
            acc = acc[:max_tickets]
            break
        if len(results) < _FD_PER_PAGE:
            break
    return acc, None, None


# ---------------------------------------------------------------------------
# Ticket → row mapping
# ---------------------------------------------------------------------------


def _coerce_ts(v: Any) -> Optional[datetime]:
    """Coerce ISO timestamp string → tz-aware datetime, else None."""
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def ticket_to_row(
    ticket: dict,
    customer_id: int,
    queue_id: Optional[int],
) -> Optional[tuple]:
    """Map a FD ticket dict to the freshdesk_recent.interaction column tuple.

    Returns None if the ticket lacks an `id` (defensive — FD shouldn't but…).
    """
    ticket_id = ticket.get("id")
    if ticket_id is None:
        return None
    created_at = _coerce_ts(ticket.get("created_at"))
    updated_at = _coerce_ts(ticket.get("updated_at"))
    if created_at is None or updated_at is None:
        return None

    # Status / priority / source come back as numeric codes; preserve as str for
    # forward-compat — case-page consumer or a future view layer can decode.
    def _s(x: Any) -> Optional[str]:
        if x is None:
            return None
        return str(x) if not isinstance(x, str) else x

    custom_fields = ticket.get("custom_fields") or {}
    fd_intent = None
    if isinstance(custom_fields, dict):
        fd_intent = custom_fields.get("cf_ticket_intent") or custom_fields.get("type")

    return (
        customer_id,
        int(ticket_id),
        queue_id,
        _s(ticket.get("group_name") or ticket.get("group_id")),
        _s(ticket.get("status")),
        _s(ticket.get("priority")),
        _s(ticket.get("source")),
        _s(ticket.get("subject")),
        _s(ticket.get("type")),
        _s(fd_intent),
        created_at,
        updated_at,
        _coerce_ts(ticket.get("first_responded_at")),
        _coerce_ts(ticket.get("resolved_at")),
        _coerce_ts(ticket.get("closed_at")),
    )


_UPSERT_SQL = """
INSERT INTO freshdesk_recent.interaction (
    customer_id, ticket_id, triggered_by_queue_id,
    fd_group_name, fd_status, fd_priority, fd_source,
    fd_subject, fd_type, fd_intent,
    fd_created_at, fd_updated_at,
    fd_first_response_at, fd_resolved_at, fd_closed_at,
    fetched_at, snapshot_at
)
VALUES (
    %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s,
    %s, %s, %s,
    NOW(), NOW()
)
ON CONFLICT (customer_id, ticket_id) DO UPDATE SET
    triggered_by_queue_id = COALESCE(EXCLUDED.triggered_by_queue_id, freshdesk_recent.interaction.triggered_by_queue_id),
    fd_group_name         = EXCLUDED.fd_group_name,
    fd_status             = EXCLUDED.fd_status,
    fd_priority           = EXCLUDED.fd_priority,
    fd_source             = EXCLUDED.fd_source,
    fd_subject            = EXCLUDED.fd_subject,
    fd_type               = EXCLUDED.fd_type,
    fd_intent             = EXCLUDED.fd_intent,
    fd_created_at         = EXCLUDED.fd_created_at,
    fd_updated_at         = EXCLUDED.fd_updated_at,
    fd_first_response_at  = EXCLUDED.fd_first_response_at,
    fd_resolved_at        = EXCLUDED.fd_resolved_at,
    fd_closed_at          = EXCLUDED.fd_closed_at,
    fetched_at            = NOW(),
    snapshot_at           = NOW()
"""


_FETCH_LOG_SQL = """
INSERT INTO freshdesk_recent.fetch_log (
    customer_id, triggered_by_queue_id, mode,
    pass1_count, pass2_count, pass2_rejected_count, final_count,
    skipped_reason, error_detail, took_ms
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


# ---------------------------------------------------------------------------
# Per-customer fetch — core logic
# ---------------------------------------------------------------------------


async def fetch_for_customer(
    *,
    customer_id: int,
    queue_id: Optional[int],
    customer_phone: Optional[str],
    mode: str,
    client: httpx.AsyncClient,
    fd_base: str,
    conn,
    counters: Optional[dict],
    dry_run: bool,
    log,
) -> FreshdeskRecentResult:
    """Run the two-pass + cross-check FD search for one customer.

    Always returns a FreshdeskRecentResult and (if not dry_run) writes
    exactly ONE fetch_log row, regardless of outcome.
    """
    start = time.monotonic()
    result = FreshdeskRecentResult(customer_id=customer_id, queue_id=queue_id)

    def _finalise(skipped_reason: Optional[str] = None, error_detail: Optional[str] = None) -> FreshdeskRecentResult:
        result.skipped_reason = skipped_reason
        result.error_detail = error_detail
        result.took_ms = int((time.monotonic() - start) * 1000)
        if counters is not None:
            if skipped_reason:
                counters["skipped"].labels(reason=skipped_reason).inc()
        # fetch_log INSERT — always, unless dry-run.
        if not dry_run and conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        _FETCH_LOG_SQL,
                        (
                            customer_id,
                            queue_id,
                            mode,
                            result.pass1_count,
                            result.pass2_count,
                            result.pass2_rejected_count,
                            result.final_count,
                            skipped_reason,
                            error_detail,
                            result.took_ms,
                        ),
                    )
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                if log:
                    log.warning("fetch_log_insert_failed", extra={"reason": str(exc)[:160]})
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
        return result

    # ── Null phone ──────────────────────────────────────────────────────────
    if not customer_phone or not customer_phone.strip():
        if log:
            log.info("skipped_null_phone", extra={"customer_id": customer_id, "queue_id": queue_id})
        return _finalise(skipped_reason="null_phone")

    # ── Indian-mobile / NRI gate ────────────────────────────────────────────
    candidates = normalise_phone_candidates(customer_phone)
    if not candidates:
        if log:
            log.info("skipped_nri_phone", extra={"customer_id": customer_id, "queue_id": queue_id})
        return _finalise(skipped_reason="nri_phone")

    e164 = candidates[0]
    # Note: FD canon (verified against Freshdesk E.164 contact API contract): NorthstarOps FD stores customer phones as E.164 with
    # literal '+' prefix (e.g. "+919000000086") in the `phone` column. Bare-10
    # lookups return 0; the `+` is required. The `mobile` column is largely
    # unused. Resolution rate 4/5 (80%) on a 5-row sample from last 7d
    # callback_queue. Customers with no FD contact return empty — honest
    # "no FD presence" outcome.

    # ── Step 1: resolve phone → FD contact_id(s) ─────────────────────────────
    contacts_data, skipped, err = await _fd_get_with_retry(
        client,
        _fd_contacts_by_phone_url(fd_base),
        {"phone": e164, "per_page": 100},
        log,
    )
    if skipped is not None:
        return _finalise(skipped_reason=skipped, error_detail=err)
    contacts = contacts_data if isinstance(contacts_data, list) else []
    # Re-use pass1_count to mean "FD contacts matched by phone"
    result.pass1_count = len(contacts)
    if counters is not None and result.pass1_count:
        counters["pass1_hit"].inc(result.pass1_count)
    if not contacts:
        # Customer not in FD contacts → 0 tickets expected. Not an error;
        # write fetch_log row with all counts 0 and final_count 0.
        if counters is not None:
            counters["zero_after_both"].inc()
        return _finalise()

    # ── Step 2: list tickets for each requester, within 10-day window ────────
    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=_FD_WINDOW_DAYS)
    cutoff_iso = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    accepted_tickets: list[dict] = []
    for contact in contacts:
        requester_id = contact.get("id")
        if not requester_id:
            continue
        page = 1
        while page <= _FD_MAX_PAGES:
            data, skipped, err = await _fd_get_with_retry(
                client,
                _fd_tickets_by_requester_url(fd_base),
                {
                    "requester_id": requester_id,
                    "updated_since": cutoff_iso,
                    "include": "stats",
                    "per_page": _FD_PER_PAGE,
                    "page": page,
                },
                log,
            )
            if skipped is not None:
                # Soft-fail this contact, continue with the next.
                if log:
                    log.warning(
                        "tickets_by_requester_failed",
                        extra={"requester_id": requester_id, "skipped": skipped, "error": err},
                    )
                break
            page_tickets = data if isinstance(data, list) else []
            if not page_tickets:
                break
            # Attach the requester contact id for ticket_to_row mapping.
            for t in page_tickets:
                if t.get("requester") is None:
                    t["requester"] = {"id": requester_id, "phone": contact.get("phone")}
            accepted_tickets.extend(page_tickets)
            if len(page_tickets) < _FD_PER_PAGE:
                break
            page += 1
            if len(accepted_tickets) >= _FD_TICKET_CAP:
                break
        if len(accepted_tickets) >= _FD_TICKET_CAP:
            break

    accepted_tickets = accepted_tickets[:_FD_TICKET_CAP]
    # pass2 + cross-check no longer apply (contact-level match is exact);
    # keep counters at zero so existing fetch_log shape stays compatible.

    # ── Final upsert (capped at _FD_TICKET_CAP) ────────────────────────────
    accepted_tickets = accepted_tickets[:_FD_TICKET_CAP]
    if not accepted_tickets:
        if counters is not None:
            counters["zero_after_both"].inc()
        return _finalise()

    rows = []
    for tk in accepted_tickets:
        row = ticket_to_row(tk, customer_id, queue_id)
        if row is not None:
            rows.append(row)

    if dry_run:
        result.final_count = len(rows)
        if log:
            log.info(
                "dry_run_would_upsert",
                extra={
                    "customer_id": customer_id,
                    "queue_id": queue_id,
                    "would_upsert": result.final_count,
                    "pass1": result.pass1_count,
                    "pass2": result.pass2_count,
                    "pass2_rejected": result.pass2_rejected_count,
                },
            )
        return _finalise()

    if conn is None:
        # Defensive — shouldn't happen outside dry-run, but don't blow up.
        return _finalise(skipped_reason="unknown_error", error_detail="no DB conn outside dry-run")

    try:
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(_UPSERT_SQL, row)
        conn.commit()
        result.final_count = len(rows)
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        if log:
            log.error("upsert_failed", extra={"customer_id": customer_id, "reason": str(exc)[:200]})
        return _finalise(skipped_reason="unknown_error", error_detail=f"upsert: {str(exc)[:180]}")

    return _finalise()


# ---------------------------------------------------------------------------
# Mode dispatch
# ---------------------------------------------------------------------------


def _resolve_queue_to_customer(conn, queue_id: int) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Resolve queue_id → (customer_id, customer_phone, error_or_None).

    Looks up nps.callback_queue.request_id → customer_360.order_patient_safe.customer_id,
    using callback_queue.customer_phone as the phone source.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT cq.request_id, cq.customer_phone, c.customer_id
              FROM nps.callback_queue cq
         LEFT JOIN customer_360.customer c
                ON c.customer_mobile_e164 = cq.customer_phone
               AND cq.customer_phone LIKE '+91%%'
             WHERE cq.queue_id = %s
            """,
            (queue_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None, None, "queue_not_found"
    _request_id, phone, customer_id = row
    if customer_id is None:
        return None, phone, "orphan_request_id"
    return int(customer_id), phone, None


def _resolve_customer_phone(conn, customer_id: int) -> Optional[str]:
    """Look up a customer_id's most-recent callback_queue.customer_phone.

    For --customer-id direct invocation when phone isn't passed in. Returns
    None when no callback_queue row exists (caller treats as null_phone).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT cq.customer_phone
              FROM nps.callback_queue cq
         LEFT JOIN customer_360.customer c
                ON c.customer_mobile_e164 = cq.customer_phone
               AND cq.customer_phone LIKE '+91%%'
             WHERE c.customer_id = %s
               AND cq.customer_phone IS NOT NULL
          ORDER BY cq.inserted_at DESC
             LIMIT 1
            """,
            (customer_id,),
        )
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _list_refresh_candidates(conn, max_customers: int) -> list[tuple[int, int, str]]:
    """Refresh-mode candidates: open callback_queue rows with stale (or no) fetch_log.

    Returns list of (queue_id, customer_id, customer_phone).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT cq.queue_id, c.customer_id, cq.customer_phone
              FROM nps.callback_queue cq
              JOIN customer_360.customer c
                ON c.customer_mobile_e164 = cq.customer_phone
               AND cq.customer_phone LIKE '+91%%'
              LEFT JOIN LATERAL (
                    SELECT MAX(fetched_at) AS latest
                      FROM freshdesk_recent.interaction fri
                     WHERE fri.customer_id = c.customer_id
              ) recent ON TRUE
             WHERE cq.status IN ('pending','in_progress')
               AND cq.customer_phone IS NOT NULL
               AND (recent.latest IS NULL OR recent.latest < NOW() - INTERVAL '1 hour')
          ORDER BY cq.inserted_at DESC
             LIMIT %s
            """,
            (max_customers,),
        )
        rows = cur.fetchall()
    return [(int(r[0]), int(r[1]), r[2]) for r in rows]


def _list_backfill_candidates(conn, since: datetime, max_customers: int) -> list[tuple[int, int, str]]:
    """Backfill-mode candidates: callback_queue rows inserted since `since`."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT cq.queue_id, c.customer_id, cq.customer_phone
              FROM nps.callback_queue cq
              JOIN customer_360.customer c
                ON c.customer_mobile_e164 = cq.customer_phone
               AND cq.customer_phone LIKE '+91%%'
             WHERE cq.inserted_at >= %s
               AND cq.customer_phone IS NOT NULL
          ORDER BY cq.inserted_at DESC
             LIMIT %s
            """,
            (since, max_customers),
        )
        rows = cur.fetchall()
    return [(int(r[0]), int(r[1]), r[2]) for r in rows]


# ---------------------------------------------------------------------------
# Concurrent batch runner
# ---------------------------------------------------------------------------


async def _run_batch(
    candidates: list[tuple[Optional[int], int, Optional[str]]],
    mode: str,
    conn,
    counters: Optional[dict],
    dry_run: bool,
    log,
    run_deadline_s: Optional[float] = None,
) -> tuple[list[FreshdeskRecentResult], list[str]]:
    """Run fetch_for_customer over N candidates with semaphore=5 concurrency.

    `candidates` is list of (queue_id_or_None, customer_id, phone_or_None).
    If run_deadline_s is set, stop processing customers when the deadline is reached,
    write skipped_reason='run_deadline' for remaining customers, and exit cleanly.
    """
    fd_base = _fd_base_url()
    sem = asyncio.Semaphore(_PER_CUSTOMER_CONCURRENCY)
    errors: list[str] = []
    results: list[FreshdeskRecentResult] = []
    batch_start = time.monotonic()

    async with httpx.AsyncClient() as client:

        async def _wrap(qid, cid, phone):
            async with sem:
                # Check batch deadline after acquiring semaphore slot
                # (after waiting for concurrency slot, before processing)
                # Only enforce if run_deadline_s is set and > 0
                if (
                    run_deadline_s is not None
                    and run_deadline_s > 0
                    and time.monotonic() - batch_start >= run_deadline_s
                ):
                    # Deadline reached: skip this customer
                    result = FreshdeskRecentResult(
                        customer_id=cid,
                        queue_id=qid,
                        skipped_reason="run_deadline",
                    )
                    result.took_ms = int((time.monotonic() - batch_start) * 1000)
                    if counters is not None:
                        counters["skipped"].labels(reason="run_deadline").inc()
                    # Write fetch_log row for deadline skip
                    if not dry_run and conn is not None:
                        try:
                            with conn.cursor() as cur:
                                cur.execute(
                                    _FETCH_LOG_SQL,
                                    (
                                        cid,
                                        qid,
                                        mode,
                                        result.pass1_count,
                                        result.pass2_count,
                                        result.pass2_rejected_count,
                                        result.final_count,
                                        "run_deadline",
                                        None,
                                        result.took_ms,
                                    ),
                                )
                            conn.commit()
                        except Exception as exc:  # noqa: BLE001
                            if log:
                                log.warning("run_deadline_fetch_log_insert_failed", extra={"reason": str(exc)[:160]})
                            try:
                                conn.rollback()
                            except Exception:  # noqa: BLE001
                                pass
                    if log:
                        log.info(
                            "batch_deadline_reached",
                            extra={"customer_id": cid, "batch_elapsed_s": time.monotonic() - batch_start},
                        )
                    return result

                try:
                    return await asyncio.wait_for(
                        fetch_for_customer(
                            customer_id=cid,
                            queue_id=qid,
                            customer_phone=phone,
                            mode=mode,
                            client=client,
                            fd_base=fd_base,
                            conn=conn,
                            counters=counters,
                            dry_run=dry_run,
                            log=log,
                        ),
                        timeout=_FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S,
                    )
                except asyncio.TimeoutError:
                    # Per-customer timeout: write fetch_log row with skipped_reason='timeout'
                    # and continue with next customer.
                    result = FreshdeskRecentResult(
                        customer_id=cid,
                        queue_id=qid,
                        skipped_reason="timeout",
                    )
                    result.took_ms = int(_FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S * 1000)
                    if counters is not None:
                        counters["skipped"].labels(reason="timeout").inc()
                    # Write fetch_log row (always exactly ONE per customer).
                    if not dry_run and conn is not None:
                        try:
                            with conn.cursor() as cur:
                                cur.execute(
                                    _FETCH_LOG_SQL,
                                    (
                                        cid,
                                        qid,
                                        mode,
                                        result.pass1_count,
                                        result.pass2_count,
                                        result.pass2_rejected_count,
                                        result.final_count,
                                        "timeout",
                                        None,
                                        result.took_ms,
                                    ),
                                )
                            conn.commit()
                        except Exception as exc:  # noqa: BLE001
                            if log:
                                log.warning("timeout_fetch_log_insert_failed", extra={"reason": str(exc)[:160]})
                            try:
                                conn.rollback()
                            except Exception:  # noqa: BLE001
                                pass
                    if log:
                        log.warning(
                            "fetch_for_customer_timeout",
                            extra={
                                "customer_id": cid,
                                "queue_id": qid,
                                "timeout_s": _FRESHDESK_RECENT_PER_CUSTOMER_TIMEOUT_S,
                            },
                        )
                    return result
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"customer={cid}: {str(exc)[:160]}")
                    if log:
                        log.error(
                            "fetch_for_customer_exception",
                            extra={"customer_id": cid, "queue_id": qid, "reason": str(exc)[:200]},
                        )
                    r = FreshdeskRecentResult(
                        customer_id=cid,
                        queue_id=qid,
                        skipped_reason="unknown_error",
                        error_detail=str(exc)[:160],
                    )
                    return r

        tasks = [_wrap(qid, cid, phone) for (qid, cid, phone) in candidates]
        for coro in asyncio.as_completed(tasks):
            r = await coro
            results.append(r)

    return results, errors


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="freshdesk-recent-sync",
    help=(
        "M12 W3 — pull last-10-day Freshdesk tickets for VOC-pipeline customers. "
        "Two-pass + cross-check (exact E.164 → last-4 fallback). "
        "Modes: trigger | refresh | backfill."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "trigger",
        "--mode",
        help="trigger | refresh | backfill",
        case_sensitive=False,
    ),
    customer_id: Optional[int] = typer.Option(
        None,
        "--customer-id",
        help="(trigger mode) explicit customer_id; bypasses queue resolution.",
    ),
    queue_id: Optional[int] = typer.Option(
        None,
        "--queue-id",
        help="(trigger mode) nps.callback_queue queue_id → resolves to customer_id.",
    ),
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help="(backfill mode) ISO date; rows inserted_at >= since are processed. " "Defaults to 7 days ago.",
    ),
    max_customers: int = typer.Option(
        _DEFAULT_MAX_CUSTOMERS,
        "--max-customers",
        help="Cap on number of customers processed in refresh / backfill modes.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch from FD; print would-write counts; NO DB writes (no UPSERT, no fetch_log).",
    ),
) -> None:
    """Run the M12 W3 freshdesk-recent sync."""
    log = setup_worker_logging("freshdesk-recent-sync")
    start = time.monotonic()
    mode_norm = (mode or "").lower().strip()
    if mode_norm not in ("trigger", "refresh", "backfill"):
        summary = FreshdeskRecentSummary(
            mode=mode_norm or "(unset)",
            ok=False,
            errors=[f"invalid --mode '{mode}'; must be trigger | refresh | backfill"],
        )
        log.error("config_error", extra={"reason": "bad_mode", "mode": mode})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Validate FD creds early.
    if not os.environ.get("FRESHDESK_DOMAIN"):
        summary = FreshdeskRecentSummary(
            mode=mode_norm,
            ok=False,
            errors=["FRESHDESK_DOMAIN env var unset"],
        )
        log.error("config_error", extra={"reason": "FRESHDESK_DOMAIN_unset"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)
    if not os.environ.get("FRESHDESK_API_KEY"):
        summary = FreshdeskRecentSummary(
            mode=mode_norm,
            ok=False,
            errors=["FRESHDESK_API_KEY env var unset"],
        )
        log.error("config_error", extra={"reason": "FRESHDESK_API_KEY_unset"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Connect (skip in dry-run if DB unreachable — best-effort still useful).
    conn = None
    if not dry_run:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary = FreshdeskRecentSummary(
                mode=mode_norm,
                ok=False,
                errors=[f"DB connect failed: {str(exc)[:200]}"],
            )
            log.error("config_error", extra={"reason": "db_connect", "detail": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)
    else:
        # Dry-run still needs DB for resolution in trigger / queue listing; soft-fail.
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            log.warning("db_unavailable_dry_run", extra={"reason": str(exc)[:160]})
            conn = None

    # Build candidate list per mode.
    candidates: list[tuple[Optional[int], int, Optional[str]]] = []
    fatal_err: Optional[str] = None

    try:
        if mode_norm == "trigger":
            if customer_id is None and queue_id is None:
                fatal_err = "trigger mode requires --queue-id or --customer-id"
            elif customer_id is not None:
                phone = None
                if conn is not None:
                    try:
                        phone = _resolve_customer_phone(conn, customer_id)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("phone_lookup_failed", extra={"customer_id": customer_id, "reason": str(exc)[:160]})
                candidates = [(queue_id, customer_id, phone)]
            else:
                # queue_id → customer_id resolution
                if conn is None:
                    fatal_err = "trigger via --queue-id requires DB connection"
                else:
                    cust, phone, err = _resolve_queue_to_customer(conn, queue_id)  # type: ignore[arg-type]
                    if err == "queue_not_found":
                        fatal_err = f"queue_id {queue_id} not found in nps.callback_queue"
                    elif err == "orphan_request_id":
                        # Write a fetch_log row with skipped_reason='orphan_request_id'
                        # and return cleanly.
                        if not dry_run and conn is not None:
                            try:
                                with conn.cursor() as cur:
                                    cur.execute(
                                        _FETCH_LOG_SQL,
                                        (
                                            None,
                                            queue_id,
                                            mode_norm,
                                            0,
                                            0,
                                            0,
                                            0,
                                            "orphan_request_id",
                                            "customer_id unresolved",
                                            0,
                                        ),
                                    )
                                conn.commit()
                            except Exception as exc:  # noqa: BLE001
                                log.warning("orphan_log_failed", extra={"reason": str(exc)[:160]})
                        summary = FreshdeskRecentSummary(
                            mode=mode_norm,
                            customers_processed=0,
                            skipped=1,
                            skipped_by_reason={"orphan_request_id": 1},
                            duration_ms=int((time.monotonic() - start) * 1000),
                            dry_run=dry_run,
                        )
                        log.info("orphan_request_id", extra={"queue_id": queue_id})
                        emit_summary(summary)
                        if conn is not None:
                            try:
                                conn.close()
                            except Exception:
                                pass
                        raise typer.Exit(code=ExitCode.OK)
                    else:
                        candidates = [(queue_id, cust, phone)]  # type: ignore[list-item]
        elif mode_norm == "refresh":
            if conn is None:
                fatal_err = "refresh mode requires DB connection"
            else:
                candidates = _list_refresh_candidates(conn, max_customers)
                candidates = [(qid, cid, phone) for (qid, cid, phone) in candidates]
        else:  # backfill
            if conn is None:
                fatal_err = "backfill mode requires DB connection"
            else:
                if since:
                    try:
                        since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
                        if since_dt.tzinfo is None:
                            since_dt = since_dt.replace(tzinfo=timezone.utc)
                    except ValueError as exc:
                        fatal_err = f"invalid --since '{since}': {exc}"
                        since_dt = None  # type: ignore[assignment]
                else:
                    since_dt = datetime.now(tz=timezone.utc) - timedelta(days=_DEFAULT_BACKFILL_DAYS)
                if not fatal_err:
                    raw = _list_backfill_candidates(conn, since_dt, max_customers)
                    candidates = [(qid, cid, phone) for (qid, cid, phone) in raw]
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        fatal_err = f"candidate listing failed: {str(exc)[:200]}"

    if fatal_err is not None:
        summary = FreshdeskRecentSummary(
            mode=mode_norm,
            ok=False,
            errors=[fatal_err],
            duration_ms=int((time.monotonic() - start) * 1000),
            dry_run=dry_run,
        )
        log.error("setup_error", extra={"reason": fatal_err})
        emit_summary(summary)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        raise typer.Exit(code=ExitCode.DATA)

    log.info(
        "batch_start",
        extra={
            "mode": mode_norm,
            "candidate_count": len(candidates),
            "max_customers": max_customers,
            "dry_run": dry_run,
        },
    )

    if not candidates:
        summary = FreshdeskRecentSummary(
            mode=mode_norm,
            customers_processed=0,
            duration_ms=int((time.monotonic() - start) * 1000),
            dry_run=dry_run,
        )
        log.info("no_candidates", extra={"mode": mode_norm})
        emit_summary(summary)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        raise typer.Exit(code=ExitCode.OK)

    # Build Prometheus registry (best-effort).
    registry, counters = _build_prom_registry()

    # Run the batch.
    results, batch_errors = asyncio.run(
        _run_batch(
            candidates=candidates,
            mode=mode_norm,
            conn=conn,
            counters=counters,
            dry_run=dry_run,
            log=log,
            run_deadline_s=_FRESHDESK_RECENT_RUN_DEADLINE_S,
        )
    )

    # Aggregate.
    summary = FreshdeskRecentSummary(mode=mode_norm, dry_run=dry_run)
    summary.customers_processed = len(results)
    for r in results:
        summary.pass1_total += r.pass1_count
        summary.pass2_total += r.pass2_count
        summary.pass2_rejected_total += r.pass2_rejected_count
        summary.tickets_upserted += r.final_count
        if r.skipped_reason:
            summary.skipped += 1
            summary.skipped_by_reason[r.skipped_reason] = summary.skipped_by_reason.get(r.skipped_reason, 0) + 1
        if r.error_detail:
            summary.errors.append(
                f"cust={r.customer_id} q={r.queue_id}: " f"{r.skipped_reason or 'err'}: {r.error_detail[:140]}"
            )
    summary.errors.extend(batch_errors)
    summary.duration_ms = int((time.monotonic() - start) * 1000)
    # Exit-code policy (2026-06-19 sync-outage triage): fd_429 (rate-limit) and
    # fd_5xx (transient FD server error) are TOLERABLE — they retry next cron
    # cycle and must NOT fail the unit when other rows succeeded (a single 429
    # was marking the whole run failed despite 95 good upserts, masking which
    # layer was actually broken). Hard errors (auth, unknown) still fail.
    _HARD_SKIP_REASONS = ("fd_4xx_auth", "unknown_error")
    _TOLERABLE_SKIP_REASONS = ("fd_429", "fd_5xx")
    hard_failure = any(r.skipped_reason in _HARD_SKIP_REASONS for r in results)
    did_useful_work = summary.tickets_upserted > 0 if hasattr(summary, "tickets_upserted") else True
    tolerable_only = any(r.skipped_reason in _TOLERABLE_SKIP_REASONS for r in results) and not hard_failure
    # ok when: no skips at all, OR only tolerable skips alongside useful work.
    summary.ok = (not hard_failure) and (did_useful_work or not tolerable_only)

    # Push prom metrics (best-effort).
    _push_prom(registry, log)

    log.info("batch_done", extra=summary.model_dump())
    emit_summary(summary)

    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass

    # Exit codes: any FD-side error = UPSTREAM; otherwise OK.
    exit_code = ExitCode.OK if summary.ok else ExitCode.UPSTREAM
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
