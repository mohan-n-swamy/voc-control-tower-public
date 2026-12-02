"""Three-hourly, two-phase Anthropic Batch worker for case dossiers (066 CR23)."""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

import typer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.lib.dossier_revision import dossier_custom_id, dossier_revision_hash
from src.lib.pii_scrubber import detect_residual, scrub
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging

# DESCRIPTIVE — caching only, no multi-case batching-in-prompt.
# Batch API contains one independent request per case; it never combines case narratives.

log = logging.getLogger("case_dossier_synth")
app = typer.Typer(name="case-dossier-synth", add_completion=False, no_args_is_help=True)


@app.callback()
def _root() -> None:
    """Submit or retrieve case-dossier Batch work."""


_ADVISORY_LOCK_KEY = 827
_MODEL = "claude-sonnet-4-6"
_MAX_INPUT_CHARS = 24_000
_MAX_OUTPUT_TOKENS = 600
# Conservative Batch upper bound for 24k-char dossier + cached system/schema + 600 output.
# Intentionally exceeds expected ~$0.0125/case so admission cannot overshoot the hard cap.
_RESERVED_COST_USD = Decimal("0.060000")
_DEFAULT_DAILY_BUDGET_USD = Decimal("50")
_SOURCE = "dossier_synth"

_NEXT_ACTIONS = ["no_action", "capa_trigger", "callback", "escalate", "wrong_person"]
_FACTORS = ["process", "training", "people", "equipment", "communication", "external", "systemic"]

SYSTEM_PROMPT = """You synthesize one NorthstarOps Voice-of-Customer case dossier for an
investigator. The dossier is an evidence map, not a verdict and not customer-facing copy. Use
only supplied evidence. Emit exactly one emit_case_dossier tool call and no prose outside it.

EVIDENCE DISCIPLINE
Treat the canonical case row as the identity and workflow spine, but never assume it is complete.
Actions are an audit chronology. Redacted transcripts are primary evidence for what was said.
Call summaries, ticket labels, categories, and prior summaries are secondary interpretations and
may be wrong. Freshdesk text is a customer/agent narrative, not proof of operational causality.
Prior cases provide context only; never copy a cause or disposition from them into the current
case. When sources conflict, state the conflict and prefer the more direct, more recent evidence.
Do not merge facts from different cases, calls, customers, or tickets. Missing evidence stays
missing. Silence is not confirmation. An absent event does not prove an event did not happen.

BLUF AND CHRONOLOGY
Open summary_text with a compact BLUF answering: what failed or concerned the customer, current
impact, and the most important unresolved next step. Follow with a chronological account using
dates/times when present. Separate customer allegation, staff statement, system event, and
investigator note. Distinguish completed action from promised action and proposed action. A status
label such as resolved or closed does not prove the customer experienced resolution. A call
attempt is not a completed conversation. A generated summary is not a transcript. If the record
does not establish outcome, say outcome is unverified.

CAUSALITY
Do not assert root cause from correlation, sequence, category, sentiment, or one person's guess.
Use causal language only when the evidence directly supports it. Prefer wording such as
"evidence indicates", "the customer reported", "the audit trail records", or "cause remains
unconfirmed". Do not convert a suggested factor tag into a proven cause. Repeated symptoms may
justify a systemic hypothesis, but label it as a hypothesis requiring RCA. Never infer clinical
facts, test accuracy, medical harm, intent, misconduct, fraud, liability, or policy breach unless
the supplied evidence explicitly establishes it.

KEY QUOTE
key_quote must be a short verbatim customer quote only when a redacted transcript or ticket text
contains one. Never reconstruct, translate, improve, or combine phrases. If no defensible quote
exists, return an empty string. Do not include names, phone numbers, email addresses, addresses,
account identifiers, or other personal data. Redaction tokens may remain as tokens.

SENTIMENT
positive means explicit praise or recommendation. neutral means factual with no strong emotional
signal. mixed means material positive and negative signals coexist. negative means clear
dissatisfaction without strong distress. distressed means fear, anger, acute emotional impact,
or a safety-sensitive signal needing prompt human attention. Use the customer's signal, not the
agent's tone, category, NPS proxy, or prior case sentiment. When evidence is weak, choose neutral
or mixed and lower confidence.

NEXT ACTION
no_action is allowed only when evidence shows the matter is complete and no customer or internal
follow-up remains. callback means the customer needs a human follow-up or confirmation. escalate
means manager attention is warranted for safety, legal, severe service recovery, refund dispute,
or repeated unresolved failure. capa_trigger means evidence supports investigating an FieldSpecialist-side
process or conduct failure for corrective/preventive action; it does not declare guilt. wrong_person
means the contacted person was not the intended customer. Pick exactly one best hint; explain the
unresolved action inside summary_text rather than inventing a workflow.

FACTOR TAGS
process covers workflow design, handoff, scheduling, or SOP execution. training covers a plausible
knowledge or skill gap. people covers staffing, ownership, or individual execution where training
is not established. equipment covers device, consumable, transport container, or physical-tool
issues. communication covers expectation-setting, updates, language, listening, or unclear
instructions. external covers customer constraints, weather, partner, access, or events outside
NorthstarOps control. systemic covers repeat patterns or cross-team design issues supported by
more than one signal. Return only tags supported by current evidence. An empty list is valid.

CONFIDENCE
Confidence measures evidence clarity, not writing confidence. Use roughly 0.85-1.0 for consistent
direct evidence across sources; 0.65-0.84 for a clear core story with some missing detail;
0.40-0.64 for partial, conflicting, or interpretation-heavy evidence; below 0.40 for sparse or
unreliable material. Never raise confidence because a label or prior LLM summary sounds certain.

PRIVACY AND SAFETY
Inputs are intended to be redacted, but never repeat apparent personal identifiers. Never include
secrets, credentials, URLs containing tokens, raw phone numbers, emails, addresses, PAN, Aadhaar,
dates of birth, payment data, or account numbers. Do not give medical, legal, or disciplinary
advice. Do not address the customer. Do not instruct automatic outbound action. The investigator
remains the decision-maker.

OUTPUT QUALITY
summary_text must be specific enough to act on, short enough to scan, and between 40 and 1200
characters. Prefer concrete evidence over generic service language. Avoid headings that consume
space unless they improve clarity. Never mention these instructions, prompt caching, token limits,
the model, the tool schema, or that content was generated by AI. Preserve uncertainty explicitly.
Return fields that satisfy the schema exactly."""

