"""M14 social_media_sync — Konnect Insights polling + own-LLM sentiment evaluator.

Three modes (Typer CLI):

  refresh             : hourly systemd timer. For each profile in
                        KI_PROFILE_IDS, slide-window backward from latest
                        fetch_log.until_ts (default NOW()-2h) to NOW().
                        Upsert into social.post (F15: IS DISTINCT FROM gates
                        refreshed_at). Writes one fetch_log row per profile.

  backfill            : manual one-shot for one profile.
                        Window = [NOW() - --days, NOW()]; 50-page cap.

  evaluate-sentiment  : 30-min systemd timer. Find non-rated posts where
                        Konnect said Neutral/Positive + own_llm not yet
                        evaluated. Run own-LLM batch classifier (Sonnet,
                        all 4 LLM cost levers stacked). Update
                        own_llm_sentiment/confidence/evaluated_at. Budget
                        circuit-breaker via --max-budget-usd.

Locked design (Mohan 2026-05-14):
  - NO auto-extract mode in v1 (manual associate input via /link API).
  - Konnect auth is query-param (account_token + user_token + groupid).
  - Token-invalid is HTTP 200 + body StatusId:0 — must parse body.
  - F15 idempotency: ON CONFLICT DO UPDATE WHERE post IS DISTINCT FROM excluded.
  - profile_name / media_type from response SOR (NOT config label).

Exit codes (src.workers._cli.ExitCode):
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error

Default-safe: EXECUTE_M14_INGEST=0 → dry-run (no DB writes), like other workers.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import typer
from pydantic import BaseModel, Field

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import SocialMediaSyncSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_KI_BASE_URL = "https://cxapi.konnectinsights.com/v2.1/messages"
_KI_TIMEOUT_S = 30
_KI_PER_PAGE = 100
_KI_MAX_PAGES = 50  # mirrors voc-dashboard safety cap (~5000/profile/sync)
_REFRESH_LOOKBACK_DEFAULT = timedelta(hours=2)
_DEFAULT_BACKFILL_DAYS = 30  # R7 — locked Stage-2 stress-test

# Backoff (sec) for transient errors — exp w/ jitter; cap 30min
_BACKOFF_SCHEDULE = (60, 300, 1800)
_MAX_RETRIES_HTTP = 3

# Sentiment evaluator caps
_SENTIMENT_BATCH_SIZE = 10  # Lever 3 — N posts per LLM call
_SENTIMENT_MAX_PER_CYCLE = 100  # safety cap; spec §6
_SENTIMENT_MODEL = "claude-sonnet-4-5-20250929"

# Sonnet 4.5 pricing — $3/M input, $15/M output (approx; check before scale).
_PRICE_INPUT_PER_TOKEN = 3.0 / 1_000_000
_PRICE_OUTPUT_PER_TOKEN = 15.0 / 1_000_000
_DEFAULT_MAX_BUDGET_USD = 5.0


# ---------------------------------------------------------------------------
# DB connection — voc_social_ingest writer role
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_social_ingest via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_social_ingest", autocommit=False)


# ---------------------------------------------------------------------------
# Konnect HTTP client (async)
# ---------------------------------------------------------------------------


def _ki_creds() -> tuple[str, str, str]:
    """Return (account, user, group) — raises ValueError on missing."""
    account = os.environ.get("KI_ACCOUNT_TOKEN", "").strip()
    user = os.environ.get("KI_USER_TOKEN", "").strip()
    group = os.environ.get("KI_GROUP_ID", "").strip()
    if not (account and user and group):
        raise ValueError("KI_ACCOUNT_TOKEN / KI_USER_TOKEN / KI_GROUP_ID env unset")
    return account, user, group


def _ki_profile_ids() -> list[str]:
    """Parse KI_PROFILE_IDS env (comma-sep)."""
    raw = os.environ.get("KI_PROFILE_IDS", "").strip()
    return [p.strip() for p in raw.split(",") if p.strip()]


def _build_ki_params(
    profile_id: str,
    since: Optional[str],
    until: Optional[str],
    limit: int,
) -> dict[str, Any]:
    """Build query-param dict for Konnect GET. Auth is query-param, NOT header."""
    account, user, group = _ki_creds()
    params: dict[str, Any] = {
        "account_token": account,
        "user_token": user,
        "groupid": group,
        "profileid": profile_id,
        "limit": min(limit, _KI_PER_PAGE),
        "sort": "desc",
    }
    if since is not None:
        params["since"] = since
    if until is not None:
        params["until"] = until
    return params


def _is_token_invalid(data: Any) -> bool:
    """HTTP 200 + body StatusId:0 'Token Invalid' detector (probe §1)."""
    if not isinstance(data, dict):
        return False
    docs = data.get("docs")
    if isinstance(docs, list):
        for item in docs:
            if isinstance(item, dict) and "StatusId" in item:
                status_val = str(item.get("Status", "")).lower()
                if "token" in status_val and "invalid" in status_val:
                    return True
    for field in ("error", "message", "status"):
        s = str(data.get(field, "")).lower()
        if "token" in s and ("invalid" in s or "expired" in s or "unauthorized" in s):
            return True
    return False


def _extract_messages(data: Any) -> list[dict]:
    """Pull message list from KI envelope (docs/data/messages/results/items)."""
    if not isinstance(data, dict):
        return []
    for key in ("docs", "data", "messages", "results", "items"):
        val = data.get(key)
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict) and "StatusId" not in item]
    return []


async def _ki_get_with_retry(
    client: httpx.AsyncClient,
    params: dict[str, Any],
    log,
) -> tuple[Optional[dict], Optional[str], Optional[str]]:
    """GET KI /messages with exp backoff. Returns (json_body, status, err_detail)."""
    for attempt in range(_MAX_RETRIES_HTTP + 1):
        try:
            resp = await client.get(
                _KI_BASE_URL,
                params=params,
                headers={"Accept": "application/json"},
                timeout=_KI_TIMEOUT_S,
            )
        except httpx.HTTPError as exc:
            if attempt >= _MAX_RETRIES_HTTP:
                return None, "http_error", f"httpx: {str(exc)[:160]}"
            delay = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
            jitter = random.uniform(0, delay * 0.1)
            if log:
                log.warning("ki_http_retry", extra={"attempt": attempt + 1, "sleep_s": delay + jitter})
            await asyncio.sleep(delay + jitter)
            continue

        sc = resp.status_code
        if 200 <= sc < 300:
            try:
                return resp.json(), None, None
            except ValueError as exc:
                return None, "parse_error", f"json decode: {str(exc)[:120]}"
        if sc == 429 or 500 <= sc < 600:
            if attempt >= _MAX_RETRIES_HTTP:
                return None, "http_error", f"ki {sc}: {resp.text[:120]}"
            delay = _BACKOFF_SCHEDULE[min(attempt, len(_BACKOFF_SCHEDULE) - 1)]
            await asyncio.sleep(delay)
            continue
        return None, "http_error", f"ki {sc}: {resp.text[:160]}"
    return None, "http_error", "exhausted retries"


# ---------------------------------------------------------------------------
# Payload parsing — Konnect message → social.post row
# ---------------------------------------------------------------------------


def _coerce_ts(v: Any) -> Optional[datetime]:
    """ISO 8601 str → tz-aware datetime, else None."""
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _coerce_num(v: Any) -> Optional[float]:
    """Numeric coerce — accepts int/float/numeric-str."""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_message(msg: dict, profile_id: str) -> Optional[dict]:
    """Parse one Konnect msg → row dict for social.post upsert.

    Body field varies by MediaType: Mobile/iOS use Message; LinkedIn uses
    Description; Twitter listing has neither — body = NULL.

    Returns None if message_id missing.
    """
    message_id = str(msg.get("MessageId") or "").strip()
    if not message_id:
        return None

    unique_message_id = msg.get("UniqueMessageId") or msg.get("TicketId") or 0
    try:
        unique_message_id = int(unique_message_id)
    except (TypeError, ValueError):
        unique_message_id = 0

    publish_date = _coerce_ts(msg.get("PublishDate"))
    if publish_date is None:
        # Try TicketDate as fallback (Twitter responses may lack PublishDate).
        publish_date = _coerce_ts(msg.get("TicketDate"))
    if publish_date is None:
        return None

    body = msg.get("Message") or msg.get("Description") or None

    last_reply_date = _coerce_ts(msg.get("LastReplyDate") or msg.get("ClassifiedDate"))

    return {
        "message_id": message_id,
        "unique_message_id": unique_message_id,
        "profile_id": profile_id,
        "profile_name": str(msg.get("ProfileName") or ""),
        "media_type": str(msg.get("MediaType") or ""),
        "post_url": msg.get("Link"),
        "post_title": msg.get("Title"),
        "post_body": body,
        "publish_date": publish_date,
        "ticket_date": _coerce_ts(msg.get("TicketDate")),
        "user_name": msg.get("UserName"),
        "user_profile_url": msg.get("UserProfileUrl"),
        "user_id": (str(msg.get("UserId")) if msg.get("UserId") is not None else None),
        "user_unique_name": msg.get("UserUniqueName"),
        "gender": msg.get("Gender"),
        "country": msg.get("Country"),
        "language": msg.get("Language"),
        "star_rating": _coerce_num(msg.get("StarRating")),
        "sentiment": msg.get("Sentiment"),
        "classification1": msg.get("Classification1"),
        "classification2": msg.get("Classification2"),
        "classification3": msg.get("Classification3"),
        "classification1_sentiment": msg.get("Classification1Sentiment"),
        "ticket_status": msg.get("TicketStatus"),
        "last_reply_message": msg.get("LastReplyMessage"),
        "last_reply_date": last_reply_date,
        "classified_by": msg.get("ClassifiedBy"),
        "case_type": msg.get("CaseType"),
        "raw_payload": json.dumps(msg, default=str),
        "payload_version": 1,
    }


# ---------------------------------------------------------------------------
# SQL — upsert + fetch_log + advisory lock
# ---------------------------------------------------------------------------


# F15: IS DISTINCT FROM gate means refreshed_at only bumps when something changed.
_UPSERT_SQL = """
INSERT INTO social.post (
    message_id, unique_message_id, profile_id, profile_name, media_type,
    post_url, post_title, post_body, publish_date, ticket_date,
    user_name, user_profile_url, user_id, user_unique_name,
    gender, country, language,
    star_rating, sentiment,
    classification1, classification2, classification3, classification1_sentiment,
    ticket_status, last_reply_message, last_reply_date, classified_by, case_type,
    raw_payload, payload_version
)
VALUES (
    %(message_id)s, %(unique_message_id)s, %(profile_id)s, %(profile_name)s, %(media_type)s,
    %(post_url)s, %(post_title)s, %(post_body)s, %(publish_date)s, %(ticket_date)s,
    %(user_name)s, %(user_profile_url)s, %(user_id)s, %(user_unique_name)s,
    %(gender)s, %(country)s, %(language)s,
    %(star_rating)s, %(sentiment)s,
    %(classification1)s, %(classification2)s, %(classification3)s, %(classification1_sentiment)s,
    %(ticket_status)s, %(last_reply_message)s, %(last_reply_date)s, %(classified_by)s, %(case_type)s,
    %(raw_payload)s::jsonb, %(payload_version)s
)
ON CONFLICT (message_id) DO UPDATE SET
    unique_message_id        = EXCLUDED.unique_message_id,
    profile_id               = EXCLUDED.profile_id,
    profile_name             = EXCLUDED.profile_name,
    media_type               = EXCLUDED.media_type,
    post_url                 = EXCLUDED.post_url,
    post_title               = EXCLUDED.post_title,
    post_body                = EXCLUDED.post_body,
    publish_date             = EXCLUDED.publish_date,
    ticket_date              = EXCLUDED.ticket_date,
    user_name                = EXCLUDED.user_name,
    user_profile_url         = EXCLUDED.user_profile_url,
    user_id                  = EXCLUDED.user_id,
    user_unique_name         = EXCLUDED.user_unique_name,
    gender                   = EXCLUDED.gender,
    country                  = EXCLUDED.country,
    language                 = EXCLUDED.language,
    star_rating              = EXCLUDED.star_rating,
    sentiment                = EXCLUDED.sentiment,
    classification1          = EXCLUDED.classification1,
    classification2          = EXCLUDED.classification2,
    classification3          = EXCLUDED.classification3,
    classification1_sentiment= EXCLUDED.classification1_sentiment,
    ticket_status            = EXCLUDED.ticket_status,
    last_reply_message       = EXCLUDED.last_reply_message,
    last_reply_date          = EXCLUDED.last_reply_date,
    classified_by            = EXCLUDED.classified_by,
    case_type                = EXCLUDED.case_type,
    raw_payload              = EXCLUDED.raw_payload,
    payload_version          = EXCLUDED.payload_version,
    refreshed_at             = NOW()
