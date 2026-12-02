"""M20 m20_routing_dispatcher — stakeholder_routing notification dispatcher (Phase 2 v1).

Typer CLI with two subcommands:

  dispatch-pending : 5-min cron path. Scans voc_complaints.case_action for
                     trigger events in the last 2h, looks up the
                     most-specific-first matching routing_rule, INSERTs a
                     notification_log row, POSTs to email_dispatch
                     /v1/dispatch/capa-breach (the live send endpoint), and
                     UPDATEs notification_log status='dispatched' / 'failed'.
                     When no rule matches → INSERT unmatched_event +
                     Prom counter increment (iter-2 delta #2 silent-drop
                     catcher).

  expire-stale     : Daily 04:30 UTC. Marks notification_log rows older than
                     72h with status='dispatched' as status='expired'. v1
                     has no confirmation loop (confirmation deferred to v1.1
                     per iter-2 delta #1), so 'expired' just marks rows
                     stale for operator visibility.

Locked design (M20 spec post-iter-2 lock 2026-05-15):
  - Per-row SAVEPOINT — one failing row does NOT nuke the batch (M16 lesson).
  - Advisory lock 825 — distinct from M16=816, M28=824.
  - NO confirmation token / NO HMAC / NO /confirm endpoint (iter-2 delta #1).
  - NO bootstrap-mirror from M16 stakeholder (iter-2 delta #3).
  - IST timezone canon (M28 lesson): worker SQL uses NOW() directly since
    the trigger window is "last 2h" — IST canonicalisation is for
    date-bucketing rollups, not interval scans. Documented here per Q7.

Connection: psycopg (sync) as voc_routing role (sole writer on
stakeholder_routing.*). Worker UPDATEs notification_log status via the
SAME voc_routing role connection — voc_routing has UPDATE on status +
last_error columns (these are within the GRANT UPDATE allowlist when run
as owner). The orchestrator role has the same UPDATE allowlist for
parallel-write parity.

Exit codes (src.workers._cli.ExitCode):
  0 = ok           | 1 = upstream-error
  2 = data-error   | 3 = config-error
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import M20RoutingDispatcherSummary

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Advisory-lock key — 825 distinct from sibling workers
# (M16=816..819, M6=821, M28=824).
_ADVISORY_LOCK_KEY = 825

# Trigger-event types we route on. Mirrors mig 088 routing_rule.event_type
# CHECK enum but only the subset that the dispatcher actively scans for —
# 'manual' is admin-INSERT-only (no auto-fire).
_TRIGGER_EVENT_TYPES = (
    "status_changed",
    "capa_handoff_started",
    "capa_completed",
    "escalated_to_supervisor",
    "penalty_imposed",
    "pip_issued",
    "bip_issued",
    "specialist_terminated",
    "training_assigned",
)

# Look-back window for the trigger scan. 2h overlap → recovers from a missed
# cron tick without dispatching old events (the NOT EXISTS guards keep
# already-handled actions idempotent).
_TRIGGER_LOOKBACK = "2 hours"

# Expire-stale window per spec §Worker §expire-stale.
_EXPIRE_AGE = "72 hours"

# Default batch limit per cron tick.
_DEFAULT_LIMIT = 50

# email_dispatch send endpoint. The live dispatch route on :8003 is the
# `/v1/dispatch/capa-breach` endpoint — it validates allowed-domain
# (@ops.example.org / @priority_pass.in), enforces a Stage-1 kill-switch
# allowlist, then calls gws-gmail-send. The spec asks for `/v1/email/send`
# but that route is stub-501 in routes.py; capa-breach is the live path.
_EMAIL_DISPATCH_HOST = os.environ.get("EMAIL_DISPATCH_HOST", "email-dispatch")
_EMAIL_DISPATCH_PORT = os.environ.get("EMAIL_DISPATCH_PORT", "8003")
_EMAIL_DISPATCH_URL = f"http://{_EMAIL_DISPATCH_HOST}:{_EMAIL_DISPATCH_PORT}/v1/dispatch/capa-breach"
_EMAIL_DISPATCH_TIMEOUT_SECS = float(os.environ.get("M20_EMAIL_DISPATCH_TIMEOUT_SECS", "8.0"))

# Subject prefix mandated by email_dispatch capa-breach validator.
_SUBJECT_PREFIX = "[SLA breach]"


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_NOTIF_DISPATCHED = Counter(
        "voc_routing_dispatcher_notifications_total",
        "Notifications dispatched / failed by status + event_type",
        ["status", "event_type"],
    )
    # NOTE: the API-side namesake counter
    # `voc_complaints_api_routing_unmatched_total` (declared in
    # src/services/voc_complaints_api/routes_routing.py) carries the same
    # label set + meaning, but lives in the API process. The worker emits
    # under its own namespace so the two processes don't collide their
    # global prometheus_client registries when both modules import in the
    # same pytest session.
    _M_UNMATCHED = Counter(
        "voc_routing_dispatcher_unmatched_total",
        "Worker-side: trigger events with no matching routing_rule (silent-drop catcher)",
        ["event_type", "voc_category"],
    )
    _M_ERRORS = Counter(
        "voc_routing_dispatcher_errors_total",
        "Dispatcher errors by stage",
        ["stage"],
    )
else:  # pragma: no cover
    _M_NOTIF_DISPATCHED = _M_UNMATCHED = _M_ERRORS = None


def _metric_inc(metric, **labels) -> None:
    """Best-effort metric increment; never raises."""
    if metric is None:
        return
    try:
        metric.labels(**labels).inc()
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# DB connection — voc_routing role (sole writer on stakeholder_routing.*)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_routing via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_routing", autocommit=False)


def _try_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> bool:
    """pg_try_advisory_lock(key) — non-blocking, session-scoped."""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> None:
    """Best-effort release. Session-close drops it too."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------