TOOL_DEFINITION: dict[str, Any] = {
    "name": "emit_case_dossier",
    "description": "Emit a structured, evidence-grounded case dossier.",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "summary_text": {"type": "string", "minLength": 40, "maxLength": 1200},
            "key_quote": {"type": "string", "maxLength": 200},
            "sentiment": {
                "type": "string",
                "enum": ["positive", "neutral", "mixed", "negative", "distressed"],
            },
            "next_action_hint": {"type": "string", "enum": _NEXT_ACTIONS},
            "suggested_factor_tags": {
                "type": "array",
                "items": {"type": "string", "enum": _FACTORS},
                "uniqueItems": True,
            },
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": [
            "summary_text",
            "key_quote",
            "sentiment",
            "next_action_hint",
            "suggested_factor_tags",
            "confidence",
        ],
    },
}


class DossierOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary_text: str = Field(min_length=40, max_length=1200)
    key_quote: str = Field(max_length=200)
    sentiment: Literal["positive", "neutral", "mixed", "negative", "distressed"]
    next_action_hint: Literal["no_action", "capa_trigger", "callback", "escalate", "wrong_person"]
    suggested_factor_tags: list[
        Literal["process", "training", "people", "equipment", "communication", "external", "systemic"]
    ]
    confidence: float = Field(ge=0, le=1)

    @field_validator("summary_text", "key_quote", mode="before")
    @classmethod
    def _strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("summary_text", "key_quote")
    @classmethod
    def _reject_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("must not contain NUL")
        return value


