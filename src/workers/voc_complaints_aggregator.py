"""M16 voc_complaints_aggregator — central spine UPSERT (Phase 1a + 1c).

Typer CLI with five subcommands:

  backfill-legacy : One-shot historical lift from `voc.complaint`
                    (~12,661 rows) into `voc_complaints.case` with
                    `source='legacy_sheet'`. Idempotent: skips rows whose
                    complaint_id is already present as a case.
                    Per-row INSERT into `voc_complaints.case_action` records
                    the ingestion event for audit.

  refresh         : 15-min systemd cron path. Scans 5 live sources —
                    nps_flagged · social · adhoc · TelephonyProvider · freshdesk_webhook
                    (M6 wired 2026-05-15) — fetches rows newer than
                    `sync_state.last_received_at - 24h`, and UPSERTs into
                    `voc_complaints.case` with sticky-edit semantics
                    (spec §4.3): worker-supplied values overwrite only when
                    `last_human_edit_at IS NULL`. Per-source sync_state
                    watermark + per-batch case_action rows.

  reflect-external : 15-min systemd path (Phase 1c). Mirrors 12 cross-module
                    external events (penalty / hr_action / training /
                    freshdesk_recent / email_dispatch / Snowflake OMS /
                    inline escalation) into `voc_complaints.case_action` as
                    idempotent reflector rows. Permission-denied surfaces
                    skip cleanly + Prometheus counter; no abort. See
                    `src/workers/_voc_complaints_reflector.py`.

  flush-sheet-queue : 15-min systemd path, GATED by env
                    `VOC_CT_SHEET_WRITER_DRY_RUN=1` (default). Pulls up to 30
                    `sheet_write_queue` rows and (when gate is OFF) appends
                    the 28-col Customer VOC payload via the gws CLI. While
                    the gate is ON: subprocess.run is NEVER called; queue
                    rows stay pending forever (intentional — Mohan 2026-05-15
                    "build it but not write in the sheet till we are done
                    with qa and the process replaces manual entry"). See
                    `src/workers/_voc_complaints_sheet_writer.py`.

  backfill-sheet-gap : One-shot fill of voc.complaint for the 2026-04-01 →
                    2026-05-13 gap. Reads Customer VOC sheet via
                    `sheets_sa_client` (SA-auth, container-native), UPSERTs
                    on UNIQUE(sheet_source, sheet_row_num). Subsequent
                    backfill-legacy passes then lift these into
                    `voc_complaints.case` as `source='legacy_sheet'`. Probes
                    voc_aggregator INSERT-grant on voc.complaint; bails clean
                    with Mig 080 candidate if denied. See
                    `src/workers/_voc_complaints_sheet_gap.py`.

Locked design (Mohan 2026-05-14, spec docs/plans/m16-voc-complaints-stage1.md):
  - Probe-verified source mappings (docs/audits/2026-05-14-m16-source-probe.md).
  - DO NOT strip city prefix from request_id (TEXT, preserve as-is).
  - DO NOT touch pipeline_status in worker UPSERT (sole mutation = orchestrator PATCH).
  - DO NOT clobber human-edited fields (last_human_edit_at gate on CASE).
  - case_action UPDATE / DELETE forbidden (REVOKE-enforced; INSERT-only via
    idempotent UNIQUE on (voc_case_id, action_type, external_event_id)).
  - `freshdesk_webhook` source wired 2026-05-15 via M6 (mig 083): reads
    freshdesk_voc.ticket rows where is_voc_group=TRUE.
  - Sticky-edit invariant enforced via CASE-guarded UPSERT (spec §4.3).
  - **customer_id resolved AT INSERT time** via request_journey.journey JOIN
    when the source row doesn't carry it (nps_flagged, legacy_sheet). Falls
    back to NULL on JOIN miss / no request_id / permission denied; metric
    counter `voc_complaints_aggregator_new_case_null_customer_id_total`
    tracks reasons. Late-arriving journey rows auto-heal on the next 24h
    refresh window (UPSERT WHERE clause includes customer_id IS DISTINCT
    FROM EXCLUDED). Added 2026-05-16; mig 100 grant.

Connection: psycopg[binary] sync (project default), advisory lock 816.
Write-guard: dry-run via `--dry-run` flag (no env gate — caller controls).

Exit codes (src.workers._cli.ExitCode):
  0 = ok           | 1 = upstream-error (source query / UPSERT failure)
  2 = data-error   | 3 = config-error (DB unreachable / role unset)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import VocComplaintsAggregatorSummary

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Constants — locked in spec §4 and §5
# ---------------------------------------------------------------------------

# Advisory-lock key: stable hash across runs; 816 keeps it distinct from M14
# (social: per-profile string-hashed) and other workers. 816 ≈ "M16" mnemonic.
_ADVISORY_LOCK_KEY = 816

# Batch commit size — matches social_media_sync.py and training_sheet_sync.py
_BATCH_COMMIT_SIZE = 500

# Refresh look-back window (overlap to capture late writers).
# Refresh queries `WHERE source_time > last_received_at - INTERVAL '24h'`.
_REFRESH_LOOKBACK_HOURS = 24

# Sources covered in Phase 1a + M6 (freshdesk_webhook wired 2026-05-15).
# legacy_sheet is one-shot backfill — handled by `backfill-legacy` subcommand,
# not by `refresh`.
_LIVE_SOURCES = ("nps_flagged", "social", "adhoc", "TelephonyProvider", "freshdesk_webhook")
_ALL_SOURCES = _LIVE_SOURCES + ("legacy_sheet",)

# Backfill actor identity (spec §5.1).
_LEGACY_BACKFILL_ACTOR = "reflector:legacy_backfill_2026-05-14"

# Refresh actor identity for live-source `ingested` audit row.
_LIVE_INGEST_ACTOR = "voc_aggregator"


# ---------------------------------------------------------------------------
# Prometheus counters (best-effort — soft-fail if package missing)
# ---------------------------------------------------------------------------


if Counter is not None:  # pragma: no cover
    _M_ROWS_INSERTED = Counter(
        "voc_complaints_aggregator_rows_inserted_total",
        "voc_complaints.case INSERTs by source",
        ["source"],
    )
    _M_ROWS_UPDATED = Counter(
        "voc_complaints_aggregator_rows_updated_total",
        "voc_complaints.case UPDATEs by source",
        ["source"],
    )
    _M_ROWS_SKIPPED = Counter(
        "voc_complaints_aggregator_rows_skipped_total",
        "voc_complaints.case rows skipped by source",
        ["source"],
    )
    _M_ERRORS = Counter(
        "voc_complaints_aggregator_errors_total",
        "voc_complaints aggregator errors by source",
        ["source"],
    )
    # Counter fires when the INSERT-time resolver lands a new case with NULL
    # customer_id DESPITE the request_id JOIN succeeding (i.e. the JOIN missed
    # because the row is genuinely orphan in request_journey.journey) — OR
    # the JOIN was skipped (request_id was NULL on the source). Distinguishes
    # 'systematic JOIN bug' (counter explodes) from 'upstream NULL' (counter
    # tracks ambient lag with M10 customer_360_sync).
    # Label `reason`: 'no_request_id' | 'journey_miss' | 'permission_denied'.
    _M_NEW_CASE_NULL_CUSTOMER = Counter(
        "voc_complaints_aggregator_new_case_null_customer_id_total",
        "New cases inserted with customer_id=NULL (by source + miss-reason)",
        ["source", "reason"],
    )
    # Counter fires when the resolver successfully populated customer_id via
    # request_journey.journey at INSERT time. Pairs with the NULL counter for
    # ratio diagnostics: resolved / (resolved + journey_miss) = JOIN hit-rate.
    _M_NEW_CASE_RESOLVED_CUSTOMER = Counter(
        "voc_complaints_aggregator_new_case_resolved_customer_id_total",
        "New cases where customer_id was resolved at INSERT via journey JOIN",
        ["source"],
    )
else:  # pragma: no cover
    _M_ROWS_INSERTED = _M_ROWS_UPDATED = _M_ROWS_SKIPPED = _M_ERRORS = None
    _M_NEW_CASE_NULL_CUSTOMER = _M_NEW_CASE_RESOLVED_CUSTOMER = None


def _metric_inc(metric, source: str, n: int = 1) -> None:
    """Best-effort metric increment; never raises."""
    if metric is None or n == 0:
        return
    try:
        metric.labels(source=source).inc(n)
    except Exception:  # pragma: no cover
        pass


def _metric_inc_kwargs(metric, n: int = 1, **labels) -> None:
    """Best-effort multi-label metric increment; never raises.

    Used by the new resolver counters that carry multiple labels
    (source + reason).
    """
    if metric is None or n == 0:
        return
    try:
        if labels:
            metric.labels(**labels).inc(n)
        else:
            metric.inc(n)
    except Exception:  # pragma: no cover
        pass


# ---------------------------------------------------------------------------
# DB connection — voc_aggregator writer role (sole writer on voc_complaints.*)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_aggregator via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_aggregator", autocommit=False)


def _try_advisory_lock(conn, key: int = _ADVISORY_LOCK_KEY) -> bool:
    """pg_try_advisory_lock(key) — non-blocking, session-scoped.

    Phase 1a defaults to 816 (refresh + backfill-legacy share). Phase 1c
    subcommands use distinct keys to allow concurrency:
      - reflect-external   : 817
      - flush-sheet-queue  : 818
      - backfill-sheet-gap : 819

    Returns True on grab; False if another worker holds the same key.
    """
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
# INSERT-time customer_id resolver — request_journey.journey JOIN
# ---------------------------------------------------------------------------
#
# Why this exists
# ---------------
# Two of the 6 aggregator sources (nps_flagged, legacy_sheet) do NOT carry
# customer_id at the source row. Pre-fix: new cases from these sources landed
# with customer_id=NULL and there was no post-pass to UPDATE them. Downstream
# consumers that fan out to customer_360 had no key to resolve until a manual
# /link-customer mutation fired.
#
# Post-fix: resolve customer_id at INSERT via request_journey.journey — the
# canonical TEXT→customer_id resolver (mig 057 line 348-349; column renamed
# from patient_id; M10 customer_360_sync populates).
#
# Why NOT customer_360.order_patient
# ----------------------------------
# order_patient.request_id is BIGINT PK (no city prefix). JOINing the spine's
# TEXT 'BLR1001106' to BIGINT requires regexp_replace + the 37-collision tenet
# (feedback_request_id_city_prefix_is_segment_key). Dual-key safety (request_id
# + city) is not viable today: order_patient.city_code is 0.004% populated
# (mig 076 line 21 probe note). request_journey.journey is the safer +
# already-canonical text-to-text resolver — same column type + prefix
# preserved. No collision risk. Used identically by call_summary_worker.
#
# Grant required: voc_aggregator → SELECT (request_id, customer_id) on
# request_journey.journey. See db/migrations/100_voc_aggregator_request_journey_grant.sql.
#
# When called
# -----------
# 1. After mapping a raw source row → _CaseRow (or _LegacyRow.params), but
#    BEFORE the UPSERT. If mapped.customer_id is already non-NULL (source
#    carried it: social/adhoc/TelephonyProvider/freshdesk_webhook), the resolver is a
#    no-op (still useful — fallback if upstream NULL). If NULL and request_id
#    is set, the resolver tries the JOIN. If JOIN succeeds, mapped.customer_id
#    is populated. If JOIN misses (request not in journey yet), customer_id
#    stays NULL — the reflector pattern.
# 2. The 24h refresh window + UPSERT-on-delta means cases inserted while
#    journey.customer_id is NULL will auto-heal on the next aggregator pass
#    once M10 catches up (see _LIVE_UPSERT_SQL WHERE clause:
#    voc_complaints.case.customer_id IS DISTINCT FROM EXCLUDED.customer_id).
#
# Failure modes
# -------------
# - request_journey.journey grant denied → caught, logged, returns None.
#   Counter fires with reason='permission_denied'. Aggregator does NOT abort
#   (per probe-real-data tenet — surface grant failures as visible metric,
#   not as crash).
# - request_id is NULL → counter fires with reason='no_request_id'. Resolver
#   returns None immediately (no query).
# - JOIN misses (request not yet in journey) → counter fires with
#   reason='journey_miss'. Resolver returns None; case lands with NULL
#   customer_id. Reflector / next refresh will pick up the late-arriving row.


# Cached state for grant-denial — when the connection is shared across many
# rows, we don't want to hammer the DB with a guaranteed-to-fail query. After
# the FIRST InsufficientPrivilege, the connection-level cache returns False
# for the rest of the run.
_RESOLVER_PERMISSION_CACHE: dict[int, bool] = {}


def _reset_resolver_permission_cache() -> None:
    """Test helper — clear cached grant state between cases."""
    _RESOLVER_PERMISSION_CACHE.clear()


def _resolver_grant_available(conn) -> bool:
    """Return True if voc_aggregator has SELECT on request_journey.journey
    (request_id, customer_id). Cached per-connection-id.

    Avoids re-running the failing query on every row when the grant is missing.
    """
    cid = id(conn)
    cached = _RESOLVER_PERMISSION_CACHE.get(cid)
    if cached is not None:
        return cached
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM request_journey.journey LIMIT 0")
        _RESOLVER_PERMISSION_CACHE[cid] = True
        return True
    except Exception:  # noqa: BLE001
        # Most often psycopg.errors.InsufficientPrivilege. Anything else
        # (table missing, schema gone) is equally a "no point trying" signal.
        try:
            conn.rollback()  # clear aborted tx
        except Exception:  # pragma: no cover
            pass
        _RESOLVER_PERMISSION_CACHE[cid] = False
        return False


def _resolve_customer_id_via_journey(
    conn,
    request_id: Optional[str],
    log: logging.Logger,
) -> tuple[Optional[int], str]:
    """JOIN spine TEXT request_id → request_journey.journey TEXT PK → customer_id.

    Returns (customer_id_or_None, reason).
        reason ∈ {'resolved', 'no_request_id', 'journey_miss', 'permission_denied'}

    Safe to call on every row — permission cached per-connection.
    """
    if not request_id:
        return None, "no_request_id"

    if not _resolver_grant_available(conn):
        return None, "permission_denied"

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT customer_id FROM request_journey.journey " "WHERE request_id = %s LIMIT 1",
                (request_id,),
            )
            row = cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        # Mid-stream failure (rare — grant cache should have caught it).
        # Roll back to clear any aborted transaction state.
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        log.warning(
            "resolver_query_failed",
            extra={"request_id": request_id, "reason": str(exc)[:160]},
        )
        return None, "permission_denied"

    if row is None or row[0] is None:
        return None, "journey_miss"
    try:
        return int(row[0]), "resolved"
    except Exception:  # pragma: no cover
        return None, "journey_miss"


def _apply_insert_time_resolver(
    conn,
    source: str,
    request_id: Optional[str],
    existing_customer_id: Optional[int],
    log: logging.Logger,
) -> Optional[int]:
    """If existing_customer_id is None, attempt JOIN to request_journey.journey.

    Returns the final customer_id (resolved value or None).

    Always increments Prometheus counters:
      - on a successful resolve: _M_NEW_CASE_RESOLVED_CUSTOMER{source}
      - on any miss (no_request_id / journey_miss / permission_denied):
        _M_NEW_CASE_NULL_CUSTOMER{source,reason}

    No-op (returns existing) when source already supplied customer_id.
    """
    if existing_customer_id is not None:
        return existing_customer_id

    resolved, reason = _resolve_customer_id_via_journey(conn, request_id, log)
    if resolved is not None and reason == "resolved":
        _metric_inc(_M_NEW_CASE_RESOLVED_CUSTOMER, source)
        return resolved

    # Track the miss so dashboards can spot bug-vs-lag.
    _metric_inc_kwargs(_M_NEW_CASE_NULL_CUSTOMER, source=source, reason=reason)
    return None


# ---------------------------------------------------------------------------
# SQL — UPSERTs into voc_complaints.case + case_action
# ---------------------------------------------------------------------------


# Sticky-edit UPSERT (spec §4.3 verbatim — preserves human-edited columns
# when last_human_edit_at IS NOT NULL).
#
# pipeline_status NEVER touched here — sole mutation path is orchestrator PATCH.
# Live-sources path. legacy_sheet uses DO NOTHING — see _LEGACY_UPSERT_SQL.
_LIVE_UPSERT_SQL = """
INSERT INTO voc_complaints.case (
    source, source_pk, request_id, customer_id, specialist_id, ticket_id,
    received_at, voc_category, voc_subcategory, voc_category_source,
    voc_category_confidence, sentiment, summary,
    fatal_flag, error_flag, flagged_reasons,
    city, channel, complaint_source_label
)
VALUES (
    %(source)s, %(source_pk)s, %(request_id)s, %(customer_id)s, %(specialist_id)s, %(ticket_id)s,
    %(received_at)s, %(voc_category)s, %(voc_subcategory)s, %(voc_category_source)s,
    %(voc_category_confidence)s, %(sentiment)s, %(summary)s,
    %(fatal_flag)s, %(error_flag)s, %(flagged_reasons)s,
    %(city)s, %(channel)s, %(complaint_source_label)s
)
ON CONFLICT (source, source_pk) DO UPDATE SET
    request_id = EXCLUDED.request_id,
    customer_id = EXCLUDED.customer_id,
    specialist_id = EXCLUDED.specialist_id,
    summary = CASE
        WHEN voc_complaints.case.last_human_edit_at IS NULL THEN EXCLUDED.summary
        ELSE voc_complaints.case.summary
    END,
    voc_category = CASE
        WHEN voc_complaints.case.last_human_edit_at IS NULL THEN EXCLUDED.voc_category
        ELSE voc_complaints.case.voc_category
    END,
    voc_subcategory = CASE
        WHEN voc_complaints.case.last_human_edit_at IS NULL THEN EXCLUDED.voc_subcategory
        ELSE voc_complaints.case.voc_subcategory
    END,
    sentiment = CASE
        WHEN voc_complaints.case.last_human_edit_at IS NULL THEN EXCLUDED.sentiment
        ELSE voc_complaints.case.sentiment
    END,
    flagged_reasons = EXCLUDED.flagged_reasons,
    refreshed_at = NOW(),
    version = voc_complaints.case.version + 1,
    last_action_at = NOW()