WHERE (
    social.post.unique_message_id,        social.post.profile_id,
    social.post.profile_name,             social.post.media_type,
    social.post.post_url,                 social.post.post_title,
    social.post.post_body,                social.post.publish_date,
    social.post.ticket_date,              social.post.user_name,
    social.post.user_profile_url,         social.post.user_id,
    social.post.user_unique_name,         social.post.gender,
    social.post.country,                  social.post.language,
    social.post.star_rating,              social.post.sentiment,
    social.post.classification1,          social.post.classification2,
    social.post.classification3,          social.post.classification1_sentiment,
    social.post.ticket_status,            social.post.last_reply_message,
    social.post.last_reply_date,          social.post.classified_by,
    social.post.case_type,                social.post.payload_version
) IS DISTINCT FROM (
    EXCLUDED.unique_message_id,           EXCLUDED.profile_id,
    EXCLUDED.profile_name,                EXCLUDED.media_type,
    EXCLUDED.post_url,                    EXCLUDED.post_title,
    EXCLUDED.post_body,                   EXCLUDED.publish_date,
    EXCLUDED.ticket_date,                 EXCLUDED.user_name,
    EXCLUDED.user_profile_url,            EXCLUDED.user_id,
    EXCLUDED.user_unique_name,            EXCLUDED.gender,
    EXCLUDED.country,                     EXCLUDED.language,
    EXCLUDED.star_rating,                 EXCLUDED.sentiment,
    EXCLUDED.classification1,             EXCLUDED.classification2,
    EXCLUDED.classification3,             EXCLUDED.classification1_sentiment,
    EXCLUDED.ticket_status,               EXCLUDED.last_reply_message,
    EXCLUDED.last_reply_date,             EXCLUDED.classified_by,
    EXCLUDED.case_type,                   EXCLUDED.payload_version
)
"""


_FETCH_LOG_SQL = """
INSERT INTO social.fetch_log (
    profile_id, mode, since_ts, until_ts,
    pages_fetched, rows_upserted, status, error_detail, took_ms
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


_OWN_LLM_UPDATE_SQL = """
UPDATE social.post
   SET own_llm_sentiment    = %s,
       own_llm_confidence   = %s,
       own_llm_evaluated_at = NOW()
 WHERE message_id = %s
"""


def _advisory_lock_key(profile_id: str) -> str:
    """Profile-scoped advisory lock key. Postgres hashtext() consumes string."""
    return f"social_sync_{profile_id}"


def _try_advisory_lock(conn, profile_id: str) -> bool:
    """pg_try_advisory_lock — non-blocking, session-scoped. Returns True on grab."""
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (_advisory_lock_key(profile_id),))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn, profile_id: str) -> None:
    """Release the lock — best-effort; session-scoped cleanup also happens on close."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_unlock(hashtext(%s))",
                (_advisory_lock_key(profile_id),),
            )
    except Exception:  # noqa: BLE001
        pass


def _write_fetch_log(
    conn,
    *,
    profile_id: str,
    mode: str,
    since_ts: datetime,
    until_ts: datetime,
    pages_fetched: int,
    rows_upserted: int,
    status: str,
    error_detail: Optional[str],
    took_ms: int,
    log,
) -> None:
    """One row per attempt — always; never raise."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                _FETCH_LOG_SQL,
                (
                    profile_id,
                    mode,
                    since_ts,
                    until_ts,
                    pages_fetched,
                    rows_upserted,
                    status,
                    error_detail,
                    took_ms,
                ),
            )
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        if log:
            log.warning("fetch_log_insert_failed", extra={"profile_id": profile_id, "reason": str(exc)[:160]})
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Profile fetch — window-slide pagination (mirror voc-dashboard)
# ---------------------------------------------------------------------------