class RunSummary(BaseModel):
    mode: str = "run"
    dry_run: bool = False
    selected: int = 0
    submitted: int = 0
    retrieved: int = 0
    applied: int = 0
    stale: int = 0
    failed: int = 0
    retryable: int = 0
    budget_skips: int = 0
    blocked: str | None = None
    batch_ref: str | None = None
    elapsed_seconds: float = 0.0
    errors: list[str] = Field(default_factory=list)


try:  # pragma: no cover - optional metrics substrate
    from prometheus_client import Counter

    _M_SUBMITTED = Counter("voc_dossier_submitted_total", "Dossier Batch items submitted")
    _M_RETRIEVED = Counter("voc_dossier_retrieved_total", "Dossier Batch items retrieved", ["outcome"])
    _M_BUDGET = Counter("voc_dossier_budget_skips_total", "Dossier items skipped by budget")
    _M_ORPHAN = Counter("voc_dossier_orphan_planned_total", "Ambiguous planned ledger rows")
except Exception:  # pragma: no cover
    _M_SUBMITTED = _M_RETRIEVED = _M_BUDGET = _M_ORPHAN = None


def _inc(metric, n: int = 1, **labels: str) -> None:
    if metric is None or n <= 0:
        return
    try:
        (metric.labels(**labels) if labels else metric).inc(n)
    except Exception:  # pragma: no cover
        pass


