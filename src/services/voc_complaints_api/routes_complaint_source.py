"""V2-COMPLAINT — complaint → source panel (spec 217, pack/V2-COMPLAINT).

READS ONLY. This module serves the panel read (C2) and its CSV twin (C8):

    GET /v1/voc/case/{voc_case_id}/source-panel?weeks=8
    GET /v1/voc/case/{voc_case_id}/source-panel/export.csv?weeks=8

It deliberately owns no write:
- the route write (C5) is V2-specialist's ``POST /v1/specialist/{id}/trainer-requests``
  (entity 39b/40; SCREEN-LIST :457) — not registered here, ever;
- canonical-category (C6a) and attribution-correction (C7a) need
  ``specialist_wbr.canonical_issue_decision`` / ``specialist_wbr.attribution_correction``.
  The pack numbered that migration 203, which the ledger (shared lld §1) gave to
  the visit substrate; no number was allocated for this screen, so the tables do
  not exist and the writes are not built. The verified-complaint side of the
  panel therefore ships ``count_8w: null`` with ``wire_state: needs_live_wire``
  — an em dash on screen, never an inferred count.

Never touched: ``voc_complaints.case.pipeline_status`` (read-side mapping to
08xx only, R1/E9), ``specialist_wbr.order_fact`` (no UPDATE), ``TrainingAcademy.*``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import StreamingResponse

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, log_access, require_tier

_REQUIRE_READ_TIER = require_tier("voc_agent")

router = APIRouter(prefix="/v1/voc", tags=["complaint-source"])
logger = logging.getLogger("voc-complaints-api.complaint-source")

_SERVICE = "voc-complaints-api"

# Shared lld §3 row 1 — verbatim.
FACT_ABSENT_DETAIL = "fact table not built — specialist_wbr.order_fact absent; run the MEA-1 build"
BUILD_RUN_DETAIL = "build run not wired"

# R5 floor: nothing before 2026-01-01 is served.
WINDOW_FLOOR = date(2026, 1, 1)

# R19 registry ids and the two labels that NEVER share a header (SCREEN-LIST Floor F3).
METRIC_VERIFIED = "voc-complaints-linked"
METRIC_SURVEY = "painful-prick-events"
LABEL_VERIFIED = "VPP (verified complaints)"
LABEL_SURVEY = "VPP (survey)"

# GOV-2: the customer's comment leaves the server masked. Fixed-width so the
# mask never leaks the comment's length.
COMMENT_MASK = "▁" * 10 + " " + "▁" * 6 + " " + "▁" * 9 + " " + "▁" * 4

# Entity 08 §(4) — read-side mapping of the legacy pipeline_status vocabulary
# (076:78, unmigrated) onto the 08xx family. E1a: integer code + mutable alias.
_CASE_STATE: dict[str, tuple[int, str]] = {
    "new": (820, "Active"),
    "triaged": (820, "Active"),
    "investigating": (820, "Active"),
    "reopened": (820, "Active"),
    "resolved": (830, "Inactive"),
    "closed": (850, "Archived"),
    "duplicate": (860, "Superseded"),
}
STATE_PROVISIONAL = (810, "Provisional")

_CSV_COLS = [
    "side",
    "metric_id",
    "request_id",
    "alnum_request_id",
    "specialist_id",
    "hub",
    "city",
    "channel",
    "event_timestamp",
    "voc_case_id",
    "case_status",
    "label",
]


# --------------------------------------------------------------------------- #
# helpers                                                                       #
# --------------------------------------------------------------------------- #


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


def case_state(pipeline_status: str | None, request_id: str | None) -> dict[str, Any]:
    """E1a wire shape: {"state_code": 8xx, "alias": ...}. Unlinked case → Provisional."""
    if not request_id:
        code, alias = STATE_PROVISIONAL
    else:
        code, alias = _CASE_STATE.get(pipeline_status or "", (820, "Active"))
    return {"state_code": code, "alias": alias, "pipeline_status": pipeline_status}


def rows_href(metric_id: str, side: str, filters: dict[str, Any]) -> str:
    """R4: one query family. '#rows/{token}' is V2-RAW's slug (shared lld §5.1);
    the token is the preset filter, URL-safe. `drill.ts` (C11c) is not on disk
    yet, so the token shape is stated here and mirrored in complaintSource.ts."""
    token = json.dumps({"metric_id": metric_id, "side": side, **filters}, sort_keys=True, default=_iso)
    return "#rows/" + quote(token, safe="")


def agreement_of(verified: int | None, survey: int | None, n: int | None) -> str:
    """lld §4: unknown when either count is null or n < 30 — never an invented agree."""
    if verified is None or survey is None or n is None or n < 30:
        return "unknown"
    if verified > 0 and survey > 0:
        return "agree"
    if verified == 0 and survey == 0:
        return "agree"
    return "disagree"


def route_recommendation_of(agreement: str, open_intervention: bool) -> str | None:
    """lld §4, literally: trainer when the signals agree and no open intervention
    chain exists. Anything else is not knowable from the data this read owns —
    None renders as an em dash (mock line 95), never a default target."""
    if agreement == "agree" and not open_intervention:
        return "trainer"
    return None


def _table_present(cur, qualified: str) -> bool:
    cur.execute("SELECT to_regclass(%s)", (qualified,))
    row = cur.fetchone()
    return bool(row and row[0])


# --------------------------------------------------------------------------- #
# the read                                                                      #
# --------------------------------------------------------------------------- #


def _load_case(cur, voc_case_id: int) -> dict[str, Any] | None:
    cur.execute(
        """
        SELECT voc_case_id, request_id, specialist_id, pipeline_status, received_at, voc_category
          FROM voc_complaints.case
         WHERE voc_case_id = %s
        """,
        (voc_case_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    keys = ("voc_case_id", "request_id", "specialist_id", "pipeline_status", "received_at", "voc_category")
    return dict(zip(keys, row, strict=False))


def _as_of(cur) -> tuple[datetime, dict[str, int]]:
    if not _table_present(cur, "specialist_wbr.build_run"):
        raise HTTPException(status_code=503, detail=BUILD_RUN_DETAIL)
    cur.execute(
        """
        SELECT ended_at, reconciliation_result
          FROM specialist_wbr.build_run
         WHERE status = 'succeeded' AND ended_at IS NOT NULL
         ORDER BY ended_at DESC
         LIMIT 1
        """
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=503, detail=BUILD_RUN_DETAIL)
    ended_at, recon = row
    if isinstance(recon, str):
        try:
            recon = json.loads(recon)
        except ValueError:
            recon = {}
    excluded = (recon or {}).get("test_excluded") or {}
    return ended_at, {"specialist": int(excluded.get("specialist", 0)), "hubs": int(excluded.get("hubs", 0))}


def build_source_panel(cur, case: dict[str, Any], weeks: int) -> dict[str, Any]:
    """One builder for the JSON read and the CSV twin (C8: never a second computation)."""
    as_of, test_excluded = _as_of(cur)
    until = as_of.date() if hasattr(as_of, "date") else date.today()
    since = max(until - timedelta(weeks=weeks), WINDOW_FLOOR)
    voc_case_id = int(case["voc_case_id"])
    request_id = case["request_id"]

    # (1) The event row: the resolved FieldSpecialist and hub come from the enriched row,
    #     never from the case's own specialist_id guess (INV-2).
    event: dict[str, Any] | None = None
    if request_id:
        cur.execute(
            """
            SELECT f.request_id, f.alnum_request_id, f.specialist_id, f.emp_id, f.name, f.doj,
                   f.hub_id, f.hub_name, f.city, f.channel, f.created_at,
                   f.nps, f.feedback_comment, f.patient_number_masked,
                   f.multi_specialist_on_request, f.is_painful
              FROM specialist_wbr.order_fact f
             WHERE f.request_id = %s
             ORDER BY f.created_at DESC
             LIMIT 1
            """,
            (request_id,),
        )
        row = cur.fetchone()
        if row is not None:
            keys = (
                "request_id",
                "alnum_request_id",
                "specialist_id",
                "emp_id",
                "name",
                "doj",
                "hub_id",
                "hub_name",
                "city",
                "channel",
                "created_at",
                "nps",
                "feedback_comment",
                "patient_number_masked",
                "multi_specialist_on_request",
                "is_painful",
            )
            event = dict(zip(keys, row, strict=False))

    specialist_id = int(event["specialist_id"]) if event and event.get("specialist_id") is not None else None
    hub_id = int(event["hub_id"]) if event and event.get("hub_id") is not None else None

    specialist = None
    hub = None
    if event and specialist_id is not None:
        specialist = {
            "specialist_id": specialist_id,
            "emp_id": event.get("emp_id"),
            "name_canonical": event.get("name"),
            "href": f"#specialist:{specialist_id}",
            "doj": _iso(event.get("doj")),
            "employment_state": None,  # people.employee is not read by this service (208 withholds it)
        }
    if event and hub_id is not None:
        hub = {
            "hub_id": hub_id,
            "hub_name": event.get("hub_name"),
            "city": event.get("city"),
            "href": f"#hub:{hub_id}",
        }

    # (2) Survey side — painful-prick-events over completed orders, orders-completed as n.
    survey_count: int | None = None
    denominator_n: int | None = None
    if specialist_id is not None:
        cur.execute(
            """
            SELECT COUNT(*) FILTER (WHERE is_painful), COUNT(*)
              FROM specialist_wbr.order_fact
             WHERE specialist_id = %s AND task_status = 3
               AND e_date >= %s AND e_date <= %s
            """,
            (specialist_id, since, until),
        )
        survey_count, denominator_n = (int(v) for v in cur.fetchone())

    # (3) Verified-complaint side — needs specialist_wbr.canonical_issue_decision, which
    #     has no migration number allocated. Honest absence, never an inferred count.
    verified_count: int | None = None
    verified_wire_state = "needs_live_wire"

    window_filters = {"since": since, "until": until}
    signals = [
        {
            "metric_id": METRIC_VERIFIED,
            "label": LABEL_VERIFIED,
            "count_8w": verified_count,
            "denominator_n": denominator_n,
            "wire_state": verified_wire_state,
            "rows_href": rows_href(METRIC_VERIFIED, "numerator", {"specialist_id": specialist_id, **window_filters}),
            "denominator_rows_href": None,
        },
        {
            "metric_id": METRIC_SURVEY,
            "label": LABEL_SURVEY,
            "count_8w": survey_count,
            "denominator_n": denominator_n,
            "wire_state": "live" if survey_count is not None else "needs_live_wire",
            "rows_href": rows_href(METRIC_SURVEY, "numerator", {"specialist_id": specialist_id, **window_filters}),
            "denominator_rows_href": rows_href(
                "orders-completed", "denominator", {"specialist_id": specialist_id, **window_filters}
            ),
        },
    ]

    # (4) Cohort badge (entity 20/22) and last intervention (entity 23).
    cohort_badge = None
    last_intervention = None
    open_intervention = False
    if specialist_id is not None and _table_present(cur, "specialist_wbr.cohort_member"):
        cur.execute(
            """
            SELECT c.cohort_id, c.cohort_name, c.cohort_type
              FROM specialist_wbr.cohort_member m
              JOIN specialist_wbr.cohort c ON c.cohort_id = m.cohort_id
             WHERE m.specialist_id = %s AND m.left_at IS NULL
             ORDER BY m.joined_at DESC
             LIMIT 1
            """,
            (specialist_id,),
        )
        row = cur.fetchone()
        if row is not None:
            cohort_badge = {"cohort_id": int(row[0]), "cohort_name": row[1], "cohort_type": row[2]}
    if specialist_id is not None and _table_present(cur, "specialist_wbr.intervention"):
        cur.execute(
            """
            SELECT intervention_id, type, occurred_on, logged_by
              FROM specialist_wbr.intervention
             WHERE specialist_id = %s AND superseded_by_id IS NULL
             ORDER BY occurred_on DESC, intervention_id DESC
             LIMIT 1
            """,
            (specialist_id,),
        )
        row = cur.fetchone()
        if row is not None:
            last_intervention = {
                "intervention_id": int(row[0]),
                "type": row[1],
                "occurred_on": _iso(row[2]),
                "logged_by": row[3],
            }
            open_intervention = bool(row[2] and row[2] >= since)

    agreement = agreement_of(verified_count, survey_count, denominator_n)
    route_recommendation = route_recommendation_of(agreement, open_intervention)

    # (5) Below the fold — the FieldSpecialist's recent raw rows (≤10) and the hub's two counts.
    recent_raw_rows: list[dict[str, Any]] = []
    hub_complaint_count: int | None = None
    hub_survey_count: int | None = None
    hub_denominator: int | None = None
    if specialist_id is not None:
        cur.execute(
            """
            SELECT request_id, alnum_request_id, specialist_id, hub_name, city, channel,
                   created_at, voc_case_id, case_status, is_painful
              FROM specialist_wbr.order_fact
             WHERE specialist_id = %s AND e_date >= %s AND e_date <= %s
               AND (is_painful OR voc_case_id IS NOT NULL)
             ORDER BY created_at DESC
             LIMIT 10
            """,
            (specialist_id, since, until),
        )
        for r in cur.fetchall():
            recent_raw_rows.append(
                {
                    "request_id": r[0],
                    "alnum_request_id": r[1],
                    "specialist_id": int(r[2]) if r[2] is not None else None,
                    "hub": r[3],
                    "city": r[4],
                    "channel": r[5],
                    "event_timestamp": _iso(r[6]),
                    "voc_case_id": int(r[7]) if r[7] is not None else None,
                    "case_status": case_state(r[8], r[0]) if r[7] is not None else None,
                    "source": "complaint" if r[7] is not None else "survey",
                }
            )
    if hub_id is not None:
        cur.execute(
            """
            SELECT COUNT(*) FILTER (WHERE voc_case_id IS NOT NULL),
                   COUNT(*) FILTER (WHERE is_painful),
                   COUNT(*)
              FROM specialist_wbr.order_fact
             WHERE hub_id = %s AND task_status = 3
               AND e_date >= %s AND e_date <= %s
            """,
            (hub_id, since, until),
        )
        hub_complaint_count, hub_survey_count, hub_denominator = (int(v) for v in cur.fetchone())

    below_fold = {
        "recent_raw_rows": recent_raw_rows,
        "hub_complaint_count_8w": hub_complaint_count,
        "hub_survey_count_8w": hub_survey_count,
        "hub_denominator_n": hub_denominator,
        "specialist_rows_href": rows_href(METRIC_SURVEY, "numerator", {"specialist_id": specialist_id, **window_filters}),
        "hub_rows_href": rows_href(METRIC_SURVEY, "numerator", {"hub_id": hub_id, **window_filters}),
        "hub_complaint_rows_href": rows_href(METRIC_VERIFIED, "numerator", {"hub_id": hub_id, **window_filters}),
        "hub_denominator_rows_href": rows_href("orders-completed", "denominator", {"hub_id": hub_id, **window_filters}),
    }

    # (6) First-sentence slots — ids only, values only, never prose (R43 / hld §6).
    sentence_slots = {
        "request-id": request_id,
        "specialist-name": specialist["name_canonical"] if specialist else None,
        "hub-name": hub["hub_name"] if hub else None,
        "verified-complaints": verified_count,
        "survey-painful-pricks": survey_count,
        "draws": denominator_n,
        "weeks": weeks,
        "agreement": agreement,
        "cohort-name": cohort_badge["cohort_name"] if cohort_badge else None,
        "cohort-type": cohort_badge["cohort_type"] if cohort_badge else None,
        "intervention-type": last_intervention["type"] if last_intervention else None,
        "intervention-date": last_intervention["occurred_on"] if last_intervention else None,
        "route-recommendation": route_recommendation,
    }

    return {
        "voc_case_id": voc_case_id,
        "case_status": case_state(case.get("pipeline_status"), request_id),
        "sentence_slots": sentence_slots,
        "specialist": specialist,
        "hub": hub,
        "channel": event.get("channel") if event else None,
        "signals": signals,
        "agreement": agreement,
        "cohort_badge": cohort_badge,
        "last_intervention": last_intervention,
        "customer_comment_masked": COMMENT_MASK if event and event.get("feedback_comment") else None,
        "patient_number_masked": event.get("patient_number_masked") if event else None,
        "nps_score": int(event["nps"]) if event and event.get("nps") is not None else None,
        "below_fold": below_fold,
        "route_recommendation": route_recommendation,
        "as_of": _iso(as_of),
        "provisional": bool(hasattr(as_of, "date") and (as_of.date() - until).days < 7),
        "period": {"grain": "rolling", "since": _iso(since), "until": _iso(until), "weeks": weeks},
        "test_excluded": test_excluded,
        "blocked_on": [
            "specialist_wbr.canonical_issue_decision (no migration number allocated; verified-complaint count unwired)",
        ],
    }


def _fetch_source_panel(voc_case_id: int, weeks: int) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            case = _load_case(cur, voc_case_id)
            if case is None:
                raise HTTPException(status_code=404, detail=f"voc_case_id {voc_case_id} not found")
            if not _table_present(cur, "specialist_wbr.order_fact"):
                raise HTTPException(status_code=503, detail=FACT_ABSENT_DETAIL)
            return build_source_panel(cur, case, weeks)


def _emit_access_log(*, ctx: AccessContext, endpoint: str, notes: str) -> None:
    """GOV-1/PUB-1 — one rbac.access_log row; best effort, never blocks the response."""
    try:
        with pg_conn() as conn:
            with conn.cursor() as cur:
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=endpoint,
                    method="GET",
                    status_code=200,
                    pii_revealed=False,
                    notes=notes,
                )
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("access_log_insert_failed", extra={"endpoint": endpoint, "error": str(exc)[:200]})


# --------------------------------------------------------------------------- #
# routes                                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — source-panel builder masks customer comment and patient number under GOV-2; CSV contains operational IDs only.
@router.get(
    "/case/{voc_case_id}/source-panel",
    summary="V2-COMPLAINT — complaint → source panel (read)",
    dependencies=[Depends(require_internal_key)],
)
def source_panel(
    voc_case_id: int = Path(..., ge=1),
    weeks: int = Query(8, ge=1, le=52),
    ctx: AccessContext = Depends(get_ctx),
    _tier: AccessContext = Depends(_REQUIRE_READ_TIER),
) -> dict[str, Any]:
    _ = ctx
    return _fetch_source_panel(voc_case_id, weeks)


def panel_csv_rows(panel: dict[str, Any]) -> list[dict[str, Any]]:
    """The panel's own rows (below-fold raw rows), tagged by side. Labels never bare 'VPP'."""
    out: list[dict[str, Any]] = []
    for r in panel["below_fold"]["recent_raw_rows"]:
        is_complaint = r.get("source") == "complaint"
        cs = r.get("case_status") or {}
        out.append(
            {
                "side": "verified_complaint" if is_complaint else "survey_painful_prick",
                "metric_id": METRIC_VERIFIED if is_complaint else METRIC_SURVEY,
                "request_id": r.get("request_id"),
                "alnum_request_id": r.get("alnum_request_id"),
                "specialist_id": r.get("specialist_id"),
                "hub": r.get("hub"),
                "city": r.get("city"),
                "channel": r.get("channel"),
                "event_timestamp": r.get("event_timestamp"),
                "voc_case_id": r.get("voc_case_id"),
                "case_status": cs.get("state_code"),
                "label": LABEL_VERIFIED if is_complaint else LABEL_SURVEY,
            }
        )
    return out


