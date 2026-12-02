"""M6 freshdesk_voc_ingestor — webhook.event → freshdesk_voc.ticket spine.

Typer CLI with two subcommands:

  process-pending : 15-min cron path. Pulls webhook.event WHERE
                    source='freshdesk' AND processing_status='pending'
                    AND event_type IN ('ticket_created','ticket_updated'),
                    parses payload JSONB, UPSERTs into freshdesk_voc.ticket,
                    appends to ticket_event (idempotent on webhook_event_id),
                    runs post-pass enrichment (customer_360 + request_journey),
                    flips webhook.event.processing_status to 'processed'.

  backfill        : One-shot replay over all FD webhook events (ignores
                    processing_status — picks up the 6 historical events that
                    the original freshdesk-webhook service marked 'processed'
                    but never sent to freshdesk_voc). Does NOT modify
                    webhook.event.processing_status.

Locked design (Mohan 2026-05-15, spec docs/plans/m6-freshdesk-voc-tickets-stage1.md):
  - Single-writer role voc_freshdesk_voc (mig 083).
  - cf_request_id absence sentinels → None via shared
    `src.lib.freshdesk_parsing.normalize_request_id` (case-insensitive across
    missing-key / null / "" / whitespace / NA / N/A / None / none / null /
    - / TBD). 4th instance of "request_id arrives post-hoc" pattern; M16
    workbench Link-Request-ID CTA fills it. Locked: clarifier 2026-05-15.
  - VOC-group filter env-configurable: FRESHDESK_VOC_GROUP_NAMES
    comma-separated; empty default = open-policy pilot (accept all).
  - is_voc_group computed at INSERT time, NOT a GENERATED column (env-dependent).
  - Per-row SAVEPOINT pattern (M16 lesson — batch-rollback amplification).
  - Description HTML stripped at parse time; description_text only.
  - Post-pass enrichment is BEST-EFFORT — permission_denied on customer_360
    / request_journey silently skips (ticket still inserts).

Connection: psycopg[binary] sync; advisory lock 821.
Exit codes (src.workers._cli.ExitCode):
  0 = ok  | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import typer

# Shared request_id absence-sentinel canon — single source of truth used by
# webhook service, this ingestor, AND the M16 aggregator's _map_freshdesk_row.
# Locked: clarifier 2026-05-15 by Mohan. Case-insensitive over 6 sentinel
# families (missing / null / blank / NA / None / - / TBD).
from src.lib.freshdesk_parsing import (
    extract_request_id_from_text,
)
from src.lib.freshdesk_parsing import (
    normalize_request_id as _normalize_request_id,
)
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import VocComplaintsAggregatorSummary

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Advisory-lock key: 821 distinct from M16 family (816-819) — concurrent-safe.
_ADVISORY_LOCK_KEY = 821

# Per-pass row cap (process-pending default).
_DEFAULT_PROCESS_LIMIT = 100

# Backfill default cap (large; one-shot).
_DEFAULT_BACKFILL_LIMIT = 1000

# Worker actor id (for logging / future audit).
_INGESTOR_ACTOR = "freshdesk_voc_ingestor"

# HTML-strip regex (used to flatten payload.description into description_text).
_HTML_TAG_RE = re.compile(r"<[^>]+>")


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_ROWS_INSERTED = Counter(
        "freshdesk_voc_ingestor_rows_inserted_total",
        "freshdesk_voc.ticket INSERTs by mode",
        ["mode"],
    )
    _M_ROWS_UPDATED = Counter(
        "freshdesk_voc_ingestor_rows_updated_total",
        "freshdesk_voc.ticket UPDATEs by mode",
        ["mode"],
    )
    _M_ROWS_SKIPPED = Counter(
        "freshdesk_voc_ingestor_rows_skipped_total",
        "freshdesk_voc.ticket rows skipped by mode",
        ["mode"],
    )
    _M_ERRORS = Counter(
        "freshdesk_voc_ingestor_errors_total",
        "freshdesk_voc_ingestor errors by mode",
        ["mode"],
    )
    _M_ENRICH_DENIED = Counter(
        "freshdesk_voc_ingestor_enrichment_permission_denied_total",
        "Post-pass enrichment permission-denied by surface",
        ["surface"],
    )
else:  # pragma: no cover
    _M_ROWS_INSERTED = _M_ROWS_UPDATED = _M_ROWS_SKIPPED = None
    _M_ERRORS = _M_ENRICH_DENIED = None


def _metric_inc(metric, label_value: str, n: int = 1) -> None:
    """Best-effort metric increment; never raises."""
    if metric is None or n == 0:
        return
    try:
        metric.labels(label_value).inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# DB connection — voc_freshdesk_voc writer role
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_freshdesk_voc via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_freshdesk_voc", autocommit=False)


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
# Payload parser
# ---------------------------------------------------------------------------


@dataclass
class _ParsedTicket:
    """Result of parsing a webhook.event.payload JSONB into typed fields.

    Tolerant of missing / "NA" sentinel values — every field is Optional[T]
    except the four NOT NULL columns (freshdesk_ticket_id, subject, status,
    fd_created_at, fd_updated_at).
    """

    freshdesk_ticket_id: int
    subject: str
    description_text: Optional[str]
    status: int
    priority: Optional[int]
    source_channel: Optional[int]
    group_id: Optional[int]
    group_name: Optional[str]
    requester_id: Optional[int]
    assigned_agent_id: Optional[int]
    assigned_agent_name: Optional[str]
    request_id: Optional[str]
    voc_category_pre: Optional[str]
    voc_subcategory_pre: Optional[str]
    fd_created_at: datetime
    fd_updated_at: datetime
    fd_resolved_at: Optional[datetime]
    fd_closed_at: Optional[datetime]
    fd_due_by: Optional[datetime]
    is_escalated: Optional[bool]
    request_id_source: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    payload_summary: Optional[dict] = None


def _strip_html(text: Optional[str]) -> Optional[str]:
    """Strip HTML tags from a string. None / "" → None."""
    if not text:
        return None
    cleaned = _HTML_TAG_RE.sub("", text).strip()
    return cleaned or None


def _coerce_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _coerce_request_id(value: Any) -> Optional[str]:
    """Pull cf_request_id; treat absence sentinels as None.

    Delegates to `src.lib.freshdesk_parsing.normalize_request_id` — the single
    source of truth for the 6 absence-sentinel families (locked clarifier
    2026-05-15 by Mohan). Case-insensitive over: missing / null / blank /
    NA-N/A / None-none-null / - / TBD-tbd. Trims real values; preserves city
    prefix (segment key).
    """
    return _normalize_request_id(value)


def _coerce_ts(value: Any) -> Optional[datetime]:
    """Parse ISO-8601 / FD timestamp string into UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    s = str(value).strip()
    if not s:
        return None
    # FD uses "2026-05-15T10:30:00Z" — also handle "+00:00" + tz-less.
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _coerce_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    s = str(value).strip().lower()
    if s in ("true", "yes", "1", "t"):
        return True
    if s in ("false", "no", "0", "f"):
        return False
    return None