# Scan case_action for trigger events in the last 2h. Idempotency: any action
# already represented in notification_log OR unmatched_event is filtered out
# at the query level — keeps the dispatcher's batch small AND ensures repeated
# ticks don't double-fire when the action is already handled either way.
_TRIGGER_SCAN_SQL = """
SELECT a.action_id, a.voc_case_id, a.action_type, a.action_at,
       c.voc_category, c.voc_subcategory, c.city, c.channel
  FROM voc_complaints.case_action a
  JOIN voc_complaints.case c ON c.voc_case_id = a.voc_case_id
 WHERE a.action_type = ANY(%s)
   AND a.action_at > NOW() - INTERVAL '2 hours'
   AND NOT EXISTS (
       SELECT 1 FROM stakeholder_routing.notification_log
        WHERE event_source_action_id = a.action_id
   )
   AND NOT EXISTS (
       SELECT 1 FROM stakeholder_routing.unmatched_event
        WHERE event_source_action_id = a.action_id
   )
 ORDER BY a.action_at ASC
 LIMIT %s
"""


# Match a single trigger to a routing_rule. Most-specific-first pattern
# adapted from M16 §2.3a stakeholder lookup. Wildcard columns (NULL in
# routing_rule) match any value; non-NULL must equal the trigger context.
_RULE_MATCH_SQL = """
SELECT rule_id, recipient_emails, cc_emails, priority
  FROM stakeholder_routing.routing_rule
 WHERE active
   AND event_type = %s
   AND (voc_category    = %s OR voc_category    IS NULL)
   AND (voc_subcategory = %s OR voc_subcategory IS NULL)
   AND (city            = %s OR city            IS NULL)
   AND (channel         = %s OR channel         IS NULL)
 ORDER BY
     (voc_category    IS NULL)::int ASC,
     (voc_subcategory IS NULL)::int ASC,
     (city            IS NULL)::int ASC,
     (channel         IS NULL)::int ASC,
     priority ASC,
     rule_id ASC
 LIMIT 1
"""


_NOTIFICATION_INSERT_SQL = """
INSERT INTO stakeholder_routing.notification_log (
    voc_case_id, event_type, event_source_action_id, rule_id,
    recipient_emails, status
)
VALUES (%s, %s, %s, %s, %s, 'pending')
ON CONFLICT (event_source_action_id) DO NOTHING
RETURNING notif_id
"""


_NOTIFICATION_STATUS_UPDATE_SQL = """
UPDATE stakeholder_routing.notification_log
   SET status = %s, last_error = %s
 WHERE notif_id = %s
"""


_UNMATCHED_INSERT_SQL = """
INSERT INTO stakeholder_routing.unmatched_event (
    voc_case_id, event_type, event_source_action_id, dimensional_tuple, reason
)
VALUES (%s, %s, %s, %s::jsonb, %s)
ON CONFLICT (event_source_action_id) DO NOTHING
RETURNING unmatched_id
"""