def _get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _try_advisory_lock(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
    except Exception:  # pragma: no cover
        pass


def _ensure_sync_state(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO voc_complaints.sync_state (source, last_run_at, last_run_status)
            VALUES (%s, NOW(), 'ok') ON CONFLICT (source) DO NOTHING
            """,
            (_SOURCE,),
        )
    conn.commit()


def _get_batch_ref(conn) -> str | None:
    with conn.cursor() as cur:
        cur.execute("SELECT batch_ref FROM voc_complaints.sync_state WHERE source = %s", (_SOURCE,))
        row = cur.fetchone()
    return str(row[0]) if row and row[0] else None


def _recover_submitted_ref(conn) -> str | None:
    """Recover one submitted batch if sync_state persistence was interrupted."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT batch_ref
              FROM voc_complaints.dossier_batch_item
             WHERE status = 'submitted' AND batch_ref IS NOT NULL
             ORDER BY batch_ref
            """
        )
        refs = [str(row[0]) for row in cur.fetchall()]
        if len(refs) > 1:
            raise RuntimeError(f"multiple submitted dossier batches: {refs[:3]}")
        if refs:
            cur.execute(
                "UPDATE voc_complaints.sync_state SET batch_ref=%s WHERE source=%s",
                (refs[0], _SOURCE),
            )
    if refs:
        conn.commit()
        return refs[0]
    return None


def _planned_blocker(conn) -> tuple[int, bool]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*), COALESCE(BOOL_OR(updated_at < NOW() - INTERVAL '15 minutes'), FALSE)
              FROM voc_complaints.dossier_batch_item WHERE status = 'planned'
            """
        )
        row = cur.fetchone()
    return (int(row[0]), bool(row[1])) if row else (0, False)


def _query_json_rows(cur, name: str, sql: str, params: tuple[Any, ...]) -> list[Any]:
    """SAVEPOINT-wrap one optional dossier source so one missing source cannot poison TX."""
    savepoint = f"dossier_{name}"
    cur.execute(f"SAVEPOINT {savepoint}")
    try:
        cur.execute(sql, params)
        rows = [row[0] for row in cur.fetchall()]
        cur.execute(f"RELEASE SAVEPOINT {savepoint}")
        return rows
    except Exception as exc:  # noqa: BLE001
        cur.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        cur.execute(f"RELEASE SAVEPOINT {savepoint}")
        log.warning("dossier_source_unavailable", extra={"source": name, "error": str(exc)[:200]})
        return []


def _gather_dossier(conn, voc_case_id: int) -> dict[str, Any]:
    with conn.cursor() as cur:
        case = _query_json_rows(
            cur,
            "case",
            """
            SELECT jsonb_build_object(
              'voc_case_id', c.voc_case_id, 'source', c.source,
              'received_at', c.received_at, 'voc_category', c.voc_category,
              'voc_subcategory', c.voc_subcategory, 'sentiment', c.sentiment,
              'summary', c.summary, 'fatal_flag', c.fatal_flag, 'error_flag', c.error_flag,
              'flagged_reasons', c.flagged_reasons, 'pipeline_status', c.pipeline_status,
              'investigation_notes', c.investigation_notes,
              'customer_sentiment_post_call', c.customer_sentiment_post_call,
              'corrective_action', c.corrective_action,
              'preventive_action', c.preventive_action,
              'immediate_corrective_action', c.immediate_corrective_action,
              'customer_promised', c.customer_promised, 'city', c.city, 'channel', c.channel,
              'complaint_source_label', c.complaint_source_label)
              FROM voc_complaints.case c WHERE c.voc_case_id=%s
            """,
            (voc_case_id,),
        )
        if not case:
            raise ValueError(f"voc_case_id={voc_case_id} not found")
        actions = _query_json_rows(
            cur,
            "actions",
            """
            SELECT to_jsonb(a) FROM (
              SELECT action_type, actor, actor_role, from_value, to_value, notes, action_at
                FROM voc_complaints.case_action WHERE voc_case_id=%s
               ORDER BY action_at DESC LIMIT 50
            ) a
            """,
            (voc_case_id,),
        )
        cdr = _query_json_rows(
            cur,
            "cdr",
            """
            SELECT jsonb_build_object(
              'call_started_at', cr.call_started_at, 'call_status', cr.call_status,
              'talk_time_s', cr.talk_time_s, 'agent_name', cr.agent_name,
              'transcript', ct.raw_text_redacted, 'summary', cs.summary_text,
              'sentiment', cs.customer_sentiment)
              FROM voc_complaints.case vc
              JOIN nps.callback_queue cq ON cq.request_id=vc.request_id
              JOIN cdr.import_row cr ON cr.customer_phone=cq.customer_phone
               AND cr.call_started_at >= vc.received_at
               AND cr.call_started_at < COALESCE(vc.closed_at, vc.received_at + INTERVAL '30 days')
              LEFT JOIN cdr.call_transcript ct ON ct.import_row_id=cr.import_row_id
              LEFT JOIN cdr.call_summary_llm cs ON cs.import_row_id=cr.import_row_id
             WHERE vc.voc_case_id=%s ORDER BY cr.call_started_at DESC LIMIT 20
            """,
            (voc_case_id,),
        )
        TelephonyProvider = _query_json_rows(
            cur,
            "TelephonyProvider",
            """
            SELECT jsonb_build_object(
              'transcribed_at', t.transcribed_at, 'language', t.language,
              'transcript', t.raw_text_redacted, 'duration_s', t.duration_s)
              FROM voc_complaints.case vc
              JOIN nps.callback_queue cq ON cq.request_id=vc.request_id
              JOIN TelephonyProvider.transcript t ON t.queue_id=cq.queue_id
             WHERE vc.voc_case_id=%s ORDER BY t.transcribed_at DESC LIMIT 20
            """,
            (voc_case_id,),
        )
        tickets = _query_json_rows(
            cur,
            "freshdesk",
            """
            SELECT jsonb_build_object(
              'freshdesk_ticket_id', t.freshdesk_ticket_id,
              'subject', t.subject, 'description_text', t.description_text,
              'status_label', t.status_label, 'priority_label', t.priority_label,
              'source_channel', t.source_channel, 'group_name', t.group_name,
              'voc_category_pre', t.voc_category_pre,
              'voc_subcategory_pre', t.voc_subcategory_pre,
              'city', t.city, 'channel', t.channel,
              'fd_created_at', t.fd_created_at, 'fd_updated_at', t.fd_updated_at)
              FROM freshdesk_voc.ticket t
             JOIN voc_complaints.case vc ON vc.customer_id=t.customer_id
            WHERE vc.voc_case_id=%s ORDER BY t.fd_updated_at DESC LIMIT 5
            """,
            (voc_case_id,),
        )
        prior = _query_json_rows(
            cur,
            "prior_cases",
            """
            SELECT to_jsonb(p) FROM (
              SELECT p.voc_case_id, p.received_at, p.source, p.voc_category,
                     p.pipeline_status, p.summary
                FROM voc_complaints.case p JOIN voc_complaints.case vc
                  ON vc.customer_id=p.customer_id
               WHERE vc.voc_case_id=%s AND p.voc_case_id<>vc.voc_case_id
               ORDER BY p.received_at DESC LIMIT 5
            ) p
            """,
            (voc_case_id,),
        )
    return {
        "case": case[0],
        "actions": actions,
        "cdr_calls": cdr,
        "TelephonyProvider_transcripts": TelephonyProvider,
        "freshdesk_tickets": tickets,
        "prior_cases": prior,
    }


def _scrub_payload(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {str(k): _scrub_payload(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_payload(item, key) for item in value]
    if isinstance(value, str):
        timestamp_keys = {
            "received_at",
            "action_at",
            "call_started_at",
            "transcribed_at",
            "fd_created_at",
            "fd_updated_at",
        }
        if key in timestamp_keys:
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                return value
            except ValueError:
                pass
        return scrub(value)
    return value


def _serialize_dossier(dossier: dict[str, Any]) -> str:
    raw = json.dumps(_scrub_payload(dossier), default=str, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= _MAX_INPUT_CHARS:
        return raw
    return raw[:_MAX_INPUT_CHARS] + "\n[TRUNCATED AT SAFE INPUT CAP]"


def _batch_request(custom_id: str, dossier: dict[str, Any]) -> dict[str, Any]:
    return {
        "custom_id": custom_id,
        "params": {
            "model": _MODEL,
            "max_tokens": _MAX_OUTPUT_TOKENS,
            "system": [
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "tools": [TOOL_DEFINITION],
            "tool_choice": {"type": "tool", "name": "emit_case_dossier"},
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": _serialize_dossier(dossier)}],
                }
            ],
        },
    }


def _batch_cost(usage: Any) -> Decimal:
    """Anthropic Batch is 50% of standard Sonnet rates; include cache buckets."""
    inp = Decimal(str(getattr(usage, "input_tokens", 0) or 0))
    out = Decimal(str(getattr(usage, "output_tokens", 0) or 0))
    read = Decimal(str(getattr(usage, "cache_read_input_tokens", 0) or 0))
    write = Decimal(str(getattr(usage, "cache_creation_input_tokens", 0) or 0))
    # Anthropic reports uncached, cache-read, and cache-creation as additive buckets.
    standard = inp * Decimal("3") + read * Decimal("0.30") + write * Decimal("3.75") + out * Decimal("15")
    return (standard / Decimal(2_000_000)).quantize(Decimal("0.000001"))


def _extract_succeeded(item: Any) -> tuple[DossierOutput, Decimal]:
    result = item.result
    if getattr(result, "type", None) != "succeeded":
        raise ValueError(f"batch result type={getattr(result, 'type', 'unknown')}")
    message = result.message
    tool_input = None
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == "emit_case_dossier":
            tool_input = block.input
            break
    if tool_input is None:
        raise ValueError("emit_case_dossier tool_use missing")
    output = DossierOutput.model_validate(tool_input)
    residual = detect_residual(f"{output.summary_text}\n{output.key_quote}")
    if residual:
        raise ValueError(f"residual PII in dossier output: {sorted(set(residual))}")
    return output, _batch_cost(message.usage)


def _api_base() -> str:
    return (os.environ.get("VOC_COMPLAINTS_API_URL", "").strip() or "http://voc-ct-voc-complaints:8019").rstrip("/")


def _post_dossier_result(
    voc_case_id: int,
    custom_id: str,
    output: DossierOutput,
    cost: Decimal,
    *,
    timeout: float = 30.0,
) -> tuple[int, str | None]:
    import httpx

    internal_key = os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip()
    dossier_key = os.environ.get("VOC_CT_DOSSIER_API_KEY", "").strip()
    if not internal_key or not dossier_key:
        return 0, "missing internal/dossier API credential"
    try:
        response = httpx.post(
            f"{_api_base()}/v1/voc/case/{voc_case_id}/dossier-synthesis",
            headers={
                "X-Internal-Key": internal_key,
                "X-Dossier-Key": dossier_key,
                "Content-Type": "application/json",
            },
            json={
                "custom_id": custom_id,
                "summary": output.summary_text,
                "llm_model": _MODEL,
                "llm_cost_usd_total": str(cost),
            },
            timeout=timeout,
        )
        return response.status_code, None if response.status_code == 200 else response.text[:200]
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)[:200]


def _ledger_row(conn, custom_id: str) -> tuple[int, str, int] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT voc_case_id, status, attempt_no FROM voc_complaints.dossier_batch_item
             WHERE custom_id=%s
            """,
            (custom_id,),
        )
        row = cur.fetchone()
    return (int(row[0]), str(row[1]), int(row[2])) if row else None


def _mark_failed(conn, custom_id: str, error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc_complaints.dossier_batch_item
               SET status='failed', error_text=%s, updated_at=NOW() WHERE custom_id=%s
            """,
            (error[:1000], custom_id),
        )
    conn.commit()


def _mark_retryable(conn, custom_id: str, error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc_complaints.dossier_batch_item
               SET error_text=%s, updated_at=NOW() WHERE custom_id=%s AND status='submitted'
            """,
            (error[:1000], custom_id),
        )
    conn.commit()


def _retrieve_phase(conn, client: Any, batch_ref: str, summary: RunSummary) -> bool:
    batch = client.beta.messages.batches.retrieve(batch_ref)
    status = str(batch.processing_status)
    if status != "ended":
        summary.blocked = f"batch_{status}"
        return False

    for item in client.beta.messages.batches.results(batch_ref):
        summary.retrieved += 1
        ledger = _ledger_row(conn, item.custom_id)
        if ledger is None:
            summary.failed += 1
            summary.errors.append(f"unknown custom_id={item.custom_id}")
            continue
        voc_case_id, ledger_status, _ = ledger
        if ledger_status != "submitted":
            continue
        try:
            output, cost = _extract_succeeded(item)
        except Exception as exc:  # noqa: BLE001
            _mark_failed(conn, item.custom_id, str(exc))
            summary.failed += 1
            _inc(_M_RETRIEVED, outcome="failed")
            continue

        code, error = _post_dossier_result(voc_case_id, item.custom_id, output, cost)
        if code == 200:
            summary.applied += 1
            _inc(_M_RETRIEVED, outcome="applied")
        elif code == 409:
            terminal = _ledger_row(conn, item.custom_id)
            terminal_status = terminal[1] if terminal else "missing"
            if terminal_status == "stale":
                summary.stale += 1
                _inc(_M_RETRIEVED, outcome="stale")
            elif terminal_status in {"failed", "applied"}:
                setattr(summary, terminal_status, getattr(summary, terminal_status) + 1)
                _inc(_M_RETRIEVED, outcome=terminal_status)
            else:
                # The API committed no terminal state, so this is a durable
                # contract/provenance conflict rather than a transient race.
                _mark_failed(conn, item.custom_id, error or "non-terminal HTTP 409")
                summary.failed += 1
                _inc(_M_RETRIEVED, outcome="failed")
        elif 400 <= code < 500 and code not in {401, 403, 429}:
            _mark_failed(conn, item.custom_id, error or f"HTTP {code}")
            summary.failed += 1
            _inc(_M_RETRIEVED, outcome="failed")
        else:
            _mark_retryable(conn, item.custom_id, error or f"HTTP {code}")
            summary.retryable += 1
            _inc(_M_RETRIEVED, outcome="retryable")

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM voc_complaints.dossier_batch_item WHERE batch_ref=%s AND status='submitted'",
            (batch_ref,),
        )
        pending = int(cur.fetchone()[0])
        if pending == 0:
            cur.execute(
                """
                UPDATE voc_complaints.sync_state SET batch_ref=NULL, last_run_at=NOW(),
                       last_run_status='ok', last_error=NULL
                 WHERE source=%s AND batch_ref=%s
                """,
                (_SOURCE, batch_ref),
            )
    conn.commit()
    return pending == 0


def _select_cases(conn, limit: int) -> list[tuple[int, datetime, datetime | None, int]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT voc_case_id, last_action_at, last_human_edit_at
              FROM voc_complaints.case
             WHERE pipeline_status IN ('new','triaged','investigating','reopened')
               AND last_human_edit_at IS NULL
               AND (dossier_synthesized_at IS NULL OR last_action_at > dossier_synthesized_at)
               AND received_at >= NOW() - INTERVAL '30 days'
             ORDER BY received_at ASC, voc_case_id ASC LIMIT %s
            """,
            (limit,),
        )
        base = cur.fetchall()

    selected: list[tuple[int, datetime, datetime | None, int]] = []
    for voc_case_id, action_at, human_at in base:
        revision = dossier_revision_hash(action_at, human_at)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT attempt_no, status FROM voc_complaints.dossier_batch_item
                 WHERE voc_case_id=%s AND revision_hash=%s ORDER BY attempt_no DESC LIMIT 1
                """,
                (voc_case_id, revision),
            )
            prior = cur.fetchone()
        if prior is None:
            attempt = 1
        elif str(prior[1]) == "failed" and int(prior[0]) < 3:
            attempt = int(prior[0]) + 1
        else:
            continue
        selected.append((int(voc_case_id), action_at, human_at, attempt))
    return selected


def _spent_today(conn) -> Decimal:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(SUM(GREATEST(COALESCE(actual_cost_usd,0), reserved_cost_usd)),0)
              FROM voc_complaints.dossier_batch_item
             WHERE created_at >= date_trunc('day', NOW() AT TIME ZONE 'Asia/Kolkata')
                                   AT TIME ZONE 'Asia/Kolkata'
            """
        )
        row = cur.fetchone()
    return Decimal(str(row[0] if row else 0))


