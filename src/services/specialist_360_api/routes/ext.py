"""spec 221 — external FieldSpecialist profile API.

    POST /ext/v1/specialist/lookup
    Authorization: Bearer ohx_<8 hex prefix>_<64 hex secret>
    {"specialist_id": 123} | {"employee_code": "<code>"} | {"phone": "98xxxxxxxx"}

One FieldSpecialist's profile (identity, hub, roster, performance, NPS, complaints,
penalties, TrainingAcademy training) for systems outside the SSO perimeter. Client
docs: docs/ext-specialist-api.md. Keys: docs/ext-specialist-api-admin.md.

Trust boundary — this router is the only thing nginx exposes, as the exact
location /ext/v1/specialist/lookup with a fixed upstream URI:
  - Auth is the per-client bearer key alone. X-Internal-Key and X-Auth-Email
    are never read here (nginx also blanks both).
  - The lookup value travels in the body. A query string is rejected (400),
    nginx forwards no query and logs this location without path or query, and
    error bodies never echo the input (fixed 422 text, not FastAPI's default).
  - The response is built ONLY through _ALLOW, and a leaf must be a scalar. A
    column someone adds to an internal composer later does not appear here
    until it is added below. Excluded on purpose: phone/last-4, photo, DOB,
    address, request and case ids, staff emails, and all customer free text
    (NPS comments, call and case summaries, feedback quotes, penalty reasons).
    Employee name, code and performance records ARE returned (Mohan,
    2026-10-01: "no PII" option = IDs, name, hub, status, tenure, stats,
    training).
  - Every authenticated request that reaches this app writes one
    ext_api.access_log row, whatever its outcome, before the response leaves
    (nginx answers query strings and rate-limited calls itself, unlogged here). If that insert fails the request
    fails (503): no unlogged disclosure.
  - At most _SLOTS compositions run at once per worker, each under a deadline,
    so external bursts cannot drain the pool the dashboard shares. Callers are
    rate-limited at nginx (10 a second per key); beyond 4 lookups in flight
    they get 503 busy and retry.

Reuse: the panels, get_specialist_profile, the TrainingAcademy proxy and the phone
normaliser are the internal ones, called as-is. Two things are new on purpose:
per-client keys (X-Internal-Key is one shared secret and SSO is for people;
neither can be issued to, or revoked from, one outside system) and _ALLOW
(src/shared/auth_gate.mask_pii_for_tier is a per-tier deny-list for SSO viewers,
so a column added later would pass through it).

Resolution: employee_code and phone match ACTIVE FieldSpecialist only (status
'active' and not is_deleted). specialist_id returns the row whatever its state;
`specialist.status` says which. More than one active match → 409 with the
candidate specialist_ids; the caller retries by id.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.lib.phone_e164 import normalize_to_e164
from src.services.specialist_360_api import pool as pool_module
from src.services.specialist_360_api.routes.specialist import _fetch_training_tab, get_specialist_profile
from src.services.specialist_360_api.routes.full_detail import (
    _fetch_current_hub,
    _fetch_specialist_base,
    _fetch_nps_summary,
    _fetch_penalty_summary,
    _fetch_roster_status,
    _fetch_voc_complaints,
    _run_panel,
)

router = APIRouter(prefix="/ext/v1/specialist", tags=["ext"])
log = logging.getLogger("specialist_360_api.ext")

_KEY_RE = re.compile(r"^Bearer (ohx_([0-9a-f]{8})_[0-9a-f]{64})$")
_UNAUTHORIZED = HTTPException(
    status_code=401,
    detail="missing or invalid API key",
    headers={"WWW-Authenticate": "Bearer"},
)
_INVALID = "body must be JSON with exactly one of: specialist_id (integer >= 1), employee_code, phone"

# ponytail: per-worker cap. 2 uvicorn workers x 2 slots x ~7 conns = ~28 of the
# 64 pool conns; raise only with pool headroom or a dedicated ext pool.
_SLOTS = asyncio.Semaphore(2)
# Slot wait + deadline stay under nginx proxy_read_timeout (15 s), so the caller
# gets this app's audited 503/504, not an unaudited nginx 504 (test_nginx_block).
_SLOT_WAIT_S = 3.0
_COMPOSE_DEADLINE_S = 10.0

# --------------------------------------------------------------------------- #
# Auth                                                                          #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ExtClient:
    client_id: int
    name: str


async def require_ext_client(authorization: Optional[str] = Header(default=None)) -> ExtClient:
    """Per-client bearer key → ExtClient, else 401. Revocation is read on every call."""
    m = _KEY_RE.match(authorization or "")
    if not m:
        raise _UNAUTHORIZED
    key, prefix = m.group(1), m.group(2)
    async with pool_module.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT client_id, name, key_hash FROM ext_api.client " "WHERE key_prefix = $1 AND revoked_at IS NULL",
            prefix,
        )
    if row is None or not hmac.compare_digest(bytes(row["key_hash"]), hashlib.sha256(key.encode()).digest()):
        raise _UNAUTHORIZED
    return ExtClient(client_id=row["client_id"], name=row["name"])


# --------------------------------------------------------------------------- #
# Request                                                                       #
# --------------------------------------------------------------------------- #


class LookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specialist_id: Optional[int] = Field(default=None, ge=1)
    employee_code: Optional[str] = Field(default=None, min_length=1, max_length=32)
    phone: Optional[str] = Field(default=None, min_length=10, max_length=20)

    @model_validator(mode="after")
    def _exactly_one(self) -> "LookupRequest":
        if sum(v is not None for v in (self.specialist_id, self.employee_code, self.phone)) != 1:
            raise ValueError("send exactly one of specialist_id, employee_code, phone")
        return self

    @property
    def kind(self) -> str:
        if self.specialist_id is not None:
            return "specialist_id"
        return "employee_code" if self.employee_code is not None else "phone"


async def _resolve(conn: Any, req: LookupRequest) -> list[int]:
    """Matching specialist_ids. employee_code / phone consider active FieldSpecialist only."""
    if req.specialist_id is not None:
        rows = await conn.fetch("SELECT specialist_id FROM specialist_360.identity WHERE specialist_id = $1", req.specialist_id)
    elif req.employee_code is not None:
        rows = await conn.fetch(
            "SELECT specialist_id FROM specialist_360.identity "
            "WHERE emp_id = $1 AND status = 'active' AND NOT is_deleted ORDER BY specialist_id",
            req.employee_code.strip(),
        )
    else:
        e164 = normalize_to_e164(req.phone)
        if e164 is None:
            return []
        rows = await conn.fetch(
            "SELECT specialist_id FROM specialist_360.identity "
            "WHERE mobile_number = $1 AND status = 'active' AND NOT is_deleted ORDER BY specialist_id",
            e164[3:],  # identity stores the bare 10 digits
        )
    return [int(r["specialist_id"]) for r in rows]


# --------------------------------------------------------------------------- #
# Projection — the ONLY path from internal panels to the response               #
# --------------------------------------------------------------------------- #

# key → None (scalar leaf), SCALAR_LIST (list of scalars, named explicitly),
# or nested spec (dict, or list of dicts).
SCALAR_LIST = "scalar-list"
_PERCENTILES = dict.fromkeys(
    (
        "nps_p25", "nps_p50", "nps_p75",
        "ontime_minutes_p25", "ontime_minutes_p50", "ontime_minutes_p75",
        "ontime_pct", "total_draws", "refreshed_at",
    )
)  # fmt: skip

_ALLOW: dict[str, Any] = {
    "specialist": dict.fromkeys(
        ("specialist_id", "emp_id", "name_canonical", "status", "doj", "leaver_date",
         "tenure_days", "is_part_time", "persona_raw")
    ),
    "hub": dict.fromkeys(("hub_id", "hub_name", "city_code", "channel", "is_hmo")),
    "roster": {
        "active": None,
        "current": dict.fromkeys(
            ("last_rostered_date", "days_since", "is_off", "shift_tags", "hub_id", "hub_name",
             "city_code", "is_pte", "task_count")
        ),
    },
    "performance": {
        "percentiles_90d": _PERCENTILES,
        "percentiles_lifetime": _PERCENTILES,
        **dict.fromkeys(
            ("draw_count_90d", "draw_count_lifetime",
             "vpp_painful_per_1000_90d", "vpp_painful_count_90d", "vpp_orders_completed_90d",
             "vpp_painful_per_1000_lifetime", "vpp_painful_count_lifetime", "vpp_orders_completed_lifetime")
        ),
    },
    "nps": {
        **dict.fromkeys(("window_days", "count_180d", "mean", "bad_count", "painful_count")),
        "latest_5": dict.fromkeys(
            ("nps", "needle_prick_experience", "appearance", "completed_at", "is_painful",
             "is_grooming_fail", "is_multi_prick", "hub_name", "city_code")
        ),
    },
    "complaints": {
        **dict.fromkeys(("open_cases", "closed_30d")),
        "recent_5": dict.fromkeys(
            ("source", "received_at", "voc_category", "voc_subcategory", "sentiment",
             "pipeline_status")
        ),
    },
    "penalties": {
        **dict.fromkeys(("total_events", "total_rs", "total_points", "active_count", "voided_count")),
        "recent_5": dict.fromkeys(
            ("penalty_date", "category", "issue_type", "points", "penalty_rs", "is_active", "source")
        ),
    },
    "training": {
        **dict.fromkeys(("resolution", "completion_pct", "last_synced_at")),
        "enrollments": dict.fromkeys(
            ("bucket", "training_id", "training_name", "module_count", "ladder_level", "validity_state",
             "validity_expires_at", "assigned_at", "due_date", "completed_at", "completion_pct",
             "avg_score", "attempts", "days_overdue")
        ),
    },
    "meta": {"degraded": SCALAR_LIST, "computed_at": None},
}  # fmt: skip


# Positive list, not a container deny-list: a Mapping that is not a dict
# (UserDict, a driver Record) must not pass as a scalar. date covers datetime;
# int covers bool; str covers str-Enums such as TrainingResolution.
_SCALARS = (str, int, float, Decimal, date)


def _project(value: Any, spec: Any) -> Any:
    """Keep only keys named in spec, recursively. Unknown keys are dropped."""
    if value is None:
        return None
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if spec is None:
        # Leaf: scalars only. A container here, at any depth, would carry
        # values nobody allow-listed.
        return value if isinstance(value, _SCALARS) else None
    if spec is SCALAR_LIST:
        ok = type(value) is list and all(isinstance(v, _SCALARS) for v in value)
        return value if ok else None
    if isinstance(value, list):
        return [_project(v, spec) for v in value]
    if not isinstance(value, dict):
        return None
    return {k: _project(value.get(k), sub) for k, sub in spec.items() if k in value}


# --------------------------------------------------------------------------- #
# Composition                                                                   #
# --------------------------------------------------------------------------- #


async def _profile_and_training(specialist_id: int, degraded: list[str]) -> tuple[Any, Any]:
    """Sequential on one connection: get_specialist_profile, then the TrainingAcademy proxy.

    Never raises (like _run_panel): if it did, gather in _compose would return
    early, the request would free its slot, and the sibling panels would keep
    running unbounded.
    """
    profile = training = None
    try:
        async with pool_module.acquire() as conn:
            try:
                profile = await get_specialist_profile(specialist_id, fields=None, conn=conn)
            except Exception as exc:  # noqa: BLE001 — a missing panel degrades, never 500s
                log.warning("ext performance failed specialist_id=%s err=%s", specialist_id, type(exc).__name__)
                degraded.append("performance")
            try:
                tab = await _fetch_training_tab(conn, specialist_id)
                if tab.degraded:
                    degraded.append("training")
                training = {
                    "resolution": tab.resolution,
                    "completion_pct": tab.completion_pct,
                    "last_synced_at": tab.last_synced_at,
                    "enrollments": [
                        {**e, "bucket": bucket}
                        for bucket, rows in (
                            ("completed", tab.enrollments_completed),
                            ("in_progress", tab.enrollments_in_progress),
                            ("not_started", tab.enrollments_not_started),
                        )
                        for e in rows
                        if isinstance(e, dict)
                    ],
                }
            except Exception as exc:  # noqa: BLE001
                log.warning("ext training failed specialist_id=%s err=%s", specialist_id, type(exc).__name__)
                degraded.append("training")
    except Exception as exc:  # noqa: BLE001 — connection acquire failed: both sections degrade
        log.warning("ext profile/training conn failed specialist_id=%s err=%s", specialist_id, type(exc).__name__)
        degraded.extend(s for s in ("performance", "training") if s not in degraded)
    return profile, training


async def _compose(specialist_id: int) -> dict[str, Any]:
    degraded: list[str] = []
    (specialist, hub, roster, nps, complaints, penalties, (profile, training)) = await asyncio.gather(
        _run_panel("specialist", lambda: _fetch_specialist_base(specialist_id), degraded=degraded),
        _run_panel("hub", lambda: _fetch_current_hub(specialist_id), degraded=degraded),
        _run_panel("roster", lambda: _fetch_roster_status(specialist_id), degraded=degraded),
        _run_panel("nps", lambda: _fetch_nps_summary(specialist_id), degraded=degraded),
        _run_panel("complaints", lambda: _fetch_voc_complaints(specialist_id), degraded=degraded),
        _run_panel("penalties", lambda: _fetch_penalty_summary(specialist_id), degraded=degraded),
        _profile_and_training(specialist_id, degraded),
    )
    raw = {
        "specialist": specialist,
        "hub": hub,
        "roster": roster,
        "performance": profile,
        "nps": nps and {**nps, "latest_5": nps.get("latest_5_quotes")},
        "complaints": complaints,
        "penalties": penalties,
        "training": training,
        "meta": {"degraded": sorted(degraded), "computed_at": datetime.now(timezone.utc).isoformat()},
    }
    return _project(raw, _ALLOW)


async def _log_access(client: ExtClient, kind: str, specialist_id: Optional[int], status: int) -> None:
    """Append one access row. Any failure → 503, so nothing leaves unlogged."""
    try:
        async with pool_module.acquire() as conn:
            await conn.execute(
                "INSERT INTO ext_api.access_log (client_id, lookup_kind, specialist_id, http_status) "
                "VALUES ($1, $2, $3, $4)",
                client.client_id,
                kind,
                specialist_id,
                status,
            )
    except Exception as exc:  # noqa: BLE001
        log.error("ext access_log insert failed client_id=%s err=%s", client.client_id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="audit log unavailable; retry later") from exc


# --------------------------------------------------------------------------- #
# POST /ext/v1/specialist/lookup                                                   #
# --------------------------------------------------------------------------- #


@router.post("/lookup", summary="One FieldSpecialist's profile (FieldSpecialist 360 + TrainingAcademy); no contact or customer data")
async def lookup(request: Request, client: ExtClient = Depends(require_ext_client)) -> Any:
    # Parsed here, not as a FastAPI body param: the default 422 echoes the input
    # (a phone number) and skips the access log.
    if request.url.query:
        await _log_access(client, "invalid", None, 400)
        raise HTTPException(status_code=400, detail="query parameters are not accepted; send the lookup in the body")
    try:
        req = LookupRequest.model_validate_json(await request.body())
    except Exception:  # noqa: BLE001 — ValidationError, or the body read failed (ClientDisconnect)
        await _log_access(client, "invalid", None, 422)
        raise HTTPException(status_code=422, detail=_INVALID) from None

    try:
        await asyncio.wait_for(_SLOTS.acquire(), timeout=_SLOT_WAIT_S)
    except asyncio.TimeoutError:
        await _log_access(client, req.kind, None, 503)
        raise HTTPException(status_code=503, detail="busy; retry shortly") from None
    specialist_id: Optional[int] = None
    try:
        async with pool_module.acquire() as conn:
            ids = await _resolve(conn, req)
        if not ids:
            await _log_access(client, req.kind, None, 404)
            raise HTTPException(status_code=404, detail="no matching FieldSpecialist")
        if len(ids) > 1:
            await _log_access(client, req.kind, None, 409)
            return JSONResponse(
                status_code=409, content={"detail": "ambiguous; retry with specialist_id", "specialist_ids": ids}
            )
        specialist_id = ids[0]
        body = await asyncio.wait_for(_compose(specialist_id), timeout=_COMPOSE_DEADLINE_S)
    except HTTPException:
        raise
    except asyncio.TimeoutError:
        await _log_access(client, req.kind, specialist_id, 504)
        raise HTTPException(status_code=504, detail="profile took too long; retry") from None
    except Exception as exc:  # noqa: BLE001 — logged by type only; the input may hold a phone
        log.error("ext lookup failed client_id=%s err=%s", client.client_id, type(exc).__name__)
        await _log_access(client, req.kind, specialist_id, 500)
        raise HTTPException(status_code=500, detail="internal error") from None
    finally:
        _SLOTS.release()
    await _log_access(client, req.kind, specialist_id, 200)
    return body