WHERE
    voc_complaints.case.request_id IS DISTINCT FROM EXCLUDED.request_id
    OR voc_complaints.case.customer_id IS DISTINCT FROM EXCLUDED.customer_id
    OR voc_complaints.case.specialist_id IS DISTINCT FROM EXCLUDED.specialist_id
    OR voc_complaints.case.flagged_reasons IS DISTINCT FROM EXCLUDED.flagged_reasons
    OR (voc_complaints.case.last_human_edit_at IS NULL
        AND (voc_complaints.case.summary IS DISTINCT FROM EXCLUDED.summary
             OR voc_complaints.case.voc_category IS DISTINCT FROM EXCLUDED.voc_category
             OR voc_complaints.case.voc_subcategory IS DISTINCT FROM EXCLUDED.voc_subcategory
             OR voc_complaints.case.sentiment IS DISTINCT FROM EXCLUDED.sentiment))
RETURNING voc_case_id, (xmax = 0) AS inserted
"""


# legacy_sheet INSERT — DO NOTHING on conflict (spec §5.1). Backfill is
# strictly additive; live-source UPSERT semantics don't apply to historical
# closed rows. Returns voc_case_id only on actual INSERT.
_LEGACY_UPSERT_SQL = """
INSERT INTO voc_complaints.case (
    source, source_pk, request_id, customer_id, specialist_id, ticket_id,
    received_at, voc_category, voc_subcategory, voc_category_source,
    sentiment, summary,
    fatal_flag, error_flag, corrective_action,
    flagged_reasons,
    pipeline_status, city, channel, complaint_source_label,
    legacy_complaint_id, resolved_at, closed_at
)
VALUES (
    %(source)s, %(source_pk)s, %(request_id)s, %(customer_id)s, %(specialist_id)s, %(ticket_id)s,
    %(received_at)s, %(voc_category)s, %(voc_subcategory)s, %(voc_category_source)s,
    %(sentiment)s, %(summary)s,
    %(fatal_flag)s, %(error_flag)s, %(corrective_action)s,
    %(flagged_reasons)s,
    %(pipeline_status)s, %(city)s, %(channel)s, %(complaint_source_label)s,
    %(legacy_complaint_id)s, %(resolved_at)s, %(closed_at)s
)
ON CONFLICT (source, source_pk) DO NOTHING
RETURNING voc_case_id
"""


# case_action audit-row INSERT. Idempotent via PARTIAL UNIQUE
# (voc_case_id, action_type, external_event_id) WHERE external_event_id IS NOT NULL.
# Postgres requires the inference WHERE clause to match the partial-index predicate
# exactly when external_event_id is non-NULL.
_CASE_ACTION_INSERT_SQL = """
INSERT INTO voc_complaints.case_action (
    voc_case_id, action_type, actor, actor_role,
    external_source, external_event_id
)
VALUES (%s, 'ingested', %s, 'reflector', %s, %s)
ON CONFLICT (voc_case_id, action_type, external_event_id)
    WHERE external_event_id IS NOT NULL
    DO NOTHING
