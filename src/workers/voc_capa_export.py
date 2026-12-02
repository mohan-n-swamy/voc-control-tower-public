"""One-shot durable exporter for VoC CAPA bridge outbox rows.

Claim commits before the CAPA Wizard call.  Remote idempotency plus a stale
delivery lease makes crash replay safe without holding a DB transaction over
the network.
"""

from __future__ import annotations

import json
import os
import socket
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import typer

from src.lib.capa_wizard_client import (
    CapaWizardClient,
    CapaWizardPermanentError,
    CapaWizardRetryableError,
)

app = typer.Typer(name="voc-capa-export", add_completion=False)

_MAX_ATTEMPTS_DEFAULT = 8
_LEASE_MINUTES = 10
_MAX_BACKOFF_SECONDS = 3600


def _get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator")


def _row_to_dict(cur, row) -> dict[str, Any]:
    return {column.name: value for column, value in zip(cur.description, row, strict=True)}


def retry_delay_seconds(
    attempt: int,
    retry_after_seconds: Optional[int] = None,
) -> int:
    """Bound exponential retry delay; Retry-After may extend but never unbound."""

    exponential = min(_MAX_BACKOFF_SECONDS, 15 * (2 ** max(0, attempt - 1)))
    if retry_after_seconds is None:
        return exponential
    return min(_MAX_BACKOFF_SECONDS, max(exponential, retry_after_seconds))


def _configured_max_attempts() -> int:
    raw = os.environ.get("CAPA_BRIDGE_MAX_ATTEMPTS", str(_MAX_ATTEMPTS_DEFAULT))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("CAPA_BRIDGE_MAX_ATTEMPTS must be an integer") from exc
    if not 1 <= value <= 50:
        raise ValueError("CAPA_BRIDGE_MAX_ATTEMPTS must be between 1 and 50")
    return value


