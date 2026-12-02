# guard:snowflake-alias ignore
# Justification: Lint-triggered lines (222, 226, 312) are all POSTGRES SQL —
# accessed via `row[0]/row[1]` positional indexing (line 239) and a positional
# RETURNING (line 328). Snowflake reads in this file (`_build_batch_sql`,
# `_build_single_sql`) use UPPERCASE-only column names with no lowercase
# aliases, consumed via SnowflakeClient.query → row tuples. The lowercase
# aliases that trip lint are entirely Postgres-side and safe. Audited
# 2026-05-12 (task #7).

"""
nps-comment-extract — batch classifier for low-NPS scorecard comments.

Per docs/plans/nps-comments-extractor.md (locked decisions 2026-05-09).
Reads GOLD.LOGISTICS.SPECIALIST_SCORECARD low-NPS rows directly from Snowflake
(specialist.scorecard mirror is a Phase-1 stub — not used here). Calls
NpsCommentExtractor (Sonnet 4.6 + extended thinking) per row. Writes one
specialist.event row per classification.

Idempotency: specialist.event UNIQUE(specialist_id, event_type, event_date, source_id).
Re-extraction (Decision F2): operator passes --re-extract --subtype-bump v2 to
emit a second event row with event_subtype='v2' (preserves audit trail).

Cost guard: --max-cost-usd defaults to $5/run. Sonnet+thinking is ~$0.012/row;
nightly batch (~50 rows) ~ $0.60. Backfill (~371 rows) ~ $4.50. Cap is generous.

Concurrency (Lever 2 — true async):
  --concurrency N (default 5, max 10). Uses asyncio.gather() + AsyncAnthropic
  to run N _process_row() coroutines in parallel over each chunk of rows.
  All share the same content-hashed prompt cache — warmup call writes it,
  N-1 subsequent calls are cache-hits. One failure does not kill the batch
  (try/except inside each coroutine). Output order preserved: gather()
  returns in input order.

Invocation:
  python -m src.workers.nps_comment_extract --mode batch --days 1
  python -m src.workers.nps_comment_extract --mode backfill --since 2026-02-01
  python -m src.workers.nps_comment_extract --mode single --request-id ABC123 --dry-run

Exit codes:
  0 = ok | 1 = upstream-error (Snowflake/Sonnet)
  2 = data-error (no rows / cost cap hit)
  3 = config-error (no creds / no DB)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import typer

from src.lib.request_id import validate_request_id
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import NpsCommentExtractSummary

_EVENT_TYPE = "nps_comment_extract"
_EVENT_SOURCE = "snowflake_scorecard"
_DEFAULT_MAX_COST_USD = 5.00
_DEFAULT_BATCH_LIMIT = 500
_MIN_COMMENT_CHARS = 10

_TABLE = "GOLD.LOGISTICS.SPECIALIST_SCORECARD"
# Stage-0 widening (2026-05-12): every NPS score (1-5) is now processed for
# LLM summarization. The filter is removed — NPS_COMMENT_MAX_NPS defaults to 10
# (effectively "all") so every row with a comment is summarised.
# The workbench queue gate (NPS≤3 OR VPP≤3 OR grooming=No) remains in the
# orchestrator — Stage 0 summarises ALL; Stage 1 gates the investigation flow.
# Env override kept for emergency rollback (set NPS_COMMENT_MAX_NPS=3 to revert).
_LOW_NPS_THRESHOLD = int(os.environ.get("NPS_COMMENT_MAX_NPS", "10"))

# Input validators (B1 fix — close SQL injection via --since / --request-id)
# request_id validator single-sourced in src/lib/request_id.py (H3 fix 2026-06-10).
_validate_request_id = validate_request_id


def _validate_iso_date(s: str) -> str:
    """Parse YYYY-MM-DD and re-format. Raises ValueError on bad input."""
    return datetime.strptime(s, "%Y-%m-%d").strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# DB connection (matches freshdesk_poller pattern: prefer DATABASE_URL)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


# ---------------------------------------------------------------------------
# Snowflake batch query
# ---------------------------------------------------------------------------


def _build_batch_sql(since_iso: str, limit: int) -> str:
    """Build the batch query. Caller MUST pre-validate `since_iso` via
    `_validate_iso_date()` and `limit` as a positive int before calling.
    """
    # Hard re-validate at SQL-build time as defence in depth
    _validate_iso_date(since_iso)
    if not isinstance(limit, int) or limit <= 0 or limit > 100_000:
        raise ValueError(f"invalid batch limit: {limit!r}")

    # Note: SPECIALIST_SCORECARD has CITY_CODE / HUB_NAME (strings), NOT CITY_ID / HUB_ID.
    # Per docs/inputs/snowflake-schema-2026-05-07.md §1. Don't add them back unless
    # the extractor or persisted row actually consumes them — currently neither does.
    return (
        "SELECT REQUEST_ID, SPECIALIST_ID, SPECIALIST_NPS, SPECIALIST_FEEDBACK_COMMENTS, "
        "CREATED_AT "
        f"FROM {_TABLE} "
        f"WHERE SPECIALIST_NPS <= {_LOW_NPS_THRESHOLD} "
        "AND SPECIALIST_FEEDBACK_COMMENTS IS NOT NULL "
        f"AND LENGTH(TRIM(SPECIALIST_FEEDBACK_COMMENTS)) >= {_MIN_COMMENT_CHARS} "
        f"AND CREATED_AT >= '{since_iso}' "
        "ORDER BY CREATED_AT DESC "
        f"LIMIT {limit}"
    )


def _build_single_sql(request_id: str) -> str:
    """Build single-row query. Caller MUST pre-validate `request_id`
    via `_validate_request_id()` (allowlist regex)."""
    _validate_request_id(request_id)  # defence in depth
    return (
        "SELECT REQUEST_ID, SPECIALIST_ID, SPECIALIST_NPS, SPECIALIST_FEEDBACK_COMMENTS, "
        "CREATED_AT "
        f"FROM {_TABLE} "
        f"WHERE REQUEST_ID = '{request_id}' "
        "LIMIT 1"
    )


def _build_snowflake_client():
    """Construct SnowflakeClient from env. Raises ValueError on missing config."""
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "")
    role = os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN")
    if not (account and pat and warehouse):
        raise ValueError("Snowflake creds missing — set SNOWFLAKE_ACCOUNT, " "SNOWFLAKE_PAT, SNOWFLAKE_WAREHOUSE.")
    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _build_anthropic_client():
    """Build an AsyncAnthropic client for use with asyncio.gather() concurrency.

    AsyncAnthropic is required so _process_row() coroutines can be gathered in
    parallel without blocking.  The SDK >=0.52.0 (pinned in requirements.txt)
    ships AsyncAnthropic alongside the synchronous client.
    """
    import anthropic  # type: ignore[import]

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY not set.")
    return anthropic.AsyncAnthropic(api_key=api_key)


# ---------------------------------------------------------------------------
# Idempotency check
# ---------------------------------------------------------------------------


def _event_exists(cur, specialist_id: int, request_id: str, event_subtype: Optional[str] = None) -> bool:
    """Return True if an specialist.event row already exists for this (specialist_id, event_type, source_id).

    UNIQUE constraint is on (specialist_id, event_type, event_date, source_id) — but
    event_date is derived from the SCORECARD CREATED_AT, which is stable per
    request_id. We additionally filter on event_subtype to allow Decision F2
    re-extractions (subtype='v2') without colliding with the original.
    """
    if event_subtype:
        cur.execute(
            "SELECT 1 FROM specialist.event "
            "WHERE specialist_id = %s AND event_type = %s AND source_id = %s "
            "AND COALESCE(event_subtype,'') = %s LIMIT 1",
            (specialist_id, _EVENT_TYPE, request_id, event_subtype),
        )
    else:
        cur.execute(
            "SELECT 1 FROM specialist.event " "WHERE specialist_id = %s AND event_type = %s AND source_id = %s LIMIT 1",
            (specialist_id, _EVENT_TYPE, request_id),
        )
    return cur.fetchone() is not None


def _event_is_skippable(cur, specialist_id: int, request_id: str, event_subtype: Optional[str] = None) -> bool:
    """Return True if the existing specialist.event row is either:
      (a) agent-override-locked → never touch
      (b) already fully classified (has all 4 new keys) → no LLM call needed

    Returns False when row is absent OR row exists with partial payload (worker
    should run LLM + UPDATE-merge). A1 fix (2026-05-12) — replaces the
    blanket _event_exists() short-circuit that caused partial baseline rows to
    skip enrichment forever.
    """
    sql = (
        "SELECT "
        "  COALESCE((payload->>'agent_override')::boolean, false) AS locked, "
        "  (payload ? 'summary_text' "
        "   AND payload ? 'matched_coc_ids' "
        "   AND payload ? 'sentiment' "
        "   AND payload ? 'theme') AS complete "
        "FROM specialist.event "
        "WHERE specialist_id = %s AND event_type = %s AND source_id = %s "
    )
    params: tuple = (specialist_id, _EVENT_TYPE, request_id)
    if event_subtype:
        sql += "AND COALESCE(event_subtype,'') = %s "
        params = params + (event_subtype,)
    sql += "LIMIT 1"
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        return False  # no existing row → must INSERT
    locked, complete = bool(row[0]), bool(row[1])
    return locked or complete


def _specialist_exists(cur, specialist_id: int) -> bool:
    """FK guard — skip rows where specialist_id isn't in our master table."""
    cur.execute(
        "SELECT 1 FROM specialist.master WHERE specialist_id = %s LIMIT 1",
        (specialist_id,),
    )
    return cur.fetchone() is not None