def _coerce_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(t).strip() for t in value if t is not None and str(t).strip()]
    return []


def _trim_payload_for_summary(payload: dict) -> dict:
    """Drop description_html; keep description_text + custom_fields + stats."""
    keep_keys = (
        "id",
        "subject",
        "description_text",
        "status",
        "priority",
        "source",
        "group_id",
        "responder_id",
        "requester_id",
        "created_at",
        "updated_at",
        "stats",
        "custom_fields",
        "tags",
        "is_escalated",
        "due_by",
    )
    return {k: payload.get(k) for k in keep_keys if k in payload}


def parse_payload(payload: dict) -> _ParsedTicket:
    """Parse a FD webhook.event.payload into a _ParsedTicket struct.

    Raises ValueError if the payload is missing fields required for INSERT
    (id, subject, status, created_at, updated_at).
    """
    if not isinstance(payload, dict):
        raise ValueError(f"payload not a dict: {type(payload).__name__}")

    ticket_id = _coerce_int(payload.get("id"))
    if ticket_id is None:
        raise ValueError("payload.id missing or non-int")

    subject = _coerce_str(payload.get("subject"))
    if subject is None:
        raise ValueError("payload.subject missing")

    status = _coerce_int(payload.get("status"))
    if status is None:
        raise ValueError("payload.status missing or non-int")

    fd_created = _coerce_ts(payload.get("created_at"))
    fd_updated = _coerce_ts(payload.get("updated_at"))
    if fd_created is None:
        raise ValueError("payload.created_at missing")
    if fd_updated is None:
        fd_updated = fd_created  # tolerate; back-fill from created_at

    description_text = _strip_html(payload.get("description_text") or payload.get("description"))

    custom_fields = payload.get("custom_fields") or {}
    if not isinstance(custom_fields, dict):
        custom_fields = {}

    stats = payload.get("stats") or {}
    if not isinstance(stats, dict):
        stats = {}

    request_id = _coerce_request_id(custom_fields.get("cf_request_id"))
    request_id_source = "source_field" if request_id else None
    if request_id is None:
        request_id = extract_request_id_from_text(subject, description_text)
        if request_id is not None:
            request_id_source = "parsed_text"

    return _ParsedTicket(
        freshdesk_ticket_id=ticket_id,
        subject=subject,
        description_text=description_text,
        status=status,
        priority=_coerce_int(payload.get("priority")),
        source_channel=_coerce_int(payload.get("source")),
        group_id=_coerce_int(payload.get("group_id")),
        group_name=_coerce_str(custom_fields.get("cf_group_name")),
        requester_id=_coerce_int(payload.get("requester_id")),
        assigned_agent_id=_coerce_int(payload.get("responder_id")),
        assigned_agent_name=_coerce_str(custom_fields.get("cf_agent_name")),
        request_id=request_id,
        voc_category_pre=_coerce_str(custom_fields.get("cf_category")),
        voc_subcategory_pre=_coerce_str(custom_fields.get("cf_subtype")),
        fd_created_at=fd_created,
        fd_updated_at=fd_updated,
        fd_resolved_at=_coerce_ts(stats.get("resolved_at")),
        fd_closed_at=_coerce_ts(stats.get("closed_at")),
        fd_due_by=_coerce_ts(payload.get("due_by") or stats.get("due_by")),
        is_escalated=_coerce_bool(payload.get("is_escalated")),
        request_id_source=request_id_source,
        tags=_coerce_tags(payload.get("tags")),
        payload_summary=_trim_payload_for_summary(payload),
    )