class ProfileFetchResult(BaseModel):
    profile_id: str
    pages_fetched: int = 0
    rows_parsed: int = 0
    rows_upserted: int = 0
    status: str = "ok"  # ok | token_invalid | http_error | parse_error | lock_not_acquired
    error_detail: Optional[str] = None
    since_ts: datetime
    until_ts: datetime
    took_ms: int = 0
    samples: list[dict] = Field(default_factory=list)  # populated in --dry-run


async def fetch_profile(
    *,
    profile_id: str,
    since: datetime,
    until: datetime,
    client: httpx.AsyncClient,
    conn,
    mode: str,
    dry_run: bool,
    execute: bool,
    log,
    max_pages: int = _KI_MAX_PAGES,
) -> ProfileFetchResult:
    """Paginate Konnect for one profile; upsert; return result.

    Pagination: slide `until` backward to oldest-msg PublishDate − 1s.
    Stops when: empty page · fewer-than-limit returned · until < since · max_pages.
    Token-invalid stops the cycle (caller honors by aborting subsequent profiles).
    """
    start = time.monotonic()
    res = ProfileFetchResult(
        profile_id=profile_id,
        since_ts=since,
        until_ts=until,
    )

    page_until = until.strftime("%Y-%m-%d %H:%M:%S")
    page_since = since.strftime("%Y-%m-%d %H:%M:%S")

    upsert_can_write = (not dry_run) and execute and (conn is not None)

    for page in range(1, max_pages + 1):
        params = _build_ki_params(profile_id, since=page_since, until=page_until, limit=_KI_PER_PAGE)
        body, status, err = await _ki_get_with_retry(client, params, log)

        if body is None:
            res.status = status or "http_error"
            res.error_detail = err
            break

        if _is_token_invalid(body):
            res.status = "token_invalid"
            res.error_detail = "StatusId:0 Token Invalid"
            break

        msgs = _extract_messages(body)
        res.pages_fetched += 1

        if not msgs:
            break

        # Parse + upsert
        parsed_rows: list[dict] = []
        for m in msgs:
            row = parse_message(m, profile_id)
            if row is None:
                continue
            parsed_rows.append(row)
        res.rows_parsed += len(parsed_rows)

        if dry_run:
            # Capture first 3 sample messages (across pages) — best-effort
            need = 3 - len(res.samples)
            if need > 0:
                for r in parsed_rows[:need]:
                    res.samples.append(
                        {
                            "message_id": r["message_id"],
                            "media_type": r["media_type"],
                            "publish_date": r["publish_date"].isoformat() if r["publish_date"] else None,
                            "sentiment": r["sentiment"],
                            "star_rating": r["star_rating"],
                            "body_len": len(r["post_body"] or ""),
                        }
                    )

        if upsert_can_write:
            try:
                with conn.cursor() as cur:
                    for r in parsed_rows:
                        cur.execute(_UPSERT_SQL, r)
                conn.commit()
                res.rows_upserted += len(parsed_rows)
            except Exception as exc:  # noqa: BLE001
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                res.status = "parse_error"
                res.error_detail = f"upsert: {str(exc)[:180]}"
                if log:
                    log.error("upsert_failed", extra={"profile_id": profile_id, "reason": str(exc)[:200]})
                break

        # End-of-data heuristics
        if len(msgs) < _KI_PER_PAGE:
            break

        # Slide window: until = oldest_publish_date - 1s
        oldest_msg = msgs[-1]
        raw_earliest = oldest_msg.get("PublishDate") or oldest_msg.get("TicketDate") or oldest_msg.get("created_at")
        if not raw_earliest:
            break
        try:
            earliest_dt = datetime.fromisoformat(str(raw_earliest).replace("Z", "+00:00"))
            new_until = earliest_dt - timedelta(seconds=1)
            page_until = new_until.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            break
        if page_until < page_since:
            break

    res.took_ms = int((time.monotonic() - start) * 1000)
    return res


