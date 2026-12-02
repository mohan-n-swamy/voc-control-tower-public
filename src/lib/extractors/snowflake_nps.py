"""
src/lib/extractors/snowflake_nps.py

SnowflakeNPSExtractor — cheapest extractor module.

Pulls a single row from GOLD.LOGISTICS.SPECIALIST_SCORECARD matching ctx.request_id.
NPS source locked 2026-05-08 per M5a discovery (STAGING.LOGISTICS is empty).
Column names verified against docs/inputs/snowflake-schema-2026-05-07.md §1
and src/lib/snowflake_client.py:351 (VPP_SCALE_VALUE from scorecard join).

Per docs/plans/extractor-modules-v0.md §5.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from src.lib.extractors.base import ExtractorContext, ExtractorResult
from src.lib.request_id import validate_request_id

_TABLE = "GOLD.LOGISTICS.SPECIALIST_SCORECARD"
_LOW_NPS = 3

# 14 columns fetched — order matches _build_structured() tuple unpack
_COLS = (
    "SPECIALIST_NPS",  # NUMBER(38,0) — per-task NPS
    "VPP_SCALE_VALUE",  # NUMBER — verified snowflake_client.py:351
    "SPECIALIST_PRICK_COUNT",  # VARCHAR: One / Two / MoreThanTwo
    "SPECIALIST_NEEDLE_PRICK_EXPERIENCE",  # VARCHAR: NoPain / HurtsALittle / HurtsEvenMore / HurtsTheMost
    "SPECIALIST_SINGLE_NEEDLE_PRICK",  # VARCHAR boolean-like
    "PATIENT_AGE",  # FLOAT
    "PATIENT_NUMBER",  # VARCHAR (PII phone)
    "SPECIALIST_ID",  # NUMBER(38,0)
    "SCHEDULED_AT",  # TIMESTAMP_NTZ
    "ARRIVED_TIME",  # TIMESTAMP_NTZ — late-arrival numerator
    "SLOT_TIME",  # TIMESTAMP_NTZ
    "RESCHEDULE_REASON",  # VARCHAR
    "CITY_ID",  # NUMBER(38,0)
    "HUB_ID",  # NUMBER(38,0)
)

_PRICK_COUNTS = frozenset({"One", "Two", "MoreThanTwo"})
_PRICK_EXPS = frozenset({"NoPain", "HurtsALittle", "HurtsEvenMore", "HurtsTheMost"})


def _build_sql(request_id: str) -> str:
    # H3: Snowflake REST API can't bind params here — validate before interpolation.
    # Fail-closed: a crafted request_id raises rather than reaching the query.
    validate_request_id(request_id)
    return f"SELECT {', '.join(_COLS)} " f"FROM {_TABLE} " f"WHERE REQUEST_ID = '{request_id}' " f"LIMIT 1"


def _to_int(v: Any) -> Optional[int]:
    try:
        return int(v) if v is not None else None
    except (ValueError, TypeError):
        return None


def _to_bool(v: Any) -> Optional[bool]:
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("true", "yes", "1"):
        return True
    if s in ("false", "no", "0"):
        return False
    return None


def _arrived_late_min(arrived: Any, slot: Any) -> Optional[int]:
    """Return minutes late (positive) or None if early / equal / unparseable."""
    if arrived is None or slot is None:
        return None
    try:

        def _parse(val: Any) -> datetime:
            if isinstance(val, datetime):
                return val
            s = str(val).strip()
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                try:
                    return datetime.strptime(s, fmt)
                except ValueError:
                    continue
            raise ValueError(f"Unparseable timestamp: {s!r}")

        delta = int((_parse(arrived) - _parse(slot)).total_seconds() / 60)
        return delta if delta > 0 else None
    except (ValueError, TypeError, AttributeError):
        return None


def _build_structured(row: tuple) -> dict[str, Any]:
    (
        nps_r,
        vpp_r,
        prick_cnt,
        prick_exp,
        single_p,
        age_r,
        phone_r,
        specialist_r,
        sched_r,
        arrived_r,
        slot_r,
        reschedule,
        city_r,
        hub_r,
    ) = row

    nps = _to_int(nps_r)
    prick_count = str(prick_cnt).strip() if prick_cnt and str(prick_cnt).strip() in _PRICK_COUNTS else None
    prick_experience = str(prick_exp).strip() if prick_exp and str(prick_exp).strip() in _PRICK_EXPS else None

    return {
        "nps": nps,
        "vpp": _to_int(vpp_r),
        "prick_count": prick_count,
        "prick_experience": prick_experience,
        "single_prick": _to_bool(single_p),
        "patient_age": int(float(age_r)) if age_r is not None else None,
        "patient_phone": str(phone_r) if phone_r is not None else None,
        "specialist_id": _to_int(specialist_r),
        "scheduled_at": str(sched_r) if sched_r is not None else None,
        "arrived_late_min": _arrived_late_min(arrived_r, slot_r),
        "reschedule_reason": str(reschedule) if reschedule is not None else None,
        "is_low_nps": (nps is not None and nps <= _LOW_NPS),
        "city_id": _to_int(city_r),
        "hub_id": _to_int(hub_r),
    }


def _build_summary(s: dict[str, Any]) -> str:
    parts = []
    if s["nps"] is not None:
        parts.append(f"NPS={s['nps']}")
    if s["patient_age"] is not None:
        parts.append(f"age={s['patient_age']}")
    if s["prick_count"]:
        parts.append(f"prick={s['prick_count']}")
    if s["arrived_late_min"] is not None:
        parts.append(f"late {s['arrived_late_min']}min")
    if s["reschedule_reason"]:
        parts.append(f"rescheduled({s['reschedule_reason'][:30]})")
    return ", ".join(parts) if parts else "Snowflake NPS: no data"


def _null_structured() -> dict[str, Any]:
    return {
        "nps": None,
        "vpp": None,
        "prick_count": None,
        "prick_experience": None,
        "single_prick": None,
        "patient_age": None,
        "patient_phone": None,
        "specialist_id": None,
        "scheduled_at": None,
        "arrived_late_min": None,
        "reschedule_reason": None,
        "is_low_nps": False,
        "city_id": None,
        "hub_id": None,
    }


class SnowflakeNPSExtractor:
    """Single-row SPECIALIST_SCORECARD pull — NPS / VPP / prick signal per ticket.

    Satisfies ExtractorModule Protocol. Expects ctx.extras['snowflake_client']
    to be a SnowflakeClient instance (injected by the orchestrator).
    """

    name: str = "snowflake_nps"
    version: str = "0.1.0"
    timeout_s: float = 2.0
    cost_class: Literal["cheap-cached"] = "cheap-cached"

    async def fetch(self, ctx: ExtractorContext) -> ExtractorResult:
        start = time.monotonic()
        tid = ctx.ticket_id

        def _result(**kw) -> ExtractorResult:
            return ExtractorResult(
                module_name=self.name,
                version=self.version,
                ticket_id=tid,
                fetched_at=datetime.now(tz=timezone.utc),
                duration_ms=int((time.monotonic() - start) * 1000),
                **kw,
            )

        if not ctx.request_id:
            return _result(
                status="ok",
                summary="Snowflake NPS: no request_id in context",
                structured=_null_structured(),
                surface_hints={},
            )

        try:
            client = ctx.extras.get("snowflake_client")
            if client is None:
                raise ValueError("ctx.extras['snowflake_client'] is required")

            qr = await asyncio.to_thread(client.query, _build_sql(ctx.request_id), int(self.timeout_s))

            if not qr.rows:
                return _result(
                    status="ok",
                    summary="Snowflake NPS: no scorecard row found",
                    structured=_null_structured(),
                    surface_hints={},
                )

            s = _build_structured(qr.rows[0])
            hints: dict[str, Any] = {"redden_specialist_dot": True} if s["is_low_nps"] else {}
            return _result(
                status="ok",
                summary=_build_summary(s),
                structured=s,
                surface_hints=hints,
            )

        except Exception as exc:  # noqa: BLE001
            return _result(
                status="error",
                summary="Snowflake NPS: fetch failed",
                structured=_null_structured(),
                surface_hints={},
                error_message=str(exc)[:500],
            )