def _parse_freshdesk_ticket(payload: dict) -> dict[str, Any]:
    """Public-contract wrapper around parse_payload returning a plain dict.

    Locked: clarifier 2026-05-15 by Mohan. Exposed for tests + downstream
    consumers (e.g. M16 _map_freshdesk_row when it lands) that prefer dict
    over the internal `_ParsedTicket` dataclass.

    Same semantics as parse_payload:
      - Raises ValueError on missing required fields (id, subject, status,
        created_at).
      - request_id absence sentinels (None / "" / whitespace / NA / N/A /
        None / null / - / TBD) → key present with value None.
      - Case is VALID even with request_id=None — downstream workbench
        Link-Request-ID CTA (M16 Phase 1b POST /v1/voc/case/{id}/link-request-id)
        fills it post-hoc.
    """
    parsed = parse_payload(payload)
    return {
        "freshdesk_ticket_id": parsed.freshdesk_ticket_id,
        "subject": parsed.subject,
        "description_text": parsed.description_text,
        "status": parsed.status,
        "priority": parsed.priority,
        "source_channel": parsed.source_channel,
        "group_id": parsed.group_id,
        "group_name": parsed.group_name,
        "requester_id": parsed.requester_id,
        "assigned_agent_id": parsed.assigned_agent_id,
        "assigned_agent_name": parsed.assigned_agent_name,
        "request_id": parsed.request_id,
        "voc_category_pre": parsed.voc_category_pre,
        "voc_subcategory_pre": parsed.voc_subcategory_pre,
        "fd_created_at": parsed.fd_created_at,
        "fd_updated_at": parsed.fd_updated_at,
        "fd_resolved_at": parsed.fd_resolved_at,
        "fd_closed_at": parsed.fd_closed_at,
        "fd_due_by": parsed.fd_due_by,
        "is_escalated": parsed.is_escalated,
        "tags": parsed.tags,
        "payload_summary": parsed.payload_summary,
    }


# ---------------------------------------------------------------------------
# VOC-group filter
# ---------------------------------------------------------------------------


def _voc_group_whitelist() -> tuple[str, ...]:
    """Parse FRESHDESK_VOC_GROUP_NAMES env into a tuple. Empty → open-policy."""
    raw = (os.environ.get("FRESHDESK_VOC_GROUP_NAMES", "") or "").strip()
    if not raw:
        return ()
    return tuple(g.strip() for g in raw.split(",") if g.strip())


def is_voc_group(group_name: Optional[str], whitelist: tuple[str, ...]) -> bool:
    """Open-policy when whitelist empty (TRUE always); else exact match."""
    if not whitelist:
        return True
    if group_name is None:
        return False
    return group_name in whitelist


# ---------------------------------------------------------------------------
# SQL — UPSERT, ticket_event, sync_state
# ---------------------------------------------------------------------------


