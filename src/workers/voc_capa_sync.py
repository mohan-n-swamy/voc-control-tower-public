"""One-shot CAPA Wizard lite-snapshot sync worker.

Each network call owns a UUID lease stored on ``capa_link``. Persistence proves
that ownership and refuses to overwrite a newer remote snapshot.
"""

from __future__ import annotations

import json
import socket
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import typer
from psycopg.types.json import Jsonb

from src.lib.capa_wizard_client import (
    CapaWizardClient,
    CapaWizardNotModified,
    CapaWizardPermanentError,
    CapaWizardRetryableError,
    bridge_enabled,
)

app = typer.Typer(name="voc-capa-sync", add_completion=False)

_DEFAULT_STALE_SECONDS = 60
_SYNC_LEASE_SECONDS = 120
_SYNC_BASE_BACKOFF_SECONDS = 30
_SYNC_MAX_BACKOFF_SECONDS = 3600
_BUSINESS_TIMEZONE = ZoneInfo("Asia/Kolkata")


class SyncLeaseLostError(RuntimeError):
    """Another worker owns the sync lease; this result must be discarded."""


def _get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator")


def _row_to_dict(cur, row) -> dict[str, Any]:
    return {column.name: value for column, value in zip(cur.description, row, strict=True)}


def _configured_stale_seconds() -> int:
    import os

    raw = os.environ.get("CAPA_BRIDGE_SYNC_STALE_SECONDS", str(_DEFAULT_STALE_SECONDS))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("CAPA_BRIDGE_SYNC_STALE_SECONDS must be an integer") from exc
    if not 15 <= value <= 3600:
        raise ValueError("CAPA_BRIDGE_SYNC_STALE_SECONDS must be between 15 and 3600")
    return value


def sync_retry_delay_seconds(
    attempt: int,
    retry_after_seconds: Optional[int] = None,
) -> int:
    bounded_exponent = min(7, max(0, attempt - 1))
    exponential = min(
        _SYNC_MAX_BACKOFF_SECONDS,
        _SYNC_BASE_BACKOFF_SECONDS * (2**bounded_exponent),
    )
    if retry_after_seconds is None:
        return exponential
    return min(_SYNC_MAX_BACKOFF_SECONDS, max(exponential, retry_after_seconds))


