"""
freshdesk-poller — hourly poller for Freshdesk tickets.

REPLACES: webhook-based ingest when Freshdesk admin lacks a "Trigger webhook"
action (per Mohan 2026-05-09 discovery). Pulls instead of pushes.

Flow (each invocation):
  1. Read watermark from sync.state (source='freshdesk.tickets').
  2. GET /api/v2/tickets?updated_since=<watermark> from Freshdesk REST API.
  3. For each ticket:
       a. Build the same payload shape the webhook expects.
       b. Compute HMAC-SHA256 with FRESHDESK_WEBHOOK_SECRET.
       c. POST to http://voc-ct-freshdesk-webhook:8001/v1/webhooks/freshdesk
          (or http://localhost:8001 outside docker).
       d. Webhook handler does its idempotent INSERT + enqueue.
  4. UPSERT watermark on success.

Architectural rationale: by posting to our own webhook, we reuse the entire
ingest pipeline (HMAC verify, idempotency UNIQUE, enqueue logic) without
duplicating. One source-of-truth for "what happens when a Freshdesk ticket
arrives" — whether via webhook or poller.

Cadence: cron every hour. Cap at 1000 tickets per run. Watermark advances
strictly on success.

Invocation:
  python -m src.workers.freshdesk_poller [--since YYYY-MM-DD] [--dry-run]
                                         [--max-tickets 1000]

Exit codes:
  0 = ok | 1 = upstream-error (FD or webhook 5xx)
  2 = data-error (no creds / bad payload)
  3 = config-error
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SyncSummary

_SOURCE = "freshdesk.tickets"
_DEFAULT_MAX_TICKETS = 1000
_WEBHOOK_URL_DEFAULT = "http://voc-ct-freshdesk-webhook:8001/v1/webhooks/freshdesk"
_FD_API_TIMEOUT_S = 30


# ---------------------------------------------------------------------------
# Watermark via sync.state
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _read_watermark(conn) -> Optional[datetime]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_synced_at FROM sync.state WHERE source = %s",
            (_SOURCE,),
        )
        row = cur.fetchone()
        return row[0] if row else None


def _upsert_watermark_ok(conn, records: int) -> None:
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
            (_SOURCE, now, now, records, now),
        )
    conn.commit()


def _upsert_watermark_error(conn, error: str) -> None:
    now = datetime.now(tz=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sync.state (source, status, error, updated_at)
            VALUES (%s, 'error', %s, %s)
            ON CONFLICT (source) DO UPDATE SET
                status = 'error', error = EXCLUDED.error, updated_at = EXCLUDED.updated_at
            """,
            (_SOURCE, error, now),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Freshdesk REST API
# ---------------------------------------------------------------------------


def _fd_base_url() -> str:
    domain = os.environ.get("FRESHDESK_DOMAIN", "")
    if not domain:
        raise ValueError("FRESHDESK_DOMAIN env var unset")
    return f"https://{domain}.freshdesk.com"


def _fd_auth() -> tuple[str, str]:
    api_key = os.environ.get("FRESHDESK_API_KEY", "")
    if not api_key:
        raise ValueError("FRESHDESK_API_KEY env var unset")
    return (api_key, "X")  # Freshdesk: api_key as username, "X" as password


# Backoff schedule (seconds) for 429 Retry-After. Capped at 3 retries.
_BACKOFF_SCHEDULE = (30, 60, 120)


def _sleep_for_backoff(attempt: int, retry_after_header: Optional[str], log) -> None:
    """Honor Retry-After header (RFC 7231) if present, else exponential."""
    delay = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
    if retry_after_header:
        try:
            ra = int(retry_after_header)
            if 0 < ra < 600:  # cap at 10min sane bound
                delay = ra
        except (ValueError, TypeError):
            pass
    if log:
        log.warning(
            "freshdesk_429_backoff",
            extra={
                "attempt": attempt + 1,
                "sleep_seconds": delay,
                "retry_after_header": retry_after_header,
            },
        )
    time.sleep(delay)