"""


_SYNC_STATE_UPSERT_SQL = """
UPDATE voc_complaints.sync_state
   SET last_received_at = COALESCE(GREATEST(%s, last_received_at), %s, last_received_at),
       last_run_at = NOW(),
       last_run_rows_inserted = %s,
       last_run_rows_updated = %s,
       last_run_status = %s,
       last_error = %s
 WHERE source = %s
"""


# ---------------------------------------------------------------------------
# Mapped row dataclass — bridges raw SELECT → UPSERT params
# ---------------------------------------------------------------------------


@dataclass
class _CaseRow:
    """One mapped row, ready for the live-source UPSERT statement."""

    source: str
    source_pk: str
    request_id: Optional[str]
    customer_id: Optional[int]
    specialist_id: Optional[int]
    ticket_id: Optional[str]
    received_at: datetime
    voc_category: Optional[str]
    voc_subcategory: Optional[str]
    voc_category_source: Optional[str]
    voc_category_confidence: Optional[float]
    sentiment: Optional[str]
    summary: Optional[str]
    fatal_flag: Optional[bool]
    error_flag: Optional[bool]
    flagged_reasons: list[str]
    city: Optional[str]
    channel: Optional[str]
    complaint_source_label: Optional[str]

    def to_params(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "source_pk": self.source_pk,
            "request_id": self.request_id,
            "customer_id": self.customer_id,
            "specialist_id": self.specialist_id,
            "ticket_id": self.ticket_id,
            "received_at": self.received_at,
            "voc_category": self.voc_category,
            "voc_subcategory": self.voc_subcategory,
            "voc_category_source": self.voc_category_source,
            "voc_category_confidence": self.voc_category_confidence,
            "sentiment": self.sentiment,
            "summary": self.summary,
            "fatal_flag": self.fatal_flag,
            "error_flag": self.error_flag,
            "flagged_reasons": self.flagged_reasons,
            "city": self.city,
            "channel": self.channel,
            "complaint_source_label": self.complaint_source_label,
        }


# ---------------------------------------------------------------------------
# Per-source SELECTs and row mappers
# ---------------------------------------------------------------------------


# nps_flagged — strict survey gate:
# bad_nps ∪ painful ∪ grooming_fail ∪ multi_prick (>2 only; mig 134).
# voc_category_source: 'llm_nps' if a JOINed nps.extraction row exists, else
# 'unclassified'. Per spec §4 row 1.
_NPS_FLAGGED_SQL = """
SELECT
    r.feedback_uuid,
    r.request_id,
    r.specialist_id,
    -- activity time, not completed_at: autosaved surveys (completed_at NULL)
    -- carry real painful/multi-prick signal and must reach the case spine —
    -- a completed_at predicate is NULL-false and silently dropped them
    -- (adversarial-verify F14, 2026-07-21). Late completions re-enter via
    -- the 24h watermark lookback and UPSERT the same case.
    COALESCE(r.completed_at, r.last_autosave_at, r.source_created_at) AS activity_at,
    r.feedback_comments,
    r.is_bad_nps,
    r.is_painful,
    r.is_grooming_fail,
    r.is_multi_prick,
    e.violation_domain AS extraction_domain
FROM nps.response_live r
-- nps.extraction is keyed on queue_id; bridge via nps.callback_queue (queue_id ↔ feedback_uuid UNIQUE).
LEFT JOIN nps.callback_queue cq ON cq.feedback_uuid = r.feedback_uuid
LEFT JOIN nps.extraction e ON e.queue_id = cq.queue_id
WHERE (r.is_bad_nps OR r.is_painful OR r.is_grooming_fail OR r.is_multi_prick)
  AND COALESCE(r.completed_at, r.last_autosave_at, r.source_created_at)
        > COALESCE(%s, '1970-01-01'::timestamptz) - INTERVAL '24 hours'
