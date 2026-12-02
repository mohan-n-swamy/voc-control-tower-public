"""Deliver durable S7 profile-link failures to L&D over Slack.

``GET /v1/TrainingAcademy/me`` never calls Slack. An unmatched login email upserts one
case-insensitive row in ``TrainingAcademy.profile_link_notification``. This 15-minute
worker leases due rows, posts them only to the dedicated L&D webhook, and
persists either ``sent`` or retryable ``failed`` state.

Incoming webhooks provide no remote idempotency key. The database prevents
page refreshes from creating new work and prevents sent rows from re-queueing;
delivery is at-least-once only across the narrow crash window after Slack has
accepted a message but before ``sent`` is committed.
"""

from __future__ import annotations

import logging
import os
import socket
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Optional

import typer
from pydantic import BaseModel

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers.academy_digest_worker import _build_http_client, _post_to_slack

app = typer.Typer(name="TrainingAcademy-profile-link", add_completion=False)

_LEASE_MINUTES = 30
_MAX_ATTEMPTS_DEFAULT = 8
_MAX_BACKOFF_SECONDS = 6 * 3600


class ProfileLinkNotificationSummary(BaseModel):
    """PII-free final worker summary."""

    status: Literal["ok", "idle", "error"]
    processed: int = 0
    sent: int = 0
    failed: int = 0
    exit_code: int = 0
    error: Optional[str] = None


@dataclass(frozen=True)
class ProfileLinkJob:
    notification_id: int
    email: str
    requested_at: datetime
    last_seen_at: datetime
    request_count: int
    attempts: int
    worker_id: str


def _get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _close(resource) -> None:
    if resource is None:
        return
    try:
        resource.close()
    except Exception:
        pass


def retry_delay_seconds(attempt: int) -> int:
    """Fifteen-minute exponential backoff, capped at six hours."""

    return min(_MAX_BACKOFF_SECONDS, 15 * 60 * (2 ** max(0, attempt - 1)))


def _configured_max_attempts() -> int:
    raw = os.environ.get(
        "ACADEMY_PROFILE_LINK_MAX_ATTEMPTS",
        str(_MAX_ATTEMPTS_DEFAULT),
    )
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("ACADEMY_PROFILE_LINK_MAX_ATTEMPTS must be an integer") from exc
    if not 1 <= value <= 20:
        raise ValueError("ACADEMY_PROFILE_LINK_MAX_ATTEMPTS must be between 1 and 20")
    return value


def claim_notification(
    conn,
    *,
    worker_id: str,
    max_attempts: int,
) -> Optional[ProfileLinkJob]:
    """Lease one due row and commit before any network operation."""

    with conn.transaction():
        with conn.cursor() as cur:
            # A worker that died on its final attempt must not leave a permanent
            # ``delivering`` lease. Preserve it as terminal failed evidence.
            cur.execute(
                """
                UPDATE TrainingAcademy.profile_link_notification
                   SET status = 'failed', next_attempt_at = NULL,
                       last_error = COALESCE(last_error, 'max_attempts_exhausted'),
                       locked_at = NULL, locked_by = NULL, updated_at = NOW()
                 WHERE status = 'delivering'
                   AND attempts >= %s
                   AND locked_at < NOW() - make_interval(mins => %s)
                """,
                (max_attempts, _LEASE_MINUTES),
            )
            cur.execute(
                """
                SELECT notification_id, email, requested_at, last_seen_at,
                       request_count, attempts
                  FROM TrainingAcademy.profile_link_notification
                 WHERE attempts < %s
                   AND (
                        (
                            status IN ('pending', 'failed')
                            AND COALESCE(next_attempt_at, requested_at) <= NOW()
                        )
                        OR (
                            status = 'delivering'
                            AND locked_at < NOW() - make_interval(mins => %s)
                        )
                   )
                 ORDER BY COALESCE(next_attempt_at, requested_at), notification_id
                 FOR UPDATE SKIP LOCKED
                 LIMIT 1
                """,
                (max_attempts, _LEASE_MINUTES),
            )
            row = cur.fetchone()
            if row is None:
                return None
            attempts = int(row[5]) + 1
            cur.execute(
                """
                UPDATE TrainingAcademy.profile_link_notification
                   SET status = 'delivering', attempts = %s,
                       next_attempt_at = NULL, last_error = NULL,
                       locked_at = NOW(), locked_by = %s, updated_at = NOW()
                 WHERE notification_id = %s
                """,
                (attempts, worker_id, row[0]),
            )
            if cur.rowcount != 1:
                raise RuntimeError("profile-link notification lease was not acquired")
    return ProfileLinkJob(
        notification_id=int(row[0]),
        email=str(row[1]),
        requested_at=row[2],
        last_seen_at=row[3],
        request_count=int(row[4]),
        attempts=attempts,
        worker_id=worker_id,
    )