_TICKET_UPSERT_SQL = """
INSERT INTO freshdesk_voc.ticket (
    freshdesk_ticket_id, subject, description_text,
    status, priority, source_channel,
    group_id, group_name, is_voc_group,
    requester_id, assigned_agent_id, assigned_agent_name,
    request_id, voc_category_pre, voc_subcategory_pre,
    fd_created_at, fd_updated_at, fd_resolved_at, fd_closed_at, fd_due_by,
    is_escalated, tags,
    last_webhook_event_id, last_webhook_received_at, payload_summary
)
VALUES (
    %(freshdesk_ticket_id)s, %(subject)s, %(description_text)s,
    %(status)s, %(priority)s, %(source_channel)s,
    %(group_id)s, %(group_name)s, %(is_voc_group)s,
    %(requester_id)s, %(assigned_agent_id)s, %(assigned_agent_name)s,
    %(request_id)s, %(voc_category_pre)s, %(voc_subcategory_pre)s,
    %(fd_created_at)s, %(fd_updated_at)s, %(fd_resolved_at)s, %(fd_closed_at)s, %(fd_due_by)s,
    %(is_escalated)s, %(tags)s,
    %(last_webhook_event_id)s, %(last_webhook_received_at)s, %(payload_summary)s
)
ON CONFLICT (freshdesk_ticket_id) DO UPDATE SET
    subject = EXCLUDED.subject,
    description_text = EXCLUDED.description_text,
    status = EXCLUDED.status,
    priority = EXCLUDED.priority,
    source_channel = EXCLUDED.source_channel,
    group_id = EXCLUDED.group_id,
    group_name = EXCLUDED.group_name,
    is_voc_group = EXCLUDED.is_voc_group,
    requester_id = EXCLUDED.requester_id,
    assigned_agent_id = EXCLUDED.assigned_agent_id,
    assigned_agent_name = EXCLUDED.assigned_agent_name,
    request_id = EXCLUDED.request_id,
    voc_category_pre = EXCLUDED.voc_category_pre,
    voc_subcategory_pre = EXCLUDED.voc_subcategory_pre,
    fd_updated_at = EXCLUDED.fd_updated_at,
    fd_resolved_at = EXCLUDED.fd_resolved_at,
    fd_closed_at = EXCLUDED.fd_closed_at,
    fd_due_by = EXCLUDED.fd_due_by,
    is_escalated = EXCLUDED.is_escalated,
    tags = EXCLUDED.tags,
    last_webhook_event_id = EXCLUDED.last_webhook_event_id,
    last_webhook_received_at = EXCLUDED.last_webhook_received_at,
    payload_summary = EXCLUDED.payload_summary,
    refreshed_at = NOW(),
    version = freshdesk_voc.ticket.version + 1
RETURNING freshdesk_ticket_id, (xmax = 0) AS inserted,
          status AS new_status, group_id AS new_group_id,
          assigned_agent_id AS new_agent_id
"""


_TICKET_EVENT_INSERT_SQL = """
INSERT INTO freshdesk_voc.ticket_event (
    freshdesk_ticket_id, webhook_event_id, received_at, event_type,
    from_status, to_status, from_group_id, to_group_id,
    from_agent_id, to_agent_id, delta_summary
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (webhook_event_id) DO NOTHING
"""


_FETCH_PENDING_SQL = """
SELECT event_id, payload, received_at, event_type, processing_status
  FROM webhook.event
 WHERE source = 'freshdesk'
   AND processing_status = 'pending'
   AND event_type IN ('ticket_created', 'ticket_updated')
 ORDER BY received_at ASC, event_id ASC
 LIMIT %s
"""


_FETCH_ALL_SQL = """
SELECT event_id, payload, received_at, event_type, processing_status
  FROM webhook.event
 WHERE source = 'freshdesk'
   AND event_type IN ('ticket_created', 'ticket_updated')
 ORDER BY received_at ASC, event_id ASC
 LIMIT %s
"""


_MARK_PROCESSED_SQL = """
UPDATE webhook.event
   SET processing_status = 'processed',
       processed_at = NOW()
 WHERE event_id = %s
"""


_FETCH_CURRENT_TICKET_SQL = """
SELECT status, group_id, assigned_agent_id
  FROM freshdesk_voc.ticket
 WHERE freshdesk_ticket_id = %s
 FOR UPDATE
"""