ORDER BY COALESCE(r.completed_at, r.last_autosave_at, r.source_created_at) ASC
"""


def _map_nps_row(row: tuple) -> _CaseRow:
    (
        feedback_uuid,
        request_id,
        specialist_id,
        activity_at,  # COALESCE(completed_at, last_autosave_at, source_created_at)
        comments,
        is_bad_nps,
        is_painful,
        is_grooming_fail,
        is_multi_prick,
        extraction_domain,
    ) = row

    reasons: list[str] = []
    if is_bad_nps:
        reasons.append("bad_nps")
    if is_painful:
        reasons.append("painful")
    if is_grooming_fail:
        reasons.append("grooming_fail")
    if is_multi_prick:
        reasons.append("extreme_multi_prick")

    if is_bad_nps:
        sentiment = "negative"
    elif is_painful:
        sentiment = "mixed"
    else:
        sentiment = "neutral"

    voc_category_source = "llm_nps" if extraction_domain else "unclassified"

    return _CaseRow(
        source="nps_flagged",
        source_pk=str(feedback_uuid),
        request_id=request_id,
        customer_id=None,  # populated by _apply_insert_time_resolver via request_journey.journey JOIN (mig 100)
        specialist_id=int(specialist_id) if specialist_id is not None else None,
        ticket_id=None,
        received_at=activity_at,
        voc_category=extraction_domain,
        voc_subcategory=None,
        voc_category_source=voc_category_source,
        voc_category_confidence=None,
        sentiment=sentiment,
        summary=comments,
        fatal_flag=None,
        error_flag=None,
        flagged_reasons=reasons,
        city=None,
        channel="B2C",  # FieldSpecialist NPS is B2C by definition
        complaint_source_label="FieldSpecialist NPS",
    )


# social — actionable Konnect posts, including those awaiting associate request-ID input.
_SOCIAL_SQL = """
SELECT
    message_id, matched_request_id, matched_customer_id,
    publish_date, post_title, post_body,
    sentiment, own_llm_sentiment,
    classification1, classification2,
    star_rating
FROM social.post
WHERE (
        LOWER(COALESCE(own_llm_sentiment, sentiment, '')) = 'negative'
        OR star_rating <= 3
      )
  AND match_method IS DISTINCT FROM 'manual_dismissed'
  AND publish_date > COALESCE(%s, '1970-01-01'::timestamptz) - INTERVAL '24 hours'
ORDER BY publish_date ASC
"""


def _map_social_row(row: tuple) -> _CaseRow:
    (
        message_id,
        request_id,
        customer_id,
        publish_date,
        title,
        body,
        sentiment,
        own_llm_sentiment,
        classification1,
        classification2,
        star_rating,
    ) = row

    effective_sentiment = own_llm_sentiment or sentiment
    title_str = (title or "").strip()
    body_str = (body or "").strip()
    if title_str and body_str:
        summary = f"{title_str}: {body_str}"
    else:
        summary = title_str or body_str or None

    if (effective_sentiment or "").lower() == "negative":
        reasons = ["social_negative"]
    else:
        reasons = ["social_lowstar"]

    return _CaseRow(
        source="social",
        source_pk=str(message_id),
        request_id=request_id,
        customer_id=int(customer_id) if customer_id is not None else None,
        specialist_id=None,
        ticket_id=None,
        received_at=publish_date,
        voc_category=classification1,
        voc_subcategory=classification2,
        voc_category_source="konnect_social",
        voc_category_confidence=None,
        sentiment=effective_sentiment,
        summary=summary,
        fatal_flag=None,
        error_flag=None,
        flagged_reasons=reasons,
        city=None,
        channel="D2C",
        complaint_source_label="Social Media",
    )


# adhoc — manual workbench complaints, LLM-classified.
_ADHOC_SQL = """
SELECT
    complaint_id, request_id, customer_id, specialist_id, ticket_id,
    entered_at,
    llm_category, llm_subcategory, llm_summary, llm_sentiment, llm_confidence,
    override_category, override_subcategory, override_summary, override_sentiment,
    llm_fatal_flag, llm_error_flag,
    llm_channel_inference,
    channel_source
FROM adhoc.complaint
WHERE llm_extracted_at IS NOT NULL
  AND entered_at > COALESCE(%s, '1970-01-01'::timestamptz) - INTERVAL '24 hours'
ORDER BY entered_at ASC
"""


def _map_adhoc_row(row: tuple) -> _CaseRow:
    (
        complaint_id,
        request_id,
        customer_id,
        specialist_id,
        ticket_id,
        entered_at,
        llm_category,
        llm_subcategory,
        llm_summary,
        llm_sentiment,
        llm_confidence,
        override_category,
        override_subcategory,
        override_summary,
        override_sentiment,
        llm_fatal_flag,
        llm_error_flag,
        llm_channel_inference,
        channel_source,
    ) = row

    category = override_category if override_category is not None else llm_category
    subcategory = override_subcategory if override_subcategory is not None else llm_subcategory
    summary = override_summary if override_summary is not None else llm_summary
    sentiment = override_sentiment if override_sentiment is not None else llm_sentiment

    voc_category_source = "manual_workbench" if override_category is not None else "llm_adhoc"
    confidence = float(llm_confidence) if llm_confidence is not None else None

    return _CaseRow(
        source="adhoc",
        source_pk=str(complaint_id),
        request_id=request_id,
        customer_id=int(customer_id) if customer_id is not None else None,
        specialist_id=int(specialist_id) if specialist_id is not None else None,
        ticket_id=ticket_id,
        received_at=entered_at,
        voc_category=category,
        voc_subcategory=subcategory,
        voc_category_source=voc_category_source,
        voc_category_confidence=confidence,
        sentiment=sentiment,
        summary=summary,
        fatal_flag=llm_fatal_flag,
        error_flag=llm_error_flag,
        flagged_reasons=["adhoc_manual"],
        city=None,
        channel=llm_channel_inference,
        complaint_source_label=(f"Adhoc · {channel_source}" if channel_source else "Adhoc Manual VOC"),
    )


# TelephonyProvider — call_summary rows where sentiment is negative or distressed.
# Spec note: "use created_at since transcribed_at requires JOIN".
# call_summary table has `generated_at` (not `created_at`) — verified via mig 061.
_TelephonyProvider_SQL = """
SELECT
    summary_id, request_id, customer_id, specialist_id,
    generated_at, summary_text, sentiment
FROM TelephonyProvider.call_summary
WHERE sentiment IN ('negative', 'distressed')
  AND generated_at > COALESCE(%s, '1970-01-01'::timestamptz) - INTERVAL '24 hours'
ORDER BY generated_at ASC
"""


def _map_TelephonyProvider_row(row: tuple) -> _CaseRow:
    (
        summary_id,
        request_id,
        customer_id,
        specialist_id,
        generated_at,
        summary_text,
        sentiment,
    ) = row

    return _CaseRow(
        source="TelephonyProvider",
        source_pk=str(summary_id),
        request_id=request_id,
        customer_id=int(customer_id) if customer_id is not None else None,
        specialist_id=int(specialist_id) if specialist_id is not None else None,
        ticket_id=None,
        received_at=generated_at,
        voc_category=None,
        voc_subcategory=None,
        voc_category_source="unclassified",
        voc_category_confidence=None,
        sentiment=sentiment,
        summary=summary_text,
        fatal_flag=None,
        error_flag=None,
        flagged_reasons=[f"TelephonyProvider_{sentiment}"],
        city=None,
        channel=None,
        complaint_source_label="Phone Call (TelephonyProvider)",
    )


# freshdesk_webhook — M6 spine. freshdesk_voc.ticket is populated by the
# freshdesk_voc_ingestor worker (mig 083). Aggregator only reads the structured
# row + maps it into a _CaseRow. Filters on is_voc_group=TRUE (worker-side env-
# configurable; open-policy in pilot).
_FRESHDESK_VOC_SQL = """
SELECT
    t.freshdesk_ticket_id,
    t.subject,
    t.description_text,
    t.request_id,
    t.customer_id,
    t.specialist_id,
    t.fd_created_at,
    t.status_label,
    t.priority_label,
    t.group_name,
    t.voc_category_pre,
    t.voc_subcategory_pre,
    t.city,
    t.channel
FROM freshdesk_voc.ticket t
WHERE t.is_voc_group = TRUE
  AND t.fd_created_at > COALESCE(%s, '1970-01-01'::timestamptz) - INTERVAL '24 hours'