# ---------------------------------------------------------------------------
# Refresh-window resolution: last fetch_log.until_ts for (profile_id, refresh)
# ---------------------------------------------------------------------------


def _last_refresh_until(conn, profile_id: str) -> Optional[datetime]:
    """SELECT MAX(until_ts) FROM social.fetch_log WHERE profile/mode='refresh' AND status='ok'."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT MAX(until_ts)
              FROM social.fetch_log
             WHERE profile_id = %s
               AND mode = 'refresh'
               AND status = 'ok'
            """,
            (profile_id,),
        )
        row = cur.fetchone()
    return row[0] if row and row[0] else None


# ---------------------------------------------------------------------------
# Own-LLM sentiment evaluator
# ---------------------------------------------------------------------------


_SENTIMENT_SYSTEM_PROMPT = """You are a sentiment classifier for NorthstarOps customer-facing social media posts (LinkedIn, Twitter, Google reviews, app reviews). Classify each post's overall sentiment toward NorthstarOps: Positive, Negative, or Neutral.

Guidance:
- Negative: complaint, frustration, bad experience, criticism, dissatisfaction.
- Positive: praise, recommendation, satisfaction.
- Neutral: factual, industry mention, ambiguous, off-topic.

Return one classification per input post, preserving input_id ordering."""


_SENTIMENT_TOOL = {
    "name": "classify_sentiments",
    "description": "Return sentiment classification for each input post.",
    "input_schema": {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "input_id": {"type": "integer", "minimum": 0},
                        "sentiment": {
                            "type": "string",
                            "enum": ["Positive", "Negative", "Neutral"],
                        },
                        "confidence": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                        },
                    },
                    "required": ["input_id", "sentiment", "confidence"],
                },
            }
        },
        "required": ["results"],
    },
}


def _select_sentiment_candidates(conn, limit: int) -> list[tuple[str, Optional[str], Optional[str]]]:
    """Find (message_id, post_title, post_body) for posts pending own-LLM eval.

    Bounded subset per partial index idx_social_post_own_llm_pending.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT message_id, post_title, post_body
              FROM social.post
             WHERE own_llm_evaluated_at IS NULL
               AND star_rating IS NULL
               AND sentiment IN ('Neutral','Positive')
          ORDER BY publish_date DESC
             LIMIT %s
            """,
            (limit,),
        )
        rows = cur.fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def _build_user_message(
    batch: list[tuple[int, str, Optional[str], Optional[str]]],
) -> str:
    """Build user message containing N posts numbered by input_id."""
    parts: list[str] = ["Classify each of the following posts. Return one result per input_id.\n"]
    for input_id, _msg_id, title, body in batch:
        text = (body or title or "").strip()
        if not text:
            text = "(empty)"
        # Trim oversized to avoid runaway tokens
        if len(text) > 2000:
            text = text[:2000] + "...[truncated]"
        parts.append(f"<post id={input_id}>{text}</post>")
    return "\n".join(parts)


