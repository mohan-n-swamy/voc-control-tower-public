from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.services.specialist_360_api.auth import verify_internal_key
from src.services.specialist_360_api.ctx import get_ctx
from src.services.specialist_360_api.deps import get_db
from src.shared.auth_gate import TIER_ORDER, AccessContext, require_tier

router = APIRouter(prefix="/v1/log", tags=["training-log"], dependencies=[Depends(verify_internal_key)])


class AttendeeIn(BaseModel):
    specialist_id: int
    attended: bool
    result: Literal["pass", "fail", "done"] | None = None
    score: Decimal | None = None
    remark: str | None = None


class SessionCreate(BaseModel):
    client_ref: str = Field(min_length=1)
    place_id: int
    place_kind: Literal["hub", "occ", "training_centre"]
    occurred_at: datetime
    course_name: str = Field(min_length=1)
    trainer_specialist_id: int | None = None
    entry_mode: Literal["field", "training_centre"]
    # Optional: an in-person cohort wave this session delivers. specialist_wbr.intervention
    # has carried cohort_id/wave_id since migration 200 (lines 83-84) but nothing ever
    # set them, so waves.py's close path waited forever for a link that was never
    # written. Stays OPTIONAL — ad-hoc sessions have no wave.
    wave_id: int | None = None
    attendees: list[AttendeeIn] = Field(default_factory=list)


class CorrectionCreate(BaseModel):
    attended: bool
    result: Literal["pass", "fail", "done"] | None = None
    score: Decimal | None = None
    remark: str | None = None
    void_reason: str = Field(min_length=1)


def _as_of() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_gate() -> dict[str, bool]:
    return {
        "trainer_tier_present": "trainer" in TIER_ORDER,
        "writes_enabled": os.getenv("V2_LOG_WRITES") == "1",
    }


def _envelope(**payload: Any) -> dict[str, Any]:
    return {**payload, "as_of": _as_of(), "write_gate": _write_gate()}


def _require_writes_enabled() -> None:
    if os.getenv("V2_LOG_WRITES") != "1":
        raise HTTPException(status_code=503, detail="writes not enabled")


def _dep_missing(exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=f"dependency unavailable: {exc}")


