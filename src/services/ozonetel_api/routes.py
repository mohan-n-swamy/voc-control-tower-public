"""TelephonyProvider_api /v1/* endpoints. X-Internal-Key gated.

Read-only access to:
- TelephonyProvider.call_recording (metadata)
- TelephonyProvider.transcript     (raw_text_redacted by default; raw_text only via ?include_pii=1)
- TelephonyProvider.call_summary   (Claude narrative summaries)

Per docs/plans/TelephonyProvider-spec.md §5.

2026-05-15 Pass-3 Axis 7 PII guard (forward-proof):
Every read endpoint now routes its payload through `mask_pii_for_tier`
so org_viewer never sees customer-voice prose in summary_text /
key_quote / next_action_hint / raw_text. Today the call_summary table is
0 rows in prod; the moment W2 case_summary_recommender starts emitting,
every read would leak — fixed BEFORE go-live.

In addition, every read records one row in rbac.access_log via
`log_access` so we have an audit trail of who touched what (pass-1
carryover, applied here so TelephonyProvider matches the sibling services). The
existing `?include_pii=1` reveal branch on /transcript/{id} preserves
its richer audit row via `audit.log_reveal()` (transcript-specific
reveal table) AND is now hard-gated by `require_tier("voc_agent")` so
org_viewer cannot escalate even with knowledge of the parameter.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from src.services.ozonetel_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import (
    TIER_ORDER,
    AccessContext,
    log_access,
    mask_pii_for_tier,
)

router = APIRouter(prefix="/v1", tags=["TelephonyProvider"])

SERVICE_NAME = "telephony-provider-api"


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _log(
    cur,
    ctx: AccessContext,
    endpoint: str,
    *,
    pii_revealed: bool = False,
    notes: Optional[str] = None,
    status_code: int = 200,
) -> None:
    """Best-effort access-log emit. Caller controls TX; this never raises.

    Failure here MUST NOT block a read response (we have other audit trails);
    swallow + log_access raises only on programmer error. We let it propagate
    only on the explicit reveal path where we want defense-in-depth.
    """
    try:
        log_access(
            cur,
            ctx=ctx,
            service=SERVICE_NAME,
            endpoint=endpoint,
            method="GET",
            status_code=status_code,
            pii_revealed=pii_revealed,
            notes=notes,
        )
    except Exception:  # noqa: BLE001
        # Best-effort. Swallow so a degraded access_log table doesn't 5xx reads.
        pass


# ============================================================================
# Recordings
# ============================================================================


@router.get(
    "/call-recording/{recording_id}",
    summary="Recording metadata (no audio bytes)",
    dependencies=[Depends(require_internal_key)],
)
async def get_call_recording(
    recording_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT recording_id, queue_id, file_path, file_hash,
                       duration_s, cdr_call_id, recording_url_source,
                       s3_url_hash, purge_at, fetched_at
                  FROM TelephonyProvider.call_recording
                 WHERE recording_id = %s
                """,
                (recording_id,),
            )
            row = cur.fetchone()
            if not row:
                _log(cur, ctx, "get_call_recording", status_code=404, notes=f"recording_id={recording_id}")
                conn.commit()
                raise HTTPException(status_code=404, detail=f"recording_id {recording_id} not found")
            payload = _row_to_dict(cur, row)
            _log(cur, ctx, "get_call_recording", notes=f"recording_id={recording_id}")
            conn.commit()
    # No free-text fields on call_recording, but route through the masker
    # anyway so we keep one canonical exit point — _PREMASKED_FIELDS + non-PII
    # columns pass through untouched, future column additions are safe.
    return mask_pii_for_tier(payload, ctx.tier)


# ============================================================================
# Transcripts
# ============================================================================