_SYNC_STATE_UPSERT_SQL = """
UPDATE freshdesk_voc.sync_state
   SET last_event_id_processed = COALESCE(GREATEST(%s, last_event_id_processed), last_event_id_processed),
       last_run_at = NOW(),
       last_run_rows_seen = %s,
       last_run_rows_inserted = %s,
       last_run_rows_updated = %s,
       last_run_status = %s,
       last_error = %s
 WHERE source = 'freshdesk_voc_ingestor'
"""


# Post-pass enrichment queries — best-effort.
_ENRICH_CUSTOMER_SQL = """
SELECT customer_id
  FROM customer_360.customer_safe
 WHERE mobile_hash = %s
 LIMIT 1
"""


_ENRICH_REQUEST_JOURNEY_SQL = """
SELECT specialist_id, city, channel
  FROM request_journey.journey
 WHERE request_id = %s
 LIMIT 1
"""


_UPDATE_ENRICHMENT_SQL = """
UPDATE freshdesk_voc.ticket
   SET customer_id = COALESCE(%s, customer_id),
       specialist_id   = COALESCE(%s, specialist_id),
       city        = COALESCE(%s, city),
       channel     = COALESCE(%s, channel),
       refreshed_at = NOW()
 WHERE freshdesk_ticket_id = %s
"""


# ---------------------------------------------------------------------------
# Per-row processing
# ---------------------------------------------------------------------------


@dataclass
class _RunResult:
    """Per-pass counters."""

    rows_seen: int = 0
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_skipped: int = 0
    enrichment_denied_surfaces: set[str] = field(default_factory=set)
    max_event_id: Optional[int] = None
    errors: list[str] = field(default_factory=list)


def _compute_delta_summary(
    from_status: Optional[int],
    to_status: int,
    from_group: Optional[int],
    to_group: Optional[int],
    from_agent: Optional[int],
    to_agent: Optional[int],
) -> str:
    """Human-readable one-line delta. Empty if nothing changed (first INSERT)."""
    parts: list[str] = []
    if from_status is not None and from_status != to_status:
        parts.append(f"status: {from_status}->{to_status}")
    if from_group != to_group and (from_group is not None or to_group is not None):
        parts.append(f"group: {from_group}->{to_group}")
    if from_agent != to_agent and (from_agent is not None or to_agent is not None):
        parts.append(f"agent: {from_agent}->{to_agent}")
    return "; ".join(parts) if parts else ""