# ---------------------------------------------------------------------------
# Event INSERT
# ---------------------------------------------------------------------------


def _insert_event(
    cur,
    specialist_id: int,
    event_date: date,
    request_id: str,
    structured: dict[str, Any],
    event_subtype: Optional[str] = None,
) -> tuple[int, str]:
    """INSERT-or-UPDATE one specialist.event row. Returns (event_id, status).

    Status is one of:
      - 'inserted' — new row written (no prior baseline existed)
      - 'updated'  — existing row had partial baseline; new keys merged into payload
      - 'skipped'  — row exists with agent_override=true OR all 4 enrichment keys
                     already present (no-op write to avoid churn)

    UPDATE-merge semantics (A1 fix, 2026-05-12):
      Older Stage-0 backfill runs wrote partial rows (e.g. voc_category only).
      Newer worker versions compute additional keys (summary_text, matched_coc_ids,
      sentiment, theme). Without this merge, ON CONFLICT DO NOTHING would silently
      drop the new keys on every re-run. We now JSONB-merge (existing || new) so
      newer keys land while preserving anything the worker no longer writes.

    Agent-override guard (NON-NEGOTIABLE):
      Rows with payload->>'agent_override' = 'true' are NEVER overwritten by the
      worker, even with newer keys. This protects human VoC-associate edits from
      being silently reverted. Today no writer sets this key, but the guard is
      wired now so any future case-page edit endpoint that flips it gets immediate
      protection (defense in depth — schema is the source of truth, not a TODO).

    Skip-if-already-complete:
      If existing payload already has all 4 new keys (summary_text, matched_coc_ids,
      sentiment, theme), we treat it as 'skipped' to avoid unnecessary writes — the
      row is already fully classified.
    """
    # JSONB merge: existing || new. Keys in EXCLUDED override matching keys in
    # existing; keys only in existing are preserved. Agent-override guard via WHERE.
    # We update ONLY when (a) row is not agent-locked, AND (b) at least one of the
    # 4 enrichment keys is missing (avoids no-op churn on fully-classified rows).
    cur.execute(
        """
        INSERT INTO specialist.event (
            specialist_id, event_type, event_subtype, event_date, payload,
            source, source_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (specialist_id, event_type, event_date, source_id) DO UPDATE
        SET payload = specialist.event.payload || EXCLUDED.payload,
            event_subtype = COALESCE(EXCLUDED.event_subtype, specialist.event.event_subtype)
        WHERE COALESCE((specialist.event.payload->>'agent_override')::boolean, false) = false
          AND (
              NOT (specialist.event.payload ? 'summary_text')
              OR NOT (specialist.event.payload ? 'matched_coc_ids')
              OR NOT (specialist.event.payload ? 'sentiment')
              OR NOT (specialist.event.payload ? 'theme')
          )
        RETURNING event_id, (xmax = 0) AS was_inserted
        """,
        (
            specialist_id,
            _EVENT_TYPE,
            event_subtype,
            event_date,
            json.dumps(structured, default=str),
            _EVENT_SOURCE,
            request_id,
        ),
    )
    row = cur.fetchone()
    if row is None:
        # WHERE clause filtered out the UPDATE — either agent-locked or already complete.
        return 0, "skipped"
    event_id, was_inserted = row[0], bool(row[1])
    return event_id, ("inserted" if was_inserted else "updated")