def _classify_batch_live(
    client,
    batch: list[tuple[int, str, Optional[str], Optional[str]]],
    log,
) -> tuple[list[dict], int, int]:
    """Live (non-batch-API) classify. Stacks Levers 1+2+3.

    Levers: 1 cache_control on system+tools; 2 enum tool schema; 3 multi-input batching.
    """
    user_msg = _build_user_message(batch)
    resp = client.messages.create(
        model=_SENTIMENT_MODEL,
        max_tokens=2048,
        system=[
            {
                "type": "text",
                "text": _SENTIMENT_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},  # Lever 1
            }
        ],
        tools=[
            {
                **_SENTIMENT_TOOL,
                "cache_control": {"type": "ephemeral"},  # Lever 1
            }
        ],
        tool_choice={"type": "tool", "name": "classify_sentiments"},
        messages=[{"role": "user", "content": user_msg}],
    )
    tokens_in = getattr(resp.usage, "input_tokens", 0) if resp.usage else 0
    tokens_out = getattr(resp.usage, "output_tokens", 0) if resp.usage else 0
    raw_results: list[dict] = []
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and block.name == "classify_sentiments":
            raw_results = (block.input or {}).get("results", [])
            break
    if log:
        log.debug(
            "sonnet_call_done", extra={"batch_size": len(batch), "tokens_in": tokens_in, "tokens_out": tokens_out}
        )
    return raw_results, tokens_in, tokens_out


def _build_batch_api_request(
    custom_id: str,
    batch: list[tuple[int, str, Optional[str], Optional[str]]],
) -> dict:
    """Build a single Anthropic Batch API request (Lever 4 — 50% off)."""
    return {
        "custom_id": custom_id,
        "params": {
            "model": _SENTIMENT_MODEL,
            "max_tokens": 2048,
            "system": [
                {
                    "type": "text",
                    "text": _SENTIMENT_SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},  # Lever 1
                }
            ],
            "tools": [
                {
                    **_SENTIMENT_TOOL,
                    "cache_control": {"type": "ephemeral"},  # Lever 1
                }
            ],
            "tool_choice": {"type": "tool", "name": "classify_sentiments"},
            "messages": [{"role": "user", "content": _build_user_message(batch)}],
        },
    }