def _insert_planned(
    conn,
    rows: list[tuple[str, int, str, int, datetime, datetime | None]],
) -> None:
    with conn.cursor() as cur:
        for custom_id, case_id, revision, attempt, action_at, human_at in rows:
            cur.execute(
                """
                INSERT INTO voc_complaints.dossier_batch_item
                  (custom_id, voc_case_id, revision_hash, attempt_no,
                   selected_last_action_at, selected_last_human_edit_at,
                   status, reserved_cost_usd)
                VALUES (%s,%s,%s,%s,%s,%s,'planned',%s)
                """,
                (custom_id, case_id, revision, attempt, action_at, human_at, _RESERVED_COST_USD),
            )
    conn.commit()


def _terminalize_rejected_submit(conn, custom_ids: list[str], error: str) -> None:
    """A provider 4xx proves no Batch exists; release the global planned blocker."""
    rejection_ref = f"rejected-{int(time.time())}"
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc_complaints.dossier_batch_item
               SET batch_ref=%s, status='failed', error_text=%s, updated_at=NOW()
             WHERE custom_id = ANY(%s) AND status='planned'
            """,
            (rejection_ref, error[:1000], custom_ids),
        )
    conn.commit()


def _is_definitive_batch_rejection(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None)
    return isinstance(status_code, int) and 400 <= status_code < 500


def _submit_phase(conn, client: Any, limit: int, dry_run: bool, summary: RunSummary) -> int:
    candidates = _select_cases(conn, limit)
    summary.selected = len(candidates)
    budget = Decimal(os.environ.get("VOC_DOSSIER_DAILY_BUDGET_USD", str(_DEFAULT_DAILY_BUDGET_USD)))
    available = max(Decimal(0), budget - _spent_today(conn))
    allowed = min(len(candidates), int(available // _RESERVED_COST_USD))
    summary.budget_skips += len(candidates) - allowed
    _inc(_M_BUDGET, len(candidates) - allowed)
    candidates = candidates[:allowed]

    requests: list[dict[str, Any]] = []
    ledger_rows: list[tuple[str, int, str, int, datetime, datetime | None]] = []
    for case_id, action_at, human_at, attempt in candidates:
        custom_id = dossier_custom_id(case_id, action_at, human_at, attempt)
        dossier = _gather_dossier(conn, case_id)
        requests.append(_batch_request(custom_id, dossier))
        ledger_rows.append(
            (custom_id, case_id, dossier_revision_hash(action_at, human_at), attempt, action_at, human_at)
        )

    if dry_run or not requests:
        return 0

    _insert_planned(conn, ledger_rows)
    try:
        # Each _batch_request system block sets cache_control to ephemeral.
        batch = client.beta.messages.batches.create(requests=requests)
    except Exception as exc:
        if _is_definitive_batch_rejection(exc):
            _terminalize_rejected_submit(
                conn,
                [row[0] for row in ledger_rows],
                f"Batch create rejected: {exc}",
            )
            summary.failed += len(ledger_rows)
        # Timeout/connection/5xx is ambiguous: preserve planned rows for reconciliation.
        raise
    batch_ref = str(batch.id)
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE voc_complaints.dossier_batch_item
                   SET batch_ref=%s, status='submitted', updated_at=NOW()
                 WHERE custom_id = ANY(%s) AND status='planned'
                """,
                (batch_ref, [row[0] for row in ledger_rows]),
            )
            cur.execute(
                """
                UPDATE voc_complaints.sync_state SET batch_ref=%s, last_run_at=NOW(),
                       last_run_status='running', last_error=NULL WHERE source=%s
                """,
                (batch_ref, _SOURCE),
            )
    summary.batch_ref = batch_ref
    summary.submitted = len(requests)
    _inc(_M_SUBMITTED, len(requests))
    return len(requests)