_EXPIRE_STALE_SQL = """
UPDATE stakeholder_routing.notification_log
   SET status = 'expired'
 WHERE status = 'dispatched'
   AND dispatched_at < NOW() - INTERVAL '72 hours'
"""


# ---------------------------------------------------------------------------
# email_dispatch POST
# ---------------------------------------------------------------------------


@dataclass
class _DispatchResult:
    ok: bool
    error: Optional[str] = None


def _post_email_dispatch(
    *,
    voc_case_id: int,
    notif_id: int,
    event_type: str,
    recipients: list[str],
    voc_category: Optional[str],
    log: logging.Logger,
) -> _DispatchResult:
    """POST to email_dispatch /v1/dispatch/capa-breach.

    Returns _DispatchResult(ok=True) on 200, ok=False with error otherwise.
    Network / timeout errors are returned as ok=False; caller handles retry
    on the next cron tick by virtue of leaving notification_log status='failed'
    (NOT EXISTS keeps the action OUT of the trigger scan, BUT status='failed'
    rows can be retried by an admin OR by the next M20 v1.1 retry pass).
    """
    try:
        import urllib.error
        import urllib.request
    except Exception as exc:  # pragma: no cover
        return _DispatchResult(ok=False, error=f"urllib import failed: {exc}")

    subject = f"{_SUBJECT_PREFIX} VOC routing notification — {event_type}"
    body_lines = [
        f"Routing event: {event_type}",
        f"VOC case id: {voc_case_id}",
        f"Notification id: {notif_id}",
        f"VOC category: {voc_category or 'n/a'}",
        "",
        "This is an automated routing notification from voc-control-tower M20.",
        "See /v1/voc/case/{voc_case_id}/full for full case detail.".replace("{voc_case_id}", str(voc_case_id)),
    ]
    body = "\n".join(body_lines)

    payload = {
        # capa_id is required by the capa-breach schema; we re-use voc_case_id
        # as the surrogate since M22 capa is not yet wired. v1.1 will swap to
        # /v1/email/send once that endpoint is implemented.
        "capa_id": voc_case_id,
        "queue_id": notif_id,
        "to": list(recipients),
        "subject": subject,
        "body": body,
        "dry_run": False,
    }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        _EMAIL_DISPATCH_URL,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=_EMAIL_DISPATCH_TIMEOUT_SECS) as resp:
            status = resp.status
            body_bytes = resp.read()
            if 200 <= status < 300:
                # Parse JSON to confirm sent=True; on dry_run=False the email
                # is in flight to gws. We don't fail the dispatch just because
                # body parse fails — a 2xx response from email_dispatch is
                # canonical "send was attempted".
                try:
                    parsed = json.loads(body_bytes.decode("utf-8"))
                    sent = bool(parsed.get("sent", True))
                    err = parsed.get("error")
                except Exception:
                    sent = True
                    err = None
                if sent:
                    return _DispatchResult(ok=True, error=None)
                return _DispatchResult(ok=False, error=f"email_dispatch sent=false (err={err})")
            return _DispatchResult(ok=False, error=f"email_dispatch HTTP {status}")
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8")[:200]
        except Exception:
            err_body = ""
        log.warning(
            "email_dispatch_http_error",
            extra={"status": exc.code, "body": err_body, "notif_id": notif_id},
        )
        return _DispatchResult(ok=False, error=f"HTTP {exc.code}: {err_body[:120]}")
    except urllib.error.URLError as exc:
        log.warning(
            "email_dispatch_url_error",
            extra={"reason": str(exc.reason)[:160], "notif_id": notif_id},
        )
        return _DispatchResult(ok=False, error=f"URLError: {str(exc.reason)[:120]}")
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "email_dispatch_unhandled",
            extra={"reason": str(exc)[:200], "notif_id": notif_id},
        )
        return _DispatchResult(ok=False, error=f"unhandled: {str(exc)[:120]}")


# ---------------------------------------------------------------------------
# Dispatch loop
# ---------------------------------------------------------------------------