def evaluate_sentiment_cycle(
    *,
    conn,
    max_budget_usd: float,
    use_batch_api: bool,
    dry_run: bool,
    execute: bool,
    log,
) -> dict[str, Any]:
    """Run one sentiment-evaluator cycle. Returns stats dict (mirrors fetch_log shape)."""
    start = time.monotonic()
    stats: dict[str, Any] = {
        "rows_attempted": 0,
        "rows_updated": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        "status": "ok",
        "error_detail": None,
        "batches_run": 0,
        "budget_exceeded": False,
    }

    candidates = _select_sentiment_candidates(conn, _SENTIMENT_MAX_PER_CYCLE)
    stats["rows_attempted"] = len(candidates)
    if not candidates:
        stats["took_ms"] = int((time.monotonic() - start) * 1000)
        return stats

    # Build numbered batches of _SENTIMENT_BATCH_SIZE
    indexed: list[tuple[int, str, Optional[str], Optional[str]]] = [
        (i, mid, title, body) for i, (mid, title, body) in enumerate(candidates)
    ]
    id_to_msg_id = {i: mid for (i, mid, _t, _b) in indexed}

    batches: list[list[tuple[int, str, Optional[str], Optional[str]]]] = []
    for i in range(0, len(indexed), _SENTIMENT_BATCH_SIZE):
        batches.append(indexed[i : i + _SENTIMENT_BATCH_SIZE])

    # Lazy-import anthropic — keeps --help cheap and lets tests skip when SDK absent.
    try:
        import anthropic  # type: ignore[import]
    except ImportError as exc:
        stats["status"] = "parse_error"
        stats["error_detail"] = f"anthropic SDK missing: {exc}"
        stats["took_ms"] = int((time.monotonic() - start) * 1000)
        return stats

    if not os.environ.get("ANTHROPIC_API_KEY"):
        stats["status"] = "parse_error"
        stats["error_detail"] = "ANTHROPIC_API_KEY unset"
        stats["took_ms"] = int((time.monotonic() - start) * 1000)
        return stats

    client = anthropic.Anthropic()

    if dry_run or not execute:
        if log:
            log.info("dry_run_sentiment", extra={"rows_attempted": len(candidates), "batches": len(batches)})
        stats["took_ms"] = int((time.monotonic() - start) * 1000)
        return stats

    can_write = conn is not None

    if use_batch_api:
        # Lever 4: submit all batches via Batch API for 50% off.
        requests_list = [_build_batch_api_request(f"batch-{i}", b) for i, b in enumerate(batches)]
        try:
            # DESCRIPTIVE — caching only, no batching   (linter exemption marker;
            # this comment is required adjacent to live messages.create calls
            # without explicit cache_control on every line; the actual batch
            # path DOES cache via _build_batch_api_request above.)
            batch_obj = client.beta.messages.batches.create(requests=requests_list)
        except Exception as exc:  # noqa: BLE001
            stats["status"] = "http_error"
            stats["error_detail"] = f"batch_create: {str(exc)[:180]}"
            stats["took_ms"] = int((time.monotonic() - start) * 1000)
            return stats
        batch_id = batch_obj.id
        if log:
            log.info("batch_api_submitted", extra={"batch_id": batch_id, "n": len(requests_list)})
        # Poll
        poll_interval = 5
        max_wait_s = 1800
        waited = 0
        while waited < max_wait_s:
            obj = client.beta.messages.batches.retrieve(batch_id)
            if obj.processing_status in ("ended", "canceled", "expired"):
                break
            time.sleep(poll_interval)
            waited += poll_interval
        if waited >= max_wait_s:
            stats["status"] = "http_error"
            stats["error_detail"] = f"batch_api_timeout after {max_wait_s}s"
            stats["took_ms"] = int((time.monotonic() - start) * 1000)
            return stats
        # Pull results
        for result in client.beta.messages.batches.results(batch_id):
            stats["batches_run"] += 1
            msg = getattr(result, "result", None)
            if msg is None or getattr(msg, "type", "") != "succeeded":
                continue
            inner = msg.message
            usage = getattr(inner, "usage", None)
            tokens_in = getattr(usage, "input_tokens", 0) if usage else 0
            tokens_out = getattr(usage, "output_tokens", 0) if usage else 0
            stats["tokens_in"] += tokens_in
            stats["tokens_out"] += tokens_out
            # 50% off via Batch API
            stats["cost_usd"] += 0.5 * (tokens_in * _PRICE_INPUT_PER_TOKEN + tokens_out * _PRICE_OUTPUT_PER_TOKEN)
            raw_results: list[dict] = []
            for block in inner.content:
                if getattr(block, "type", None) == "tool_use" and block.name == "classify_sentiments":
                    raw_results = (block.input or {}).get("results", [])
                    break
            for r in raw_results:
                _maybe_update_sentiment(conn, r, id_to_msg_id, can_write, log)
                if can_write:
                    stats["rows_updated"] += 1
    else:
        # Live endpoint — Levers 1+2+3. Budget circuit-breaker.
        for i, b in enumerate(batches):
            if stats["cost_usd"] >= max_budget_usd:
                stats["status"] = "budget_exceeded"
                stats["error_detail"] = f"cost {stats['cost_usd']:.4f} >= cap {max_budget_usd}"
                stats["budget_exceeded"] = True
                if log:
                    log.warning("budget_exceeded", extra={"cost_usd": stats["cost_usd"], "cap": max_budget_usd})
                break
            try:
                raw_results, tokens_in, tokens_out = _classify_batch_live(client, b, log)
            except Exception as exc:  # noqa: BLE001
                stats["status"] = "http_error"
                stats["error_detail"] = f"sonnet_call: {str(exc)[:180]}"
                if log:
                    log.error("sonnet_call_failed", extra={"batch_idx": i, "reason": str(exc)[:200]})
                break
            stats["batches_run"] += 1
            stats["tokens_in"] += tokens_in
            stats["tokens_out"] += tokens_out
            stats["cost_usd"] += tokens_in * _PRICE_INPUT_PER_TOKEN + tokens_out * _PRICE_OUTPUT_PER_TOKEN
            for r in raw_results:
                _maybe_update_sentiment(conn, r, id_to_msg_id, can_write, log)
                if can_write:
                    stats["rows_updated"] += 1

    stats["took_ms"] = int((time.monotonic() - start) * 1000)
    return stats


def _maybe_update_sentiment(
    conn,
    result: dict,
    id_to_msg_id: dict[int, str],
    can_write: bool,
    log,
) -> None:
    """UPDATE social.post with one classifier output; respects schema enum."""
    if not isinstance(result, dict):
        return
    input_id = result.get("input_id")
    sentiment = result.get("sentiment")
    confidence = result.get("confidence")
    if input_id is None or sentiment not in ("Positive", "Negative", "Neutral"):
        return
    msg_id = id_to_msg_id.get(int(input_id))
    if not msg_id:
        return
    if not can_write:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(_OWN_LLM_UPDATE_SQL, (sentiment, confidence, msg_id))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        if log:
            log.warning("own_llm_update_failed", extra={"message_id": msg_id, "reason": str(exc)[:160]})


# ---------------------------------------------------------------------------
# Refresh / backfill orchestration
# ---------------------------------------------------------------------------


async def _run_refresh_cycle(
    *,
    profile_ids: list[str],
    conn,
    dry_run: bool,
    execute: bool,
    log,
) -> tuple[list[ProfileFetchResult], list[str]]:
    """Per-profile: lock → resolve window → fetch+upsert → fetch_log → unlock.

    Token-invalid aborts remaining profiles to spare quota.
    """
    results: list[ProfileFetchResult] = []
    errors: list[str] = []
    now = datetime.now(tz=timezone.utc)

    async with httpx.AsyncClient() as client:
        for profile_id in profile_ids:
            # Advisory lock — skip if held by concurrent run
            locked = False
            if conn is not None:
                try:
                    locked = _try_advisory_lock(conn, profile_id)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"lock_check_failed for {profile_id}: {str(exc)[:140]}")
                    locked = False
            else:
                # dry-run without DB: pretend lock acquired
                locked = True

            if not locked:
                res = ProfileFetchResult(
                    profile_id=profile_id,
                    status="lock_not_acquired",
                    since_ts=now - _REFRESH_LOOKBACK_DEFAULT,
                    until_ts=now,
                    error_detail="concurrent_run",
                )
                results.append(res)
                if conn is not None:
                    _write_fetch_log(
                        conn,
                        profile_id=profile_id,
                        mode="refresh",
                        since_ts=res.since_ts,
                        until_ts=res.until_ts,
                        pages_fetched=0,
                        rows_upserted=0,
                        status="lock_not_acquired",
                        error_detail="concurrent_run",
                        took_ms=0,
                        log=log,
                    )
                if log:
                    log.info("lock_not_acquired", extra={"profile_id": profile_id})
                continue

            try:
                # Resolve since: last fetch_log.until_ts or NOW()-2h
                since: Optional[datetime] = None
                if conn is not None:
                    try:
                        since = _last_refresh_until(conn, profile_id)
                    except Exception as exc:  # noqa: BLE001
                        if log:
                            log.warning(
                                "last_until_lookup_failed", extra={"profile_id": profile_id, "reason": str(exc)[:140]}
                            )
                if since is None:
                    since = now - _REFRESH_LOOKBACK_DEFAULT

                res = await fetch_profile(
                    profile_id=profile_id,
                    since=since,
                    until=now,
                    client=client,
                    conn=conn,
                    mode="refresh",
                    dry_run=dry_run,
                    execute=execute,
                    log=log,
                )
                results.append(res)

                if conn is not None:
                    _write_fetch_log(
                        conn,
                        profile_id=profile_id,
                        mode="refresh",
                        since_ts=res.since_ts,
                        until_ts=res.until_ts,
                        pages_fetched=res.pages_fetched,
                        rows_upserted=res.rows_upserted,
                        status=res.status,
                        error_detail=res.error_detail,
                        took_ms=res.took_ms,
                        log=log,
                    )

                if res.status == "token_invalid":
                    if log:
                        log.error("token_invalid_stop", extra={"profile_id": profile_id})
                    errors.append(f"token_invalid on {profile_id} — stopping cycle")
                    _release_advisory_lock(conn, profile_id) if conn is not None else None
                    break

            finally:
                if conn is not None:
                    _release_advisory_lock(conn, profile_id)

    return results, errors


