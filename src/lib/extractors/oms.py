"""
src/lib/extractors/oms.py — OMS timeline-spine extractor.

Tables: STAGING.PROD_ORDER_DB.LOGS · STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED
        STAGING.PROD_HEALTH_API.REPORTS

Per extractor-modules-v0.md §5 + integrated-timeline-shape.md §1.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

from src.lib.extractors.base import ExtractorContext, ExtractorResult
from src.lib.request_id import validate_request_id
from src.lib.snowflake_client import SnowflakeClient

# ---------------------------------------------------------------------------
# Severity maps
# ---------------------------------------------------------------------------

_OMS_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"final report.*delivered", re.I), "ok"),
    (re.compile(r"order.*completed", re.I), "ok"),
    (re.compile(r"request.*completed", re.I), "ok"),
    (re.compile(r"report.*delivered", re.I), "ok"),
    (re.compile(r"sample rejection", re.I), "red"),
    (re.compile(r"reschedule", re.I), "amber"),
    (re.compile(r"resample", re.I), "amber"),
]

_SCHED_SEV: dict[str, str] = {
    "TASK_CANCELLATION": "red",
    "TASK_PARKED": "red",
    "REMAP_SLOT": "amber",
    "TASK_SLOT_CHANGE": "amber",
    "TASK_ASSIGNMENT": "info",
    "TASK_START": "info",
    "TASK_ASSIGNEE_ARRIVAL": "ok",
    "TASK_COMPLETION": "ok",
    "SPECIALIST_FEEDBACK": "ok",
    "SAMPLE_SCANNED": "ok",
}

# ---------------------------------------------------------------------------
# SQL templates (STAGING per extractor-modules-v0.md §10b)
# ---------------------------------------------------------------------------

_SQL_OMS = """
SELECT CREATED_ON, CHANGE_TYPE, KEY_NAME, "FROM", "TO", LOG_TEXT, ORDER_ID, REQUEST_ID
FROM STAGING.PROD_ORDER_DB.LOGS WHERE REQUEST_ID = {req_num} ORDER BY CREATED_ON
"""

_SQL_SCHED = """
SELECT EVENT_TIMESTAMP, EVENT_TYPE, EVENT_SOURCE, ACTION,
       SPECIALIST_NUMBER, TASK_ID, REQUEST_ID, REQUESTED_SLOT_TIME, CAUSE