def fetch_tickets_since(
    since: datetime,
    *,
    page: int = 1,
    per_page: int = 100,
    timeout_s: int = _FD_API_TIMEOUT_S,
    max_retries: int = 3,
    log=None,
) -> list[dict]:
    """GET /api/v2/tickets?updated_since=<since> — returns ticket list.

    Freshdesk pagination: ?page=1..N with per_page (max 100). Caller iterates.

    On 429 (rate limit) retries up to ``max_retries`` times with exponential
    backoff (30s → 60s → 120s). Honors Retry-After header if present.
    Other 5xx pass through to caller.
    """
    url = f"{_fd_base_url()}/api/v2/tickets"
    params = {
        "updated_since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "include": "stats",
        "per_page": per_page,
        "page": page,
        "order_by": "updated_at",
        "order_type": "asc",
    }
    last_resp = None
    for attempt in range(max_retries + 1):
        resp = httpx.get(url, auth=_fd_auth(), params=params, timeout=timeout_s)
        last_resp = resp
        if resp.status_code == 401:
            raise RuntimeError("Freshdesk 401 — FRESHDESK_API_KEY invalid")
        if resp.status_code == 429:
            if attempt >= max_retries:
                break
            _sleep_for_backoff(attempt, resp.headers.get("Retry-After"), log)
            continue
        if not resp.is_success:
            raise RuntimeError(f"Freshdesk {resp.status_code}: {resp.text[:200]}")
        return resp.json()
    # Exhausted retries on 429
    raise RuntimeError(
        f"Freshdesk 429 — rate limited after {max_retries + 1} attempts "
        f"(last Retry-After={last_resp.headers.get('Retry-After')!r})"
    )


# ---------------------------------------------------------------------------
# Webhook payload shape + signing
# ---------------------------------------------------------------------------


def _build_webhook_body(ticket: dict) -> dict:
    """Map a Freshdesk REST ticket → the {freshdesk_webhook, event_type, ...}
    shape that our /v1/webhooks/freshdesk handler expects.
    """
    return {
        "freshdesk_webhook": ticket,
        "event_type": "ticket_updated",  # poller can't distinguish create vs update
        "triggered_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _sign_body(body_bytes: bytes, secret: str) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body_bytes, hashlib.sha256).digest()).decode("ascii")


def post_ticket_to_webhook(
    ticket: dict,
    webhook_url: str,
    secret: str,
    timeout_s: int = 30,
) -> int:
    """POST one ticket to our local /v1/webhooks/freshdesk handler.

    Returns the HTTP status code. Caller decides what to do with it:
      200 → ok (event persisted)
      400 → signature check failed (don't retry; bug)
      503 → DB pool down (retry via watermark)
      anything else → log + retry next run
    """
    body = _build_webhook_body(ticket)
    body_bytes = json.dumps(body, separators=(",", ":")).encode()
    sig = _sign_body(body_bytes, secret)
    resp = httpx.post(
        webhook_url,
        content=body_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Freshdesk-Webhook-Signature": sig,
        },
        timeout=timeout_s,
    )
    return resp.status_code


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="freshdesk-poller",
    help="Hourly poller for Freshdesk tickets — replaces webhook ingest.",
    add_completion=False,
)