def _enrich_customer_safe(
    conn,
    parsed: _ParsedTicket,
    log: logging.Logger,
    denied_surfaces: set[str],
) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Best-effort post-pass enrichment.

    Returns (customer_id, city, channel). Permission-denied → all None and
    surface flagged in `denied_surfaces` (skip future attempts in same run).
    request_id JOIN populates city + channel; customer JOIN populates customer_id.
    """
    customer_id: Optional[int] = None
    city: Optional[str] = None
    channel: Optional[str] = None

    if parsed.request_id and "request_journey" not in denied_surfaces:
        try:
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT enrich_rj")
                cur.execute(_ENRICH_REQUEST_JOURNEY_SQL, (parsed.request_id,))
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT enrich_rj")
            if row:
                _specialist_id, city, channel = row[0], row[1], row[2]
                # specialist_id is returned but applied separately below to
                # keep this helper's responsibility scoped.
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT enrich_rj")
                    cur_rb.execute("RELEASE SAVEPOINT enrich_rj")
            except Exception:  # pragma: no cover
                pass
            if "permission denied" in msg:
                denied_surfaces.add("request_journey")
                _metric_inc(_M_ENRICH_DENIED, "request_journey")
                log.info(
                    "enrich_denied",
                    extra={"surface": "request_journey", "reason": str(exc)[:160]},
                )
            else:
                log.warning(
                    "enrich_failed",
                    extra={"surface": "request_journey", "reason": str(exc)[:200]},
                )

    # Customer 360 lookup — phone hash. We hash mobile_hash with the same
    # canonical mechanism (sha256 of E.164 normalised phone). Phone is not
    # part of FD payload by default; ingestor leaves customer_id NULL when
    # requester_phone is missing.
    # Phase 1: requester_phone is parsed from payload (none of the 6 historical
    # rows had it populated); leave None until that surface lands.

    return customer_id, city, channel


def _enrich_specialist_via_request(
    conn,
    parsed: _ParsedTicket,
    log: logging.Logger,
    denied_surfaces: set[str],
) -> Optional[int]:
    """Fetch specialist_id from request_journey.journey via request_id.

    Best-effort. Returns None on miss / permission-denied / no request_id.
    """
    if not parsed.request_id or "request_journey" in denied_surfaces:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT enrich_em")
            cur.execute(_ENRICH_REQUEST_JOURNEY_SQL, (parsed.request_id,))
            row = cur.fetchone()
            cur.execute("RELEASE SAVEPOINT enrich_em")
        if row and row[0] is not None:
            return int(row[0])
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).lower()
        try:
            with conn.cursor() as cur_rb:
                cur_rb.execute("ROLLBACK TO SAVEPOINT enrich_em")
                cur_rb.execute("RELEASE SAVEPOINT enrich_em")
        except Exception:  # pragma: no cover
            pass
        if "permission denied" in msg:
            denied_surfaces.add("request_journey")
            _metric_inc(_M_ENRICH_DENIED, "request_journey")
    return None


def _process_one_event(
    conn,
    event_row: tuple,
    voc_whitelist: tuple[str, ...],
    denied_surfaces: set[str],
    mark_webhook_processed: bool,
    log: logging.Logger,
) -> tuple[str, Optional[int]]:
    """Process a single webhook.event row inside a per-row SAVEPOINT.

    Returns ("inserted" | "updated" | "skipped" | "error", freshdesk_ticket_id_or_none).
    """
    event_id, payload_raw, received_at, event_type, _ps = event_row

    # psycopg returns JSONB as dict already; raw text path defensive.
    if isinstance(payload_raw, (dict, list)):
        payload = payload_raw
    else:
        try:
            payload = json.loads(payload_raw) if payload_raw else {}
        except Exception:  # pragma: no cover
            payload = {}

    if not isinstance(payload, dict):
        log.warning("payload_not_dict", extra={"event_id": event_id})
        return "skipped", None

    with conn.cursor() as cur:
        cur.execute("SAVEPOINT row_sp")

    try:
        parsed = parse_payload(payload)
    except ValueError as exc:
        with conn.cursor() as cur:
            cur.execute("ROLLBACK TO SAVEPOINT row_sp")
            cur.execute("RELEASE SAVEPOINT row_sp")
        log.warning(
            "parse_failed",
            extra={"event_id": event_id, "reason": str(exc)[:200]},
        )
        return "skipped", None

    if parsed.request_id_source == "parsed_text":
        log.info(
            "request_id_parsed",
            extra={
                "ticket": parsed.freshdesk_ticket_id,
                "request_id": parsed.request_id,
            },
        )

    voc_flag = is_voc_group(parsed.group_name, voc_whitelist)

    # Fetch current row state (for delta + agent/group from_*).
    from_status: Optional[int] = None
    from_group: Optional[int] = None
    from_agent: Optional[int] = None
    try:
        with conn.cursor() as cur:
            cur.execute(_FETCH_CURRENT_TICKET_SQL, (parsed.freshdesk_ticket_id,))
            current = cur.fetchone()
        if current is not None:
            from_status = current[0]
            from_group = current[1]
            from_agent = current[2]
    except Exception as exc:  # noqa: BLE001
        # If the SELECT FOR UPDATE fails (rare; e.g. row-lock contention),
        # treat as fresh INSERT — no delta computed.
        log.info(
            "fetch_current_failed",
            extra={"event_id": event_id, "reason": str(exc)[:160]},
        )

    upsert_params = {
        "freshdesk_ticket_id": parsed.freshdesk_ticket_id,
        "subject": parsed.subject,
        "description_text": parsed.description_text,
        "status": parsed.status,
        "priority": parsed.priority,
        "source_channel": parsed.source_channel,
        "group_id": parsed.group_id,
        "group_name": parsed.group_name,
        "is_voc_group": voc_flag,
        "requester_id": parsed.requester_id,
        "assigned_agent_id": parsed.assigned_agent_id,
        "assigned_agent_name": parsed.assigned_agent_name,
        "request_id": parsed.request_id,
        "voc_category_pre": parsed.voc_category_pre,
        "voc_subcategory_pre": parsed.voc_subcategory_pre,
        "fd_created_at": parsed.fd_created_at,
        "fd_updated_at": parsed.fd_updated_at,
        "fd_resolved_at": parsed.fd_resolved_at,
        "fd_closed_at": parsed.fd_closed_at,
        "fd_due_by": parsed.fd_due_by,
        "is_escalated": parsed.is_escalated,
        "tags": parsed.tags,
        "last_webhook_event_id": event_id,
        "last_webhook_received_at": received_at,
        "payload_summary": json.dumps(parsed.payload_summary) if parsed.payload_summary else None,
    }

    try:
        with conn.cursor() as cur:
            cur.execute(_TICKET_UPSERT_SQL, upsert_params)
            row = cur.fetchone()
            if row is None:
                # Shouldn't happen with ON CONFLICT DO UPDATE — defensive.
                cur.execute("RELEASE SAVEPOINT row_sp")
                return "skipped", None
            ticket_id = int(row[0])
            inserted = bool(row[1])

            delta_summary = _compute_delta_summary(
                from_status=from_status,
                to_status=parsed.status,
                from_group=from_group,
                to_group=parsed.group_id,
                from_agent=from_agent,
                to_agent=parsed.assigned_agent_id,
            )

            cur.execute(
                _TICKET_EVENT_INSERT_SQL,
                (
                    ticket_id,
                    event_id,
                    received_at,
                    event_type,
                    from_status,
                    parsed.status,
                    from_group,
                    parsed.group_id,
                    from_agent,
                    parsed.assigned_agent_id,
                    delta_summary,
                ),
            )

            # Post-pass enrichment (best-effort).
            specialist_id = _enrich_specialist_via_request(
                conn,
                parsed,
                log,
                denied_surfaces,
            )
            customer_id, city, channel = _enrich_customer_safe(
                conn,
                parsed,
                log,
                denied_surfaces,
            )
            if specialist_id is not None or customer_id is not None or city is not None or channel is not None:
                cur.execute(
                    _UPDATE_ENRICHMENT_SQL,
                    (customer_id, specialist_id, city, channel, ticket_id),
                )

            if mark_webhook_processed:
                cur.execute(_MARK_PROCESSED_SQL, (event_id,))

            cur.execute("RELEASE SAVEPOINT row_sp")

        return "inserted" if inserted else "updated", ticket_id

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
        log.warning(
            "upsert_failed",
            extra={
                "event_id": event_id,
                "ticket_id": parsed.freshdesk_ticket_id,
                "reason": str(exc)[:200],
            },
        )
        return "error", parsed.freshdesk_ticket_id


# ---------------------------------------------------------------------------
# Run loops
# ---------------------------------------------------------------------------


def _run_pass(
    conn,
    fetch_sql: str,
    limit: int,
    mark_webhook_processed: bool,
    log: logging.Logger,
) -> _RunResult:
    """Pull a batch of webhook events and process each in a SAVEPOINT.

    Used by both process-pending (mark_webhook_processed=True, fetch_sql=
    _FETCH_PENDING_SQL) and backfill (mark_webhook_processed=False,
    fetch_sql=_FETCH_ALL_SQL).
    """
    result = _RunResult()
    voc_whitelist = _voc_group_whitelist()

    try:
        with conn.cursor() as cur:
            cur.execute(fetch_sql, (limit,))
            rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        result.errors.append(f"fetch failed: {str(exc)[:200]}")
        log.error("fetch_failed", extra={"reason": str(exc)[:200]})
        return result

    result.rows_seen = len(rows)
    log.info(
        "fetch_ok",
        extra={
            "rows": result.rows_seen,
            "voc_whitelist": list(voc_whitelist) or "OPEN_POLICY",
        },
    )

    if not rows:
        return result

    for raw in rows:
        event_id = raw[0]
        if result.max_event_id is None or event_id > result.max_event_id:
            result.max_event_id = int(event_id)

        outcome, _tid = _process_one_event(
            conn,
            raw,
            voc_whitelist=voc_whitelist,
            denied_surfaces=result.enrichment_denied_surfaces,
            mark_webhook_processed=mark_webhook_processed,
            log=log,
        )

        if outcome == "inserted":
            result.rows_inserted += 1
        elif outcome == "updated":
            result.rows_updated += 1
        elif outcome == "skipped":
            result.rows_skipped += 1
        else:  # error
            result.rows_skipped += 1

        # Commit per-row (each event already wrapped in SAVEPOINT). Keeps
        # the failure blast-radius minimal — one bad row, one rolled-back
        # SAVEPOINT, prior writes already in WAL.
        try:
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            result.errors.append(f"commit after event {event_id} failed: {str(exc)[:160]}")
            log.error(
                "commit_failed",
                extra={"event_id": event_id, "reason": str(exc)[:200]},
            )
            break

    return result


def _update_sync_state(
    conn,
    *,
    max_event_id: Optional[int],
    rows_seen: int,
    rows_inserted: int,
    rows_updated: int,
    status: str,
    last_error: Optional[str],
    log: logging.Logger,
) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute(
                _SYNC_STATE_UPSERT_SQL,
                (
                    max_event_id,
                    rows_seen,
                    rows_inserted,
                    rows_updated,
                    status,
                    last_error,
                ),
            )
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        log.warning("sync_state_update_failed", extra={"reason": str(exc)[:200]})


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="freshdesk-voc-ingestor",
    help=(
        "M6 freshdesk_voc_ingestor — webhook.event → freshdesk_voc.ticket "
        "spine. Subcommands: process-pending | backfill."
    ),
    add_completion=False,
)


def _run_command(
    mode_label: str,
    fetch_sql: str,
    limit: int,
    mark_webhook_processed: bool,
) -> None:
    """Shared body for both subcommands. Holds advisory lock, runs the pass,
    updates sync_state, emits summary, exits."""
    log = setup_worker_logging("freshdesk-voc-ingestor")
    start = time.monotonic()

    # Re-use M16 summary model (no project drift — M6 surfaces as a freshdesk
    # source in the same dashboard).
    summary = VocComplaintsAggregatorSummary(mode="refresh", dry_run=False)
    # Re-purpose per_source to surface M6 ingest counters under
    # 'freshdesk_voc_ingestor' label so callers can grep summaries.
    summary.per_source = {}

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
            log.info(
                "run_start",
                extra={"mode": mode_label, "limit": limit},
            )
            result = _run_pass(
                conn,
                fetch_sql=fetch_sql,
                limit=limit,
                mark_webhook_processed=mark_webhook_processed,
                log=log,
            )

            summary.rows_seen = result.rows_seen
            summary.rows_inserted = result.rows_inserted
            summary.rows_updated = result.rows_updated
            summary.rows_skipped = result.rows_skipped
            summary.per_source["freshdesk_voc_ingestor"] = {
                "mode": mode_label,
                "rows_seen": result.rows_seen,
                "rows_inserted": result.rows_inserted,
                "rows_updated": result.rows_updated,
                "rows_skipped": result.rows_skipped,
                "max_event_id": result.max_event_id,
                "enrichment_denied": sorted(result.enrichment_denied_surfaces),
                "voc_group_filter": "OPEN_POLICY" if not _voc_group_whitelist() else "WHITELIST",
                "errors": result.errors[:5],
            }

            if result.errors:
                summary.errors.extend(result.errors)

            _metric_inc(_M_ROWS_INSERTED, mode_label, result.rows_inserted)
            _metric_inc(_M_ROWS_UPDATED, mode_label, result.rows_updated)
            _metric_inc(_M_ROWS_SKIPPED, mode_label, result.rows_skipped)
            if result.errors:
                _metric_inc(_M_ERRORS, mode_label, len(result.errors))

            status = (
                "error"
                if (result.errors and result.rows_inserted + result.rows_updated == 0)
                else ("partial" if result.errors else "ok")
            )
            summary.status = status

            _update_sync_state(
                conn,
                max_event_id=result.max_event_id,
                rows_seen=result.rows_seen,
                rows_inserted=result.rows_inserted,
                rows_updated=result.rows_updated,
                status=status,
                last_error=result.errors[0] if result.errors else None,
                log=log,
            )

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
        "run_done",
        extra={
            "mode": mode_label,
            "status": summary.status,
            "rows_seen": summary.rows_seen,
            "rows_inserted": summary.rows_inserted,
            "rows_updated": summary.rows_updated,
            "rows_skipped": summary.rows_skipped,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


@app.command("process-pending")
def cli_process_pending(
    limit: int = typer.Option(
        _DEFAULT_PROCESS_LIMIT,
        "--limit",
        help="Max pending webhook events to process this pass.",
        min=1,
        max=10_000,
    ),
) -> None:
    """15-min cron path — drain pending freshdesk webhook events."""
    _run_command(
        mode_label="process-pending",
        fetch_sql=_FETCH_PENDING_SQL,
        limit=limit,
        mark_webhook_processed=True,
    )


@app.command("backfill")
def cli_backfill(
    limit: int = typer.Option(
        _DEFAULT_BACKFILL_LIMIT,
        "--limit",
        help="Max FD webhook events to backfill (regardless of processing_status).",
        min=1,
        max=100_000,
    ),
) -> None:
    """One-shot replay — pull all FD webhook events (incl. already-processed)
    and UPSERT into freshdesk_voc.ticket. Does NOT modify webhook.event state.
    """
    _run_command(
        mode_label="backfill",
        fetch_sql=_FETCH_ALL_SQL,
        limit=limit,
        mark_webhook_processed=False,
    )


if __name__ == "__main__":  # pragma: no cover
    app()