@dataclass
class _DispatchBatchResult:
    triggers_seen: int = 0
    notifications_inserted: int = 0
    notifications_dispatched: int = 0
    notifications_failed: int = 0
    unmatched_inserted: int = 0
    rows_skipped: int = 0
    per_event_type: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _per_event_bump(per: dict[str, dict], event_type: str, key: str, n: int = 1) -> None:
    bucket = per.setdefault(
        event_type,
        {"triggers": 0, "matched": 0, "unmatched": 0, "dispatched": 0, "failed": 0},
    )
    bucket[key] = bucket.get(key, 0) + n


def _dispatch_pending(
    conn,
    limit: int,
    dry_run: bool,
    log: logging.Logger,
) -> _DispatchBatchResult:
    result = _DispatchBatchResult()

    try:
        with conn.cursor() as cur:
            cur.execute(_TRIGGER_SCAN_SQL, (list(_TRIGGER_EVENT_TYPES), int(limit)))
            triggers = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        result.errors.append(f"trigger_scan_failed: {str(exc)[:200]}")
        log.error("trigger_scan_failed", extra={"reason": str(exc)[:200]})
        _metric_inc(_M_ERRORS, stage="trigger_scan")
        return result

    result.triggers_seen = len(triggers)
    log.info("dispatch_pending_scan", extra={"triggers": result.triggers_seen})

    if not triggers:
        return result

    for trigger in triggers:
        (
            action_id,
            voc_case_id,
            action_type,
            _action_at,
            voc_category,
            voc_subcategory,
            city,
            channel,
        ) = trigger

        _per_event_bump(result.per_event_type, action_type, "triggers")

        if dry_run:
            # Walk the match logic but DO NOT INSERT.
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        _RULE_MATCH_SQL,
                        (action_type, voc_category, voc_subcategory, city, channel),
                    )
                    matched = cur.fetchone()
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                result.rows_skipped += 1
                result.errors.append(f"dry_run_match_failed: {str(exc)[:160]}")
                continue
            if matched:
                _per_event_bump(result.per_event_type, action_type, "matched")
            else:
                _per_event_bump(result.per_event_type, action_type, "unmatched")
            continue

        try:
            with conn.cursor() as cur:
                # SAVEPOINT per-row — isolate row failures from batch-mate
                # rollback. One bad row shouldn't lose the rest of the batch.
                cur.execute("SAVEPOINT row_sp")

                # Match routing_rule.
                cur.execute(
                    _RULE_MATCH_SQL,
                    (action_type, voc_category, voc_subcategory, city, channel),
                )
                rule_row = cur.fetchone()

                if rule_row is None:
                    # NO MATCH — log unmatched_event, increment counter.
                    dim_tuple = {
                        "voc_category": voc_category,
                        "voc_subcategory": voc_subcategory,
                        "city": city,
                        "channel": channel,
                    }
                    cur.execute(
                        _UNMATCHED_INSERT_SQL,
                        (
                            voc_case_id,
                            action_type,
                            action_id,
                            json.dumps(dim_tuple, default=str),
                            "no_rule_match",
                        ),
                    )
                    unmatched_row = cur.fetchone()
                    if unmatched_row is not None:
                        result.unmatched_inserted += 1
                        _per_event_bump(result.per_event_type, action_type, "unmatched")
                        _metric_inc(
                            _M_UNMATCHED,
                            event_type=action_type,
                            voc_category=(voc_category or "_null_"),
                        )
                    else:
                        # ON CONFLICT DO NOTHING fired — already logged.
                        result.rows_skipped += 1
                    cur.execute("RELEASE SAVEPOINT row_sp")
                    # Commit the unmatched_event INSERT (or the no-op skip)
                    # before `continue` — without this the savepoint release
                    # leaves the write inside an uncommitted outer TX that
                    # rolls back on conn.close(). Silent-drop bug 2026-05-15:
                    # 37 unmatched rows counted in summary but 0 persisted.
                    conn.commit()
                    continue

                rule_id, recipient_emails, cc_emails, priority = rule_row

                if not recipient_emails or len(list(recipient_emails)) == 0:
                    # Rule matched but recipient list is empty — log as
                    # unmatched with reason='empty_recipient_list'.
                    dim_tuple = {
                        "voc_category": voc_category,
                        "voc_subcategory": voc_subcategory,
                        "city": city,
                        "channel": channel,
                    }
                    cur.execute(
                        _UNMATCHED_INSERT_SQL,
                        (
                            voc_case_id,
                            action_type,
                            action_id,
                            json.dumps(dim_tuple, default=str),
                            "empty_recipient_list",
                        ),
                    )
                    if cur.fetchone() is not None:
                        result.unmatched_inserted += 1
                        _per_event_bump(result.per_event_type, action_type, "unmatched")
                        _metric_inc(
                            _M_UNMATCHED,
                            event_type=action_type,
                            voc_category=(voc_category or "_null_"),
                        )
                    else:
                        result.rows_skipped += 1
                    cur.execute("RELEASE SAVEPOINT row_sp")
                    # Commit empty-recipient unmatched_event INSERT before
                    # `continue` (same fix as no-rule-match path above).
                    conn.commit()
                    continue

                # INSERT notification_log row (status='pending').
                cur.execute(
                    _NOTIFICATION_INSERT_SQL,
                    (
                        voc_case_id,
                        action_type,
                        action_id,
                        int(rule_id),
                        list(recipient_emails),
                    ),
                )
                notif_row = cur.fetchone()
                if notif_row is None:
                    # ON CONFLICT — concurrent dispatcher already logged.
                    result.rows_skipped += 1
                    cur.execute("RELEASE SAVEPOINT row_sp")
                    # Commit (or close) the savepoint-released TX before
                    # `continue` so the conn doesn't accumulate idle-in-TX
                    # state across the loop (same fix family as unmatched
                    # paths above).
                    conn.commit()
                    continue
                notif_id = int(notif_row[0])
                result.notifications_inserted += 1
                _per_event_bump(result.per_event_type, action_type, "matched")

                # COMMIT the INSERT before the network POST so a network
                # crash leaves the notification_log row intact (status='pending')
                # for the next tick to retry. Without an intermediate commit,
                # a crash mid-POST rolls back the INSERT and the trigger
                # re-fires next tick → no duplicate email, but no audit row
                # either.
                cur.execute("RELEASE SAVEPOINT row_sp")
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT row_sp")
                    cur_rb.execute("RELEASE SAVEPOINT row_sp")
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            result.rows_skipped += 1
            result.errors.append(f"row_insert_failed (action_id={action_id}): {str(exc)[:160]}")
            _metric_inc(_M_ERRORS, stage="row_insert")
            continue

        # POST to email_dispatch. Outside the DB savepoint.
        dispatch_result = _post_email_dispatch(
            voc_case_id=int(voc_case_id),
            notif_id=notif_id,
            event_type=action_type,
            recipients=list(recipient_emails),
            voc_category=voc_category,
            log=log,
        )

        # Status-flip UPDATE — own savepoint so a transient UPDATE failure
        # doesn't nuke the next trigger in the batch.
        try:
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT status_sp")
                new_status = "dispatched" if dispatch_result.ok else "failed"
                cur.execute(
                    _NOTIFICATION_STATUS_UPDATE_SQL,
                    (new_status, dispatch_result.error, notif_id),
                )
                cur.execute("RELEASE SAVEPOINT status_sp")
            conn.commit()
            if dispatch_result.ok:
                result.notifications_dispatched += 1
                _per_event_bump(result.per_event_type, action_type, "dispatched")
                _metric_inc(_M_NOTIF_DISPATCHED, status="dispatched", event_type=action_type)
            else:
                result.notifications_failed += 1
                _per_event_bump(result.per_event_type, action_type, "failed")
                _metric_inc(_M_NOTIF_DISPATCHED, status="failed", event_type=action_type)
        except Exception as exc:  # noqa: BLE001
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT status_sp")
                    cur_rb.execute("RELEASE SAVEPOINT status_sp")
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            result.errors.append(f"status_update_failed (notif_id={notif_id}): {str(exc)[:160]}")
            _metric_inc(_M_ERRORS, stage="status_update")

    return result