# ---------------------------------------------------------------------------
# Scorecard UPSERT (Stage-0 summary write — migration 023)
# ---------------------------------------------------------------------------


def _upsert_scorecard_summary(cur, request_id: str, structured: dict) -> None:
    """Write Stage-0 summary fields to specialist.scorecard.latest_nps_comment_summary.

    Keyed on request_id (SPECIALIST_SCORECARD PK). Only updates the new JSONB column —
    all other scorecard columns are unchanged (F5 preservation requirement).

    Summary shape (mirrors HLD §3.0a + LLD §7.3 layered fields):
      voc_category, voc_subcategory, mentioned_violations,
      sentiment, theme, contains_suggestion, suggestion_text, summary_text,
      matched_coc_ids, overall_confidence
    """
    import json as _json

    # Extract Stage-0 summary fields from structured payload
    summary_payload = {
        "voc_category": structured.get("voc_category"),
        "voc_subcategory": structured.get("voc_subcategory"),
        "mentioned_violations": structured.get("mentioned_violations") or [],
        "sentiment": structured.get("sentiment"),
        "theme": structured.get("theme"),
        "contains_suggestion": structured.get("contains_suggestion"),
        "suggestion_text": structured.get("suggestion_text"),
        "summary_text": structured.get("summary_text"),
        "matched_coc_ids": structured.get("matched_coc_ids") or [],
        "overall_confidence": structured.get("confidence"),  # top-level confidence field
        "severity": structured.get("severity"),
        "fatal": structured.get("fatal"),
        "language": structured.get("language"),
        "model": structured.get("model"),
    }

    # Best-effort: if the scorecard row doesn't exist yet (scorecard populated by
    # specialist_sync), the UPDATE is a no-op (0 rows affected). The worker logs this.
    cur.execute(
        """
        UPDATE specialist.scorecard
           SET latest_nps_comment_summary = %s
         WHERE request_id = %s
        """,
        (
            _json.dumps(summary_payload, default=str),
            request_id,
        ),
    )