FROM STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED
WHERE REQUEST_ID = '{req_alpha}' ORDER BY EVENT_TIMESTAMP
"""

_SQL_REPORTS = """
SELECT ID, MASTER_TEST_ID, REPORT_DELIVERED_AT, CREATED_AT, UPDATED_AT
FROM STAGING.PROD_HEALTH_API.REPORTS WHERE REQUEST_ID = {req_num} LIMIT 20
"""

# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------


def _ts(v: Any) -> str:
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _oms_sev(key_name: Optional[str], log_text: Optional[str]) -> str:
    text = log_text or (key_name or "")
    for pat, sev in _OMS_PATTERNS:
        if pat.search(text):
            return sev
    return "info"


def _parse_oms_events(rows: list[tuple], request_id: str) -> list[dict]:
    events = []
    for row in rows:
        ts, change_type, key_name, frm, to_, log_text = row[:6]
        order_id = row[6] if len(row) > 6 else None
        req_id = row[7] if len(row) > 7 else None
        if key_name:
            label = f"{key_name}: {(frm or '∅')[:40]} → {(to_ or '∅')[:40]}"
            ev_type = "field_change"
        else:
            label = (log_text or "")[:120]
            ev_type = "log_text"
        events.append(
            {
                "ts": _ts(ts),
                "band": "request",
                "src": "OMS",
                "type": ev_type,
                "label": label,
                "severity": _oms_sev(key_name, log_text),
                "details": {
                    "change_type": change_type,
                    "key_name": key_name,
                    "from": str(frm) if frm is not None else None,
                    "to": str(to_) if to_ is not None else None,
                    "log_text": log_text,
                    "order_id": order_id,
                    "request_id": req_id,
                },
                "join_keys": {"request_id": request_id},
            }
        )
    return events


def _parse_scheduler_events(rows: list[tuple], request_id: str) -> list[dict]:
    events = []
    for row in rows:
        ts, ev_type, ev_source, action, specialist_num, task_id, req_id, slot, cause = row[:9]
        extras = [f"specialist={specialist_num}"] if specialist_num else []
        if task_id:
            extras.append(f"task={task_id}")
        if cause:
            extras.append(f"cause={cause}")
        label = ev_type or "scheduler_event"
        if extras:
            label += " · " + " ".join(extras)
        events.append(
            {
                "ts": _ts(ts),
                "band": "request",
                "src": "SCHEDULER",
                "type": ev_type or "unknown",
                "label": label[:120],
                "severity": _SCHED_SEV.get(ev_type or "", "info"),
                "details": {
                    "event_source": ev_source,
                    "action": str(action)[:200] if action else None,
                    "specialist_number": specialist_num,
                    "task_id": task_id,
                    "requested_slot_time": str(slot) if slot else None,
                    "cause": cause,
                },
                "join_keys": {"request_id": request_id},
            }
        )
    return events


def _parse_reports(rows: list[tuple]) -> list[dict]:
    return [
        {
            "report_id": row[0],
            "master_test_id": row[1],
            "delivered_at": _ts(row[2]) if row[2] else None,
            "created_at": _ts(row[3]) if row[3] else None,
        }
        for row in rows
    ]


def _build_summary(oms: list[dict], sched: list[dict]) -> str:
    reschedules = sum(
        1
        for e in oms + sched
        if "reschedule" in e.get("label", "").lower() or e.get("type") in ("REMAP_SLOT", "TASK_SLOT_CHANGE")
    )
    rejections = sum(1 for e in oms if e.get("severity") == "red")
    parts = [f"{len(oms)} OMS events + {len(sched)} scheduler events"]
    # arrival timing
    arrivals = [e for e in sched if e.get("type") == "TASK_ASSIGNEE_ARRIVAL"]
    slots = [e for e in sched if e.get("type") in ("TASK_ASSIGNMENT", "TASK_CREATION")]
    if arrivals and slots:
        try:
            delta = int(
                (datetime.fromisoformat(arrivals[0]["ts"]) - datetime.fromisoformat(slots[0]["ts"])).total_seconds()
                / 60
            )
            if delta > 10:
                parts.append(f"arrived {delta}min late")
            elif delta < -10:
                parts.append(f"arrived {abs(delta)}min early")
        except (ValueError, KeyError):
            pass
    if reschedules:
        parts.append(f"{reschedules} reschedule(s)")
    if rejections:
        parts.append(f"{rejections} rejection(s)")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# OMSExtractor
# ---------------------------------------------------------------------------


def _req_num(req_alpha: str) -> int:
    return int(re.sub(r"^[A-Z]+", "", req_alpha))


class OMSExtractor:
    """OMS timeline-spine extractor. Implements ExtractorModule Protocol."""

    name: str = "oms"
    version: str = "0.1.0"
    timeout_s: float = 4.0
    cost_class: str = "cheap-cached"

    def __init__(self, snowflake: SnowflakeClient) -> None:
        self._sf = snowflake

    def _run_query(self, sql: str) -> list[tuple]:
        return list(self._sf.query(sql.strip(), timeout_s=int(self.timeout_s)).rows)

    async def fetch(self, ctx: ExtractorContext) -> ExtractorResult:
        start = time.monotonic()
        try:
            return await asyncio.wait_for(self._fetch_inner(ctx), timeout=self.timeout_s)
        except asyncio.TimeoutError:
            return ExtractorResult(
                module_name=self.name,
                version=self.version,
                ticket_id=ctx.ticket_id,
                fetched_at=datetime.now(tz=timezone.utc),
                duration_ms=int((time.monotonic() - start) * 1000),
                status="timeout",
                summary=f"OMS fetch timed out after {self.timeout_s}s",
                error_message=f"asyncio.TimeoutError after {self.timeout_s}s",
            )
        except Exception as exc:
            return ExtractorResult(
                module_name=self.name,
                version=self.version,
                ticket_id=ctx.ticket_id,
                fetched_at=datetime.now(tz=timezone.utc),
                duration_ms=int((time.monotonic() - start) * 1000),
                status="error",
                summary=f"OMS fetch failed: {type(exc).__name__}",
                error_message=str(exc)[:500],
            )

    async def _fetch_inner(self, ctx: ExtractorContext) -> ExtractorResult:
        start = time.monotonic()
        req_alpha = ctx.request_id or ""
        # H3: req_alpha is interpolated raw into _SQL_SCHED (Snowflake REST, no
        # bind params). Validate before use — fail-closed. (req_num is int-cast,
        # already injection-safe.)
        if req_alpha:
            validate_request_id(req_alpha)
        req_num = _req_num(req_alpha) if req_alpha else 0
        loop = asyncio.get_event_loop()

        oms_rows, sched_rows, report_rows = await asyncio.gather(
            loop.run_in_executor(None, self._run_query, _SQL_OMS.format(req_num=req_num)),
            loop.run_in_executor(None, self._run_query, _SQL_SCHED.format(req_alpha=req_alpha)),
            loop.run_in_executor(None, self._run_query, _SQL_REPORTS.format(req_num=req_num)),
        )

        oms_events = _parse_oms_events(oms_rows, req_alpha)
        sched_events = _parse_scheduler_events(sched_rows, req_alpha)
        reports = _parse_reports(report_rows)

        all_events = sorted(oms_events + sched_events, key=lambda e: e["ts"])

        tests_block: dict[str, Any] = {
            "ordered": [
                e["label"][:80]
                for e in oms_events
                if "added for order" in e["label"].lower() or ("test" in e["label"].lower() and e["type"] == "log_text")
            ],
            "done": [e["label"][:80] for e in sched_events if e.get("type") == "SAMPLE_SCANNED"],
            "delivered": [r["report_id"] for r in reports if r.get("delivered_at")],
        }

        capa: list[dict] = []
        created = [e for e in all_events if "created" in e.get("label", "").lower()]
        if created:
            capa += [
                {"capa_field": "incident_summary", "value": created[0]["label"]},
                {"capa_field": "incident_date", "value": created[0]["ts"][:10]},
            ]
        red = [e for e in all_events if e.get("severity") == "red"]
        if red:
            capa.append({"capa_field": "investigation_notes", "value": red[0]["label"]})

        redden_zones = list({"at-customer" for e in sched_events if e.get("severity") in ("red", "amber")})

        return ExtractorResult(
            module_name=self.name,
            version=self.version,
            ticket_id=ctx.ticket_id,
            fetched_at=datetime.now(tz=timezone.utc),
            duration_ms=int((time.monotonic() - start) * 1000),
            status="ok",
            summary=_build_summary(oms_events, sched_events),
            structured={
                "events": all_events,
                "tests": tests_block,
                "payment_link": None,
                "summary_counts": {"oms_events": len(oms_events), "scheduler_events": len(sched_events)},
            },
            surface_hints={
                "capa_prefill_targets": capa,
                "redden_zones": redden_zones,
                "timeline_band": "request",
            },
        )

    async def healthz(self) -> bool:
        try:
            await asyncio.wait_for(
                asyncio.get_event_loop().run_in_executor(
                    None, self._sf.query, "SELECT 1 FROM STAGING.PROD_ORDER_DB.LOGS LIMIT 1"
                ),
                timeout=5.0,
            )
            return True
        except Exception:
            return False
