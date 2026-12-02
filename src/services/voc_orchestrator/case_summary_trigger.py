"""
src/services/voc_orchestrator/case_summary_trigger.py

Hybrid eager/lazy trigger for the Case Summary Synthesis service (per
docs/plans/case-summary-synthesis.md Decision B3, locked 2026-05-09).

Called from the queue transition handler when a row reaches `extracted` state:
  - Looks up the row's nps.extraction (severity + voc_category + voc_subcategory)
  - Eager path: severity ≥ 4 OR fatal-marked failure_point → POST /v1/case-summary/{id}/synthesize NOW
  - Lazy path: everything else → no-op (case_summary_api will synthesize on first GET)

Implementation:
  - Fire-and-forget — synthesizer errors NEVER fail the transition (logged only)
  - Uses asyncio.create_task so the transition response returns immediately
  - 30s timeout on the HTTP call (synthesizer median ~2-4s with cache hits)

V-gate: caller passes the queue_id post-transition; we look up extraction +
decide. If extraction missing (race condition — extractor hasn't INSERTed yet),
we fall through to lazy (synthesize will be triggered later by first GET).
"""

from __future__ import annotations

import asyncio
import logging
import os

import httpx

from src.shared.voc_taxonomy import is_fatal

logger = logging.getLogger("voc-orchestrator.case_summary_trigger")

# Eager threshold: severity ≥ this → call synthesizer eagerly
_EAGER_SEVERITY_THRESHOLD = 4

# HTTP timeout for synthesizer call (sec). Sonnet+thinking median ~2-4s,
# cache miss ~6-8s. Cap conservative at 30s to allow first-call cache write.
_SYNTHESIZE_TIMEOUT_S = 30.0

# Internal API key reused from voc-orchestrator env
_INTERNAL_KEY_ENV = "VOC_CT_INTERNAL_API_KEY"

# case-summary-api URL — defaults to the docker-compose service name on :8004,
# override via env for non-docker dev or remote testing.
_CASE_SUMMARY_URL_ENV = "CASE_SUMMARY_API_URL"
_DEFAULT_URL = "http://voc-ct-case-summary:8004"


async def maybe_trigger_synthesis(db, queue_id: int, *, request_id: str = "-") -> None:
    """Inspect nps.extraction for the given queue_id; if eager-criteria met,
    fire POST /v1/case-summary/{queue_id}/synthesize as a background task.

    Caller should NOT await beyond returning (uses asyncio.create_task).
    Errors are logged but never raised — transition handler must remain green.

    Args:
      db: asyncpg connection (already in scope from get_db)
      queue_id: nps.callback_queue.queue_id that just transitioned to 'extracted'
      request_id: for log correlation across services
    """
    try:
        eager = await _should_synthesize_eagerly(db, queue_id, request_id=request_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "case_summary_trigger.lookup_failed",
            extra={
                "request_id": request_id,
                "queue_id": queue_id,
                "error": str(exc)[:300],
            },
        )
        return

    if not eager:
        logger.info(
            "case_summary_trigger.lazy_path",
            extra={"request_id": request_id, "queue_id": queue_id},
        )
        return

    # Fire-and-forget: schedule the HTTP call without blocking the transition response
    asyncio.create_task(
        _synthesize_async(queue_id, request_id=request_id),
        name=f"case-summary-synthesize-{queue_id}",
    )
    logger.info(
        "case_summary_trigger.eager_scheduled",
        extra={"request_id": request_id, "queue_id": queue_id},
    )


async def _should_synthesize_eagerly(db, queue_id: int, *, request_id: str) -> bool:
    """True if nps.extraction for queue_id has severity ≥4 OR fatal-marked
    voc_category/voc_subcategory pair.

    Returns False if no extraction row exists (race or missing data) — lazy
    path will catch it later.
    """
    row = await db.fetchrow(
        """
        SELECT severity_within_step, voc_category, voc_subcategory
        FROM nps.extraction
        WHERE queue_id = $1
        ORDER BY extracted_at DESC
        LIMIT 1
        """,
        queue_id,
    )
    if not row:
        logger.info(
            "case_summary_trigger.no_extraction_yet",
            extra={"request_id": request_id, "queue_id": queue_id},
        )
        return False

    severity = row["severity_within_step"]
    voc_cat = row["voc_category"]
    voc_subcat = row["voc_subcategory"]

    sev_eager = severity is not None and severity >= _EAGER_SEVERITY_THRESHOLD
    fatal_eager = is_fatal(voc_cat, voc_subcat)

    if sev_eager:
        logger.info(
            "case_summary_trigger.eager_severity",
            extra={"request_id": request_id, "queue_id": queue_id, "severity": severity},
        )
    if fatal_eager:
        logger.info(
            "case_summary_trigger.eager_fatal",
            extra={
                "request_id": request_id,
                "queue_id": queue_id,
                "voc_category": voc_cat,
                "voc_subcategory": voc_subcat,
            },
        )

    return sev_eager or fatal_eager


async def _synthesize_async(queue_id: int, *, request_id: str) -> None:
    """Fire POST to case-summary-api. Errors logged + swallowed.

    This runs OUTSIDE the transition handler's request scope — so it must
    not touch the transition's DB transaction.
    """
    base_url = os.environ.get(_CASE_SUMMARY_URL_ENV, _DEFAULT_URL).rstrip("/")
    url = f"{base_url}/v1/case-summary/{queue_id}/synthesize"
    api_key = os.environ.get(_INTERNAL_KEY_ENV, "")
    if not api_key:
        logger.warning(
            "case_summary_trigger.no_api_key",
            extra={"request_id": request_id, "queue_id": queue_id},
        )
        return

    headers = {
        "X-Internal-Key": api_key,
        "X-Request-Id": request_id,
        "Content-Type": "application/json",
    }
    body = {"force_resynthesize": False}

    try:
        async with httpx.AsyncClient(timeout=_SYNTHESIZE_TIMEOUT_S) as client:
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code >= 400:
                logger.warning(
                    "case_summary_trigger.synthesize_http_error",
                    extra={
                        "request_id": request_id,
                        "queue_id": queue_id,
                        "status_code": resp.status_code,
                        "body": resp.text[:300],
                    },
                )
                return
            data = resp.json() if resp.content else {}
            logger.info(
                "case_summary_trigger.synthesize_ok",
                extra={
                    "request_id": request_id,
                    "queue_id": queue_id,
                    "version": data.get("version"),
                    "is_llm_generated": data.get("is_llm_generated"),
                    "cost_usd": data.get("cost_usd"),
                },
            )
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        logger.warning(
            "case_summary_trigger.synthesize_request_error",
            extra={
                "request_id": request_id,
                "queue_id": queue_id,
                "error": str(exc)[:300],
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "case_summary_trigger.synthesize_unexpected_error",
            extra={
                "request_id": request_id,
                "queue_id": queue_id,
                "error": str(exc)[:300],
            },
        )
