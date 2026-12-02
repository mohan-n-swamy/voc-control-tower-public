"""POST/GET /v1/voc/case/{id}/fetch-calls — on-demand CDR fetch + transcribe.

Locked design (Mohan 2026-07-23): fully ON-DEMAND transcription, no bulk/batch
STT. The agent presses "Fetch calls & transcribe" on the case page; this
endpoint runs the chain (src.lib.cdr_case_fetch) asynchronously:

  resolve case → phone/request_id → fetch_cdr_day × N days (31s TelephonyProvider
  pacing — why this is 202 + poll, not sync) → import matching rows via the
  cdr_import subprocess (dedup + queue advancement preserved) → STT + LLM
  summary for each NEW answered row → re-fire the case summary.

State lives in voc_complaints.fetch_call_job (mig 173); the GET poll returns
stage + counts. One active job per case: a second POST while a non-stale job
is running → 409.

Auth: X-Internal-Key + M24 RBAC (voc_agent tier to fire; any authenticated
ctx to poll — the job row carries no PII, only counters).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from src.lib.cdr_case_fetch import MAX_DAYS, STAGE_QUEUED, run_fetch_chain
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.routes_mutations import actor_identity
from src.shared.auth_gate import require_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_fetch_calls"])
logger = logging.getLogger("voc-complaints-api.fetch-calls")


class FetchCallsRequest(BaseModel):
    days: int = Field(
        default=3,
        ge=1,
        le=MAX_DAYS,
        description="TelephonyProvider CDR days to scan backwards from today (API serves last 15 max).",
    )


class FetchCallsAccepted(BaseModel):
    job_id: int
    voc_case_id: int
    status: str
    stage: str
    poll_url: str


# pii-mask: not-applicable — mutation returns fetch-job metadata only, no customer fields
@router.post(
    "/case/{voc_case_id}/fetch-calls",
    summary="On-demand: scan TelephonyProvider CDR for this case, import + transcribe new calls",
    status_code=202,
    dependencies=[
        Depends(require_internal_key),
        Depends(get_ctx),
        Depends(require_tier("voc_agent")),
    ],
)
def fetch_calls(
    background_tasks: BackgroundTasks,
    body: Optional[FetchCallsRequest] = None,
    voc_case_id: int = Path(..., ge=1),
    identity: tuple[str, str] = Depends(actor_identity),
) -> FetchCallsAccepted:
    actor, _actor_role = identity
    days = body.days if body else 3

    with pg_conn() as conn:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute(
                "SELECT voc_case_id FROM voc_complaints.case WHERE voc_case_id = %s",
                (voc_case_id,),
            )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")

            # One active job per case. Jobs running longer than the stale
            # window (service restarted mid-chain) don't block a new fetch.
            cur.execute(
                """
                SELECT job_id FROM voc_complaints.fetch_call_job
                 WHERE voc_case_id = %s
                   AND status = 'running'
                   AND created_at > NOW() - INTERVAL '30 minutes'
                 LIMIT 1
                """,
                (voc_case_id,),
            )
            running = cur.fetchone()
            if running is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"fetch-calls job {running[0]} already running for this case",
                )

            cur.execute(
                """
                INSERT INTO voc_complaints.fetch_call_job
                    (voc_case_id, status, stage, days, created_by, trigger_source)
                VALUES (%s, 'running', %s, %s, %s, 'manual')
                RETURNING job_id
                """,
                (voc_case_id, STAGE_QUEUED, days, actor),
            )
            job_id = int(cur.fetchone()[0])

    # Chain runs after the 202 is sent (sync fn → threadpool). It owns its
    # own DB connection; the request's conn is already closed here.
    background_tasks.add_task(
        run_fetch_chain,
        job_id=job_id,
        voc_case_id=voc_case_id,
        days=days,
        actor=actor,
        trigger_source="manual",
        log=logger,
    )
    logger.info(
        "fetch_calls_accepted",
        extra={"voc_case_id": voc_case_id, "job_id": job_id, "days": days, "actor": actor},
    )
    return FetchCallsAccepted(
        job_id=job_id,
        voc_case_id=voc_case_id,
        status="running",
        stage=STAGE_QUEUED,
        poll_url=f"/v1/voc/case/{voc_case_id}/fetch-calls/{job_id}",
    )


# pii-mask: not-applicable — poll response contains fetch-job metadata and aggregate counts only
@router.get(
    "/case/{voc_case_id}/fetch-calls/{job_id}",
    summary="Poll a fetch-calls job (stage + counts + error)",
    dependencies=[Depends(require_internal_key), Depends(get_ctx)],
)
def fetch_calls_job_status(
    voc_case_id: int = Path(..., ge=1),
    job_id: int = Path(..., ge=1),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT job_id, voc_case_id, status, stage, days, counts, error,
                       created_by, trigger_source, created_at, updated_at, finished_at
                  FROM voc_complaints.fetch_call_job
                 WHERE job_id = %s AND voc_case_id = %s
                """,
                (job_id, voc_case_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(
                    status_code=404, detail=f"fetch-calls job {job_id} not found for case {voc_case_id}"
                )
            cols = [d.name for d in cur.description]
    job = {c: (v.isoformat() if hasattr(v, "isoformat") else v) for c, v in zip(cols, row, strict=False)}
    return {"job": job}