@app.command()
def main(
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help="ISO datetime override (e.g. 2026-05-09T00:00:00Z). Overrides watermark.",
    ),
    max_tickets: int = typer.Option(
        _DEFAULT_MAX_TICKETS,
        "--max-tickets",
        help="Cap total tickets fetched + posted per run.",
    ),
    webhook_url: str = typer.Option(
        os.environ.get("FRESHDESK_WEBHOOK_URL", _WEBHOOK_URL_DEFAULT),
        "--webhook-url",
        help="Internal voc-control-tower webhook URL the poller posts to.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch + log; no posts to webhook; no watermark write.",
    ),
) -> None:
    """Hourly poll: Freshdesk → local webhook with HMAC."""
    log = setup_worker_logging("freshdesk-poller")

    # Validate creds early.
    secret = os.environ.get("FRESHDESK_WEBHOOK_SECRET", "")
    if not secret or secret.startswith("placeholder-"):
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=["FRESHDESK_WEBHOOK_SECRET unset or placeholder"],
        )
        log.error("config_error", extra={"reason": "secret_unset"})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Determine since.
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.warning("db_unavailable", extra={"reason": str(exc)})
        conn = None

    if since:
        try:
            since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError as exc:
            summary = SyncSummary(
                rows_seen=0,
                rows_upserted=0,
                new_records=0,
                history_rows_added=0,
                errors=[f"Invalid --since: {exc}"],
            )
            log.error("config_error", extra={"reason": str(exc)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)
    elif conn:
        wm = _read_watermark(conn)
        since_dt = wm or (datetime.now(tz=timezone.utc) - timedelta(hours=2))
    else:
        # No DB → conservative 2h window.
        since_dt = datetime.now(tz=timezone.utc) - timedelta(hours=2)

    log.info(
        "poller_start",
        extra={
            "since": since_dt.isoformat(),
            "max_tickets": max_tickets,
            "webhook_url": webhook_url,
            "dry_run": dry_run,
        },
    )

    # Fetch loop.
    fetched: list[dict] = []
    try:
        page = 1
        while len(fetched) < max_tickets:
            tickets = fetch_tickets_since(
                since_dt,
                page=page,
                per_page=min(100, max_tickets - len(fetched)),
                log=log,
            )
            if not tickets:
                break
            fetched.extend(tickets)
            if len(tickets) < 100:
                break
            page += 1
        log.info("fetched", extra={"count": len(fetched)})
    except Exception as exc:
        err_msg = f"Freshdesk fetch failed: {exc}"
        log.error("fetch_failed", extra={"reason": str(exc)})
        if conn:
            try:
                _upsert_watermark_error(conn, err_msg)
            except Exception as watermark_exc:
                log.exception(
                    "watermark_update_failed_during_fetch_error",
                    extra={
                        "original_fetch_error": str(exc),
                        "watermark_error": str(watermark_exc),
                    },
                )
            conn.close()
        summary = SyncSummary(
            rows_seen=0,
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[err_msg],
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    if dry_run:
        summary = SyncSummary(
            rows_seen=len(fetched),
            rows_upserted=0,
            new_records=0,
            history_rows_added=0,
            errors=[
                f"dry_run=True; would POST {len(fetched)} tickets to {webhook_url} " f"(since={since_dt.isoformat()})"
            ],
        )
        log.info("dry_run_complete", extra={"would_post": len(fetched)})
        if conn:
            conn.close()
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # POST loop.
    posted_ok = 0
    posted_fail = 0
    fail_codes: dict[int, int] = {}
    for t in fetched:
        try:
            code = post_ticket_to_webhook(t, webhook_url, secret)
        except Exception as exc:
            posted_fail += 1
            log.warning(
                "post_exception",
                extra={
                    "ticket_id": t.get("id"),
                    "reason": str(exc),
                },
            )
            continue
        if 200 <= code < 300:
            posted_ok += 1
        else:
            posted_fail += 1
            fail_codes[code] = fail_codes.get(code, 0) + 1
            log.warning(
                "post_non_2xx",
                extra={
                    "ticket_id": t.get("id"),
                    "status": code,
                },
            )

    log.info(
        "post_summary",
        extra={
            "posted_ok": posted_ok,
            "posted_fail": posted_fail,
            "fail_codes": fail_codes,
        },
    )

    # Watermark advance only if all posts succeeded; partial-fail leaves
    # watermark untouched so next run retries.
    errors: list[str] = []
    if posted_fail > 0:
        errors.append(f"{posted_fail}/{len(fetched)} POSTs failed; " f"fail_codes={fail_codes}; watermark NOT advanced")
        if conn:
            try:
                _upsert_watermark_error(conn, errors[0])
            except Exception as watermark_exc:
                log.exception(
                    "watermark_update_failed_after_post_failure",
                    extra={
                        "posted_fail": len([t for t in fetched if t]),
                        "watermark_error": str(watermark_exc),
                    },
                )
    elif conn:
        try:
            _upsert_watermark_ok(conn, posted_ok)
        except Exception as watermark_exc:
            log.exception(
                "watermark_update_failed_after_success",
                extra={
                    "posted_ok": posted_ok,
                    "watermark_error": str(watermark_exc),
                },
            )

    if conn:
        conn.close()

    summary = SyncSummary(
        rows_seen=len(fetched),
        rows_upserted=posted_ok,
        new_records=posted_ok,
        history_rows_added=0,
        errors=errors,
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK if not errors else ExitCode.UPSTREAM)


if __name__ == "__main__":
    app()