# pii-mask: not-applicable — source-panel builder masks customer comment and patient number under GOV-2; CSV contains operational IDs only.
@router.get(
    "/case/{voc_case_id}/source-panel/export.csv",
    summary="V2-COMPLAINT — CSV twin of the panel (PUB-1)",
    dependencies=[Depends(require_internal_key)],
)
def source_panel_csv(
    voc_case_id: int = Path(..., ge=1),
    weeks: int = Query(8, ge=1, le=52),
    ctx: AccessContext = Depends(get_ctx),
    _tier: AccessContext = Depends(_REQUIRE_READ_TIER),
) -> StreamingResponse:
    panel = _fetch_source_panel(voc_case_id, weeks)
    rows = panel_csv_rows(panel)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"source-panel_{voc_case_id}_{ts}.csv"
    excl = panel["test_excluded"]
    header1 = (
        f"# scope=voc_case_id:{voc_case_id} weeks={weeks}"
        f" since={panel['period']['since']} until={panel['period']['until']}"
        f" as_of={panel['as_of']}"
        f" test_excluded={excl.get('specialist')}e/{excl.get('hubs')}h"
        f" divergence=VPP_(verified_complaints)_!=_VPP_(survey)"
    )
    buf = io.StringIO()
    buf.write(header1 + "\r\n")
    writer = csv.DictWriter(buf, fieldnames=_CSV_COLS, lineterminator="\r\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in _CSV_COLS})
    body = buf.getvalue()
    endpoint = f"/v1/voc/case/{voc_case_id}/source-panel/export.csv"
    _emit_access_log(ctx=ctx, endpoint=endpoint, notes=f"source-panel.export.csv:n={len(rows)}")
    return StreamingResponse(
        iter([body]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(len(rows)),
            "Cache-Control": "no-store",
        },
    )