@router.get("/places")
async def list_log_places(
    q: str = "",
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    try:
        rows = await conn.fetch(
            """
            SELECT hub_id AS place_id, hub_name AS place_name, city_code, channel, is_active,
                   CASE
                     WHEN channel = 'occ' THEN 'occ'
                     WHEN hub_name ILIKE '%training%centre%' OR hub_name ILIKE '%training%center%'
                       THEN 'training_centre'
                     ELSE 'hub'
                   END AS place_kind
              FROM hub_org.hub
             WHERE is_active = TRUE
               AND ($1 = '' OR hub_name ILIKE '%' || $1 || '%' OR city_code ILIKE $1)
             ORDER BY city_code, hub_name
             LIMIT 50
            """,
            q.strip(),
        )
    except Exception as exc:
        raise _dep_missing(exc) from exc
    return _envelope(places=[dict(r) for r in rows])


@router.get("/courses")
async def list_log_courses(
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    # Catalogue reads are nationwide; create_log_session still checks facilitator authority.
    sql = """
        SELECT cc.course_name, cc.kind, cc.delivery_mode, cc.max_score, cc.validity_months
          FROM TrainingAcademy.course_config cc
         WHERE cc.delivery_mode = 'in_person'
         ORDER BY (cc.kind = 'non_certifying'), cc.course_name
    """
    try:
        rows = await conn.fetch(sql)
    except Exception as exc:
        raise _dep_missing(exc) from exc
    return _envelope(courses=[dict(r) for r in rows])


@router.get("/places/{place_id}/people")
async def list_place_people(
    place_id: int,
    course: str = Query(default=""),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    try:
        rows = await conn.fetch(
            """
            SELECT he.specialist_id, he.emp_id, he.name, he.is_hmo,
                   d.due_state, d.expires_on,
                   CASE WHEN d.due_state = 'failed' THEN d.last_completed_at::date ELSE NULL END AS failed_on
              FROM hub_org.hub_specialists he
              LEFT JOIN specialist_wbr.certification_due_v d
                ON d.specialist_id = he.specialist_id AND d.course_name = $2
             WHERE he.hub_id = $1
               AND he.status = 'active'
             ORDER BY he.is_hmo DESC, he.name
            """,
            place_id,
            course,
        )
    except Exception as exc:
        raise _dep_missing(exc) from exc
    return _envelope(
        people=[dict(r) for r in rows],
        roster_source="hub_specialists",
        scheduler_tasks="NEEDS_LIVE_WIRE",
    )


async def _fetch_attendance_flat(conn: Any, place_id: int, day: date) -> list[dict[str, Any]]:
    # identity carries name_canonical (050_specialist_360_identity_init.sql:34-51) — it has
    # no name/name_full column; trainer display name comes from trainer_registry.name_full.
    rows = await conn.fetch(
        """
        SELECT s.session_id, s.occurred_at, s.place_id, s.course_name, s.entry_mode,
               s.trainer_specialist_id,
               i2.emp_id AS trainer_emp_id, tr.name_full AS trainer_name, s.logged_by,
               s.state_code AS session_state_code,
               COALESCE(ssc.state_alias, s.state_code::text) AS session_state_alias,
               a.attendance_id, a.specialist_id, i.emp_id, i.name_canonical AS name,
               a.attended, a.result, a.score, a.remark,
               a.state_code, COALESCE(sc.state_alias, a.state_code::text) AS state_alias,
               a.superseded_by_id, a.supersedes_id, a.void_reason, a.intervention_id
          FROM training_offline.session s
          LEFT JOIN training_offline.attendance a ON a.session_id = s.session_id
          LEFT JOIN specialist_360.identity i ON i.specialist_id = a.specialist_id
          LEFT JOIN TrainingAcademy.trainer_registry tr ON tr.specialist_id = s.trainer_specialist_id
          LEFT JOIN specialist_360.identity i2 ON i2.specialist_id = s.trainer_specialist_id
          LEFT JOIN specialist_wbr.state_code sc ON sc.state_code = a.state_code
          LEFT JOIN specialist_wbr.state_code ssc ON ssc.state_code = s.state_code
         WHERE s.place_id = $1
           AND (s.occurred_at AT TIME ZONE 'Asia/Kolkata')::date = $2
         ORDER BY s.occurred_at DESC, a.attendance_id
        """,
        place_id,
        day,
    )
    return [dict(r) for r in rows]


@router.get("/sessions")
async def list_log_sessions(
    place_id: int,
    date_: date = Query(alias="date"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    try:
        rows = await _fetch_attendance_flat(conn, place_id, date_)
    except Exception as exc:
        raise _dep_missing(exc) from exc
    by_id: dict[int, dict[str, Any]] = {}
    for r in rows:
        sid = r["session_id"]
        sess = by_id.setdefault(
            sid,
            {
                "session_id": sid,
                "occurred_at": r["occurred_at"],
                "course_name": r["course_name"],
                "entry_mode": r["entry_mode"],
                "trainer": {
                    "specialist_id": r["trainer_specialist_id"],
                    "name": r["trainer_name"],
                    "emp_id": r["trainer_emp_id"],
                },
                "logged_by": r["logged_by"],
                "state_code": r["session_state_code"],
                "state_alias": r["session_state_alias"],
                "counts": {"attended": 0, "passed": 0, "failed": 0, "done": 0, "absent": 0},
                "attendees": [],
            },
        )
        if r.get("specialist_id") is None:
            continue
        attendee = {
            k: r[k]
            for k in [
                "specialist_id",
                "emp_id",
                "name",
                "attended",
                "result",
                "score",
                "remark",
                "state_code",
                "state_alias",
                "superseded_by_id",
                "supersedes_id",
                "void_reason",
                "intervention_id",
            ]
        }
        attendee["attendance_id"] = r.get("attendance_id")
        sess["attendees"].append(attendee)
        if r["superseded_by_id"] is not None or r["state_code"] not in (4220, 4230, 4250):
            continue
        if r["attended"]:
            sess["counts"]["attended"] += 1
            if r["result"] == "pass":
                sess["counts"]["passed"] += 1
            if r["result"] == "fail":
                sess["counts"]["failed"] += 1
            if r["result"] == "done":
                sess["counts"]["done"] += 1
        else:
            sess["counts"]["absent"] += 1
    return _envelope(sessions=list(by_id.values()))


@router.get("/sessions/export.csv")
async def export_log_sessions_csv(
    place_id: int,
    date_: date = Query(alias="date"),
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> StreamingResponse:
    _ = ctx
    try:
        rows = await _fetch_attendance_flat(conn, place_id, date_)
    except Exception as exc:
        raise _dep_missing(exc) from exc
    as_of = datetime.now(timezone.utc)
    fieldnames = [
        "session_id",
        "occurred_at",
        "place_id",
        "course_name",
        "entry_mode",
        "trainer_emp_id",
        "trainer_name",
        "logged_by",
        "specialist_id",
        "emp_id",
        "name",
        "attended",
        "result",
        "score",
        "remark",
        "state_code",
        "state_alias",
        "superseded_by_id",
        "void_reason",
        "intervention_id",
        "as_of",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({**row, "as_of": as_of.isoformat()})
    filename = f"log-{place_id}-{date_.isoformat()}-{as_of.strftime('%Y%m%dT%H%M%SZ')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )


async def _course_meta(conn: Any, course_name: str) -> dict[str, Any]:
    row = await conn.fetchrow(
        "SELECT kind, max_score FROM TrainingAcademy.course_config WHERE course_name=$1 AND delivery_mode='in_person'",
        course_name,
    )
    if row is None:
        raise HTTPException(status_code=422, detail="course is not in-person")
    return dict(row)


def _validate_result_row(
    *,
    attended: bool,
    result: str | None,
    score: Decimal | None,
    remark: str | None,
    meta: dict[str, Any],
) -> None:
    """lld §2.5 422 matrix for one attendee/correction row.

    Kind rules constrain ATTENDED rows only — an absent row always carries
    result IS NULL (the V2-VISIT attendance CHECK is the backstop). Never
    derives result from score (R61).
    """
    kind = meta["kind"]
    max_score = meta.get("max_score")
    if attended and result is None:
        raise HTTPException(status_code=422, detail="attended rows require result")
    if not attended and result is not None:
        raise HTTPException(status_code=422, detail="absent rows require null result")
    if attended:
        if kind == "certifying" and result == "done":
            raise HTTPException(status_code=422, detail="certifying result cannot be done")
        if kind == "non_certifying" and (result != "done" or not (remark or "").strip()):
            raise HTTPException(status_code=422, detail="non-certifying rows require done and remark")
    if score is not None and score < 0:
        raise HTTPException(status_code=422, detail="score must be non-negative")
    if score is not None and max_score is not None and score > max_score:
        raise HTTPException(status_code=422, detail="score exceeds max_score")


async def _resolve_trainer(conn: Any, ctx: AccessContext) -> dict[str, Any] | None:
    """Actor→trainer resolution (lld §3): TrainingAcademy.trainer_registry via email."""
    row = await conn.fetchrow(
        """
        SELECT specialist_id, name_full, courses_facilitated
          FROM TrainingAcademy.trainer_registry
         WHERE lower(email) = lower($1)
        """,
        ctx.email,
    )
    return dict(row) if row is not None else None


def _is_training_lead(ctx: AccessContext) -> bool:
    return TIER_ORDER.get(ctx.tier, 0) >= TIER_ORDER["training_team"]


async def _replay_response(conn: Any, client_ref: str, session_id: int) -> dict[str, Any]:
    """Idempotent replay (lld §2.5): return the EXISTING ids, write nothing."""
    att = await conn.fetch(
        "SELECT attendance_id, intervention_id FROM training_offline.attendance WHERE session_id=$1 ORDER BY attendance_id",
        session_id,
    )
    return {
        "session_id": session_id,
        "client_ref": client_ref,
        "attendance_ids": [r["attendance_id"] for r in att],
        "intervention_ids": [r["intervention_id"] for r in att if r["intervention_id"] is not None],
        "closed_request_ids": [],
    }


async def _close_training_requests(
    conn: Any,
    intervention_id: int,
    specialist_id: int,
    occurred_at: datetime,
) -> list[int]:
    rows = await conn.fetch(
        """
        UPDATE specialist_wbr.trainer_request
           SET state_code=4050, closed_by_intervention_id=$1, updated_at=now()
         WHERE specialist_id=$2 AND state_code=4020
           AND requested_on <= $3::timestamptz
         RETURNING request_id
        """,
        intervention_id,
        specialist_id,
        occurred_at,
    )
    return [r["request_id"] for r in rows]


# get_ctx MUST precede require_tier in the deps list — require_tier reads the
# AccessContext get_ctx stashes on request.state (auth_gate.py:274-287).
@router.post("/sessions", status_code=201, dependencies=[Depends(get_ctx), Depends(require_tier("trainer"))])
async def create_log_session(
    body: SessionCreate,
    response: Response,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _require_writes_enabled()
    occurred_at = body.occurred_at
    if occurred_at.tzinfo is None:
        occurred_at = occurred_at.replace(tzinfo=timezone.utc)
    if occurred_at < datetime(2026, 1, 1, tzinfo=timezone.utc):
        raise HTTPException(status_code=422, detail="occurred_at before 2026-01-01")
    fingerprint = hashlib.sha256(
        json.dumps(
            body.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    async with conn.transaction():
        # Serialize retries of the same offline submission, including concurrent flushes.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", body.client_ref)
        existing = await conn.fetchrow(
            "SELECT session_id, logged_by, request_fingerprint FROM training_offline.session WHERE client_ref=$1",
            body.client_ref,
        )
        if existing:
            if existing["logged_by"].lower() != ctx.email.lower():
                raise HTTPException(status_code=409, detail="client_ref belongs to another actor")
            if existing.get("request_fingerprint") not in (None, fingerprint):
                raise HTTPException(status_code=409, detail="client_ref already used for a different session")
            response.status_code = 200
            return await _replay_response(conn, body.client_ref, existing["session_id"])
        # Replays use the original submission; later policy changes govern only new writes.
        meta = await _course_meta(conn, body.course_name)
        if len({a.specialist_id for a in body.attendees}) != len(body.attendees):
            raise HTTPException(status_code=422, detail="duplicate attendee")
        for a in body.attendees:
            _validate_result_row(attended=a.attended, result=a.result, score=a.score, remark=a.remark, meta=meta)
        lead = _is_training_lead(ctx)
        trainer = await _resolve_trainer(conn, ctx)
        if trainer is None and not lead:
            raise HTTPException(status_code=403, detail="not registered as trainer")
        if not lead and trainer is not None and body.course_name not in (trainer.get("courses_facilitated") or []):
            raise HTTPException(status_code=422, detail="course outside courses_facilitated")
        trainer_specialist_id = body.trainer_specialist_id
        if not lead and trainer_specialist_id is not None and trainer_specialist_id != trainer["specialist_id"]:
            raise HTTPException(status_code=403, detail="trainer identity does not match logged-in trainer")
        if trainer_specialist_id is None and trainer is not None:
            trainer_specialist_id = trainer["specialist_id"]
        wave_cohort_id = None
        if body.wave_id is not None:
            wave_row = await conn.fetchrow(
                "SELECT cohort_id, state_code, course_name, delivery_mode "
                "FROM specialist_wbr.cohort_wave WHERE wave_id = $1 FOR UPDATE",
                body.wave_id,
            )
            if wave_row is None:
                raise HTTPException(status_code=404, detail=f"wave {body.wave_id} not found")
            if int(wave_row["state_code"]) in (2150, 2160):
                raise HTTPException(status_code=409, detail=f"wave {body.wave_id} already closed")
            if wave_row["delivery_mode"] != "in_person":
                raise HTTPException(status_code=422, detail="wave is not in-person")
            if wave_row["course_name"] != body.course_name:
                raise HTTPException(status_code=422, detail="course does not match wave")
            wave_cohort_id = wave_row["cohort_id"]
            members = {
                int(r["specialist_id"])
                for r in await conn.fetch(
                    "SELECT specialist_id FROM specialist_wbr.cohort_member WHERE wave_id = $1 AND state_code = 2220",
                    body.wave_id,
                )
            }
            strangers = sorted({a.specialist_id for a in body.attendees} - members)
            if strangers:
                raise HTTPException(
                    status_code=422, detail=f"not confirmed members of wave {body.wave_id}: {strangers}"
                )
        session_id = await conn.fetchval(
            """
            INSERT INTO training_offline.session
              (place_id, place_kind, occurred_at, course_name, trainer_specialist_id, entry_mode,
               logged_by, client_ref, state_code, wave_id, request_fingerprint)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
            RETURNING session_id
            """,
            body.place_id,
            body.place_kind,
            occurred_at,
            body.course_name,
            trainer_specialist_id,
            body.entry_mode,
            ctx.email,
            body.client_ref,
            4120 if body.attendees else 4130,
            body.wave_id,
            fingerprint,
        )
        attendance_ids: list[int] = []
        intervention_ids: list[int] = []
        closed_request_ids: list[int] = []
        for a in body.attendees:
            attendance_id = await conn.fetchval(
                """
                INSERT INTO training_offline.attendance
                  (session_id, specialist_id, attended, result, score, remark, state_code, logged_by)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                RETURNING attendance_id
                """,
                session_id,
                a.specialist_id,
                a.attended,
                a.result if a.attended else None,
                a.score,
                a.remark,
                4220 if a.attended else 4230,
                ctx.email,
            )
            attendance_ids.append(attendance_id)
            if a.attended:
                intervention_id = await conn.fetchval(
                    """
                    INSERT INTO specialist_wbr.intervention
                      (specialist_id, type, source, occurred_on, attendance_id, trainer_id,
                       cohort_id, wave_id, logged_by, remark, state_code)
                    VALUES ($1,$2,'in_person',$3,$4,$5,$6,$7,$8,$9,2320)
                    RETURNING intervention_id
                    """,
                    a.specialist_id,
                    body.course_name,
                    occurred_at.astimezone(ZoneInfo("Asia/Kolkata")).date(),
                    attendance_id,
                    trainer_specialist_id,
                    wave_cohort_id,
                    body.wave_id,
                    ctx.email,
                    a.remark,
                )
                intervention_ids.append(intervention_id)
                await conn.execute(
                    "UPDATE training_offline.attendance SET intervention_id=$1 WHERE attendance_id=$2",
                    intervention_id,
                    attendance_id,
                )
                closed_request_ids.extend(
                    await _close_training_requests(
                        conn,
                        intervention_id,
                        a.specialist_id,
                        occurred_at,
                    )
                )
    return {
        "session_id": session_id,
        "client_ref": body.client_ref,
        "attendance_ids": attendance_ids,
        "intervention_ids": intervention_ids,
        "closed_request_ids": closed_request_ids,
    }


@router.post(
    "/attendance/{attendance_id}/correction",
    status_code=201,
    dependencies=[Depends(get_ctx), Depends(require_tier("trainer"))],
)
async def correct_attendance(
    attendance_id: int,
    body: CorrectionCreate,
    ctx: AccessContext = Depends(get_ctx),
    conn: Any = Depends(get_db),
) -> dict[str, Any]:
    _require_writes_enabled()
    if not body.void_reason.strip():
        raise HTTPException(status_code=422, detail="void_reason required")
    async with conn.transaction():
        original = await conn.fetchrow(
            """
            SELECT a.*, s.course_name, s.trainer_specialist_id, s.occurred_at,
                   s.wave_id, cw.cohort_id
              FROM training_offline.attendance a
              JOIN training_offline.session s ON s.session_id = a.session_id
              LEFT JOIN specialist_wbr.cohort_wave cw ON cw.wave_id = s.wave_id
             WHERE a.attendance_id=$1
             FOR UPDATE OF a
            """,
            attendance_id,
        )
        if original is None:
            raise HTTPException(status_code=404, detail="attendance not found")
        if original["superseded_by_id"] is not None:
            raise HTTPException(status_code=409, detail="already superseded")
        meta = await _course_meta(conn, original["course_name"])
        _validate_result_row(
            attended=body.attended, result=body.result, score=body.score, remark=body.remark, meta=meta
        )
        new_id = await conn.fetchval(
            """
            INSERT INTO training_offline.attendance
              (session_id, specialist_id, attended, result, score, remark, state_code, supersedes_id, logged_by)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            RETURNING attendance_id
            """,
            original["session_id"],
            original["specialist_id"],
            body.attended,
            body.result if body.attended else None,
            body.score,
            body.remark,
            4220 if body.attended else 4230,
            attendance_id,
            ctx.email,
        )
        await conn.execute(
            "UPDATE training_offline.attendance SET state_code=4260, superseded_by_id=$1, void_reason=$2 WHERE attendance_id=$3",
            new_id,
            body.void_reason.strip(),
            attendance_id,
        )
        new_intervention_id = None
        if body.attended:
            new_intervention_id = await conn.fetchval(
                """
                INSERT INTO specialist_wbr.intervention
                  (specialist_id, type, source, occurred_on, attendance_id, trainer_id, state_code,
                   supersedes_id, cohort_id, wave_id, logged_by, remark)
                VALUES ($1,$2,'in_person',$3,$4,$5,2320,$6,$7,$8,$9,$10)
                RETURNING intervention_id
                """,
                original["specialist_id"],
                original["course_name"],
                original["occurred_at"].astimezone(ZoneInfo("Asia/Kolkata")).date(),
                new_id,
                original["trainer_specialist_id"],
                original["intervention_id"],
                original.get("cohort_id"),
                original.get("wave_id"),
                ctx.email,
                body.remark,
            )
            await conn.execute(
                "UPDATE training_offline.attendance SET intervention_id=$1 WHERE attendance_id=$2",
                new_intervention_id,
                new_id,
            )
            await _close_training_requests(
                conn,
                new_intervention_id,
                original["specialist_id"],
                original["occurred_at"],
            )
        if original["intervention_id"] is not None:
            await conn.execute(
                "UPDATE specialist_wbr.intervention SET state_code=2360, superseded_by_id=$1 WHERE intervention_id=$2",
                new_intervention_id,
                original["intervention_id"],
            )
            await conn.execute(
                """
                UPDATE specialist_wbr.trainer_request
                   SET closed_by_intervention_id=$1, state_code=$2,
                       terminal_reason=NULL, updated_at=now()
                 WHERE state_code=4050 AND closed_by_intervention_id=$3
                """,
                new_intervention_id,
                4050 if body.attended else 4020,
                original["intervention_id"],
            )
    return {
        "new_attendance_id": new_id,
        "new_intervention_id": new_intervention_id,
        "superseded_attendance_id": attendance_id,
    }