@router.get(
    "/transcript/{transcript_id}",
    summary="Transcript text — redacted by default (raw via ?include_pii=1 + tier-gate + audit)",
    dependencies=[Depends(require_internal_key)],
)
async def get_transcript(
    transcript_id: int,
    include_pii: int = Query(0, ge=0, le=1, description="1 = return raw_text; 0 = redacted only"),
    reason: Optional[str] = Query(
        None,
        min_length=3,
        max_length=500,
        description="Required when include_pii=1: business reason for revealing raw transcript",
    ),
    x_user_email: Optional[str] = Header(
        None,
        description="Required when include_pii=1: caller's email (audit accessor)",
    ),
    x_user_role: Optional[str] = Header(
        None,
        description="Caller's role; defaults to 'voc_associate' if absent",
    ),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    # Audit-gate the raw-text path. Spec §149 + audit-spec §5.
    if include_pii:
        # M24 RBAC gate — org_viewer cannot escalate to raw transcript
        # even with x_user_email + reason. Mirrors require_tier("voc_agent")
        # used on the voc_complaints reveal-PII endpoint. We can't use
        # Depends(require_tier(...)) here because the tier check is
        # conditional on include_pii=1, so re-run the check inline.
        if TIER_ORDER.get(ctx.tier, 0) < TIER_ORDER["voc_agent"]:
            raise HTTPException(
                status_code=403,
                detail=(f"Insufficient tier for include_pii=1: required=voc_agent; " f"actual={ctx.tier}."),
            )
        if not x_user_email:
            raise HTTPException(
                status_code=400,
                detail="X-User-Email header required when include_pii=1",
            )
        if not reason:
            raise HTTPException(
                status_code=400,
                detail="reason query param required when include_pii=1 (min 3 chars)",
            )

    text_col = "raw_text" if include_pii else "raw_text_redacted"
    with pg_conn() as conn:
        with conn.cursor() as cur:
            # Fetch transcript row first; need queue_id + request_id for audit context.
            cur.execute(
                f"""
                SELECT t.transcript_id, t.recording_id, t.queue_id, t.file_hash,
                       t.{text_col} AS text,
                       t.language, t.confidence, t.stt_provider, t.stt_model,
                       t.duration_s, t.transcribed_at, q.request_id, q.specialist_id
                  FROM TelephonyProvider.transcript t
                  LEFT JOIN nps.callback_queue q ON q.queue_id = t.queue_id
                 WHERE t.transcript_id = %s
                """,
                (transcript_id,),
            )
            row = cur.fetchone()
            if not row:
                _log(
                    cur,
                    ctx,
                    "get_transcript",
                    status_code=404,
                    notes=f"transcript_id={transcript_id} include_pii={include_pii}",
                )
                conn.commit()
                raise HTTPException(status_code=404, detail=f"transcript_id {transcript_id} not found")
            result = _row_to_dict(cur, row)

            # Two parallel audit trails on the reveal path:
            # (a) audit.log_reveal — transcript-specific reveal table with
            #     business reason + accessor context. Hard requirement on
            #     reveal: failure MUST suppress the response.
            # (b) rbac.access_log — generic per-request access trail with
            #     pii_revealed=True. Best-effort.
            if include_pii:
                try:
                    cur.execute(
                        """
                        SELECT audit.log_reveal(
                            p_field              => 'TelephonyProvider_transcript_raw',
                            p_accessor           => %s,
                            p_accessor_role      => %s,
                            p_specialist_id          => %s,
                            p_request_id_context => %s,
                            p_reason             => %s
                        )
                        """,
                        (
                            x_user_email,
                            (x_user_role or "voc_associate"),
                            result.get("specialist_id"),
                            (str(result.get("request_id")) if result.get("request_id") else None),
                            reason,
                        ),
                    )
                except Exception as e:  # noqa: BLE001
                    raise HTTPException(
                        status_code=500,
                        detail=f"audit write failed; raw text suppressed: {str(e)[:120]}",
                    )

            _log(
                cur,
                ctx,
                "get_transcript",
                pii_revealed=bool(include_pii),
                notes=(
                    f"transcript_id={transcript_id} include_pii={include_pii}"
                    + (f" reason={reason[:80]}" if include_pii and reason else "")
                ),
            )
            conn.commit()

            # Strip non-response context columns
            result.pop("specialist_id", None)
            result.pop("request_id", None)
            result["pii_revealed"] = bool(include_pii)

    # Default path returns raw_text_redacted under the alias `text`. Even so,
    # route through the masker so any future columns added to the SELECT and
    # any free-text field name in _FREETEXT_FIELDS gets scrubbed for
    # org_viewer. voc_agent on the reveal path sees the verbatim raw_text.
    return mask_pii_for_tier(
        result,
        ctx.tier,
        revealed_fields={"text"} if include_pii else None,
    )


@router.get(
    "/transcript/by-queue/{queue_id}",
    summary="Latest transcript for a callback queue row",
    dependencies=[Depends(require_internal_key)],
)
async def transcript_by_queue(
    queue_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT transcript_id, recording_id, queue_id, file_hash,
                       raw_text_redacted AS text,
                       language, confidence, stt_provider, stt_model,
                       duration_s, transcribed_at
                  FROM TelephonyProvider.transcript
                 WHERE queue_id = %s
                 ORDER BY transcribed_at DESC
                 LIMIT 1
                """,
                (queue_id,),
            )
            row = cur.fetchone()
            if not row:
                _log(cur, ctx, "transcript_by_queue", status_code=404, notes=f"queue_id={queue_id}")
                conn.commit()
                raise HTTPException(status_code=404, detail=f"no transcript for queue_id {queue_id}")
            payload = _row_to_dict(cur, row)
            _log(cur, ctx, "transcript_by_queue", notes=f"queue_id={queue_id}")
            conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


# ============================================================================
# Call summaries
# ============================================================================


@router.get(
    "/summary/{summary_id}",
    summary="Call summary by ID",
    dependencies=[Depends(require_internal_key)],
)
async def get_summary(
    summary_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT summary_id, transcript_id, recording_id, queue_id,
                       request_id, specialist_id, customer_id,
                       summary_text, key_quote, sentiment, next_action_hint,
                       confidence, llm_provider, llm_model,
                       tokens_in, tokens_out, cached_tokens_in, cost_usd,
                       generated_at
                  FROM TelephonyProvider.call_summary
                 WHERE summary_id = %s
                """,
                (summary_id,),
            )
            row = cur.fetchone()
            if not row:
                _log(cur, ctx, "get_summary", status_code=404, notes=f"summary_id={summary_id}")
                conn.commit()
                raise HTTPException(status_code=404, detail=f"summary_id {summary_id} not found")
            payload = _row_to_dict(cur, row)
            _log(cur, ctx, "get_summary", notes=f"summary_id={summary_id}")
            conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/summary/by-transcript/{transcript_id}",
    summary="Call summary for a given transcript",
    dependencies=[Depends(require_internal_key)],
)
async def summary_by_transcript(
    transcript_id: int,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT summary_id, transcript_id, recording_id, queue_id,
                       request_id, specialist_id, customer_id,
                       summary_text, key_quote, sentiment, next_action_hint,
                       confidence, llm_provider, llm_model, generated_at
                  FROM TelephonyProvider.call_summary
                 WHERE transcript_id = %s
                """,
                (transcript_id,),
            )
            row = cur.fetchone()
            if not row:
                _log(cur, ctx, "summary_by_transcript", status_code=404, notes=f"transcript_id={transcript_id}")
                conn.commit()
                raise HTTPException(status_code=404, detail=f"no summary for transcript_id {transcript_id}")
            payload = _row_to_dict(cur, row)
            _log(cur, ctx, "summary_by_transcript", notes=f"transcript_id={transcript_id}")
            conn.commit()
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/summary/by-request/{request_id}",
    summary="All call summaries for a request_id (typically 1)",
    dependencies=[Depends(require_internal_key)],
)
async def summary_by_request(
    request_id: str,
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT summary_id, transcript_id, queue_id,
                       request_id, specialist_id, customer_id,
                       summary_text, key_quote, sentiment, next_action_hint,
                       confidence, llm_model, generated_at
                  FROM TelephonyProvider.call_summary
                 WHERE request_id = %s
                 ORDER BY generated_at DESC
                """,
                (request_id,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            _log(cur, ctx, "summary_by_request", notes=f"request_id={request_id} count={len(rows)}")
            conn.commit()
    payload = {"request_id": request_id, "count": len(rows), "summaries": rows}
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/summary/by-specialist/{specialist_id}",
    summary="Recent summaries per specialist (sentiment mix for specialist_360)",
    dependencies=[Depends(require_internal_key)],
)
async def summary_by_specialist(
    specialist_id: int,
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(200, ge=1, le=2000),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT summary_id, transcript_id, queue_id, request_id, customer_id,
                       summary_text, key_quote, sentiment, next_action_hint,
                       confidence, generated_at
                  FROM TelephonyProvider.call_summary
                 WHERE specialist_id = %s
                   AND generated_at >= NOW() - INTERVAL '{days} days'
                 ORDER BY generated_at DESC
                 LIMIT %s
                """,
                (specialist_id, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            _log(cur, ctx, "summary_by_specialist", notes=f"specialist_id={specialist_id} days={days} count={len(rows)}")
            conn.commit()
    payload = {"specialist_id": specialist_id, "window_days": days, "count": len(rows), "summaries": rows}
    return mask_pii_for_tier(payload, ctx.tier)


@router.get(
    "/summary/by-customer/{customer_id}",
    summary="Call-history strip for a customer (for customer_360 read)",
    dependencies=[Depends(require_internal_key)],
)
async def summary_by_customer(
    customer_id: int,
    days: int = Query(90, ge=1, le=365),
    limit: int = Query(50, ge=1, le=500),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT summary_id, transcript_id, request_id, specialist_id,
                       summary_text, key_quote, sentiment, next_action_hint,
                       confidence, generated_at
                  FROM TelephonyProvider.call_summary
                 WHERE customer_id = %s
                   AND generated_at >= NOW() - INTERVAL '{days} days'
                 ORDER BY generated_at DESC
                 LIMIT %s
                """,
                (customer_id, limit),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
            _log(cur, ctx, "summary_by_customer", notes=f"customer_id={customer_id} days={days} count={len(rows)}")
            conn.commit()
    payload = {"customer_id": customer_id, "window_days": days, "count": len(rows), "summaries": rows}
    return mask_pii_for_tier(payload, ctx.tier)


# ============================================================================
# Stats
# ============================================================================


@router.get(
    "/stats/coverage",
    summary="Operational stats — counts, cache-hit-rate, provider mix",
    dependencies=[Depends(require_internal_key)],
)
async def stats_coverage(
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM TelephonyProvider.call_recording")
            n_rec = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM TelephonyProvider.transcript")
            n_tx = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM TelephonyProvider.call_summary")
            n_sum = cur.fetchone()[0]

            cur.execute(
                """
                SELECT stt_provider, COUNT(*) AS n
                  FROM TelephonyProvider.transcript
                 GROUP BY stt_provider
                 ORDER BY n DESC
                """
            )
            provider_mix = [_row_to_dict(cur, r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT sentiment, COUNT(*) AS n
                  FROM TelephonyProvider.call_summary
                 GROUP BY sentiment
                 ORDER BY n DESC
                """
            )
            sentiment_mix = [_row_to_dict(cur, r) for r in cur.fetchall()]

            # cache-hit ratio (cached_tokens_in / tokens_in) over last 7d summaries
            cur.execute(
                """
                SELECT COALESCE(SUM(cached_tokens_in)::numeric, 0) AS cached_in,
                       COALESCE(SUM(tokens_in)::numeric, 0)        AS total_in
                  FROM TelephonyProvider.call_summary
                 WHERE generated_at >= NOW() - INTERVAL '7 days'
                """
            )
            cached_in, total_in = cur.fetchone()
            cache_hit_rate = float(cached_in / total_in) if total_in and float(total_in) > 0 else 0.0

            _log(cur, ctx, "stats_coverage", notes=f"rec={n_rec} tx={n_tx} sum={n_sum}")
            conn.commit()

    # Aggregate counts — no _FREETEXT_FIELDS keys. Route through the masker
    # anyway for the same canonical-exit reason as get_call_recording.
    payload = {
        "recordings": n_rec,
        "transcripts": n_tx,
        "summaries": n_sum,
        "summary_coverage_pct": round((n_sum / n_tx * 100) if n_tx else 0.0, 2),
        "stt_provider_mix": provider_mix,
        "summary_sentiment_mix": sentiment_mix,
        "cache_hit_rate_7d": round(cache_hit_rate, 4),
    }
    return mask_pii_for_tier(payload, ctx.tier)