# ---------------------------------------------------------------------------
# Per-row processing
# ---------------------------------------------------------------------------


async def _process_row(
    row: tuple,
    cur,
    extractor,
    anthropic_client,
    log,
    event_subtype: Optional[str],
    dry_run: bool,
) -> dict[str, Any]:
    """Process one Snowflake row. Returns counters + cost."""
    from src.lib.extractors.base import ExtractorContext

    request_id, specialist_id_raw, nps_raw, comment_raw, created_at_raw = row
    out = {
        "classified": 0,
        "updated": 0,
        "skipped_dup": 0,
        "failed": 0,
        "capture_issue": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        "error": None,
    }

    try:
        specialist_id = int(specialist_id_raw)
    except (TypeError, ValueError):
        out["failed"] = 1
        out["error"] = f"specialist_id parse failed: {specialist_id_raw!r}"
        return out

    request_id = str(request_id) if request_id else ""
    if not request_id:
        out["failed"] = 1
        out["error"] = "missing request_id"
        return out

    # FK guard
    if not _specialist_exists(cur, specialist_id):
        out["failed"] = 1
        out["error"] = f"specialist_id {specialist_id} not in master"
        return out

    # Idempotency — skip LLM only if the row is either fully classified (all 4
    # new keys present) OR agent-override-locked. Partial baseline rows fall
    # through so the worker re-classifies and UPDATE-merges. (A1 fix 2026-05-12.)
    if _event_is_skippable(cur, specialist_id, request_id, event_subtype):
        out["skipped_dup"] = 1
        return out

    # Build context
    nps = int(nps_raw) if nps_raw is not None else None
    # BUG FIX (2026-05-09): Snowflake REST returns TIMESTAMP_NTZ as strings,
    # including epoch-seconds form (e.g. "1741872000.000"). datetime.fromisoformat()
    # cannot parse epoch strings — use _parse_sf_datetime() which handles all formats.
    from src.lib.snowflake_client import _parse_sf_datetime as _sf_dt

    _parsed_created = _sf_dt(created_at_raw)
    if _parsed_created is not None:
        ctx_created = _parsed_created if _parsed_created.tzinfo else _parsed_created.replace(tzinfo=timezone.utc)
        event_dt = ctx_created.date()
    elif isinstance(created_at_raw, datetime):
        ctx_created = created_at_raw if created_at_raw.tzinfo else created_at_raw.replace(tzinfo=timezone.utc)
        event_dt = ctx_created.date()
    else:
        log.warning(
            "nps_comment_extract_created_at_unparseable",
            extra={"created_at_raw": str(created_at_raw)[:80], "request_id": request_id},
        )
        ctx_created = datetime.now(tz=timezone.utc)
        event_dt = ctx_created.date()

    ctx = ExtractorContext(
        ticket_id=request_id,
        request_id=request_id,
        specialist_id=specialist_id,
        nps_score=nps,
        created_at=ctx_created,
        extras={
            "comment_text": str(comment_raw or ""),
            "anthropic_client": anthropic_client,
        },
    )

    if dry_run:
        out["skipped_dup"] = 0
        out["classified"] = 0
        return out

    # Call extractor
    result = await extractor.fetch(ctx)
    if result.status != "ok":
        out["failed"] = 1
        out["error"] = result.error_message or "extractor returned non-ok status"
        log.warning(
            "nps_comment_extract_row_error",
            extra={
                "request_id": request_id,
                "specialist_id": specialist_id,
                "status": result.status,
                "error": out["error"][:200] if out["error"] else None,
            },
        )
        return out

    structured = dict(result.structured)
    out["tokens_in"] = int(structured.get("tokens_in", 0))
    out["tokens_out"] = int(structured.get("tokens_out", 0))
    out["cost_usd"] = float(structured.get("cost_usd", 0.0))

    capture_issue = bool(result.surface_hints.get("capture_issue_candidate", False))
    if capture_issue:
        out["capture_issue"] = 1
        structured["capture_issue_flag"] = True

    event_id, status = _insert_event(
        cur,
        specialist_id=specialist_id,
        event_date=event_dt,
        request_id=request_id,
        structured=structured,
        event_subtype=event_subtype,
    )

    if status == "inserted":
        out["classified"] = 1
    elif status == "updated":
        out["updated"] = 1
    else:
        # 'skipped' — agent-override-locked or already complete (race window:
        # row was fully classified between our skippable-check and merge)
        out["skipped_dup"] = 1

    # Stage-0 scorecard UPSERT — write Stage-0 summary fields to
    # specialist.scorecard.latest_nps_comment_summary (migration 023).
    # Keyed on request_id (scorecard PK). Existing scorecard columns preserved —
    # we only UPDATE the new JSONB column; no other field is touched.
    _upsert_scorecard_summary(cur, request_id=request_id, structured=structured)

    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="nps-comment-extract",
    help="Batch-classify free-text NPS comments using Sonnet 4.6 + thinking. See docs/plans/nps-comments-extractor.md.",
    add_completion=False,
)