def claim_export(
    conn,
    worker_id: str,
    max_attempts: int,
) -> Optional[dict[str, Any]]:
    """Lease one due row with SKIP LOCKED and commit the lease only."""

    with conn.transaction():
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE voc_complaints.capa_export_outbox
            SET state = 'dead', next_attempt_at = NULL,
                last_error = COALESCE(last_error, 'max_attempts_exhausted'),
                locked_at = NULL, locked_by = NULL, updated_at = NOW()
            WHERE attempts >= %s
              AND (
                    state IN ('pending', 'retry')
                    OR (
                        state = 'delivering'
                        AND COALESCE(locked_at, '-infinity'::timestamptz)
                            < NOW() - make_interval(mins => %s)
                    )
                  )
            """,
            (max_attempts, _LEASE_MINUTES),
        )
        cur.execute(
            """
            SELECT outbox_id, voc_case_id, idempotency_key, payload_hash, payload,
                   attempts, request_id
            FROM voc_complaints.capa_export_outbox
            WHERE (
                    (
                        state IN ('pending', 'retry')
                        AND COALESCE(next_attempt_at, requested_at) <= NOW()
                    )
                    OR (
                        state = 'delivering'
                        AND COALESCE(locked_at, '-infinity'::timestamptz)
                            < NOW() - make_interval(mins => %s)
                    )
                  )
              AND attempts < %s
            ORDER BY COALESCE(next_attempt_at, requested_at), outbox_id
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """,
            (_LEASE_MINUTES, max_attempts),
        )
        row = cur.fetchone()
        if row is None:
            return None
        job = _row_to_dict(cur, row)
        attempts = int(job["attempts"]) + 1
        cur.execute(
            """
            UPDATE voc_complaints.capa_export_outbox
            SET state = 'delivering', attempts = %s, locked_at = NOW(),
                locked_by = %s, last_error = NULL, updated_at = NOW()
            WHERE outbox_id = %s
            """,
            (attempts, worker_id, job["outbox_id"]),
        )
        job["attempts"] = attempts
        job["worker_id"] = worker_id
        return job


def _dead_letter_link_conflict(
    cur,
    job: dict[str, Any],
    error: str,
) -> dict[str, Any]:
    cur.execute(
        """
        UPDATE voc_complaints.capa_export_outbox
        SET state = 'dead', next_attempt_at = NULL, last_error = %s,
            locked_at = NULL, locked_by = NULL, updated_at = NOW()
        WHERE outbox_id = %s AND state = 'delivering' AND locked_by = %s
        """,
        (error, job["outbox_id"], job["worker_id"]),
    )
    if cur.rowcount != 1:
        raise RuntimeError("CAPA export lease lost during canonical-link conflict")
    return {"status": "dead", "error": error, "voc_case_id": job["voc_case_id"]}


def persist_delivery(conn, job: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    """Persist one immutable canonical link, or dead-letter a remote mismatch."""

    capa_id = str(response["capa_id"])
    capa_number = str(response["capa_number"])
    capa_url = str(response["capa_url"])
    remote_updated_at = response["updated_at"]

    with conn.transaction():
        cur = conn.cursor()
        cur.execute(
            """
            SELECT capa_id, capa_number
            FROM voc_complaints.capa_link
            WHERE voc_case_id = %s
            FOR UPDATE
            """,
            (job["voc_case_id"],),
        )
        existing = cur.fetchone()
        if existing is not None and (existing[0] != capa_id or existing[1] != capa_number):
            error = "canonical_link_conflict: CAPA Wizard returned a different CAPA for this VoC case"
            return _dead_letter_link_conflict(cur, job, error)

        link_needs_update = existing is not None
        if existing is None:
            cur.execute(
                """
                INSERT INTO voc_complaints.capa_link
                    (voc_case_id, capa_id, capa_number, capa_url, remote_updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                (job["voc_case_id"], capa_id, capa_number, capa_url, remote_updated_at),
            )
            if cur.rowcount != 1:
                cur.execute(
                    """
                    SELECT capa_id, capa_number
                    FROM voc_complaints.capa_link
                    WHERE voc_case_id = %s
                    FOR UPDATE
                    """,
                    (job["voc_case_id"],),
                )
                raced = cur.fetchone()
                if raced is None or raced[0] != capa_id or raced[1] != capa_number:
                    error = "canonical_identity_collision: CAPA id or number is already " "linked to another VoC case"
                    return _dead_letter_link_conflict(cur, job, error)
                link_needs_update = True

        if link_needs_update:
            cur.execute(
                """
                UPDATE voc_complaints.capa_link
                SET capa_url = %s, remote_updated_at = %s, updated_at = NOW()
                WHERE voc_case_id = %s AND capa_id = %s AND capa_number = %s
                """,
                (capa_url, remote_updated_at, job["voc_case_id"], capa_id, capa_number),
            )
            if cur.rowcount != 1:
                error = "canonical_link_conflict: CAPA link changed during delivery persistence"
                return _dead_letter_link_conflict(cur, job, error)
        cur.execute(
            """
            UPDATE voc_complaints.capa_export_outbox
            SET state = 'delivered', delivered_at = NOW(), next_attempt_at = NULL,
                last_error = NULL, locked_at = NULL, locked_by = NULL,
                updated_at = NOW()
            WHERE outbox_id = %s AND state = 'delivering' AND locked_by = %s
            """,
            (job["outbox_id"], job["worker_id"]),
        )
        if cur.rowcount != 1:
            raise RuntimeError("CAPA export lease lost before delivery persistence")

    return {
        "status": "delivered",
        "voc_case_id": job["voc_case_id"],
        "capa_id": capa_id,
        "capa_number": capa_number,
    }


def persist_failure(
    conn,
    job: dict[str, Any],
    error: Exception,
    *,
    permanent: bool,
    max_attempts: int,
) -> dict[str, Any]:
    attempts = int(job["attempts"])
    dead = permanent or attempts >= max_attempts
    message = f"{type(error).__name__}: {error}"[:2000]
    retry_after = error.retry_after_seconds if isinstance(error, CapaWizardRetryableError) else None
    delay = retry_delay_seconds(attempts, retry_after)

    with conn.transaction():
        cur = conn.cursor()
        if dead:
            cur.execute(
                """
                UPDATE voc_complaints.capa_export_outbox
                SET state = 'dead', next_attempt_at = NULL, last_error = %s,
                    locked_at = NULL, locked_by = NULL, updated_at = NOW()
                WHERE outbox_id = %s AND locked_by = %s
                """,
                (message, job["outbox_id"], job["worker_id"]),
            )
        else:
            cur.execute(
                """
                UPDATE voc_complaints.capa_export_outbox
                SET state = 'retry', next_attempt_at = NOW() + make_interval(secs => %s),
                    last_error = %s, locked_at = NULL, locked_by = NULL,
                    updated_at = NOW()
                WHERE outbox_id = %s AND locked_by = %s
                """,
                (delay, message, job["outbox_id"], job["worker_id"]),
            )
        if cur.rowcount != 1:
            raise RuntimeError("CAPA export lease lost before failure persistence")

    return {
        "status": "dead" if dead else "retry",
        "voc_case_id": job["voc_case_id"],
        "attempts": attempts,
        "retry_in_seconds": None if dead else delay,
        "error": message,
    }


