"""
src/lib/case_summary_synthesizer.py

Case Summary Synthesizer — Sonnet 4.6 + extended thinking + prompt caching.

Per docs/plans/case-summary-synthesis.md (decisions A-F locked 2026-05-09):
  - A1: separate service (this module is the load-bearing pure function the
        FastAPI service on :8004 will call)
  - B3: hybrid trigger (caller decides eager vs lazy; this module is sync)
  - C2: typed columns (CaseSummaryRecord matches mig 017 1:1)
  - D2: append-only (caller computes next version; this module emits version=N)
  - E1: single-shot — one Sonnet call, no refine loop (revisit after 50 cases)
  - F3: synthesizer outputs full text; caller decides para split for email

Doctrine: docs/DESIGN-PRINCIPLES.md
  - Principle 1: synthesis_action is the LEAD field (top-card "what to do")
  - Principle 4: voc_taxonomy.yaml is the only source for category/subcategory
  - Principle 5: prompt caching + central pricing module

Architecture:
  gather_inputs(case_id, pg_conn) → CaseInputs (pure read)
  synthesize(inputs, anthropic_client, version=N) → CaseSummaryRecord (LLM call)

Caller (FastAPI service in src/services/case_summary_api/) handles:
  - Idempotency check via workbench.case_summary_current
  - INSERT into workbench.case_summary
  - Cost cap enforcement
  - Edit-rate telemetry
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from src.lib.pii_scrubber import detect_residual
from src.shared.case_summary_schema import CaseSummaryLLMOutput, CaseSummaryRecord
from src.shared.llm_pricing import estimate_sonnet_cost
from src.shared.voc_taxonomy import (
    VocCategory,
    all_subcategory_strings,
    format_for_llm_prompt,
    is_fatal,
    normalize_to_canonical,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LLM config (locked per Mohan 2026-05-09 — Decision E1)
# ---------------------------------------------------------------------------

_MODEL_ID = "claude-sonnet-4-6"
_MAX_TOKENS = 4096
_THINKING_BUDGET = 2048
_TOOL_NAME = "synthesize_case_summary"

_SOURCE_TAG = "system:case-summary-api"


# ---------------------------------------------------------------------------
# CaseInputs — frozen aggregate of everything the synthesizer reads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseInputs:
    """Frozen snapshot of inputs at synthesize time. Pure read from DB."""

    case_id: int
    queue: dict[str, Any]  # nps.callback_queue row (queue_id, specialist_id, request_id, status)
    specialist: Optional[dict[str, Any]]  # specialist.master row (name, hub, doj, status)
    event_history: list[dict[str, Any]] = field(default_factory=list)  # last 50 specialist.event rows
    transcript: Optional[dict[str, Any]] = None  # TelephonyProvider.transcript row (raw_text_redacted, language)
    extraction: Optional[dict[str, Any]] = None  # nps.extraction row
    voc_complaints: list[dict[str, Any]] = field(default_factory=list)  # voc.complaint history
    scorecard: Optional[dict[str, Any]] = None  # specialist.scorecard for this request_id
    investigation_notes: list[dict[str, Any]] = field(default_factory=list)  # workbench.investigation_note rows
    # cdr.call_summary_llm rows for the case's phone (M16 bridge only, mig 173) —
    # what the on-demand fetch-calls chain produces; without this the re-fired
    # case summary cannot see newly transcribed calls.
    call_summaries: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# gather_inputs — pure read
# ---------------------------------------------------------------------------


def gather_inputs(case_id: int, pg_conn) -> CaseInputs:
    """Pull all synthesis inputs from Postgres. Pure read (no writes).

    Caller is responsible for transaction context (read-only is fine).
    Returns CaseInputs even if some inputs are missing — synthesis can
    degrade gracefully on partial data (per pre-mortem edge-case).
    """
    cur = pg_conn.cursor()

    # --- queue (load-bearing — case_id IS queue_id)
    cur.execute(
        "SELECT queue_id, specialist_id, request_id, status, customer_phone, "
        "       nps, is_vpp, scheduled_at, inserted_at "
        "FROM nps.callback_queue WHERE queue_id = %s",
        (case_id,),
    )
    queue_row = cur.fetchone()
    if not queue_row:
        raise ValueError(f"case_id {case_id} not found in nps.callback_queue")
    queue = {
        "queue_id": queue_row[0],
        "specialist_id": queue_row[1],
        "request_id": queue_row[2],
        "status": queue_row[3],
        "customer_phone": queue_row[4],
        "nps": queue_row[5],
        "is_vpp": queue_row[6],
        "scheduled_at": queue_row[7],
        "inserted_at": queue_row[8],
    }
    specialist_id = queue["specialist_id"]
    request_id = queue["request_id"]

    # --- specialist master
    specialist = None
    if specialist_id is not None:
        cur.execute(
            "SELECT specialist_id, name_canonical, hub_name, city_code, doj, status, "
            "       hmo_name, employment_type, leaver_date "
            "FROM specialist.master WHERE specialist_id = %s",
            (specialist_id,),
        )
        e = cur.fetchone()
        if e:
            specialist = {
                "specialist_id": e[0],
                "name": e[1],
                "hub": e[2],
                "city_code": e[3],
                "doj": e[4],
                "status": e[5],
                "hmo": e[6],
                "employment_type": e[7],
                "leaver_date": e[8],
            }

    # --- event history (last 50, last 90d)
    event_history: list[dict[str, Any]] = []
    if specialist_id is not None:
        cur.execute(
            "SELECT event_type, event_subtype, event_date, payload, source "
            "FROM specialist.event "
            "WHERE specialist_id = %s AND event_date > NOW() - INTERVAL '90 days' "
            "ORDER BY event_date DESC LIMIT 50",
            (specialist_id,),
        )
        for r in cur.fetchall():
            event_history.append(
                {
                    "event_type": r[0],
                    "event_subtype": r[1],
                    "event_date": r[2],
                    "payload": r[3] or {},
                    "source": r[4],
                }
            )

    # --- transcript
    transcript = None
    cur.execute(
        "SELECT transcript_id, raw_text_redacted, language, confidence "
        "FROM TelephonyProvider.transcript WHERE queue_id = %s "
        "ORDER BY transcribed_at DESC LIMIT 1",
        (case_id,),
    )
    t = cur.fetchone()
    if t:
        transcript = {
            "transcript_id": t[0],
            "text": t[1],  # already PII-redacted by stt_worker
            "language": t[2],
            "confidence": t[3],
        }

    # --- extraction
    extraction = None
    cur.execute(
        "SELECT extraction_id, violation_domain, violation_specific, type_of_issue, "
        "       iap_action, summary, customer_quote, confidence_overall, "
        "       voc_category, voc_subcategory, matched_rule_id, severity_within_step "
        "FROM nps.extraction WHERE queue_id = %s ORDER BY extracted_at DESC LIMIT 1",
        (case_id,),
    )
    x = cur.fetchone()
    if x:
        extraction = {
            "extraction_id": x[0],
            "violation_domain": x[1],
            "violation_specific": x[2],
            "type_of_issue": x[3],
            "iap_action": x[4],
            "summary": x[5],
            "customer_quote": x[6],
            "confidence_overall": x[7],
            "voc_category": x[8],
            "voc_subcategory": x[9],
            "matched_rule_id": x[10],
            "severity_within_step": x[11],
        }

    # --- voc.complaint history (this customer + this specialist, last 90d)
    voc_complaints: list[dict[str, Any]] = []
    if queue.get("customer_phone") or specialist_id is not None:
        cur.execute(
            "SELECT complaint_id, date, category, subcategory, complaint_summary, "
            "       complaint_details, status "
            "FROM voc.complaint "
            "WHERE (specialist_id = %s OR ticket_id = %s) "
            "  AND date > CURRENT_DATE - INTERVAL '90 days' "
            "ORDER BY date DESC LIMIT 20",
            (specialist_id, request_id),
        )
        for r in cur.fetchall():
            voc_complaints.append(
                {
                    "complaint_id": r[0],
                    "date": r[1],
                    "category": r[2],
                    "subcategory": r[3],
                    "summary": r[4],
                    "details": r[5],
                    "status": r[6],
                }
            )

    # --- scorecard (timing + VPP signals)
    scorecard = None
    if request_id and specialist_id is not None:
        cur.execute(
            "SELECT request_id, scheduled_at, arrived_time, vpp_scale_value, "
            "       vpp_pain_flag, vpp_hematoma_flag, collection_type "
            "FROM specialist.scorecard "
            "WHERE request_id = %s AND specialist_id = %s LIMIT 1",
            (request_id, specialist_id),
        )
        s = cur.fetchone()
        if s:
            scorecard = {
                "request_id": s[0],
                "scheduled_at": s[1],
                "arrived_time": s[2],
                "vpp_scale_value": s[3],
                "vpp_pain_flag": s[4],
                "vpp_hematoma_flag": s[5],
                "collection_type": s[6],
            }

    # --- investigation notes (associate context)
    investigation_notes: list[dict[str, Any]] = []
    if request_id:
        cur.execute(
            "SELECT note_body, editor_email, created_at "
            "FROM workbench.investigation_note "
            "WHERE ticket_id = %s ORDER BY created_at DESC LIMIT 10",
            (request_id,),
        )
        for r in cur.fetchall():
            investigation_notes.append(
                {
                    "text": r[0],
                    "author": r[1],
                    "created_at": r[2],
                }
            )

    return CaseInputs(
        case_id=case_id,
        queue=queue,
        specialist=specialist,
        event_history=event_history,
        transcript=transcript,
        extraction=extraction,
        voc_complaints=voc_complaints,
        scorecard=scorecard,
        investigation_notes=investigation_notes,
    )


# ---------------------------------------------------------------------------
# gather_inputs_from_voc_case — M16 bridge variant (additive, keyed on
# voc_complaints.case.voc_case_id rather than nps.callback_queue.queue_id)
# ---------------------------------------------------------------------------


def _safe_select(cur, sql: str, params: tuple) -> list[tuple]:
    """Run a SELECT but swallow grant / permission-denied / missing-table errors.

    Returns rows on success, [] on any permission-denied / missing-relation error.
    Logs a warning so the bridge can still see the gap without aborting synthesis.

    Per spec §"Input gathering (M16-native)" — graceful degradation across
    enrichment surfaces so a single missing grant doesn't kill the synthesis.
    """
    try:
        cur.execute(sql, params)
        return cur.fetchall()
    except Exception as e:  # noqa: BLE001 — broad on purpose; psycopg sub-classes
        # rollback the failed statement so the txn keeps going on remaining selects.
        try:
            cur.connection.rollback()
        except Exception:  # pragma: no cover
            pass
        logger.warning(
            "gather_inputs_from_voc_case_safe_select_failed",
            extra={"sql_head": sql.strip().split("\n", 1)[0][:120], "error": str(e)[:200]},
        )
        return []


def gather_inputs_from_voc_case(voc_case_id: int, pg_conn) -> CaseInputs:
    """M16 bridge variant of gather_inputs. Pulls all synthesis inputs from
    Postgres keyed on `voc_complaints.case.voc_case_id` (not nps queue_id).

    Pure read. Caller controls TX context. Permission-denied on any single
    enrichment surface is logged + skipped (synthesis degrades gracefully on
    partial data per pre-mortem). voc_case_id-not-found is hard-fail (ValueError).

    Returns CaseInputs with the existing dataclass shape — per-source data
    slotted into the appropriate fields:
      - queue        ← voc_complaints.case row (synthesized "queue-like" dict)
      - specialist       ← specialist_360.identity (if specialist_id non-null)
      - transcript   ← TelephonyProvider.transcript (if matched via request_id)
      - extraction   ← per-source LLM extraction (adhoc / nps_flagged / social)
      - event_history← case_action history + customer order_patient_safe
      - voc_complaints← same-specialist 90d case history
      - scorecard    ← NULL (legacy nps-only; M16 doesn't have a direct equivalent)
      - investigation_notes ← case_action notes (last 20)
      - call_summaries ← cdr.call_summary_llm phone-matched rows (mig 173 —
        the on-demand fetch-calls chain's output; newest 5 since received_at)
    """
    cur = pg_conn.cursor()

    # --- root case row (load-bearing)
    cur.execute(
        "SELECT voc_case_id, source, source_pk, request_id, customer_id, "
        "       specialist_id, received_at, voc_category, voc_subcategory, "
        "       summary, sentiment, flagged_reasons, pipeline_status, "
        "       city, channel, complaint_source_label "
        "FROM voc_complaints.case WHERE voc_case_id = %s",
        (voc_case_id,),
    )
    case_row = cur.fetchone()
    if not case_row:
        raise ValueError(f"voc_case_id {voc_case_id} not found in voc_complaints.case")
    (
        _vc_id,
        source,
        source_pk,
        request_id,
        customer_id,
        specialist_id,
        received_at,
        voc_category,
        voc_subcategory,
        summary,
        sentiment,
        flagged_reasons,
        pipeline_status,
        city,
        channel,
        complaint_source_label,
    ) = case_row

    # Synthesize a queue-like dict so the existing serialize/prompt path
    # (which reads inputs.queue.*) keeps working unchanged.
    queue = {
        "queue_id": voc_case_id,
        "specialist_id": specialist_id,
        "request_id": request_id,
        "status": pipeline_status,
        "customer_phone": None,  # M16 case does not store raw PII
        "nps": None,  # filled below from nps.response if source matches
        "is_vpp": None,
        "scheduled_at": None,
        "inserted_at": received_at,
        # M16-specific signals (consumed by future prompt enhancements; the
        # legacy serializer ignores unknown keys — safe forward-compat).
        "voc_case_id": voc_case_id,
        "source": source,
        "source_pk": source_pk,
        "city": city,
        "channel": channel,
        "complaint_source_label": complaint_source_label,
        "flagged_reasons": list(flagged_reasons or []),
        "voc_category": voc_category,
        "voc_subcategory": voc_subcategory,
        "case_summary": summary,
        "case_sentiment": sentiment,
    }

    # --- specialist_360.identity (preferred over specialist.master for M16)
    specialist: Optional[dict[str, Any]] = None
    if specialist_id is not None:
        rows = _safe_select(
            cur,
            "SELECT specialist_id, emp_id, name, mobile_last4, hub_id, role_type, status "
            "FROM specialist_360.identity WHERE specialist_id = %s",
            (specialist_id,),
        )
        if rows:
            e = rows[0]
            specialist = {
                "specialist_id": e[0],
                "emp_id": e[1],
                "name": e[2],
                "mobile_last4": e[3],
                "hub": e[4],  # hub_id; existing serializer expects 'hub'
                "city_code": None,  # not stored in identity; left None
                "role_type": e[5],
                "status": e[6],
                # Legacy fields the existing serializer touches — populate as None
                "doj": None,
                "hmo": None,
                "employment_type": None,
                "leaver_date": None,
            }

    # --- customer_360 (lifetime + last 5 orders)
    customer_orders: list[dict[str, Any]] = []
    if customer_id is not None:
        cust_rows = _safe_select(
            cur,
            "SELECT customer_id, mobile_last4, age_bucket, lifetime_orders "
            "FROM customer_360.customer_safe WHERE customer_id = %s",
            (customer_id,),
        )
        if cust_rows:
            c = cust_rows[0]
            queue["customer"] = {
                "customer_id": c[0],
                "mobile_last4": c[1],
                "age_bucket": c[2],
                "lifetime_orders": c[3],
            }
        order_rows = _safe_select(
            cur,
            "SELECT request_id, age_bucket, test_count, pincode_prefix "
            "FROM customer_360.order_patient_safe WHERE customer_id = %s "
            "LIMIT 5",
            (customer_id,),
        )
        for r in order_rows:
            customer_orders.append(
                {
                    "request_id": r[0],
                    "age_bucket": r[1],
                    "test_count": r[2],
                    "pincode_prefix": r[3],
                }
            )

    # --- request_journey (last 50 events, single request)
    journey_rows: list[dict[str, Any]] = []
    if request_id is not None:
        rows = _safe_select(
            cur,
            "SELECT event_type, event_subtype, event_at, payload, event_source "
            "FROM request_journey.journey WHERE request_id = %s "
            "ORDER BY event_at LIMIT 50",
            (request_id,),
        )
        for r in rows:
            journey_rows.append(
                {
                    "event_type": r[0],
                    "event_subtype": r[1],
                    "event_date": r[2],
                    "payload": r[3] or {},
                    "source": r[4],
                }
            )

    # --- TelephonyProvider call summary + transcript (via request_id)
    transcript: Optional[dict[str, Any]] = None
    if request_id is not None:
        rows = _safe_select(
            cur,
            "SELECT cs.summary_text, cs.sentiment, cs.next_action_hint, "
            "       cs.confidence, t.transcript_redacted_text, t.transcript_id, "
            "       t.language "
            "FROM TelephonyProvider.call_summary cs "
            "JOIN TelephonyProvider.transcript t ON t.transcript_id = cs.transcript_id "
            "WHERE cs.request_id = %s LIMIT 1",
            (request_id,),
        )
        if rows:
            r = rows[0]
            transcript = {
                "transcript_id": r[5],
                "text": r[4],
                "language": r[6],
                "confidence": r[3],
                # M16 enrichments — surfaced into queue dict for prompt assembly
                "summary_text": r[0],
                "TelephonyProvider_sentiment": r[1],
                "next_action_hint": r[2],
            }

    # --- CDR callback call-summaries (cdr.call_summary_llm via phone match)
    # The on-demand fetch-calls chain (mig 173) transcribes + summarizes calls
    # into cdr.* — keyed on import_row_id, NOT request_id, so the TelephonyProvider.*
    # lookup above never sees them. Phone resolution mirrors
    # routes_call_attempts: nps.callback_queue by request_id, customer_360
    # fallback by customer_id. Window: calls at/after the case was received.
    call_summaries: list[dict[str, Any]] = []
    case_phone: Optional[str] = None
    if request_id is not None:
        rows = _safe_select(
            cur,
            "SELECT customer_phone FROM nps.callback_queue "
            "WHERE request_id = %s AND customer_phone IS NOT NULL "
            "ORDER BY inserted_at DESC, queue_id DESC LIMIT 1",
            (request_id,),
        )
        if rows and rows[0][0]:
            case_phone = str(rows[0][0])
    if case_phone is None and customer_id is not None:
        rows = _safe_select(
            cur,
            "SELECT customer_mobile_e164 FROM customer_360.customer WHERE customer_id = %s",
            (customer_id,),
        )
        if rows and rows[0][0]:
            case_phone = str(rows[0][0])
    if case_phone is not None:
        rows = _safe_select(
            cur,
            "SELECT cr.call_started_at, cs.summary_text, cs.call_outcome, "
            "       cs.customer_sentiment, cs.key_issues "
            "FROM cdr.import_row cr "
            "JOIN cdr.call_summary_llm cs ON cs.import_row_id = cr.import_row_id "
            "WHERE cr.customer_phone = %s "
            "  AND cr.call_started_at >= %s "
            "ORDER BY cr.call_started_at DESC LIMIT 5",
            (case_phone, received_at),
        )
        for r in rows:
            call_summaries.append(
                {
                    "at": r[0],
                    "summary_text": r[1],
                    "call_outcome": r[2],
                    "customer_sentiment": r[3],
                    "key_issues": r[4],
                }
            )

    # --- per-source enrichment → extraction-shaped dict
    extraction: Optional[dict[str, Any]] = None
    if source == "nps_flagged" and source_pk is not None:
        rows = _safe_select(
            cur,
            "SELECT request_id, nps_score, comment, is_painful, "
            "       is_grooming_fail, completed_at "
            "FROM nps.response_live WHERE feedback_uuid = %s",
            (source_pk,),
        )
        if rows:
            r = rows[0]
            queue["nps"] = r[1]
            queue["is_painful"] = r[3]
            queue["is_grooming_fail"] = r[4]
            queue["scheduled_at"] = r[5]
            extraction = {
                "extraction_id": None,
                "violation_domain": voc_category,
                "violation_specific": voc_subcategory,
                "type_of_issue": None,
                "iap_action": None,
                "summary": r[2],
                "customer_quote": r[2],
                "confidence_overall": None,
                "voc_category": voc_category,
                "voc_subcategory": voc_subcategory,
                "matched_rule_id": None,
                "severity_within_step": None,
                "source_kind": "nps_flagged",
            }
    elif source == "social" and source_pk is not None:
        rows = _safe_select(
            cur,
            "SELECT message_text, sentiment, post_url, posted_at, channel " "FROM social.post WHERE message_id = %s",
            (source_pk,),
        )
        if rows:
            r = rows[0]
            extraction = {
                "extraction_id": None,
                "violation_domain": voc_category,
                "violation_specific": voc_subcategory,
                "type_of_issue": None,
                "iap_action": None,
                "summary": r[0],
                "customer_quote": r[0],
                "confidence_overall": None,
                "voc_category": voc_category,
                "voc_subcategory": voc_subcategory,
                "matched_rule_id": None,
                "severity_within_step": None,
                "source_kind": "social",
                "post_url": r[2],
                "posted_at": r[3],
                "channel": r[4],
                "sentiment": r[1],
            }
    elif source == "adhoc" and source_pk is not None:
        rows = _safe_select(
            cur,
            "SELECT raw_content, llm_category, llm_subcategory, "
            "       llm_sentiment, channel, image_urls "
            "FROM adhoc.complaint WHERE complaint_id::text = %s",
            (source_pk,),
        )
        if rows:
            r = rows[0]
            extraction = {
                "extraction_id": None,
                "violation_domain": r[1],
                "violation_specific": r[2],
                "type_of_issue": None,
                "iap_action": None,
                "summary": r[0],
                "customer_quote": r[0],
                "confidence_overall": None,
                "voc_category": r[1] or voc_category,
                "voc_subcategory": r[2] or voc_subcategory,
                "matched_rule_id": None,
                "severity_within_step": None,
                "source_kind": "adhoc",
                "sentiment": r[3],
                "channel": r[4],
                "image_urls": list(r[5] or []),
            }

    # --- freshdesk_recent (customer-scoped, last 5)
    freshdesk_rows: list[dict[str, Any]] = []
    if customer_id is not None:
        rows = _safe_select(
            cur,
            "SELECT subject, status, category, status_changed_at, body_excerpt "
            "FROM freshdesk_recent.interaction WHERE customer_id = %s "
            "ORDER BY status_changed_at DESC LIMIT 5",
            (customer_id,),
        )
        for r in rows:
            freshdesk_rows.append(
                {
                    "subject": r[0],
                    "status": r[1],
                    "category": r[2],
                    "status_changed_at": r[3],
                    "body_excerpt": r[4],
                }
            )

    # --- case_action history (last 20, this case)
    case_actions: list[dict[str, Any]] = []
    rows = _safe_select(
        cur,
        "SELECT action_type, action_at, actor, notes "
        "FROM voc_complaints.case_action WHERE voc_case_id = %s "
        "ORDER BY action_at DESC LIMIT 20",
        (voc_case_id,),
    )
    for r in rows:
        case_actions.append(
            {
                "action_type": r[0],
                "action_at": r[1],
                "actor": r[2],
                "notes": r[3],
            }
        )

    # --- same-specialist 90d case history (excluding this case)
    voc_complaints: list[dict[str, Any]] = []
    if specialist_id is not None:
        rows = _safe_select(
            cur,
            "SELECT voc_case_id, voc_category, voc_subcategory, "
            "       received_at, summary "
            "FROM voc_complaints.case "
            "WHERE specialist_id = %s AND voc_case_id != %s "
            "  AND received_at > NOW() - INTERVAL '90 days' "
            "ORDER BY received_at DESC LIMIT 10",
            (specialist_id, voc_case_id),
        )
        for r in rows:
            voc_complaints.append(
                {
                    "complaint_id": r[0],
                    "date": r[3],
                    "category": r[1],
                    "subcategory": r[2],
                    "summary": r[4],
                    "details": None,
                    "status": None,
                }
            )

    # event_history pseudo-feed: case_action audit-trail + journey events.
    # The legacy serializer reads inputs.event_history; we union the two
    # M16 sources so it has something to render. Order: case_actions newest-first,
    # then journey events newest-first (truncated to 50 total).
    event_history: list[dict[str, Any]] = []
    for a in case_actions[:25]:
        event_history.append(
            {
                "event_type": a["action_type"],
                "event_subtype": None,
                "event_date": a["action_at"],
                "payload": {"actor": a["actor"], "notes": a["notes"]},
                "source": "case_action",
            }
        )
    for j in journey_rows[:25]:
        event_history.append(j)

    # investigation_notes pseudo-feed: pull notes-bearing case_action rows.
    investigation_notes: list[dict[str, Any]] = []
    for a in case_actions:
        if a.get("notes"):
            investigation_notes.append(
                {
                    "text": a["notes"],
                    "author": a["actor"],
                    "created_at": a["action_at"],
                }
            )
        if len(investigation_notes) >= 10:
            break

    # Surface freshdesk + customer-orders inside queue so future serialize
    # passes can pick them up. The legacy serializer ignores unknown keys.
    if freshdesk_rows:
        queue["freshdesk_recent"] = freshdesk_rows
    if customer_orders:
        queue["customer_orders"] = customer_orders

    return CaseInputs(
        case_id=voc_case_id,
        queue=queue,
        specialist=specialist,
        event_history=event_history,
        transcript=transcript,
        extraction=extraction,
        voc_complaints=voc_complaints,
        scorecard=None,
        investigation_notes=investigation_notes,
        call_summaries=call_summaries,
    )


# ---------------------------------------------------------------------------
# Tool schema (Sonnet tool-use)
# ---------------------------------------------------------------------------


def _build_tool_def() -> dict[str, Any]:
    """Schema mirrors CaseSummaryLLMOutput Pydantic model."""
    return {
        "name": _TOOL_NAME,
        "description": (
            "Synthesize a case summary from all available inputs (transcript + "
            "extraction + specialist profile + history + complaint records + CoC matches). "
            "Anchor synthesis_text on 5 points: context · what happened · what failed "
            "· pattern · recommendation. synthesis_action is the 1-line top-card lead."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "synthesis_action": {
                    "type": "string",
                    "minLength": 10,
                    "maxLength": 200,
                    "description": (
                        "1-line imperative recommended action. The TOP-CARD lead — "
                        "what the VoC associate should do next. Example: "
                        "'Issue BIP for repeat Multiple-Prick (3+) — FieldSpecialist Sample A · ₹1000.'"
                    ),
                },
                "synthesis_text": {
                    "type": "string",
                    "minLength": 50,
                    "maxLength": 4000,
                    "description": (
                        "Markdown narrative anchored on 5 points: context, what happened, "
                        "what failed, pattern, recommendation. ~3-6 short paragraphs."
                    ),
                },
                "synthesis_confidence": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "description": "Confidence in synthesis. <0.7 triggers capture-issue review.",
                },
                "synthesis_severity": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5,
                    "description": "1=minor, 5=safety/legal/integrity. Anchor: customer harm.",
                },
                "voc_category": {
                    "type": "string",
                    "enum": list(VocCategory.values()),
                    "description": "OMIT if no category fits cleanly.",
                },
                "voc_subcategory": {
                    "type": "string",
                    "enum": all_subcategory_strings(),
                    "maxLength": 200,
                    "description": "Verbatim from voc_taxonomy.yaml allowlist.",
                },
                "rationale": {
                    "type": "string",
                    "maxLength": 1000,
                    "description": "Brief justification for synthesis_action + severity pick.",
                },
            },
            "required": [
                "synthesis_action",
                "synthesis_text",
                "synthesis_confidence",
                "synthesis_severity",
                "rationale",
            ],
        },
    }


# ---------------------------------------------------------------------------
# Prompt assembly — system prompt cached, user message per-call
# ---------------------------------------------------------------------------


_SYSTEM_PROMPT_HEADER = (
    "You are the Case Summary Synthesizer for Northstar Operations' Voice-of-Customer "
    "Control Tower.\n\n"
    "Your reader is a VoC associate (SupportAgentA, SupportAgentB, SupportAgentC, QualityLead, etc.) who "
    "triages 50-100 cases/day. They are domain experts, not data analysts. They need "
    "to see the synthesis + the action FIRST so they can decide in 5 seconds, not 5 "
    "minutes.\n\n"
    "Anchors — synthesis_text MUST cover these 5 points in this order, as markdown "
    "headings:\n"
    "  ## Context — who (FieldSpecialist + customer), when, where (hub/city), nature of visit\n"
    "  ## What happened — customer's experience in their own framing\n"
    "  ## What failed — root-cause hypothesis (procedure/SOP/communication/integrity)\n"
    "  ## Pattern — is this one-off or persona-consistent? Use event_history\n"
    "  ## Recommendation — concrete next step (matches synthesis_action)\n\n"
    "Hard rules:\n"
    "  - Use the synthesize_case_summary tool — no free-form text.\n"
    "  - synthesis_action is the lead — imperative voice, 1 line, action verb first.\n"
    "  - Customer harm anchors severity; not just SOP-breach severity.\n"
    "  - Auto-escalate severity to 5 if matched failure_point is [FATAL]-marked.\n"
    "  - voc_subcategory MUST be verbatim from the allowlist for picked category.\n"
    "  - If category doesn't fit cleanly, OMIT both voc_* fields rather than invent.\n"
    "  - Never invent metrics. Only state numbers / dates / names that appear in inputs.\n"
    "  - Mask any residual PII in customer_quote-style direct quotes as [REDACTED].\n\n"
    "Use extended thinking to reason carefully about ambiguous integrity-tier signals "
    "(sexual harassment, theft, fraud) and multi-language transcripts.\n\n"
    "Below is the canonical VoC taxonomy:\n\n"
)


def _build_system_prompt() -> str:
    """Stable across calls — cached via cache_control: ephemeral."""
    return _SYSTEM_PROMPT_HEADER + format_for_llm_prompt()


def _serialize_inputs_for_prompt(inputs: CaseInputs) -> str:
    """Convert CaseInputs → structured user message. Per-call (NOT cached)."""
    parts: list[str] = []
    parts.append(f"## Case ID: {inputs.case_id}")
    parts.append(f"Request ID: {inputs.queue.get('request_id') or '—'}")
    parts.append(f"Queue status: {inputs.queue.get('status') or '—'}")
    parts.append(f"NPS: {inputs.queue.get('nps')} · is_vpp: {inputs.queue.get('is_vpp')}")
    parts.append("")

    # FieldSpecialist profile
    if inputs.specialist:
        e = inputs.specialist
        tenure_days = (datetime.now(tz=timezone.utc).date() - e["doj"]).days if e.get("doj") else None
        parts.append("## FieldSpecialist")
        parts.append(f"  Name: {e.get('name')}")
        parts.append(f"  Hub: {e.get('hub')} ({e.get('city_code')})")
        parts.append(f"  Tenure: {tenure_days} days · Status: {e.get('status')}")
        parts.append(f"  Employment: {e.get('employment_type')} · HMO: {e.get('hmo')}")
        if e.get("leaver_date"):
            parts.append(f"  LEAVER as of: {e['leaver_date']}")
        parts.append("")

    # Event history (compressed)
    if inputs.event_history:
        parts.append(f"## FieldSpecialist event history (last {len(inputs.event_history)}, 90d)")
        for ev in inputs.event_history[:25]:
            parts.append(
                f"  {ev['event_date']} · {ev['event_type']}"
                + (f"/{ev['event_subtype']}" if ev.get("event_subtype") else "")
                + (f" · {json.dumps(ev['payload'], default=str)[:120]}" if ev.get("payload") else "")
            )
        parts.append("")

    # Transcript
    if inputs.transcript and inputs.transcript.get("text"):
        parts.append(f"## Call transcript (language: {inputs.transcript.get('language')})")
        parts.append("```")
        parts.append(str(inputs.transcript["text"])[:4000])
        parts.append("```")
        parts.append("")

    # Existing extraction (LLM's prior pass)
    if inputs.extraction:
        x = inputs.extraction
        parts.append("## Prior LLM extraction")
        parts.append(f"  violation: {x.get('violation_domain')} / {x.get('violation_specific')}")
        parts.append(f"  type: {x.get('type_of_issue')} · iap: {x.get('iap_action')}")
        parts.append(f"  voc: {x.get('voc_category')} / {x.get('voc_subcategory')}")
        parts.append(f"  summary: {x.get('summary')}")
        if x.get("customer_quote"):
            parts.append(f"  quote: {x.get('customer_quote')}")
        parts.append(f"  confidence: {x.get('confidence_overall')} · matched_rule: {x.get('matched_rule_id')}")
        parts.append("")

    # VOC complaint history
    if inputs.voc_complaints:
        parts.append(f"## VoC complaint history ({len(inputs.voc_complaints)} in 90d)")
        for c in inputs.voc_complaints[:10]:
            parts.append(
                f"  {c['date']} · {c.get('category')}/{c.get('subcategory')} · "
                f"{(c.get('summary') or c.get('details') or '')[:100]}"
            )
        parts.append("")

    # Scorecard timing
    if inputs.scorecard:
        s = inputs.scorecard
        parts.append("## Scorecard / VPP signals")
        parts.append(f"  scheduled: {s.get('scheduled_at')} · arrived: {s.get('arrived_time')}")
        parts.append(
            f"  VPP scale: {s.get('vpp_scale_value')} · "
            f"pain_flag: {s.get('vpp_pain_flag')} · hematoma: {s.get('vpp_hematoma_flag')}"
        )
        parts.append("")

    # CDR callback summaries (mig 173 on-demand fetch-calls output)
    if inputs.call_summaries:
        parts.append(f"## Callback call summaries ({len(inputs.call_summaries)}, newest first)")
        for cs in inputs.call_summaries[:5]:
            issues = cs.get("key_issues") or []
            issues_str = ", ".join(str(i) for i in issues) if isinstance(issues, list) else str(issues)
            parts.append(
                f"  {cs.get('at')} · outcome: {cs.get('call_outcome')} · "
                f"sentiment: {cs.get('customer_sentiment')}" + (f" · issues: {issues_str}" if issues_str else "")
            )
            parts.append(f"  {(cs.get('summary_text') or '')[:600]}")
        parts.append("")

    # Investigation notes
    if inputs.investigation_notes:
        parts.append(f"## Associate investigation notes ({len(inputs.investigation_notes)})")
        for n in inputs.investigation_notes[:5]:
            parts.append(f"  [{n.get('author')}] {(n.get('text') or '')[:200]}")
        parts.append("")

    parts.append(
        "Synthesize the case using the synthesize_case_summary tool. Anchor on "
        "the 5 points (context · what happened · what failed · pattern · "
        "recommendation). Lead with synthesis_action."
    )
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# synthesize — main entry point (LLM call)
# ---------------------------------------------------------------------------


def synthesize(
    inputs: CaseInputs,
    anthropic_client: Any,
    version: int = 1,
    edited_by: str = _SOURCE_TAG,
) -> CaseSummaryRecord:
    """Call Sonnet 4.6 + extended thinking + prompt caching to produce a
    CaseSummaryRecord for `inputs`.

    Args:
      inputs: CaseInputs gathered via gather_inputs()
      anthropic_client: an anthropic.Anthropic instance (injected for testing)
      version: append-only version number (caller computes via SELECT MAX+1)
      edited_by: 'system:case-summary-api' for LLM-generated; user email for
                 associate edits (associate edits don't typically call this
                 function — they go through the API edit path)

    Returns CaseSummaryRecord ready for INSERT into workbench.case_summary.

    Raises:
      ValueError: malformed LLM response (no tool_use block)
      anthropic.APIError: upstream LLM error (caller handles fallback)

    Cost-discipline: system prompt is cached via cache_control: ephemeral.
    First call writes cache (~$0.020); subsequent within-5-min reads at 0.1×
    input rate (~$0.001).
    """
    user_msg = _serialize_inputs_for_prompt(inputs)
    system_prompt = _build_system_prompt()

    # DESCRIPTIVE — caching only, no batching
    # Each case summary is a multi-paragraph narrative synthesised from a unique
    # set of signals; batching multiple cases per call risks cross-contamination
    # (evidence from case A bleeds into case B's narrative). One call per case.
    # Prompt caching (cache_control: ephemeral on system block) is still applied
    # per the LLM cost-engineering doctrine (Lever 1 always-on).
    # See: ~/.claude/rules/llm-cost-engineering.md §exception(descriptive-output)
    #
    # NOTE: extended thinking + tool_choice={"type":"any"} rejected by API
    # (as of 2026-05). With thinking enabled, tool_choice must be "auto" —
    # the system prompt instructs the model to always call the tool, and
    # extended thinking makes compliance reliable.
    resp = anthropic_client.messages.create(
        model=_MODEL_ID,
        max_tokens=_MAX_TOKENS,
        thinking={"type": "enabled", "budget_tokens": _THINKING_BUDGET},
        system=[
            {
                "type": "text",
                "text": system_prompt,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[_build_tool_def()],
        tool_choice={"type": "auto"},
        messages=[{"role": "user", "content": user_msg}],
    )

    # Parse tool_use block (skip thinking blocks if present)
    tool_input: Optional[dict[str, Any]] = None
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and block.name == _TOOL_NAME:
            tool_input = block.input
            break
    if tool_input is None:
        raise ValueError(f"Sonnet did not call {_TOOL_NAME} tool for case_id {inputs.case_id}")

    # Validate via Pydantic (catches enum / bound violations)
    llm_out = CaseSummaryLLMOutput(**tool_input)

    # Normalize voc taxonomy (defence-in-depth — Pydantic enum already enforced)
    cat_str = llm_out.voc_category.value if llm_out.voc_category else None
    cat_norm, sub_norm = normalize_to_canonical(cat_str, llm_out.voc_subcategory)

    # Fatal-pair auto-escalation (Principle 2 trust gradient)
    severity = llm_out.synthesis_severity
    if is_fatal(cat_norm, sub_norm) and severity < 5:
        severity = 5

    # Residual-PII scan on synthesis_text + synthesis_action (parity with extractor)
    residual_action = detect_residual(llm_out.synthesis_action) if llm_out.synthesis_action else []
    residual_text = detect_residual(llm_out.synthesis_text) if llm_out.synthesis_text else []
    residual_extras: dict[str, Any] = {}
    if residual_action:
        residual_extras["residual_pii_action"] = residual_action
    if residual_text:
        residual_extras["residual_pii_text"] = residual_text

    # Cost computation (cache-aware)
    tokens_in = getattr(resp.usage, "input_tokens", 0) if resp.usage else 0
    tokens_out = getattr(resp.usage, "output_tokens", 0) if resp.usage else 0
    cache_read = getattr(resp.usage, "cache_read_input_tokens", 0) if resp.usage else 0
    cache_write = getattr(resp.usage, "cache_creation_input_tokens", 0) if resp.usage else 0
    cost = estimate_sonnet_cost(
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
    )

    extra_payload: dict[str, Any] = {
        "rationale": llm_out.rationale,
        "fatal_auto_escalated": is_fatal(cat_norm, sub_norm) and llm_out.synthesis_severity < 5,
        **residual_extras,
    }

    return CaseSummaryRecord(
        case_id=inputs.case_id,
        version=version,
        synthesis_text=llm_out.synthesis_text,
        synthesis_action=llm_out.synthesis_action,
        synthesis_confidence=llm_out.synthesis_confidence,
        synthesis_severity=severity,
        voc_category=cat_norm,
        voc_subcategory=sub_norm,
        is_llm_generated=True,
        edited_by=edited_by,
        edited_at=datetime.now(tz=timezone.utc),
        llm_model=_MODEL_ID,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cost_usd=cost,
        diff_summary=None,  # version=1 has no prior; caller computes for v≥2
        extra=extra_payload,
    )


# ---------------------------------------------------------------------------
# Fallback — degraded synthesis from extraction.summary (per pre-mortem)
# ---------------------------------------------------------------------------


def fallback_from_extraction(inputs: CaseInputs, version: int = 1) -> Optional[CaseSummaryRecord]:
    """Degraded path when Sonnet is unavailable / fails: build a minimal
    CaseSummaryRecord from extraction.summary + the prior extraction's voc fields.

    Returns None if there's no extraction to fall back on.
    Per pre-mortem #5 mitigation: if edit-rate stays > 40%, this is also the
    safe-mode the operator can manually flip to.
    """
    if not inputs.extraction:
        return None
    x = inputs.extraction
    summary = x.get("summary") or "(no extraction summary available)"
    action = (
        f"Review extraction (extraction_id={x.get('extraction_id')}). "
        f"Recommended IAP: {x.get('iap_action') or 'unknown'}."
    )
    return CaseSummaryRecord(
        case_id=inputs.case_id,
        version=version,
        synthesis_text=str(summary)[:2000],
        synthesis_action=action[:200],
        synthesis_confidence=float(x.get("confidence_overall") or 0.0),
        synthesis_severity=None,
        voc_category=x.get("voc_category"),
        voc_subcategory=x.get("voc_subcategory"),
        is_llm_generated=False,  # fallback is NOT a synthesis call
        edited_by="system:fallback-from-extraction",
        edited_at=datetime.now(tz=timezone.utc),
        llm_model=None,
        diff_summary=None,
        extra={"fallback_reason": "sonnet_unavailable_or_fallback_mode"},
    )