_DEFAULT_CONCURRENCY = 5
_MAX_CONCURRENCY = 10


@app.command()
def main(
    mode: str = typer.Option(
        "batch",
        "--mode",
        help="batch (last N days) | backfill (since date) | single (one request_id)",
    ),
    days: int = typer.Option(1, "--days", help="batch mode: lookback window in days"),
    since: Optional[str] = typer.Option(None, "--since", help="backfill mode: ISO date 'YYYY-MM-DD'"),
    request_id: Optional[str] = typer.Option(None, "--request-id", help="single mode: specific REQUEST_ID"),
    limit: int = typer.Option(_DEFAULT_BATCH_LIMIT, "--limit", help="max rows to pull from Snowflake"),
    max_cost_usd: float = typer.Option(
        _DEFAULT_MAX_COST_USD, "--max-cost-usd", help="halt run when cumulative cost exceeds this"
    ),
    event_subtype: Optional[str] = typer.Option(
        None, "--event-subtype", help="set specialist.event.event_subtype (Decision F2 re-extraction: 'v2')"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="validate creds + Snowflake query; no LLM, no INSERT"),
    concurrency: int = typer.Option(
        _DEFAULT_CONCURRENCY,
        "--concurrency",
        help=(
            f"Number of parallel Anthropic requests per chunk (default {_DEFAULT_CONCURRENCY}, "
            f"max {_MAX_CONCURRENCY}). All parallel calls share the same prompt-cache key → "
            "N-1 calls are cache-hits after warmup. One failure does not kill the chunk."
        ),
    ),
) -> None:
    """Batch-classify NPS comments. See docs/plans/nps-comments-extractor.md."""
    log = setup_worker_logging("nps-comment-extract")
    start = time.monotonic()

    # Clamp concurrency to safe range
    concurrency = max(1, min(_MAX_CONCURRENCY, concurrency))

    summary = NpsCommentExtractSummary(mode=mode if mode in ("batch", "backfill", "single") else "batch")

    log.info(
        "nps_comment_extract_start",
        extra={
            "mode": mode,
            "days": days,
            "since": since,
            "limit": limit,
            "max_cost_usd": max_cost_usd,
            "dry_run": dry_run,
            "concurrency": concurrency,
        },
    )

    # ----- Validate args (B1: close SQL-injection surface from CLI inputs) -----
    if mode == "backfill" and not since:
        summary.errors.append("backfill mode requires --since YYYY-MM-DD")
        log.error("config_error", extra={"reason": summary.errors[-1]})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    if mode == "single" and not request_id:
        summary.errors.append("single mode requires --request-id")
        log.error("config_error", extra={"reason": summary.errors[-1]})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Validate --since (when present) and --request-id (when present) before
    # they're interpolated into Snowflake SQL. Reject malformed input early.
    if since:
        try:
            since = _validate_iso_date(since)
        except ValueError as e:
            summary.errors.append(f"--since: {e}")
            log.error("config_error", extra={"reason": str(e)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

    if request_id:
        try:
            request_id = _validate_request_id(request_id)
        except ValueError as e:
            summary.errors.append(f"--request-id: {e}")
            log.error("config_error", extra={"reason": str(e)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

    # ----- Build clients -----
    try:
        sf_client = _build_snowflake_client()
    except ValueError as e:
        summary.errors.append(str(e))
        log.error("config_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    if not dry_run:
        try:
            anthropic_client = _build_anthropic_client()
        except (ValueError, ImportError) as e:
            summary.errors.append(str(e))
            log.error("config_error", extra={"reason": str(e)})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)
    else:
        anthropic_client = None  # type: ignore[assignment]

    # ----- Build SQL -----
    if mode == "single":
        sql = _build_single_sql(request_id)  # type: ignore[arg-type]
    elif mode == "backfill":
        sql = _build_batch_sql(since, limit)  # type: ignore[arg-type]
    else:
        cutoff = (datetime.now(tz=timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        sql = _build_batch_sql(cutoff, limit)

    # ----- Snowflake fetch -----
    try:
        qr = sf_client.query(sql, timeout_s=60)
    except Exception as e:  # noqa: BLE001
        summary.errors.append(f"Snowflake query failed: {e}")
        log.error("snowflake_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    rows = list(qr.rows or [])
    summary.rows_seen = len(rows)
    log.info("nps_comment_extract_fetched", extra={"rows": summary.rows_seen})

    if dry_run:
        # Dry-run path: short-circuit before any LLM call or DB write
        summary.duration_seconds = round(time.monotonic() - start, 2)
        log.info("nps_comment_extract_dry_run_ok", extra=summary.model_dump())
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    if summary.rows_seen == 0:
        summary.duration_seconds = round(time.monotonic() - start, 2)
        log.info("nps_comment_extract_no_rows", extra=summary.model_dump())
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    summary.rows_substantive = sum(1 for r in rows if r[3] and len(str(r[3]).strip()) >= _MIN_COMMENT_CHARS)

    # ----- DB connect + per-row loop -----
    try:
        conn = _get_pg_conn()
    except Exception as e:
        summary.errors.append(f"DB connect failed: {e}")
        log.error("config_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    from src.lib.extractors.nps_comment import NpsCommentExtractor

    extractor = NpsCommentExtractor()

    cumulative_cost = 0.0
    cost_cap_hit = False
    rows_processed = 0  # commit-gate counter (independent of summary fields
    # so exception rows still tick the gate — fixes S2 drift)

    async def _process_chunk(chunk: list, cur_inner) -> list[dict]:
        """Run _process_row() for each row in the chunk concurrently via gather().

        Per-row errors are isolated — one failure returns an error dict without
        cancelling sibling tasks.  gather() preserves input order.
        """

        async def _safe_process(row) -> dict:
            try:
                return await _process_row(
                    row=row,
                    cur=cur_inner,
                    extractor=extractor,
                    anthropic_client=anthropic_client,
                    log=log,
                    event_subtype=event_subtype,
                    dry_run=False,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "nps_comment_extract_row_exception",
                    extra={"error": str(exc)[:200], "request_id": str(row[0])},
                )
                return {
                    "classified": 0,
                    "updated": 0,
                    "skipped_dup": 0,
                    "failed": 1,
                    "capture_issue": 0,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "cost_usd": 0.0,
                    "error": f"row exception: {str(exc)[:200]}",
                }

        return list(await asyncio.gather(*[_safe_process(r) for r in chunk]))

    async def _run_all() -> None:
        nonlocal cumulative_cost, cost_cap_hit, rows_processed

        with conn:
            with conn.cursor() as cur:
                # Process rows in chunks of `concurrency` — each chunk is a
                # gather() call that fires N parallel LLM requests.
                for chunk_start in range(0, len(rows), concurrency):
                    # Cost cap checked at chunk boundary (soft cap — current
                    # chunk runs to completion; overshoot ≤ concurrency×$0.012)
                    if cumulative_cost >= max_cost_usd:
                        cost_cap_hit = True
                        summary.errors.append(f"cost_cap_hit at ${cumulative_cost:.2f} (cap ${max_cost_usd:.2f})")
                        break

                    chunk = rows[chunk_start : chunk_start + concurrency]
                    results = await _process_chunk(chunk, cur)

                    for i, out in enumerate(results):
                        row = chunk[i]
                        summary.rows_classified += out["classified"]
                        summary.rows_updated += out.get("updated", 0)
                        summary.rows_skipped_dup += out["skipped_dup"]
                        summary.rows_failed += out["failed"]
                        summary.capture_issue_flagged += out["capture_issue"]
                        summary.tokens_in += out["tokens_in"]
                        summary.tokens_out += out["tokens_out"]
                        cumulative_cost += out["cost_usd"]
                        rows_processed += 1

                        if out.get("error"):
                            summary.errors.append(f"{row[0]}: {out['error'][:200]}")

                    # Commit after each chunk so cost-cap halt preserves partial work
                    conn.commit()

    asyncio.run(_run_all())

    summary.cost_usd = round(cumulative_cost, 6)
    summary.duration_seconds = round(time.monotonic() - start, 2)

    log.info(
        "nps_comment_extract_done",
        extra={
            **summary.model_dump(),
            "cost_cap_hit": cost_cap_hit,
        },
    )

    # Prometheus counter (G-guard #3) — best-effort emit; don't fail the run if this errors.
    try:
        from prometheus_client import CollectorRegistry, Counter, push_to_gateway  # type: ignore

        registry = CollectorRegistry()
        counter = Counter(
            "voc_nps_comment_extracted_total",
            "NPS comment extractions performed",
            ["status"],
            registry=registry,
        )
        counter.labels(status="classified").inc(summary.rows_classified)
        counter.labels(status="updated").inc(summary.rows_updated)
        counter.labels(status="skipped_dup").inc(summary.rows_skipped_dup)
        counter.labels(status="failed").inc(summary.rows_failed)
        gateway = os.environ.get("PROM_PUSHGATEWAY")
        if gateway:
            push_to_gateway(gateway, job="nps_comment_extract", registry=registry)
    except Exception as e:  # noqa: BLE001
        log.info("prometheus_emit_skipped", extra={"reason": str(e)[:100]})

    emit_summary(summary)
    if cost_cap_hit:
        raise typer.Exit(code=ExitCode.DATA)
    # Treat UPDATE-merged rows as successful work (post A1 fix 2026-05-12) — a run
    # that only updates existing partial rows is healthy, not upstream-failed.
    if summary.rows_failed > 0 and summary.rows_classified == 0 and summary.rows_updated == 0:
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