def process_one(
    *,
    client: Optional[CapaWizardClient] = None,
    conn_factory: Callable[[], Any] = _get_pg_conn,
    worker_id: Optional[str] = None,
    max_attempts: Optional[int] = None,
) -> dict[str, Any]:
    if os.environ.get("CAPA_BRIDGE_ENABLED", "0").strip() != "1":
        return {"status": "disabled", "reason": "CAPA_BRIDGE_ENABLED=0"}

    effective_max_attempts = max_attempts or _configured_max_attempts()
    worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    conn = conn_factory()
    try:
        job = claim_export(conn, worker_id, effective_max_attempts)
    finally:
        conn.close()
    if job is None:
        return {"status": "idle"}

    owns_client = client is None
    active_client = client
    try:
        if active_client is None:
            active_client = CapaWizardClient.from_env()
        response = active_client.create_or_replay(
            job["payload"],
            job["idempotency_key"],
            job.get("request_id") or str(uuid.uuid4()),
        )
    except CapaWizardPermanentError as exc:
        conn = conn_factory()
        try:
            return persist_failure(
                conn,
                job,
                exc,
                permanent=True,
                max_attempts=effective_max_attempts,
            )
        finally:
            conn.close()
    except CapaWizardRetryableError as exc:
        conn = conn_factory()
        try:
            return persist_failure(
                conn,
                job,
                exc,
                permanent=False,
                max_attempts=effective_max_attempts,
            )
        finally:
            conn.close()
    except Exception as exc:  # defensive: no claimed row may disappear silently
        conn = conn_factory()
        try:
            return persist_failure(
                conn,
                job,
                exc,
                permanent=False,
                max_attempts=effective_max_attempts,
            )
        finally:
            conn.close()
    finally:
        if owns_client and active_client is not None:
            active_client.close()

    try:
        conn = conn_factory()
        try:
            return persist_delivery(conn, job, response)
        finally:
            conn.close()
    except Exception as exc:
        conn = conn_factory()
        try:
            return persist_failure(
                conn,
                job,
                exc,
                permanent=False,
                max_attempts=effective_max_attempts,
            )
        finally:
            conn.close()


@app.command()
def main(
    limit: int = typer.Option(25, "--limit", "--max-rows", min=1, max=500),
    max_attempts: int = typer.Option(
        0,
        help="Override CAPA_BRIDGE_MAX_ATTEMPTS; 0 reads environment",
        min=0,
        max=50,
    ),
) -> None:
    results: list[dict[str, Any]] = []
    for _ in range(limit):
        result = process_one(max_attempts=max_attempts or None)
        results.append(result)
        if result["status"] in {"disabled", "idle"}:
            break

    summary = {
        "processed": sum(result["status"] not in {"disabled", "idle"} for result in results),
        "delivered": sum(result["status"] == "delivered" for result in results),
        "retry": sum(result["status"] == "retry" for result in results),
        "dead": sum(result["status"] == "dead" for result in results),
        "status": results[-1]["status"] if results else "idle",
        "at": datetime.now(timezone.utc).isoformat(),
    }
    print(json.dumps(summary, sort_keys=True))
    if summary["dead"]:
        raise typer.Exit(code=2)


if __name__ == "__main__":
    app()


__all__ = [
    "claim_export",
    "persist_delivery",
    "persist_failure",
    "process_one",
    "retry_delay_seconds",
]