def mark_sent(conn, job: ProfileLinkJob) -> None:
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE TrainingAcademy.profile_link_notification
                   SET status = 'sent', delivered_at = NOW(),
                       next_attempt_at = NULL, last_error = NULL,
                       locked_at = NULL, locked_by = NULL, updated_at = NOW()
                 WHERE notification_id = %s
                   AND status = 'delivering'
                   AND locked_by = %s
                """,
                (job.notification_id, job.worker_id),
            )
            if cur.rowcount != 1:
                raise RuntimeError("profile-link notification lease lost after delivery")


def mark_failed(
    conn,
    job: ProfileLinkJob,
    *,
    reason: str,
    max_attempts: int,
) -> None:
    retry_delay = None if job.attempts >= max_attempts else retry_delay_seconds(job.attempts)
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE TrainingAcademy.profile_link_notification
                   SET status = 'failed',
                       next_attempt_at = CASE
                           WHEN %s::integer IS NULL THEN NULL
                           ELSE NOW() + make_interval(secs => %s)
                       END,
                       last_error = %s,
                       locked_at = NULL, locked_by = NULL, updated_at = NOW()
                 WHERE notification_id = %s
                   AND status = 'delivering'
                   AND locked_by = %s
                """,
                (
                    retry_delay,
                    retry_delay,
                    reason[:500],
                    job.notification_id,
                    job.worker_id,
                ),
            )
            if cur.rowcount != 1:
                raise RuntimeError("profile-link notification lease lost after failure")


def _slack_safe(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("`", "'")


def build_slack_message(job: ProfileLinkJob) -> dict:
    """Render one actionable L&D alert. Email appears only in the payload."""

    email = _slack_safe(job.email)
    first_seen = job.requested_at.astimezone(timezone.utc).isoformat()
    last_seen = job.last_seen_at.astimezone(timezone.utc).isoformat()
    detail = (
        f"*Queue ID:* {job.notification_id}\n"
        f"*Sign-in email:* `{email}`\n"
        f"*First seen:* {first_seen}\n"
        f"*Last seen:* {last_seen}\n"
        f"*Profile checks:* {job.request_count}\n"
        "Match this email to the correct `training.user_registry` learner. "
        "Do not guess the employee identity."
    )
    return {
        "text": "TrainingAcademy profile link needs L&D attention",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "TrainingAcademy profile not linked"},
            },
            {"type": "section", "text": {"type": "mrkdwn", "text": detail}},
        ],
    }


def run_profile_link_notifications(
    *,
    limit: int = 100,
    log: Optional[logging.Logger] = None,
) -> ProfileLinkNotificationSummary:
    """Process a bounded batch. No job is ever silently dropped."""

    active_log = log or setup_worker_logging("TrainingAcademy-profile-link")
    webhook_url = os.environ.get(
        "ACADEMY_PROFILE_LINK_SLACK_WEBHOOK_URL",
        "",
    ).strip()
    if not webhook_url:
        active_log.error("profile_link_webhook_missing")
        return ProfileLinkNotificationSummary(
            status="error",
            exit_code=int(ExitCode.CONFIG),
            error="ACADEMY_PROFILE_LINK_SLACK_WEBHOOK_URL not set",
        )
    if not 1 <= limit <= 500:
        return ProfileLinkNotificationSummary(
            status="error",
            exit_code=int(ExitCode.CONFIG),
            error="limit must be between 1 and 500",
        )
    try:
        max_attempts = _configured_max_attempts()
    except ValueError as exc:
        active_log.error("profile_link_retry_config_invalid")
        return ProfileLinkNotificationSummary(
            status="error",
            exit_code=int(ExitCode.CONFIG),
            error=str(exc),
        )

    conn = None
    client = None
    processed = sent = failed = 0
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    try:
        conn = _get_pg_conn()
        for _ in range(limit):
            job = claim_notification(
                conn,
                worker_id=worker_id,
                max_attempts=max_attempts,
            )
            if job is None:
                break
            processed += 1
            if client is None:
                client = _build_http_client()
            try:
                ok, reason = _post_to_slack(
                    client,
                    webhook_url,
                    build_slack_message(job),
                    active_log,
                )
            except Exception as exc:  # no claimed row may disappear silently
                ok, reason = False, type(exc).__name__
            if ok:
                mark_sent(conn, job)
                sent += 1
                continue
            mark_failed(
                conn,
                job,
                reason=reason or "slack_delivery_failed",
                max_attempts=max_attempts,
            )
            failed += 1
            # A webhook failure is likely systemic. Stop this tick and
            # leave all other rows pending rather than hammering the endpoint.
            break
    except Exception as exc:
        active_log.error(
            "profile_link_worker_failed",
            extra={"exc_class": type(exc).__name__},
        )
        return ProfileLinkNotificationSummary(
            status="error",
            processed=processed,
            sent=sent,
            failed=max(1, failed),
            exit_code=int(ExitCode.UPSTREAM),
            error="profile-link queue processing failed",
        )
    finally:
        _close(client)
        _close(conn)

    if failed:
        return ProfileLinkNotificationSummary(
            status="error",
            processed=processed,
            sent=sent,
            failed=failed,
            exit_code=int(ExitCode.UPSTREAM),
            error="Slack delivery failed; notification retained for retry",
        )
    return ProfileLinkNotificationSummary(
        status="ok" if processed else "idle",
        processed=processed,
        sent=sent,
    )


@app.command()
def main(
    limit: int = typer.Option(100, "--limit", min=1, max=500),
) -> None:
    log = setup_worker_logging("TrainingAcademy-profile-link")
    summary = run_profile_link_notifications(limit=limit, log=log)
    log.info(
        "profile_link_worker_complete",
        extra={
            "status": summary.status,
            "processed": summary.processed,
            "sent": summary.sent,
            "failed": summary.failed,
        },
    )
    emit_summary(summary)
    if summary.exit_code:
        raise typer.Exit(code=summary.exit_code)


if __name__ == "__main__":
    app()


__all__ = [
    "ProfileLinkJob",
    "ProfileLinkNotificationSummary",
    "build_slack_message",
    "claim_notification",
    "mark_failed",
    "mark_sent",
    "retry_delay_seconds",
    "run_profile_link_notifications",
]
