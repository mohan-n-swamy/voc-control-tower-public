"""
Mple activity sync — pulls /users/get-all-activity for each bookId
and updates training.mple_module_event time_spent_seconds + max_attempts.

Imported by mple_module_sync.py after module-detail pull; runs in same
transaction with same retry backoff (429/5xx resilience).

API contract (verified against docs/module-activity-pull-guide.md if present):
  GET https://api.mple.ai/users/get-all-activity?bookId={id}&filter={json}
  Header: x-api-key: ${MPLE_API_KEY}
  Expected response per-row fields: timeSpent (seconds), activityScore,
    attempts, maxAttempts, mple_user_id (ObjectId), training_name, module_name.
  NEEDS_LIVE_WIRE: verify actual field names + cardinality in prod Mple instance.

Unit semantics (per LLD §6):
  time_spent_seconds: INT, cumulative learner seconds on module
  max_attempts: INT, learner's max-attempt assignment (from course config)
  Both nullable (legacy courses, on-demand modules may not track).

Idempotency:
  Rows are matched by (mple_user_id, training_name, module_name) from activity
  payload, then UPDATEd in place (same transaction as module-detail UPSERT).
  Re-running activity sync in same run overwrites prior time/attempts values.
  A failed activity sync leaves module-detail changes intact (separate error path).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_HTTP_TIMEOUT_S = 10.0
_RATE_LIMIT_SLEEP_S = 30.0
_SERVER_ERROR_SLEEP_S = 5.0
_MAX_RATE_LIMIT_RETRIES = 1
_MAX_SERVER_ERROR_RETRIES = 1

_HTTP_STATUS_OK = 200
_HTTP_STATUS_RATE_LIMIT = 429
_HTTP_STATUS_NOT_FOUND = 404


# ---------------------------------------------------------------------------
# Fetch result
# ---------------------------------------------------------------------------


@dataclass
class _ActivityFetchResult:
    """Outcome of a single GET /users/get-all-activity?bookId={id} call."""

    status_code: int = 0
    payload: Optional[dict] = None
    rows_count: int = 0
    error: Optional[str] = (
        None  # one of: "auth", "not_found", "rate_limit", "server_5xx", "timeout", "decode_error", "unknown"
    )


def _build_http_client(timeout_s: float = _HTTP_TIMEOUT_S):
    """Defer httpx import so module load is fast."""
    import httpx  # type: ignore[import]

    return httpx.Client(timeout=timeout_s)


def _fetch_activity(
    client,
    base_url: str,
    api_key: str,
    book_id: str,
    log: logging.Logger,
) -> _ActivityFetchResult:
    """Single GET /users/get-all-activity?bookId={id} with retry policy.

    Same backoff as module-detail fetch: 1 retry for 429 (30s sleep),
    1 retry for 5xx (5s sleep).

    Returns _ActivityFetchResult. Caller classifies further.
    """
    import httpx  # type: ignore[import]

    url = base_url.rstrip("/") + "/users/get-all-activity"
    # Standard Mple filter: active learners + completed/in-progress modules.
    filter_json = json.dumps(
        {
            "isActive": True,
            "sortBy": "name",
            "limit": 10000,  # per-book activity rows
        }
    )
    params = {
        "bookId": book_id,
        "filter": filter_json,
    }
    # /users/get-all-activity is an UNDOCUMENTED SPA-internal route (absent from
    # the mple.ai Tech Integration Guide). It currently answers 401 to the
    # api-key and 500 to a bearer token — it cannot succeed by any auth we hold.
    # We still send the api-key (the documented model) and treat any failure as
    # best-effort: activity enrichment must never gate the core sync. See
    # src/lib/mple_auth.py for the endpoint-family matrix.
    headers = {"x-api-key": api_key, "Accept": "application/json"}

    rate_limit_retries = 0
    server_error_retries = 0

    while True:
        try:
            resp = client.get(url, params=params, headers=headers)
        except httpx.TimeoutException:
            log.warning("mple_activity_timeout", extra={"book_id": book_id})
            return _ActivityFetchResult(error="timeout")
        except httpx.HTTPError as exc:
            log.warning("mple_activity_http_error", extra={"book_id": book_id, "reason": str(exc)[:160]})
            return _ActivityFetchResult(error="unknown")

        status = resp.status_code

        if status == _HTTP_STATUS_OK:
            try:
                payload = resp.json()
            except (json.JSONDecodeError, ValueError):
                log.warning(
                    "mple_activity_decode_error",
                    extra={"book_id": book_id, "body_prefix": resp.text[:120] if resp.text else ""},
                )
                return _ActivityFetchResult(status_code=status, error="decode_error")
            rows = payload.get("data", {}).get("results", []) if isinstance(payload, dict) else []
            rows_count = len(rows) if isinstance(rows, list) else 0
            return _ActivityFetchResult(status_code=status, payload=payload, rows_count=rows_count)

        if status in (401, 403):
            log.error("mple_activity_auth_failed", extra={"book_id": book_id, "status": status})
            return _ActivityFetchResult(status_code=status, error="auth")

        if status == _HTTP_STATUS_NOT_FOUND:
            log.warning("mple_activity_book_not_found", extra={"book_id": book_id})
            return _ActivityFetchResult(status_code=status, error="not_found")

        if status == _HTTP_STATUS_RATE_LIMIT:
            if rate_limit_retries < _MAX_RATE_LIMIT_RETRIES:
                rate_limit_retries += 1
                log.warning(
                    "mple_activity_rate_limited_retry",
                    extra={"book_id": book_id, "sleep_s": _RATE_LIMIT_SLEEP_S, "retry": rate_limit_retries},
                )
                time.sleep(_RATE_LIMIT_SLEEP_S)
                continue
            log.error("mple_activity_rate_limited_exhausted", extra={"book_id": book_id})
            return _ActivityFetchResult(status_code=status, error="rate_limit")

        if 500 <= status < 600:
            if server_error_retries < _MAX_SERVER_ERROR_RETRIES:
                server_error_retries += 1
                log.warning(
                    "mple_activity_server_error_retry",
                    extra={"book_id": book_id, "status": status, "retry": server_error_retries},
                )
                time.sleep(_SERVER_ERROR_SLEEP_S)
                continue
            log.warning("mple_activity_server_error_exhausted", extra={"book_id": book_id, "status": status})
            return _ActivityFetchResult(status_code=status, error="server_5xx")

        log.warning("mple_activity_unexpected_status", extra={"book_id": book_id, "status": status})
        return _ActivityFetchResult(status_code=status, error="unknown")


# ---------------------------------------------------------------------------
# Activity row → UPDATE mapping
# ---------------------------------------------------------------------------


def _update_activity_for_book(
    conn,
    payload: dict,
    log: logging.Logger,
) -> tuple[int, int]:
    """Parse activity rows from payload; UPDATE mple_module_event for each.

    Expected activity row fields (NEEDS_LIVE_WIRE):
      mple_user_id (ObjectId string)
      training_name (matches module-detail trainingName)
      module_name (matches module-detail moduleName)
      timeSpent (integer seconds, nullable)
      maxAttempts (integer, nullable)
      attempts (integer, already in mple_module_event; only update if larger)

    Returns (rows_processed, rows_updated). A row is "updated" only if it
    matched an existing (mple_user_id, training_name, module_name) in
    training.mple_module_event.

    Matching is case-sensitive (same as module-detail pull); empty/missing
    values are logged but do not UPDATE.

    Rolls forward max_attempts in-place only if activity.attempts > current
    value (no downgrade).
    """
    rows_processed = 0
    rows_updated = 0

    data = (payload or {}).get("data") or {}
    results = data.get("results") or []
    if not isinstance(results, list):
        log.warning("mple_activity_results_not_list")
        return rows_processed, rows_updated

    with conn.cursor() as cur:
        for row in results:
            if not isinstance(row, dict):
                log.warning("mple_activity_row_not_dict")
                continue

            rows_processed += 1

            mple_user_id = (row.get("mple_user_id") or "").strip()
            training_name = (row.get("training_name") or "").strip()
            module_name = (row.get("module_name") or "").strip()

            if not all([mple_user_id, training_name, module_name]):
                log.debug(
                    "mple_activity_row_missing_key",
                    extra={"keys_present": [k for k in ["mple_user_id", "training_name", "module_name"] if row.get(k)]},
                )
                continue

            # Extract numeric fields; NULL is acceptable.
            time_spent = row.get("timeSpent")
            max_attempts = row.get("maxAttempts")
            attempts = row.get("attempts")

            # Coerce to int if present and numeric-like.
            if time_spent is not None:
                try:
                    time_spent = int(time_spent)
                except (ValueError, TypeError):
                    log.debug("mple_activity_time_spent_not_numeric", extra={"value": time_spent})
                    time_spent = None

            if max_attempts is not None:
                try:
                    max_attempts = int(max_attempts)
                except (ValueError, TypeError):
                    log.debug("mple_activity_max_attempts_not_numeric", extra={"value": max_attempts})
                    max_attempts = None

            if attempts is not None:
                try:
                    attempts = int(attempts)
                except (ValueError, TypeError):
                    log.debug("mple_activity_attempts_not_numeric", extra={"value": attempts})
                    attempts = None

            # UPDATE: both time_spent_seconds and max_attempts are set.
            # attempts is already in mple_module_event (mig 149); only update
            # if activity.attempts > current (rollforward, no downgrade).
            cur.execute(
                """
                UPDATE training.mple_module_event
                   SET time_spent_seconds = COALESCE(%s, time_spent_seconds),
                       max_attempts = COALESCE(%s, max_attempts),
                       attempts = GREATEST(attempts, COALESCE(%s, attempts))
                 WHERE mple_user_id = %s
                   AND training_name = %s
                   AND module_name = %s
                   AND (
                       %s IS NOT NULL  -- time_spent
                       OR %s IS NOT NULL  -- max_attempts
                       OR %s > COALESCE(attempts, 0)  -- attempts rollforward
                   )
                """,
                (
                    time_spent,
                    max_attempts,
                    attempts,
                    mple_user_id,
                    training_name,
                    module_name,
                    time_spent,
                    max_attempts,
                    attempts or 0,
                ),
            )
            if cur.rowcount > 0:
                rows_updated += cur.rowcount

    return rows_processed, rows_updated


# ---------------------------------------------------------------------------
# Public sync interface
# ---------------------------------------------------------------------------


def sync_activity_for_books(
    conn,
    book_ids: list[str],
    api_key: str,
    base_url: str,
    log: logging.Logger,
) -> tuple[int, int, int]:
    """Fetch activity for each bookId; UPDATE mple_module_event in same transaction.

    Called AFTER module-detail pull completes (in the same transaction).

    book_ids: list of active course Mongo ObjectIds (populated by mple_module_sync.py
              during module-detail pull — unique training_name values assigned to
              active learners).

    Returns (books_total, books_succeeded, errors_accumulator).
    - books_total: len(book_ids)
    - books_succeeded: count where fetch succeeded (error == None)
    - errors_accumulator: count of (404 + auth + rate-limit + 5xx + timeout)

    Errors are logged at WARNING/ERROR level and do NOT roll back the transaction
    (module-detail changes remain committed; activity sync is advisory on time/attempts).

    Per LLD §6, 429/5xx errors increment the sync_run.errors counter; the run itself
    does not abort (run status: "partial" if accumulated errors > 0).
    """
    books_total = len(book_ids)
    books_succeeded = 0
    errors_accumulator = 0

    if not book_ids:
        log.info("sync_activity_no_books")
        return books_total, books_succeeded, errors_accumulator

    if not api_key:
        log.error("sync_activity_api_key_missing")
        return books_total, 0, books_total

    try:
        client = _build_http_client()
    except Exception as exc:
        log.error("sync_activity_httpx_init_failed", extra={"reason": str(exc)[:200]})
        return books_total, 0, books_total

    try:
        for book_id in book_ids:
            result = _fetch_activity(client, base_url, api_key, book_id, log)

            if result.error == "auth":
                log.error("sync_activity_auth_failed", extra={"book_id": book_id})
                errors_accumulator += 1
                continue
            if result.error == "rate_limit":
                log.error("sync_activity_rate_limit", extra={"book_id": book_id})
                errors_accumulator += 1
                continue
            if result.error == "not_found":
                log.warning("sync_activity_book_not_found", extra={"book_id": book_id})
                errors_accumulator += 1
                continue
            if result.error in ("timeout", "server_5xx", "decode_error", "unknown"):
                log.warning("sync_activity_fetch_failed", extra={"book_id": book_id, "error": result.error})
                errors_accumulator += 1
                continue

            # Fetch succeeded; update rows.
            books_succeeded += 1
            if result.payload:
                try:
                    rows_processed, rows_updated = _update_activity_for_book(conn, result.payload, log)
                    log.info(
                        "sync_activity_updated",
                        extra={
                            "book_id": book_id,
                            "rows_fetched": result.rows_count,
                            "rows_processed": rows_processed,
                            "rows_updated": rows_updated,
                        },
                    )
                except Exception as exc:
                    log.warning(
                        "sync_activity_update_failed",
                        extra={"book_id": book_id, "reason": str(exc)[:200]},
                    )
                    # Do NOT increment errors; this is a per-book update failure.
                    # If rows were partially updated, they remain (transaction is
                    # not rolled back by sync_activity).
            else:
                log.warning("sync_activity_empty_payload", extra={"book_id": book_id})

    finally:
        try:
            client.close()
        except Exception:
            pass

    return books_total, books_succeeded, errors_accumulator