ORDER BY t.fd_created_at ASC
"""


def _map_freshdesk_row(row: tuple) -> _CaseRow:
    """Map a freshdesk_voc.ticket row → _CaseRow for voc_complaints.case.

    source='freshdesk_webhook' (CHECK constraint requires this exact name —
    spec §M16 Decision Q5; do not rename).
    """
    (
        freshdesk_ticket_id,
        subject,
        description_text,
        request_id,
        customer_id,
        specialist_id,
        fd_created_at,
        status_label,
        priority_label,
        group_name,
        voc_category_pre,
        voc_subcategory_pre,
        city,
        channel,
    ) = row

    # Summary: subject + first 500 chars of description (joined by em-dash).
    subj = (subject or "").strip()
    body = (description_text or "").strip()[:500]
    if subj and body:
        summary = f"{subj} — {body}"
    else:
        summary = subj or body or None

    # voc_category_source: 'llm_freshdesk' if FD-side pre-classification was
    # set; else 'unclassified' (workbench will fill via M16 LLM extractor).
    category_source = "llm_freshdesk" if voc_category_pre else "unclassified"

    return _CaseRow(
        source="freshdesk_webhook",
        source_pk=str(freshdesk_ticket_id),
        request_id=request_id,
        customer_id=int(customer_id) if customer_id is not None else None,
        specialist_id=int(specialist_id) if specialist_id is not None else None,
        ticket_id=str(freshdesk_ticket_id),
        received_at=fd_created_at,
        voc_category=voc_category_pre,
        voc_subcategory=voc_subcategory_pre,
        voc_category_source=category_source,
        voc_category_confidence=None,
        sentiment=None,
        summary=summary,
        fatal_flag=None,
        error_flag=None,
        flagged_reasons=["freshdesk_inbound"],
        city=city,
        channel=channel,
        complaint_source_label="Freshdesk Ticket",
    )


# Per-source registry
_SOURCE_REGISTRY: dict[str, dict] = {
    "nps_flagged": {"sql": _NPS_FLAGGED_SQL, "mapper": _map_nps_row},
    "social": {"sql": _SOCIAL_SQL, "mapper": _map_social_row},
    "adhoc": {"sql": _ADHOC_SQL, "mapper": _map_adhoc_row},
    "TelephonyProvider": {"sql": _TelephonyProvider_SQL, "mapper": _map_TelephonyProvider_row},
    "freshdesk_webhook": {"sql": _FRESHDESK_VOC_SQL, "mapper": _map_freshdesk_row},
}


# ---------------------------------------------------------------------------
# legacy_sheet — voc.complaint → voc_complaints.case backfill
# ---------------------------------------------------------------------------


# Selects only un-migrated legacy rows. Idempotent — re-running picks up just
# the new (still un-backfilled) rows.
_LEGACY_SELECT_SQL = """
SELECT
    complaint_id, request_id, ticket_id, date, channel,
    category, subcategory, city, source AS sheet_source_label,
    complaint_summary, complaint_details, issue_identified,
    fatal, error_flag, corrective_action, status, rca_categories,
    specialist_id, sheet_source, sheet_appended_row, inserted_at
FROM voc.complaint
WHERE complaint_id NOT IN (
    SELECT legacy_complaint_id
      FROM voc_complaints.case
     WHERE legacy_complaint_id IS NOT NULL
)
ORDER BY complaint_id ASC
"""


@dataclass
class _LegacyRow:
    """voc.complaint row mapped to voc_complaints.case UPSERT params."""

    complaint_id: int
    params: dict[str, Any]


def _map_legacy_row(row: tuple) -> _LegacyRow:
    """Map one voc.complaint row → UPSERT params for voc_complaints.case
    with source='legacy_sheet'. Per spec §4.1.
    """
    (
        complaint_id,
        request_id,
        ticket_id,
        date_val,
        channel,
        category,
        subcategory,
        city,
        sheet_source_label,
        complaint_summary,
        complaint_details,
        issue_identified,
        fatal,
        error_flag_str,
        corrective_action,
        status,
        rca_categories,
        specialist_id,
        sheet_source,
        sheet_appended_row,
        inserted_at,
    ) = row

    # received_at — assume IST midnight on the legacy date.
    # (date::timestamp AT TIME ZONE 'Asia/Kolkata') — emit via psycopg as
    # parameterised cast. Python-side: build a naive datetime at IST midnight,
    # convert to UTC, attach tzinfo. The DB-side equivalent is simpler.
    received_at: Optional[datetime]
    if date_val is None:
        received_at = None
    else:
        from datetime import time as dt_time

        # date_val is a `datetime.date` from psycopg
        ist_naive = datetime.combine(date_val, dt_time(0, 0, 0))
        # IST offset = +05:30 → UTC = IST - 5h30m
        from datetime import timedelta as td

        utc_dt = ist_naive - td(hours=5, minutes=30)
        received_at = utc_dt.replace(tzinfo=timezone.utc)

    # Pipeline status derivation per spec §4.1
    status_l = (status or "").lower()
    if "closed" in status_l or "satisfied" in status_l or "resolved" in status_l:
        pipeline_status = "closed"
    elif "ongoing" in status_l:
        pipeline_status = "investigating"
    elif "pending" in status_l or "queued" in status_l:
        pipeline_status = "triaged"
    else:
        # spec §4.1 default — historical rows that don't say "ongoing" are
        # treated as closed
        pipeline_status = "closed"

    # Summary: prefer complaint_summary; fall back to details if first is empty.
    summary_pref = (complaint_summary or "").strip()
    summary: Optional[str] = summary_pref or complaint_details or None

    fatal_flag = (fatal or "").strip().upper() == "Y" if fatal else None
    error_flag_bool = (error_flag_str or "").strip().upper() == "YES" if error_flag_str else None

    # Terminal timestamps — only set when status='closed'
    resolved_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    if pipeline_status == "closed" and received_at is not None:
        resolved_at = received_at
        closed_at = received_at

    params = {
        "source": "legacy_sheet",
        "source_pk": f"legacy:{complaint_id}",
        "request_id": request_id,
        "customer_id": None,  # populated by _apply_insert_time_resolver via request_journey.journey JOIN (mig 100)
        "specialist_id": int(specialist_id) if specialist_id is not None else None,
        "ticket_id": ticket_id,
        "received_at": received_at,
        "voc_category": category,
        "voc_subcategory": subcategory,
        "voc_category_source": "human_legacy",
        "sentiment": None,
        "summary": summary,
        "fatal_flag": fatal_flag,
        "error_flag": error_flag_bool,
        "corrective_action": corrective_action,
        "flagged_reasons": ["legacy_sheet"],
        "pipeline_status": pipeline_status,
        "city": city,
        "channel": channel,
        "complaint_source_label": sheet_source_label,
        "legacy_complaint_id": int(complaint_id),
        "resolved_at": resolved_at,
        "closed_at": closed_at,
    }
    return _LegacyRow(complaint_id=int(complaint_id), params=params)


# ---------------------------------------------------------------------------
# sync_state helpers
# ---------------------------------------------------------------------------


def _get_last_received_at(conn, source: str) -> Optional[datetime]:
    """Read sync_state.last_received_at for source; None if no row or NULL."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_received_at FROM voc_complaints.sync_state WHERE source = %s",
            (source,),
        )
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _update_sync_state(
    conn,
    source: str,
    max_received_at: Optional[datetime],
    rows_inserted: int,
    rows_updated: int,
    status: str,
    last_error: Optional[str],
) -> None:
    """Bump sync_state for source. NULL max_received_at = no rows seen → keep
    previous watermark (UPDATE uses COALESCE+GREATEST).
    """
    with conn.cursor() as cur:
        cur.execute(
            _SYNC_STATE_UPSERT_SQL,
            (
                max_received_at,
                max_received_at,
                rows_inserted,
                rows_updated,
                status,
                last_error,
                source,
            ),
        )


# ---------------------------------------------------------------------------
# Refresh — per-source UPSERT loop
# ---------------------------------------------------------------------------


@dataclass
class _SourceResult:
    """Per-source refresh counters."""

    source: str
    rows_seen: int = 0
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_skipped: int = 0
    max_received_at: Optional[datetime] = None
    error: Optional[str] = None