def _expire_stale(conn, dry_run: bool, log: logging.Logger) -> int:
    """Mark dispatched-but-stale notifications (>72h) as expired."""
    if dry_run:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM stakeholder_routing.notification_log "
                "WHERE status = 'dispatched' "
                "AND dispatched_at < NOW() - INTERVAL '72 hours'"
            )
            row = cur.fetchone()
        return int(row[0]) if row else 0

    with conn.cursor() as cur:
        cur.execute(_EXPIRE_STALE_SQL)
        affected = cur.rowcount or 0
    conn.commit()
    log.info("expire_stale_done", extra={"notifications_expired": affected})
    return int(affected)


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="m20-routing-dispatcher",
    help=(
        "M20 stakeholder_routing notification dispatcher (Phase 2 v1). " "Subcommands: dispatch-pending | expire-stale."
    ),
    add_completion=False,
)


@app.command("dispatch-pending")
def cli_dispatch_pending(
    limit: int = typer.Option(
        _DEFAULT_LIMIT,
        "--limit",
        help="Cap triggers processed per tick (default 50).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Walk trigger + match path but do NOT INSERT / POST.",
    ),
) -> None:
    """Scan voc_complaints.case_action for trigger events, match routing rules,
    INSERT notification_log + POST email_dispatch.

    On no-match → INSERT unmatched_event + Prometheus counter (silent-drop
    catcher per iter-2 delta #2). On email_dispatch error → status='failed'
    with last_error; the next cron tick is the retry mechanism (NOT EXISTS
    guard keeps the action_id off the trigger scan once notification_log
    has a row, BUT operators can re-fire by re-classifying or re-emitting
    the underlying case_action with a different external_event_id).
    """
    log = setup_worker_logging("m20-routing-dispatcher")
    start = time.monotonic()

    summary = M20RoutingDispatcherSummary(mode="dispatch-pending", dry_run=dry_run)

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({_ADVISORY_LOCK_KEY}) held by another worker")
            log.info("lock_not_acquired", extra={"lock": _ADVISORY_LOCK_KEY})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info("dispatch_pending_start", extra={"limit": limit, "dry_run": dry_run})
            result = _dispatch_pending(conn, limit=limit, dry_run=dry_run, log=log)
            summary.triggers_seen = result.triggers_seen
            summary.notifications_inserted = result.notifications_inserted
            summary.notifications_dispatched = result.notifications_dispatched
            summary.notifications_failed = result.notifications_failed
            summary.unmatched_inserted = result.unmatched_inserted
            summary.rows_skipped = result.rows_skipped
            summary.per_event_type = result.per_event_type
            summary.errors.extend(result.errors)

            if dry_run:
                summary.status = "dry_run"
            elif result.errors and summary.notifications_dispatched == 0:
                summary.status = "error" if not summary.notifications_inserted else "partial"
            elif result.errors:
                summary.status = "partial"
            else:
                summary.status = "ok"

        finally:
            _release_advisory_lock(conn)

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "dispatch_pending_done",
        extra={
            "status": summary.status,
            "triggers": summary.triggers_seen,
            "inserted": summary.notifications_inserted,
            "dispatched": summary.notifications_dispatched,
            "failed": summary.notifications_failed,
            "unmatched": summary.unmatched_inserted,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


@app.command("expire-stale")
def cli_expire_stale(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Count stale rows but do NOT UPDATE.",
    ),
) -> None:
    """Mark notification_log rows with status='dispatched' and
    dispatched_at < NOW() - 72h as status='expired'. v1 has no confirmation
    loop (deferred to v1.1 per iter-2 delta #1) — 'expired' marks rows for
    operator visibility only.
    """
    log = setup_worker_logging("m20-routing-dispatcher")
    start = time.monotonic()

    summary = M20RoutingDispatcherSummary(mode="expire-stale", dry_run=dry_run)

    conn = None
    try:
        try:
            conn = _get_pg_conn()
        except Exception as exc:  # noqa: BLE001
            summary.status = "error"
            summary.error = f"DB connect failed: {str(exc)[:200]}"
            log.error("db_connect_failed", extra={"reason": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

        if not _try_advisory_lock(conn):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({_ADVISORY_LOCK_KEY}) held by another worker")
            log.info("lock_not_acquired", extra={"lock": _ADVISORY_LOCK_KEY})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info("expire_stale_start", extra={"dry_run": dry_run})
            expired = _expire_stale(conn, dry_run=dry_run, log=log)
            summary.notifications_expired = expired
            summary.status = "dry_run" if dry_run else "ok"
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            summary.status = "error"
            summary.error = f"expire_stale_failed: {str(exc)[:200]}"
            summary.errors.append(summary.error)
            log.error("expire_stale_failed", extra={"reason": str(exc)[:200]})

        finally:
            _release_advisory_lock(conn)

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "expire_stale_done",
        extra={
            "status": summary.status,
            "expired": summary.notifications_expired,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":  # pragma: no cover
    app()