def claim_link(
    conn,
    *,
    stale_seconds: Optional[int] = None,
    lock_token: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Lease one stale link using a unique token committed before network I/O."""

    stale_seconds = stale_seconds or _configured_stale_seconds()
    lock_token = lock_token or str(uuid.uuid4())
    with conn.transaction():
        cur = conn.cursor()
        cur.execute(
            """
            SELECT l.voc_case_id, l.capa_id, l.capa_number,
                   l.remote_due_date, l.remote_status,
                   l.preventive_action_published_at,
                   l.all_actions_closed_at,
                   s.etag, COALESCE(s.sync_attempts, 0) AS sync_attempts
            FROM voc_complaints.capa_link AS l
            LEFT JOIN voc_complaints.capa_snapshot AS s USING (voc_case_id)
            WHERE COALESCE(s.last_error, '') NOT LIKE 'permanent:%'
              AND (
                    l.sync_lock_token IS NULL
                    OR l.sync_locked_at < NOW() - make_interval(secs => %s)
                  )
              AND COALESCE(
                    s.sync_next_attempt_at,
                    GREATEST(
                        l.linked_at,
                        COALESCE(s.synced_at, '-infinity'::timestamptz),
                        COALESCE(s.last_error_at, '-infinity'::timestamptz)
                    ) + make_interval(secs => %s)
                  ) <= NOW()
            ORDER BY COALESCE(
                         s.sync_next_attempt_at,
                         GREATEST(
                             l.linked_at,
                             COALESCE(s.synced_at, '-infinity'::timestamptz),
                             COALESCE(s.last_error_at, '-infinity'::timestamptz)
                         ) + make_interval(secs => %s)
                     ), l.voc_case_id
            FOR UPDATE OF l SKIP LOCKED
            LIMIT 1
            """,
            (_SYNC_LEASE_SECONDS, stale_seconds, stale_seconds),
        )
        row = cur.fetchone()
        if row is None:
            return None
        job = _row_to_dict(cur, row)
        cur.execute(
            """
            UPDATE voc_complaints.capa_link
            SET sync_lock_token = %s, sync_locked_at = NOW()
            WHERE voc_case_id = %s
            """,
            (lock_token, job["voc_case_id"]),
        )
        if cur.rowcount != 1:
            raise SyncLeaseLostError("CAPA sync link changed before lease persistence")
        job["sync_lock_token"] = lock_token
        job["stale_seconds"] = stale_seconds
        return job


def _parse_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return value
    if isinstance(value, datetime):
        return None
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _lifecycle_updates(
    snapshot: dict[str, Any],
    due_date: Optional[date],
    *,
    now: Optional[datetime] = None,
) -> tuple[Optional[datetime], Optional[datetime], Optional[datetime]]:
    """Project current remote truth; reopened CAPAs are open again."""

    preventive_at = _parse_datetime(snapshot.get("preventive_action_published_at"))
    all_closed_at = _parse_datetime(snapshot.get("all_actions_closed_at"))
    normalized_status = snapshot.get("status")
    now = now or datetime.now(timezone.utc)
    breached_at = None
    if due_date is not None:
        if (
            normalized_status == "CLOSED"
            and all_closed_at is not None
            and all_closed_at.astimezone(_BUSINESS_TIMEZONE).date() > due_date
        ):
            breached_at = datetime.combine(
                due_date + timedelta(days=1),
                time.min,
                tzinfo=_BUSINESS_TIMEZONE,
            ).astimezone(timezone.utc)
        elif normalized_status != "CLOSED" and now.astimezone(_BUSINESS_TIMEZONE).date() > due_date:
            breached_at = datetime.combine(
                due_date + timedelta(days=1),
                time.min,
                tzinfo=_BUSINESS_TIMEZONE,
            ).astimezone(timezone.utc)
    return preventive_at, all_closed_at, breached_at


def _lock_owned_link(cur, job: dict[str, Any]) -> Optional[datetime]:
    cur.execute(
        """
        SELECT remote_updated_at
        FROM voc_complaints.capa_link
        WHERE voc_case_id = %s AND sync_lock_token = %s
        FOR UPDATE
        """,
        (job["voc_case_id"], job["sync_lock_token"]),
    )
    row = cur.fetchone()
    if row is None:
        raise SyncLeaseLostError("CAPA sync lease lost before persistence")
    return _parse_datetime(row[0])


def _clear_owned_lease(cur, job: dict[str, Any]) -> None:
    cur.execute(
        """
        UPDATE voc_complaints.capa_link
        SET sync_lock_token = NULL, sync_locked_at = NULL, updated_at = NOW()
        WHERE voc_case_id = %s AND sync_lock_token = %s
        """,
        (job["voc_case_id"], job["sync_lock_token"]),
    )
    if cur.rowcount != 1:
        raise SyncLeaseLostError("CAPA sync lease lost while clearing persistence")


def persist_snapshot(
    conn,
    job: dict[str, Any],
    payload: dict[str, Any],
    etag: Optional[str],
) -> dict[str, Any]:
    remote_due_date = _parse_date(payload.get("due_date"))
    if payload.get("due_date") is not None and remote_due_date is None:
        raise ValueError("CAPA snapshot due_date must be an ISO date or null")
    remote_status = payload.get("status")
    preventive_at, all_closed_at, breached_at = _lifecycle_updates(
        payload,
        remote_due_date,
    )
    remote_updated_at = _parse_datetime(payload.get("updated_at"))
    if remote_updated_at is None:
        raise ValueError("CAPA snapshot updated_at must be timezone-aware")

    with conn.transaction():
        cur = conn.cursor()
        stored_remote_updated_at = _lock_owned_link(cur, job)
        if stored_remote_updated_at is not None and remote_updated_at < stored_remote_updated_at:
            cur.execute(
                """
                INSERT INTO voc_complaints.capa_snapshot
                    (voc_case_id, payload, sync_next_attempt_at)
                VALUES (%s, NULL, NOW() + make_interval(secs => %s))
                ON CONFLICT (voc_case_id) DO UPDATE
                SET sync_next_attempt_at = EXCLUDED.sync_next_attempt_at,
                    updated_at = NOW()
                """,
                (job["voc_case_id"], job.get("stale_seconds", _DEFAULT_STALE_SECONDS)),
            )
            _clear_owned_lease(cur, job)
            return {
                "status": "stale_ignored",
                "voc_case_id": job["voc_case_id"],
            }

        cur.execute(
            """
            INSERT INTO voc_complaints.capa_snapshot
                (voc_case_id, payload, etag, remote_updated_at, synced_at,
                 last_error, last_error_at)
            VALUES (%s, %s, %s, %s, NOW(), NULL, NULL)
            ON CONFLICT (voc_case_id) DO UPDATE
            SET payload = EXCLUDED.payload,
                etag = EXCLUDED.etag,
                remote_updated_at = EXCLUDED.remote_updated_at,
                synced_at = NOW(),
                last_error = NULL,
                last_error_at = NULL,
                sync_attempts = 0,
                sync_next_attempt_at = NULL,
                updated_at = NOW()
            WHERE voc_complaints.capa_snapshot.remote_updated_at IS NULL
               OR voc_complaints.capa_snapshot.remote_updated_at
                    <= EXCLUDED.remote_updated_at
            """,
            (job["voc_case_id"], Jsonb(payload), etag, remote_updated_at),
        )
        if cur.rowcount != 1:
            _clear_owned_lease(cur, job)
            return {
                "status": "stale_ignored",
                "voc_case_id": job["voc_case_id"],
            }
        cur.execute(
            """
            UPDATE voc_complaints.capa_link
            SET remote_updated_at = %s,
                remote_due_date = %s,
                remote_status = %s,
                preventive_action_published_at = %s,
                all_actions_closed_at = %s,
                breached_at = %s,
                sync_lock_token = NULL,
                sync_locked_at = NULL,
                updated_at = NOW()
            WHERE voc_case_id = %s AND sync_lock_token = %s
            """,
            (
                remote_updated_at,
                remote_due_date,
                remote_status,
                preventive_at,
                all_closed_at,
                breached_at,
                job["voc_case_id"],
                job["sync_lock_token"],
            ),
        )
        if cur.rowcount != 1:
            raise SyncLeaseLostError("CAPA sync lease lost before link persistence")
    return {"status": "synced", "voc_case_id": job["voc_case_id"], "etag": etag}


def persist_not_modified(conn, job: dict[str, Any]) -> dict[str, Any]:
    _, _, breached_at = _lifecycle_updates(
        {
            "status": job.get("remote_status"),
            "preventive_action_published_at": job.get("preventive_action_published_at"),
            "all_actions_closed_at": job.get("all_actions_closed_at"),
        },
        _parse_date(job.get("remote_due_date")),
    )
    with conn.transaction():
        cur = conn.cursor()
        _lock_owned_link(cur, job)
        cur.execute(
            """
            UPDATE voc_complaints.capa_snapshot
            SET synced_at = NOW(), last_error = NULL, last_error_at = NULL,
                sync_attempts = 0, sync_next_attempt_at = NULL,
                updated_at = NOW()
            WHERE voc_case_id = %s
            """,
            (job["voc_case_id"],),
        )
        if cur.rowcount != 1:
            raise RuntimeError("CAPA Wizard returned 304 before any local snapshot existed")
        cur.execute(
            """
            UPDATE voc_complaints.capa_link
            SET breached_at = %s,
                sync_lock_token = NULL,
                sync_locked_at = NULL,
                updated_at = NOW()
            WHERE voc_case_id = %s AND sync_lock_token = %s
            """,
            (breached_at, job["voc_case_id"], job["sync_lock_token"]),
        )
        if cur.rowcount != 1:
            raise SyncLeaseLostError("CAPA sync lease lost during 304 persistence")
    return {"status": "not_modified", "voc_case_id": job["voc_case_id"]}


def persist_sync_error(
    conn,
    job: dict[str, Any],
    error: Exception,
    *,
    permanent: bool,
) -> dict[str, Any]:
    prefix = "permanent" if permanent else "retryable"
    message = f"{prefix}:{type(error).__name__}: {error}"[:2000]
    attempts = int(job.get("sync_attempts") or 0) + 1
    retry_after = error.retry_after_seconds if isinstance(error, CapaWizardRetryableError) else None
    delay = None if permanent else sync_retry_delay_seconds(attempts, retry_after)
    with conn.transaction():
        cur = conn.cursor()
        _lock_owned_link(cur, job)
        cur.execute(
            """
            INSERT INTO voc_complaints.capa_snapshot
                (voc_case_id, payload, synced_at, last_error, last_error_at,
                 sync_attempts, sync_next_attempt_at)
            VALUES (%s, NULL, NULL, %s, NOW(), %s,
                    CASE WHEN %s THEN NULL
                         ELSE NOW() + make_interval(secs => %s) END)
            ON CONFLICT (voc_case_id) DO UPDATE
            SET last_error = EXCLUDED.last_error,
                last_error_at = NOW(),
                sync_attempts = EXCLUDED.sync_attempts,
                sync_next_attempt_at = EXCLUDED.sync_next_attempt_at,
                updated_at = NOW()
            """,
            (job["voc_case_id"], message, attempts, permanent, delay or 0),
        )
        _clear_owned_lease(cur, job)
    return {
        "status": "dead" if permanent else "retry",
        "voc_case_id": job["voc_case_id"],
        "error": message,
        "attempts": attempts,
        "retry_in_seconds": delay,
    }


def _with_connection(conn_factory: Callable[[], Any], operation: Callable[[Any], Any]) -> Any:
    conn = conn_factory()
    try:
        return operation(conn)
    finally:
        conn.close()


def _record_sync_error(
    conn_factory: Callable[[], Any],
    job: dict[str, Any],
    error: Exception,
    *,
    permanent: bool,
) -> dict[str, Any]:
    try:
        return _with_connection(
            conn_factory,
            lambda conn: persist_sync_error(
                conn,
                job,
                error,
                permanent=permanent,
            ),
        )
    except SyncLeaseLostError:
        return {"status": "lease_lost", "voc_case_id": job["voc_case_id"]}


def process_one(
    *,
    client: Optional[CapaWizardClient] = None,
    conn_factory: Callable[[], Any] = _get_pg_conn,
) -> dict[str, Any]:
    if not bridge_enabled():
        return {"status": "disabled", "reason": "CAPA_BRIDGE_ENABLED=0"}

    conn = conn_factory()
    try:
        job = claim_link(conn)
    finally:
        conn.close()
    if job is None:
        return {"status": "idle"}

    owns_client = client is None
    active_client = client
    request_id = f"voc-capa-sync:{socket.gethostname()}:{uuid.uuid4()}"
    try:
        if active_client is None:
            active_client = CapaWizardClient.from_env()
        payload, etag = active_client.get_lite(
            job["capa_id"],
            job["capa_number"],
            job.get("etag"),
            request_id,
        )
    except CapaWizardNotModified:
        try:
            return _with_connection(
                conn_factory,
                lambda conn: persist_not_modified(conn, job),
            )
        except SyncLeaseLostError:
            return {"status": "lease_lost", "voc_case_id": job["voc_case_id"]}
        except Exception as exc:
            return _record_sync_error(
                conn_factory,
                job,
                exc,
                permanent=False,
            )
    except CapaWizardPermanentError as exc:
        return _record_sync_error(conn_factory, job, exc, permanent=True)
    except CapaWizardRetryableError as exc:
        return _record_sync_error(conn_factory, job, exc, permanent=False)
    except Exception as exc:
        return _record_sync_error(conn_factory, job, exc, permanent=False)
    finally:
        if owns_client and active_client is not None:
            active_client.close()

    try:
        return _with_connection(
            conn_factory,
            lambda conn: persist_snapshot(conn, job, payload, etag),
        )
    except SyncLeaseLostError:
        return {"status": "lease_lost", "voc_case_id": job["voc_case_id"]}
    except Exception as exc:
        return _record_sync_error(conn_factory, job, exc, permanent=False)


@app.command()
def main(
    limit: int = typer.Option(100, "--limit", "--max-rows", min=1, max=1000),
) -> None:
    results: list[dict[str, Any]] = []
    for _ in range(limit):
        result = process_one()
        results.append(result)
        if result["status"] in {"disabled", "idle"}:
            break
    summary = {
        "processed": sum(result["status"] not in {"disabled", "idle"} for result in results),
        "synced": sum(result["status"] in {"synced", "not_modified", "stale_ignored"} for result in results),
        "retry": sum(result["status"] == "retry" for result in results),
        "dead": sum(result["status"] == "dead" for result in results),
        "lease_lost": sum(result["status"] == "lease_lost" for result in results),
        "status": results[-1]["status"] if results else "idle",
        "at": datetime.now(timezone.utc).isoformat(),
    }
    print(json.dumps(summary, sort_keys=True))
    if summary["dead"]:
        raise typer.Exit(code=2)


if __name__ == "__main__":
    app()


__all__ = [
    "SyncLeaseLostError",
    "claim_link",
    "persist_not_modified",
    "persist_snapshot",
    "persist_sync_error",
    "process_one",
    "sync_retry_delay_seconds",
]