def _refresh_one_source(
    conn,
    source: str,
    dry_run: bool,
    log: logging.Logger,
) -> _SourceResult:
    """Pull live rows for one source, UPSERT into voc_complaints.case,
    INSERT case_action(ingested) rows, bump sync_state watermark.
    """
    result = _SourceResult(source=source)
    reg = _SOURCE_REGISTRY[source]
    sql: str = reg["sql"]
    mapper = reg["mapper"]

    try:
        last_received_at = _get_last_received_at(conn, source)
    except Exception as exc:  # noqa: BLE001
        result.error = f"sync_state read failed: {str(exc)[:160]}"
        log.error(
            "sync_state_read_failed",
            extra={"source": source, "reason": str(exc)[:200]},
        )
        return result

    try:
        with conn.cursor() as cur:
            cur.execute(sql, (last_received_at,))
            rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        result.error = f"source SELECT failed: {str(exc)[:200]}"
        log.error(
            "source_select_failed",
            extra={"source": source, "reason": str(exc)[:200]},
        )
        _metric_inc(_M_ERRORS, source)
        return result

    result.rows_seen = len(rows)
    log.info(
        "refresh_source_select",
        extra={
            "source": source,
            "rows": result.rows_seen,
            "since": last_received_at.isoformat() if last_received_at else None,
        },
    )

    if dry_run or not rows:
        # In dry-run, walk the mapper to surface mapping errors but DO NOT WRITE.
        if dry_run:
            for raw in rows:
                try:
                    mapped = mapper(raw)
                    if mapped.received_at and (
                        result.max_received_at is None or mapped.received_at > result.max_received_at
                    ):
                        result.max_received_at = mapped.received_at
                except Exception as exc:  # noqa: BLE001
                    result.rows_skipped += 1
                    log.warning(
                        "dry_run_map_failed",
                        extra={"source": source, "reason": str(exc)[:160]},
                    )
        return result

    # Batch UPSERTs into 500-row commits. Per-row try so one bad row doesn't
    # nuke the batch (rolled-back, counted as skipped).
    batch_count = 0
    for raw in rows:
        try:
            mapped = mapper(raw)
        except Exception as exc:  # noqa: BLE001
            result.rows_skipped += 1
            log.warning(
                "row_map_failed",
                extra={"source": source, "reason": str(exc)[:160]},
            )
            continue

        if mapped.received_at and (result.max_received_at is None or mapped.received_at > result.max_received_at):
            result.max_received_at = mapped.received_at

        # INSERT-time customer_id resolver — JOIN to request_journey.journey
        # when the source didn't supply customer_id. Counter fires on success
        # OR miss; aggregator never aborts on miss (reflector pattern).
        mapped.customer_id = _apply_insert_time_resolver(
            conn=conn,
            source=source,
            request_id=mapped.request_id,
            existing_customer_id=mapped.customer_id,
            log=log,
        )

        try:
            with conn.cursor() as cur:
                cur.execute(_LIVE_UPSERT_SQL, mapped.to_params())
                row = cur.fetchone()
                if row is None:
                    # No-op (WHERE-clause prevented UPDATE; sticky-edit + no
                    # delta). Count as skipped — not an error.
                    result.rows_skipped += 1
                else:
                    voc_case_id, inserted = int(row[0]), bool(row[1])
                    if inserted:
                        result.rows_inserted += 1
                        _metric_inc(_M_ROWS_INSERTED, source)
                    else:
                        result.rows_updated += 1
                        _metric_inc(_M_ROWS_UPDATED, source)

                    # Append-only case_action audit row — idempotent UNIQUE on
                    # (voc_case_id, action_type, external_event_id).
                    cur.execute(
                        _CASE_ACTION_INSERT_SQL,
                        (
                            voc_case_id,
                            _LIVE_INGEST_ACTOR,
                            source,
                            mapped.source_pk,
                        ),
                    )

            batch_count += 1
            if batch_count >= _BATCH_COMMIT_SIZE:
                conn.commit()
                log.info(
                    "refresh_batch_committed",
                    extra={
                        "source": source,
                        "inserted": result.rows_inserted,
                        "updated": result.rows_updated,
                    },
                )
                batch_count = 0

        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            result.rows_skipped += 1
            _metric_inc(_M_ERRORS, source)
            log.warning(
                "upsert_failed",
                extra={
                    "source": source,
                    "source_pk": str(getattr(mapped, "source_pk", "?"))[:60],
                    "reason": str(exc)[:200],
                },
            )

    if batch_count > 0:
        try:
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            result.error = f"final commit failed: {str(exc)[:160]}"

    _metric_inc(_M_ROWS_SKIPPED, source, result.rows_skipped)
    return result


# ---------------------------------------------------------------------------
# backfill-legacy — voc.complaint → voc_complaints.case (one-shot)
# ---------------------------------------------------------------------------


def _backfill_legacy(
    conn,
    dry_run: bool,
    limit: Optional[int],
    log: logging.Logger,
) -> _SourceResult:
    """One-shot lift from voc.complaint with source='legacy_sheet'.

    Idempotent: SELECT WHERE complaint_id NOT IN (already-backfilled).
    Batch commits every 500 rows; per-row try/except so one bad row doesn't
    nuke the batch.
    """
    result = _SourceResult(source="legacy_sheet")

    sql = _LEGACY_SELECT_SQL
    if limit is not None and limit > 0:
        sql = sql + f"\nLIMIT {int(limit)}"

    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # pragma: no cover
            pass
        result.error = f"legacy SELECT failed: {str(exc)[:200]}"
        log.error(
            "legacy_select_failed",
            extra={"reason": str(exc)[:200]},
        )
        _metric_inc(_M_ERRORS, "legacy_sheet")
        return result

    result.rows_seen = len(rows)
    log.info("legacy_backfill_select", extra={"rows": result.rows_seen})

    if not rows:
        return result

    batch_count = 0
    for raw in rows:
        try:
            mapped = _map_legacy_row(raw)
        except Exception as exc:  # noqa: BLE001
            result.rows_skipped += 1
            log.warning(
                "legacy_map_failed",
                extra={"complaint_id": raw[0] if raw else "?", "reason": str(exc)[:200]},
            )
            continue

        rec_at = mapped.params.get("received_at")
        if rec_at and (result.max_received_at is None or rec_at > result.max_received_at):
            result.max_received_at = rec_at

        # INSERT-time customer_id resolver for legacy_sheet — voc.complaint
        # rows never carry customer_id (no source surface). JOIN spine
        # request_id → request_journey.journey to populate at INSERT.
        # Legacy backfill is a one-shot path; misses stay NULL and the
        # 11,133 pre-2022 rows without a journey row remain a separate
        # business problem (out of scope per task — backfill from Snowflake).
        mapped.params["customer_id"] = _apply_insert_time_resolver(
            conn=conn,
            source="legacy_sheet",
            request_id=mapped.params.get("request_id"),
            existing_customer_id=mapped.params.get("customer_id"),
            log=log,
        )

        if dry_run:
            result.rows_inserted += 1
            continue

        try:
            # SAVEPOINT per-row — isolate row failures from batch-mate rollback.
            # Without savepoint, a single NULL-required-col row would abort the
            # entire batch (~500 rows lost). With savepoint, only the bad row
            # rolls back, batch continues.
            with conn.cursor() as cur:
                cur.execute("SAVEPOINT row_sp")
                cur.execute(_LEGACY_UPSERT_SQL, mapped.params)
                row = cur.fetchone()
                if row is None:
                    cur.execute("RELEASE SAVEPOINT row_sp")
                    # Already exists — UNIQUE(source, source_pk) conflict.
                    result.rows_skipped += 1
                    continue
                voc_case_id = int(row[0])
                cur.execute(
                    _CASE_ACTION_INSERT_SQL,
                    (
                        voc_case_id,
                        _LEGACY_BACKFILL_ACTOR,
                        "voc.complaint",
                        str(mapped.complaint_id),
                    ),
                )
                cur.execute("RELEASE SAVEPOINT row_sp")
            result.rows_inserted += 1
            _metric_inc(_M_ROWS_INSERTED, "legacy_sheet")
            batch_count += 1
            if batch_count >= _BATCH_COMMIT_SIZE:
                conn.commit()
                log.info(
                    "legacy_batch_committed",
                    extra={"inserted": result.rows_inserted},
                )
                batch_count = 0
        except Exception as exc:  # noqa: BLE001
            # Rollback ONLY to the savepoint — preserves prior rows in batch.
            try:
                with conn.cursor() as cur_rb:
                    cur_rb.execute("ROLLBACK TO SAVEPOINT row_sp")
                    cur_rb.execute("RELEASE SAVEPOINT row_sp")
            except Exception:  # pragma: no cover
                try:
                    conn.rollback()
                except Exception:
                    pass
            result.rows_skipped += 1
            _metric_inc(_M_ERRORS, "legacy_sheet")
            log.warning(
                "legacy_upsert_failed",
                extra={
                    "complaint_id": mapped.complaint_id,
                    "reason": str(exc)[:200],
                },
            )

    if batch_count > 0:
        try:
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # pragma: no cover
                pass
            result.error = f"legacy final commit failed: {str(exc)[:160]}"

    _metric_inc(_M_ROWS_SKIPPED, "legacy_sheet", result.rows_skipped)
    return result


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="voc-complaints-aggregator",
    help=(
        "M16 voc_complaints aggregator — central spine UPSERT + reflector "
        "+ sheet writer (Phase 1a + 1c). Subcommands: backfill-legacy | "
        "refresh | reflect-external | flush-sheet-queue | backfill-sheet-gap."
    ),
    add_completion=False,
)