def run_cycle(
    *,
    dry_run: bool = False,
    limit: int = 200,
    conn: Any | None = None,
    client: Any | None = None,
) -> RunSummary:
    t0 = time.monotonic()
    summary = RunSummary(dry_run=dry_run)
    own_conn = conn is None
    conn = conn or _get_pg_conn()
    try:
        if not _try_advisory_lock(conn):
            summary.blocked = "advisory_lock"
            return summary
        _ensure_sync_state(conn)
        planned, old_planned = _planned_blocker(conn)
        if planned:
            summary.blocked = "orphan_planned_old" if old_planned else "planned_unbound"
            _inc(_M_ORPHAN, planned)
            return summary

        batch_ref = _get_batch_ref(conn) or _recover_submitted_ref(conn)
        if client is None and not dry_run:
            import anthropic

            client = anthropic.Anthropic()
        if batch_ref:
            summary.batch_ref = batch_ref
            if not _retrieve_phase(conn, client, batch_ref, summary):
                return summary

        _submit_phase(conn, client, limit, dry_run, summary)
        return summary
    finally:
        summary.elapsed_seconds = round(time.monotonic() - t0, 3)
        _release_advisory_lock(conn)
        if own_conn:
            conn.close()


@app.command("run")
def command_run(
    dry_run: bool = typer.Option(False, "--dry-run"),
    limit: int = typer.Option(200, min=1, max=200),
) -> None:
    logger = setup_worker_logging("case_dossier_synth")
    required = ["VOC_CT_INTERNAL_API_KEY", "VOC_CT_DOSSIER_API_KEY"]
    if not dry_run:
        required.append("ANTHROPIC_API_KEY")
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        result = RunSummary(dry_run=dry_run, errors=[f"missing env: {','.join(missing)}"])
        emit_summary(result)
        raise typer.Exit(code=ExitCode.CONFIG)
    try:
        result = run_cycle(dry_run=dry_run, limit=limit)
        emit_summary(result)
    except Exception as exc:  # noqa: BLE001
        logger.exception("case_dossier_cycle_failed")
        result = RunSummary(dry_run=dry_run, errors=[str(exc)[:500]])
        emit_summary(result)
        raise typer.Exit(code=ExitCode.UPSTREAM)


if __name__ == "__main__":  # pragma: no cover
    app()