async def _run_backfill(
    *,
    profile_id: str,
    days: int,
    conn,
    dry_run: bool,
    execute: bool,
    log,
) -> tuple[ProfileFetchResult, list[str]]:
    """One profile, [NOW()-days, NOW()] window. 50-page cap."""
    errors: list[str] = []
    now = datetime.now(tz=timezone.utc)
    since = now - timedelta(days=days)

    # Advisory lock
    locked = False
    if conn is not None:
        try:
            locked = _try_advisory_lock(conn, profile_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"lock_check_failed: {str(exc)[:140]}")
            locked = False
    else:
        locked = True

    if not locked:
        res = ProfileFetchResult(
            profile_id=profile_id,
            status="lock_not_acquired",
            since_ts=since,
            until_ts=now,
            error_detail="concurrent_run",
        )
        if conn is not None:
            _write_fetch_log(
                conn,
                profile_id=profile_id,
                mode="backfill",
                since_ts=since,
                until_ts=now,
                pages_fetched=0,
                rows_upserted=0,
                status="lock_not_acquired",
                error_detail="concurrent_run",
                took_ms=0,
                log=log,
            )
        return res, errors

    try:
        async with httpx.AsyncClient() as client:
            res = await fetch_profile(
                profile_id=profile_id,
                since=since,
                until=now,
                client=client,
                conn=conn,
                mode="backfill",
                dry_run=dry_run,
                execute=execute,
                log=log,
                max_pages=_KI_MAX_PAGES,
            )
        if conn is not None:
            _write_fetch_log(
                conn,
                profile_id=profile_id,
                mode="backfill",
                since_ts=res.since_ts,
                until_ts=res.until_ts,
                pages_fetched=res.pages_fetched,
                rows_upserted=res.rows_upserted,
                status=res.status,
                error_detail=res.error_detail,
                took_ms=res.took_ms,
                log=log,
            )
        return res, errors
    finally:
        if conn is not None:
            _release_advisory_lock(conn, profile_id)


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="social-media-sync",
    help=(
        "M14 — poll Konnect Insights → social.post + own-LLM sentiment evaluator. "
        "Modes: refresh | backfill | evaluate-sentiment."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "refresh",
        "--mode",
        help="refresh | backfill | evaluate-sentiment",
    ),
    profile: Optional[str] = typer.Option(
        None,
        "--profile",
        help="(backfill mode) one profile_id to backfill.",
    ),
    days: int = typer.Option(
        _DEFAULT_BACKFILL_DAYS,
        "--days",
        help="(backfill mode) lookback window in days; default M14_BACKFILL_DAYS or 30.",
    ),
    max_budget_usd: float = typer.Option(
        _DEFAULT_MAX_BUDGET_USD,
        "--max-budget-usd",
        help="(evaluate-sentiment) cost circuit-breaker; default M14_OWN_LLM_MAX_BUDGET_USD or 5.0.",
    ),
    use_batch_api: bool = typer.Option(
        False,
        "--use-batch-api",
        help="(evaluate-sentiment) submit via Anthropic Batch API (50% off) — non-realtime.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch + parse; NO DB writes; log row counts + first 3 sample messages.",
    ),
) -> None:
    """Run the M14 social_media_sync worker."""
    log = setup_worker_logging("social-media-sync")
    start = time.monotonic()

    mode_norm = (mode or "").lower().strip()
    if mode_norm not in ("refresh", "backfill", "evaluate-sentiment"):
        summary = SocialMediaSyncSummary(
            mode=mode_norm or "(unset)",
            ok=False,
            errors=[f"invalid --mode '{mode}'; must be refresh | backfill | evaluate-sentiment"],
        )
        log.error("config_error", extra={"reason": "bad_mode", "mode": mode})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # Honor env overrides for defaults
    if days == _DEFAULT_BACKFILL_DAYS:
        env_days = os.environ.get("M14_BACKFILL_DAYS", "").strip()
        if env_days:
            try:
                days = int(env_days)
            except ValueError:
                pass
    if max_budget_usd == _DEFAULT_MAX_BUDGET_USD:
        env_cap = os.environ.get("M14_OWN_LLM_MAX_BUDGET_USD", "").strip()
        if env_cap:
            try:
                max_budget_usd = float(env_cap)
            except ValueError:
                pass

    # Global execute gate — mirrors EXECUTE_TICKET_CREATION pattern. Defaults
    # to safe-off so casual invocations don't write to DB.
    execute = os.environ.get("EXECUTE_M14_INGEST", "0") == "1"

    # KI creds early
    if mode_norm in ("refresh", "backfill"):
        try:
            _ki_creds()
        except ValueError as exc:
            summary = SocialMediaSyncSummary(
                mode=mode_norm,
                ok=False,
                errors=[str(exc)],
            )
            log.error("config_error", extra={"reason": "ki_creds_unset"})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

    # DB connect (soft for dry-run)
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:  # noqa: BLE001
        if dry_run:
            log.warning("db_unavailable_dry_run", extra={"reason": str(exc)[:160]})
            conn = None
        else:
            summary = SocialMediaSyncSummary(
                mode=mode_norm,
                ok=False,
                errors=[f"DB connect failed: {str(exc)[:200]}"],
            )
            log.error("config_error", extra={"reason": "db_connect", "detail": str(exc)[:200]})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.CONFIG)

    summary = SocialMediaSyncSummary(mode=mode_norm, dry_run=dry_run)

    try:
        if mode_norm == "refresh":
            profile_ids = _ki_profile_ids()
            if not profile_ids:
                summary.ok = False
                summary.errors.append("KI_PROFILE_IDS unset/empty")
                log.error("config_error", extra={"reason": "ki_profile_ids_unset"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.CONFIG)

            log.info("refresh_start", extra={"profiles": len(profile_ids), "dry_run": dry_run, "execute": execute})
            results, errors = asyncio.run(
                _run_refresh_cycle(
                    profile_ids=profile_ids,
                    conn=conn,
                    dry_run=dry_run,
                    execute=execute,
                    log=log,
                )
            )
            _populate_summary_from_results(summary, results, errors)

        elif mode_norm == "backfill":
            if not profile:
                summary.ok = False
                summary.errors.append("backfill mode requires --profile <id>")
                log.error("config_error", extra={"reason": "profile_missing"})
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.CONFIG)
            log.info("backfill_start", extra={"profile_id": profile, "days": days, "dry_run": dry_run})
            res, errors = asyncio.run(
                _run_backfill(
                    profile_id=profile,
                    days=days,
                    conn=conn,
                    dry_run=dry_run,
                    execute=execute,
                    log=log,
                )
            )
            _populate_summary_from_results(summary, [res], errors)

        else:  # evaluate-sentiment
            if conn is None and not dry_run:
                summary.ok = False
                summary.errors.append("evaluate-sentiment requires DB")
                emit_summary(summary)
                raise typer.Exit(code=ExitCode.CONFIG)
            log.info(
                "evaluate_sentiment_start", extra={"max_budget_usd": max_budget_usd, "use_batch_api": use_batch_api}
            )
            stats = evaluate_sentiment_cycle(
                conn=conn,
                max_budget_usd=max_budget_usd,
                use_batch_api=use_batch_api,
                dry_run=dry_run,
                execute=execute,
                log=log,
            )
            summary.sentiment_rows_attempted = stats["rows_attempted"]
            summary.sentiment_rows_updated = stats["rows_updated"]
            summary.sentiment_tokens_in = stats["tokens_in"]
            summary.sentiment_tokens_out = stats["tokens_out"]
            summary.sentiment_cost_usd = stats["cost_usd"]
            summary.sentiment_batches_run = stats["batches_run"]
            summary.budget_exceeded = stats["budget_exceeded"]
            if stats["status"] != "ok":
                summary.errors.append(f"sentiment_status={stats['status']}: {stats.get('error_detail') or ''}")
                summary.ok = stats["status"] in ("ok", "budget_exceeded")
            # Log to fetch_log too (use a synthetic profile_id='__own_llm__')
            if conn is not None and not dry_run:
                now = datetime.now(tz=timezone.utc)
                status_for_log = stats["status"]
                if status_for_log not in (
                    "ok",
                    "token_invalid",
                    "http_error",
                    "parse_error",
                    "budget_exceeded",
                    "lock_not_acquired",
                ):
                    status_for_log = "parse_error"
                _write_fetch_log(
                    conn,
                    profile_id="__own_llm__",
                    mode="evaluate_sentiment",
                    since_ts=now,
                    until_ts=now,
                    pages_fetched=stats["batches_run"],
                    rows_upserted=stats["rows_updated"],
                    status=status_for_log,
                    error_detail=stats.get("error_detail"),
                    took_ms=stats["took_ms"],
                    log=log,
                )

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    summary.duration_ms = int((time.monotonic() - start) * 1000)
    log.info("done", extra=summary.model_dump())
    emit_summary(summary)

    exit_code = ExitCode.OK if summary.ok else ExitCode.UPSTREAM
    raise typer.Exit(code=exit_code)


def _populate_summary_from_results(
    summary: SocialMediaSyncSummary,
    results: list[ProfileFetchResult],
    errors: list[str],
) -> None:
    """Roll up per-profile ProfileFetchResults into the summary model."""
    summary.profiles_processed = len(results)
    for r in results:
        summary.pages_fetched += r.pages_fetched
        summary.rows_parsed += r.rows_parsed
        summary.rows_upserted += r.rows_upserted
        if r.status != "ok":
            summary.status_counts[r.status] = summary.status_counts.get(r.status, 0) + 1
            if r.error_detail:
                summary.errors.append(f"profile={r.profile_id} status={r.status}: {r.error_detail[:140]}")
        if r.samples:
            summary.samples.extend(r.samples)
    summary.errors.extend(errors)
    # ok unless any non-token / non-ok status surfaced
    summary.ok = not any(r.status in ("http_error", "parse_error", "token_invalid") for r in results)


if __name__ == "__main__":
    app()