@app.command("backfill-legacy")
def cli_backfill_legacy(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Map rows + count but do NOT write to DB.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Cap rows processed (testing).",
    ),
) -> None:
    """One-shot historical lift from voc.complaint → voc_complaints.case."""
    log = setup_worker_logging("voc-complaints-aggregator")
    start = time.monotonic()

    summary = VocComplaintsAggregatorSummary(
        mode="backfill-legacy",
        dry_run=dry_run,
    )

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
            summary.errors.append("advisory_lock(816) held by another worker")
            log.info("lock_not_acquired", extra={"lock": _ADVISORY_LOCK_KEY})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "backfill_legacy_start",
                extra={"dry_run": dry_run, "limit": limit},
            )
            result = _backfill_legacy(conn, dry_run=dry_run, limit=limit, log=log)
            summary.legacy_rows_seen = result.rows_seen
            summary.legacy_rows_inserted = result.rows_inserted
            summary.legacy_rows_skipped = result.rows_skipped
            summary.rows_seen = result.rows_seen
            summary.rows_inserted = result.rows_inserted
            summary.rows_skipped = result.rows_skipped
            summary.per_source["legacy_sheet"] = {
                "rows_seen": result.rows_seen,
                "rows_inserted": result.rows_inserted,
                "rows_updated": 0,
                "rows_skipped": result.rows_skipped,
                "max_received_at": (result.max_received_at.isoformat() if result.max_received_at else None),
                "error": result.error,
            }

            # Watermark — only when not dry-run AND we wrote rows.
            if not dry_run and result.rows_inserted > 0:
                try:
                    _update_sync_state(
                        conn,
                        source="legacy_sheet",
                        max_received_at=result.max_received_at,
                        rows_inserted=result.rows_inserted,
                        rows_updated=0,
                        status="ok" if not result.error else "error",
                        last_error=result.error,
                    )
                    conn.commit()
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.rollback()
                    except Exception:  # pragma: no cover
                        pass
                    log.warning(
                        "legacy_sync_state_update_failed",
                        extra={"reason": str(exc)[:200]},
                    )

            if result.error:
                summary.errors.append(f"legacy_sheet: {result.error}")
                summary.status = "partial" if result.rows_inserted else "error"
            elif dry_run:
                summary.status = "dry_run"
            else:
                summary.status = "ok"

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
        "backfill_legacy_done",
        extra={
            "status": summary.status,
            "rows_inserted": summary.legacy_rows_inserted,
            "rows_skipped": summary.legacy_rows_skipped,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


@app.command("refresh")
def cli_refresh(
    source_filter: Optional[str] = typer.Option(
        None,
        "--source",
        help=(
            "Restrict refresh to one source "
            "(nps_flagged | social | adhoc | TelephonyProvider | freshdesk_webhook). "
            "Default: all 5."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Map rows + count but do NOT write to DB.",
    ),
) -> None:
    """15-min cron path — scan live sources and UPSERT with sticky-edit."""
    log = setup_worker_logging("voc-complaints-aggregator")
    start = time.monotonic()

    summary = VocComplaintsAggregatorSummary(mode="refresh", dry_run=dry_run)

    if source_filter is not None and source_filter not in _LIVE_SOURCES:
        summary.status = "error"
        summary.error = f"invalid --source '{source_filter}'; must be one of {list(_LIVE_SOURCES)}"
        log.error("config_error", extra={"reason": "bad_source", "source": source_filter})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    sources = (source_filter,) if source_filter else _LIVE_SOURCES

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
            summary.errors.append("advisory_lock(816) held by another worker")
            log.info("lock_not_acquired", extra={"lock": _ADVISORY_LOCK_KEY})
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "refresh_start",
                extra={"sources": list(sources), "dry_run": dry_run},
            )

            had_error = False
            for src in sources:
                try:
                    res = _refresh_one_source(conn, src, dry_run=dry_run, log=log)
                except Exception as exc:  # noqa: BLE001
                    # One-source failure does NOT block others — log + continue.
                    log.error(
                        "source_unhandled_exception",
                        extra={"source": src, "reason": str(exc)[:200]},
                    )
                    res = _SourceResult(source=src, error=f"unhandled: {str(exc)[:200]}")
                    _metric_inc(_M_ERRORS, src)

                summary.per_source[src] = {
                    "rows_seen": res.rows_seen,
                    "rows_inserted": res.rows_inserted,
                    "rows_updated": res.rows_updated,
                    "rows_skipped": res.rows_skipped,
                    "max_received_at": (res.max_received_at.isoformat() if res.max_received_at else None),
                    "error": res.error,
                }
                summary.rows_seen += res.rows_seen
                summary.rows_inserted += res.rows_inserted
                summary.rows_updated += res.rows_updated
                summary.rows_skipped += res.rows_skipped

                if res.error:
                    had_error = True
                    summary.errors.append(f"{src}: {res.error}")

                # Update sync_state per source (skip in dry-run)
                if not dry_run:
                    try:
                        _update_sync_state(
                            conn,
                            source=src,
                            max_received_at=res.max_received_at,
                            rows_inserted=res.rows_inserted,
                            rows_updated=res.rows_updated,
                            status="error" if res.error else "ok",
                            last_error=res.error,
                        )
                        conn.commit()
                    except Exception as exc:  # noqa: BLE001
                        try:
                            conn.rollback()
                        except Exception:  # pragma: no cover
                            pass
                        had_error = True
                        log.warning(
                            "sync_state_update_failed",
                            extra={"source": src, "reason": str(exc)[:200]},
                        )

            if dry_run:
                summary.status = "dry_run"
            elif had_error and (summary.rows_inserted + summary.rows_updated) == 0:
                summary.status = "error"
            elif had_error:
                summary.status = "partial"
            else:
                summary.status = "ok"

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
        "refresh_done",
        extra={
            "status": summary.status,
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


# ---------------------------------------------------------------------------
# Phase 1c — reflect-external subcommand
# ---------------------------------------------------------------------------


@app.command("reflect-external")
def cli_reflect_external(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Load case window + log; do NOT INSERT case_action rows.",
    ),
) -> None:
    """Mirror 12 cross-module events into voc_complaints.case_action.

    Runs every ~15 min via voc-ct-voc-complaints-reflect.timer. For each
    case received in the last 14d, queries penalty / training / freshdesk /
    email / Snowflake OMS surfaces and emits idempotent reflector rows.
    Permission-denied surfaces (e.g. voc_aggregator lacks SELECT on
    penalty.*) skip cleanly with a Prometheus counter increment.

    See `src/workers/_voc_complaints_reflector.py`.
    """
    log = setup_worker_logging("voc-complaints-aggregator-reflect")
    start = time.monotonic()

    # Local import keeps unrelated subcommands fast.
    from src.workers._voc_complaints_reflector import (
        ADVISORY_LOCK_KEY_REFLECT,
        ALL_EVENT_TYPES,
        run_reflect,
    )

    summary = VocComplaintsAggregatorSummary(
        mode="reflect-external",
        dry_run=dry_run,
    )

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

        if not _try_advisory_lock(conn, key=ADVISORY_LOCK_KEY_REFLECT):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({ADVISORY_LOCK_KEY_REFLECT}) held by another worker")
            log.info(
                "reflect_lock_not_acquired",
                extra={"lock": ADVISORY_LOCK_KEY_REFLECT},
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "reflect_external_start",
                extra={
                    "dry_run": dry_run,
                    "event_types": list(ALL_EVENT_TYPES),
                },
            )
            result = run_reflect(conn, dry_run=dry_run, log=log)

            summary.reflector_cases_scanned = result.cases_scanned
            summary.reflector_actions_emitted = result.actions_emitted
            summary.reflector_actions_skipped_dup = result.actions_skipped_dup
            summary.reflector_skipped_event_types = sorted(result.skipped_event_types)
            summary.reflector_cap_hit_cases = result.cap_hit_cases
            summary.per_event_type = result.per_event_type
            if result.errors:
                summary.errors.extend(result.errors)

            if dry_run:
                summary.status = "dry_run"
            elif result.errors and result.actions_emitted == 0:
                summary.status = "error"
            elif result.skipped_event_types or result.errors:
                summary.status = "partial"
            else:
                summary.status = "ok"

        finally:
            _release_advisory_lock(conn, key=ADVISORY_LOCK_KEY_REFLECT)

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "reflect_external_done",
        extra={
            "status": summary.status,
            "cases_scanned": summary.reflector_cases_scanned,
            "actions_emitted": summary.reflector_actions_emitted,
            "actions_skipped_dup": summary.reflector_actions_skipped_dup,
            "skipped_event_types": summary.reflector_skipped_event_types,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


# ---------------------------------------------------------------------------
# Phase 1c — flush-sheet-queue subcommand (DRY-RUN GATED)
# ---------------------------------------------------------------------------


@app.command("flush-sheet-queue")
def cli_flush_sheet_queue(
    force_live: bool = typer.Option(
        False,
        "--force-live",
        help=(
            "Test-only override of VOC_CT_SHEET_WRITER_DRY_RUN. NEVER pass in " "prod — Mohan's gate is the env var."
        ),
    ),
) -> None:
    """Pull up to 30 sheet_write_queue rows and (env-gated) append to
    Customer VOC sheet via gws CLI.

    DRY-RUN GATE: VOC_CT_SHEET_WRITER_DRY_RUN=1 (default) → subprocess.run
    is NEVER called; queue rows stay pending. Operator flips env to 0
    post-QA per docs/deploy-m16-phase1c.md.

    See `src/workers/_voc_complaints_sheet_writer.py`.
    """
    log = setup_worker_logging("voc-complaints-aggregator-flush")
    start = time.monotonic()

    from src.workers._voc_complaints_sheet_writer import (
        ADVISORY_LOCK_KEY_FLUSH,
        DRY_RUN_ENV_VAR,
        is_dry_run,
        run_flush,
    )

    dry_run_env_value = is_dry_run()

    summary = VocComplaintsAggregatorSummary(
        mode="flush-sheet-queue",
        dry_run=dry_run_env_value,
    )
    summary.sheet_writer_dry_run_env = dry_run_env_value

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

        if not _try_advisory_lock(conn, key=ADVISORY_LOCK_KEY_FLUSH):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({ADVISORY_LOCK_KEY_FLUSH}) held by another worker")
            log.info(
                "flush_lock_not_acquired",
                extra={"lock": ADVISORY_LOCK_KEY_FLUSH},
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "flush_sheet_queue_start",
                extra={
                    "dry_run_env": dry_run_env_value,
                    "dry_run_env_var": DRY_RUN_ENV_VAR,
                    "force_live": force_live,
                },
            )
            result = run_flush(conn, log=log, force_live=force_live)

            summary.sheet_queue_seen = result.seen
            summary.sheet_queue_dry_run_skipped = result.dry_run_skipped
            summary.sheet_queue_appended = result.appended
            summary.sheet_queue_failed = result.failed
            if result.errors:
                summary.errors.extend(result.errors)

            if result.dry_run_skipped > 0 and result.appended == 0:
                summary.status = "dry_run"
            elif result.failed > 0 and result.appended == 0:
                summary.status = "error"
            elif result.failed > 0:
                summary.status = "partial"
            else:
                summary.status = "ok"

        finally:
            _release_advisory_lock(conn, key=ADVISORY_LOCK_KEY_FLUSH)

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "flush_sheet_queue_done",
        extra={
            "status": summary.status,
            "seen": summary.sheet_queue_seen,
            "appended": summary.sheet_queue_appended,
            "dry_run_skipped": summary.sheet_queue_dry_run_skipped,
            "failed": summary.sheet_queue_failed,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


# ---------------------------------------------------------------------------
# Phase 1c — backfill-sheet-gap subcommand (one-shot)
# ---------------------------------------------------------------------------


@app.command("backfill-sheet-gap")
def cli_backfill_sheet_gap(
    gap_start: str = typer.Option(
        "2026-04-01",
        "--gap-start",
        help="ISO date inclusive (default 2026-04-01 per spec §10).",
    ),
    gap_end: str = typer.Option(
        "",
        "--gap-end",
        help=(
            "ISO date inclusive (default = today, computed at runtime). "
            "Mohan 2026-05-17: making this dynamic lets the nightly timer "
            "auto-roll forward without hardcoded edits."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Read sheet + count in-range rows; do NOT INSERT voc.complaint.",
    ),
) -> None:
    """One-shot fill of voc.complaint for the 2026-04-01..05-13 gap.

    Reads Customer VOC sheet via SA-auth Sheets API + INSERTs into
    voc.complaint the rows it lacks, by ticket id or content key (T-25). The newly inserted
    rows are picked up by the next backfill-legacy pass.

    Probes voc_aggregator INSERT-grant on voc.complaint. If denied: returns
    voc_complaint_grant_ok=False + Mig 080 candidate in errors.

    See `src/workers/_voc_complaints_sheet_gap.py`.
    """
    from datetime import date as _date

    log = setup_worker_logging("voc-complaints-aggregator-sheet-gap")
    start = time.monotonic()

    from src.workers._voc_complaints_sheet_gap import (
        ADVISORY_LOCK_KEY_SHEET_GAP,
        run_sheet_gap_backfill,
    )

    summary = VocComplaintsAggregatorSummary(
        mode="backfill-sheet-gap",
        dry_run=dry_run,
    )

    # Parse gap_start / gap_end. Empty gap_end defaults to today (dynamic
    # roll-forward — Mohan 2026-05-17 substrate fix).
    try:
        gs = _date.fromisoformat(gap_start)
        ge = _date.today() if not gap_end else _date.fromisoformat(gap_end)
    except ValueError as exc:
        summary.status = "error"
        summary.error = f"bad gap date: {exc}"
        log.error("config_error", extra={"reason": str(exc)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    if gs > ge:
        summary.status = "error"
        summary.error = f"gap-start ({gs}) > gap-end ({ge})"
        log.error("config_error", extra={"gap_start": str(gs), "gap_end": str(ge)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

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

        if not _try_advisory_lock(conn, key=ADVISORY_LOCK_KEY_SHEET_GAP):
            summary.status = "lock_not_acquired"
            summary.errors.append(f"advisory_lock({ADVISORY_LOCK_KEY_SHEET_GAP}) held by another worker")
            log.info(
                "sheet_gap_lock_not_acquired",
                extra={"lock": ADVISORY_LOCK_KEY_SHEET_GAP},
            )
            emit_summary(summary)
            raise typer.Exit(code=ExitCode.OK)

        try:
            log.info(
                "backfill_sheet_gap_start",
                extra={
                    "gap_start": str(gs),
                    "gap_end": str(ge),
                    "dry_run": dry_run,
                },
            )
            result = run_sheet_gap_backfill(
                conn,
                dry_run=dry_run,
                gap_start=gs,
                gap_end=ge,
                log=log,
            )

            summary.sheet_gap_rows_read = result.rows_read
            summary.sheet_gap_rows_inserted = result.rows_inserted
            summary.sheet_gap_rows_skipped_dup = result.rows_skipped_dup
            summary.sheet_gap_rows_skipped_outside_range = result.rows_skipped_outside_range
            summary.sheet_gap_voc_complaint_grant_ok = result.voc_complaint_grant_ok
            summary.sheet_gap_tickets_missing_after = result.tickets_missing_after
            if result.errors:
                summary.errors.extend(result.errors)

            if dry_run:
                summary.status = "dry_run"
            elif not result.voc_complaint_grant_ok:
                summary.status = "error"
                summary.error = "voc_aggregator lacks INSERT on voc.complaint " "(Mig 080 candidate)"
            elif result.tickets_missing_after:
                # T-25: sheet complaints that never reached the DB fail the unit (OnFailure alert),
                # even when other rows inserted — partial success hid the row-number skip.
                summary.status = "error"
                summary.error = f"{result.tickets_missing_after} sheet tickets missing from voc.complaint"
            elif result.errors and result.rows_inserted == 0:
                summary.status = "error"
            elif result.errors:
                summary.status = "partial"
            else:
                summary.status = "ok"

        finally:
            _release_advisory_lock(conn, key=ADVISORY_LOCK_KEY_SHEET_GAP)

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover
                pass

    summary.duration_seconds = time.monotonic() - start
    log.info(
        "backfill_sheet_gap_done",
        extra={
            "status": summary.status,
            "rows_read": summary.sheet_gap_rows_read,
            "rows_inserted": summary.sheet_gap_rows_inserted,
            "rows_skipped_dup": summary.sheet_gap_rows_skipped_dup,
            "grant_ok": summary.sheet_gap_voc_complaint_grant_ok,
            "tickets_missing_after": summary.sheet_gap_tickets_missing_after,
            "duration_s": summary.duration_seconds,
        },
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
