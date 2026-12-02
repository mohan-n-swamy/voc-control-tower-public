"""
academy_digest_worker — TrainingAcademy daily/weekly Slack digest (PRD F33/F38).

Read-only fan-out over academy_api (C11):
  GET /v1/TrainingAcademy/summary                                   -> org KPIs + dept leaderboard
  GET /v1/TrainingAcademy/followups                                 -> overdue rollups by course/location/manager
  GET /v1/TrainingAcademy/legend                                    -> shared ladder legend

Compares the current /summary KPIs against the most recent frozen snapshot of
the same cadence in TrainingAcademy.published_report_snapshot. Daily reports show
day-over-day (DoD) movement; weekly/adhoc reports retain week-over-week (WoW)
movement, then:
  1. Builds a Slack message (text + blocks) from
     data/TrainingAcademy-config/slack_template.json (lld.md §9, verbatim).
  2. POSTs it to the Slack incoming-webhook URL (ACADEMY_SLACK_WEBHOOK_URL).
  3. INSERTs the frozen snapshot into TrainingAcademy.published_report_snapshot. The
     snapshot is the same-cadence comparison baseline for the NEXT run (S6 —
     published reports are immutable; late-arriving data never restates it).

Auth to academy_api: header X-Internal-Key = ${VOC_CT_INTERNAL_API_KEY}
(REAL contract from src/shared/middleware.py:60 — NOT the lld.md §10 sketch).

Cadence: daily 11:00 IST (= 05:30 UTC, after the daily Mple sync) and weekly
Sunday 09:00 IST (= 03:30 UTC) via separate systemd timers. Operators can
override OnCalendar with standard systemd timer drop-ins.
Admin "release now" = run the worker manually out-of-schedule (F33).

Concurrency: a cadence-specific Postgres advisory lock prevents duplicate
releases. A successful snapshot makes later runs for the same calendar day
(daily) or ISO week (weekly/adhoc) idempotent: they return
``already_published`` without another Slack POST or INSERT. dry_run skips both
POST and INSERT.

Exit codes (per src/workers/_cli.py):
  0 = OK (Slack posted + snapshot inserted, OR dry_run)
  1 = UPSTREAM (academy_api repeatedly 5xx / unreachable; Slack webhook repeatedly 5xx)
  2 = DATA (academy_api returned non-200 decode / empty summary; nothing to publish)
  3 = CONFIG (missing ACADEMY_SLACK_WEBHOOK_URL, VOC_CT_INTERNAL_API_KEY,
              ACADEMY_API_BASE_URL placeholder, or invalid --mode)
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import AcademyDigestSummary
from src.workers.academy_report_delivery import (
    mark_delivery_ambiguous,
    mark_delivery_complete,
    mark_delivery_posted,
    mark_delivery_posting,
    reserve_delivery,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_API_BASE_URL = "http://voc-ct-academy-api:8024"
_API_SUMMARY_PATH = "/v1/TrainingAcademy/summary"
_API_FOLLOWUPS_PATH = "/v1/TrainingAcademy/followups"
_API_LEGEND_PATH = "/v1/TrainingAcademy/legend"
_HTTP_TIMEOUT_S = 15.0
_HTTP_STATUS_OK = 200
_HTTP_STATUS_UNAUTHORIZED = 401
_HTTP_STATUS_FORBIDDEN = 403

_REPORT_TYPE = "weekly_digest"  # Backward-compatible default for direct helper callers.
_ADVISORY_LOCK_BY_REPORT_TYPE = {
    "daily_digest": "TrainingAcademy.daily_digest.release.v1",
    "weekly_digest": "TrainingAcademy.weekly_digest.release.v1",
}

_TEMPLATE_PATH_DEFAULT = "data/TrainingAcademy-config/slack_template.json"
_IST = ZoneInfo("Asia/Kolkata")

DigestMode = Literal["daily", "weekly", "adhoc"]


@dataclass(frozen=True)
class _DigestCadence:
    report_type: Literal["daily_digest", "weekly_digest"]
    period_date: date
    comparison_label: Literal["DoD", "WoW"]
    movers_label: str
    header: str
    idempotency_period: str


def _digest_cadence(mode: DigestMode, today: date, template: dict) -> _DigestCadence:
    """Resolve user-visible cadence and DB grain from one validated mode."""

    if mode == "daily":
        return _DigestCadence(
            report_type="daily_digest",
            period_date=today,
            comparison_label="DoD",
            movers_label="Day-over-Day Movers",
            header="🎓 TrainingAcademy Daily Status — Training Compliance",
            idempotency_period="calendar day",
        )
    return _DigestCadence(
        report_type="weekly_digest",
        period_date=_week_monday(today),
        comparison_label="WoW",
        movers_label=template["sections"]["wow_movers"],
        header=template["header"],
        idempotency_period="ISO week",
    )


# ---------------------------------------------------------------------------
# DB helpers (psycopg sync — mirrors mple_module_sync.py pattern)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open the worker connection as the login role voc_orchestrator.

    ``voc_academy`` is deliberately NOLOGIN. Migration 155 gives
    ``voc_orchestrator`` only SELECT + INSERT on the immutable snapshot table
    and USAGE on its sequence; it never receives UPDATE or DELETE.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


_SELECT_PRIOR_SNAPSHOT_SQL = """
SELECT payload
  FROM TrainingAcademy.published_report_snapshot
 WHERE report_type = %s
   AND period_date < %s
 ORDER BY period_date DESC, generated_at DESC
 LIMIT 1
"""

_SELECT_EXISTING_SNAPSHOT_SQL = """
SELECT snapshot_id
  FROM TrainingAcademy.published_report_snapshot
 WHERE report_type = %s
   AND period_date = %s
 ORDER BY generated_at DESC
 LIMIT 1
"""

_INSERT_SNAPSHOT_SQL = """
INSERT INTO TrainingAcademy.published_report_snapshot (period_date, report_type, payload)
VALUES (%s, %s, %s::jsonb)
RETURNING snapshot_id
"""

_TRY_ADVISORY_LOCK_SQL = "SELECT pg_try_advisory_lock(hashtext(%s))"
_RELEASE_ADVISORY_LOCK_SQL = "SELECT pg_advisory_unlock(hashtext(%s))"


class PriorSnapshotUnavailable(RuntimeError):
    """Prior-snapshot SELECT failed after its transaction was rolled back."""


def _try_acquire_run_lock(
    conn,
    log: logging.Logger,
    *,
    report_type: str = _REPORT_TYPE,
) -> Optional[bool]:
    """Acquire one cross-process release lock without waiting."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                _TRY_ADVISORY_LOCK_SQL,
                (_ADVISORY_LOCK_BY_REPORT_TYPE[report_type],),
            )
            row = cur.fetchone()
        return bool(row and row[0])
    except Exception as exc:
        log.error("digest_lock_acquire_failed", extra={"exc_class": type(exc).__name__})
        return None


def _release_run_lock(
    conn,
    log: logging.Logger,
    *,
    report_type: str = _REPORT_TYPE,
) -> None:
    """Best-effort advisory-lock release; connection close is the backstop."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                _RELEASE_ADVISORY_LOCK_SQL,
                (_ADVISORY_LOCK_BY_REPORT_TYPE[report_type],),
            )
    except Exception as exc:
        log.warning("digest_lock_release_failed", extra={"exc_class": type(exc).__name__})


def _find_existing_snapshot(
    conn,
    period_date: date,
    log: logging.Logger,
    *,
    report_type: str = _REPORT_TYPE,
) -> tuple[bool, Optional[int]]:
    """Return ``(query_ok, snapshot_id)`` for this report period.

    Query failure is distinct from an empty result so the caller fails closed
    instead of risking a duplicate Slack post when idempotency cannot be proven.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(_SELECT_EXISTING_SNAPSHOT_SQL, (report_type, period_date))
            row = cur.fetchone()
        return True, int(row[0]) if row else None
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error(
            "existing_snapshot_check_failed",
            extra={"exc_class": type(exc).__name__},
        )
        return False, None


def _load_prior_snapshot(
    conn,
    period_date: date,
    log: logging.Logger,
    *,
    report_type: str = _REPORT_TYPE,
) -> Optional[dict]:
    """Return the most recent same-cadence frozen payload (dict), or None.

    None on first-ever run — the comparison section has no baseline. A SELECT
    error is rolled back and fails the run closed; continuing would leave
    psycopg's transaction aborted before persistence.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(_SELECT_PRIOR_SNAPSHOT_SQL, (report_type, period_date))
            row = cur.fetchone()
        if row is None:
            log.info("no_prior_snapshot_first_run")
            return None
        payload = row[0]
        if not isinstance(payload, dict):
            return None
        # v1 envelope freezes every published artifact. Older snapshots stored
        # the summary directly; retain that read compatibility for WoW.
        nested_summary = payload.get("summary")
        return nested_summary if isinstance(nested_summary, dict) else payload
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error(
            "prior_snapshot_load_failed",
            extra={"exc_class": type(exc).__name__},
        )
        raise PriorSnapshotUnavailable("prior snapshot query failed") from exc


def _insert_snapshot(
    conn,
    period_date: date,
    payload: dict,
    log: logging.Logger,
    *,
    report_type: str = _REPORT_TYPE,
) -> Optional[int]:
    """INSERT the frozen snapshot; return snapshot_id (None on failure).

    Per S6 the snapshot is immutable and append-only — no UPSERT, no
    ON CONFLICT. period_date = the calendar day for daily reports and ISO
    Monday for weekly/adhoc reports.
    """
    try:
        payload_json = json.dumps(payload, default=str, ensure_ascii=False)
        with conn.cursor() as cur:
            cur.execute(_INSERT_SNAPSHOT_SQL, (period_date, report_type, payload_json))
            snapshot_id: int = cur.fetchone()[0]
        conn.commit()
        return snapshot_id
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error("snapshot_insert_failed", extra={"reason": str(exc)[:200]})
        return None


# ---------------------------------------------------------------------------
# ISO-week helper
# ---------------------------------------------------------------------------


def _week_monday(d: date) -> date:
    """Return the Monday of the ISO week containing d (period_date grain).

    Uses date arithmetic only — no Date.now()/datetime.now() (forbidden in
    workflow scripts; fine here, but kept pure for testability).
    """
    return d - __import__("datetime").timedelta(days=d.weekday())


# ---------------------------------------------------------------------------
# HTTP fetch (httpx) — academy_api GETs
# ---------------------------------------------------------------------------


@dataclass
class _ApiResult:
    """Outcome of one academy_api GET."""

    status_code: int = 0
    payload: Optional[dict] = None
    error: Optional[str] = None  # 'auth' | 'config' | 'upstream' | 'decode' | 'empty'


def _summary_payload_valid(payload: object) -> bool:
    """Require every summary field used in the published Slack artifact."""
    if not isinstance(payload, dict):
        return False
    count_fields = (
        "headcount_active",
        "learners_adopted",
        "learners_completed",
        "learners_not_started",
    )
    percent_fields = ("pct_adopted", "pct_completed")
    return (
        all(isinstance(payload.get(key), int) and not isinstance(payload.get(key), bool) for key in count_fields)
        and all(
            isinstance(payload.get(key), (int, float)) and not isinstance(payload.get(key), bool)
            for key in percent_fields
        )
        and isinstance(payload.get("by_dept"), list)
        and isinstance(payload.get("last_synced_at"), str)
        and bool(payload["last_synced_at"].strip())
    )


def _build_http_client(timeout_s: float = _HTTP_TIMEOUT_S):
    """Defer httpx import so --help works without the dep installed."""
    import httpx  # type: ignore[import]

    return httpx.Client(timeout=timeout_s)


def _api_get(
    client,
    base_url: str,
    path: str,
    internal_key: str,
    log: logging.Logger,
    *,
    label: str,
) -> _ApiResult:
    """Single GET to academy_api with the REAL X-Internal-Key contract."""
    import httpx  # type: ignore[import]

    url = base_url.rstrip("/") + path
    headers = {"X-Internal-Key": internal_key, "Accept": "application/json"}
    try:
        resp = client.get(url, headers=headers)
    except httpx.TimeoutException:
        log.warning("academy_api_timeout", extra={"label": label, "path": path})
        return _ApiResult(error="upstream")
    except httpx.HTTPError as exc:
        log.warning("academy_api_http_error", extra={"label": label, "reason": str(exc)[:160]})
        return _ApiResult(error="upstream")

    status = resp.status_code
    if status == _HTTP_STATUS_OK:
        try:
            payload = resp.json()
        except (json.JSONDecodeError, ValueError):
            log.warning("academy_api_decode_error", extra={"label": label})
            return _ApiResult(status_code=status, error="decode")
        return _ApiResult(status_code=status, payload=payload)
    if status in (_HTTP_STATUS_UNAUTHORIZED, _HTTP_STATUS_FORBIDDEN):
        log.error("academy_api_auth_failed", extra={"label": label, "status": status})
        return _ApiResult(status_code=status, error="auth")
    log.warning("academy_api_unexpected_status", extra={"label": label, "status": status})
    return _ApiResult(status_code=status, error="upstream")


# ---------------------------------------------------------------------------
# Slack message formatting (template-driven, lld.md §9 verbatim)
# ---------------------------------------------------------------------------


def _load_template(path: str, log: logging.Logger) -> Optional[dict]:
    """Load and strictly validate lld.md §9's Slack template shape."""
    try:
        with open(path, encoding="utf-8") as f:
            tpl = json.load(f)
    except FileNotFoundError:
        log.error("slack_template_missing", extra={"path": path})
        return None
    except (json.JSONDecodeError, ValueError) as exc:
        log.error("slack_template_invalid_json", extra={"path": path, "reason": str(exc)[:160]})
        return None
    if not isinstance(tpl, dict):
        log.error("slack_template_not_object", extra={"path": path})
        return None
    required_top_level = {"header", "footer", "csv_url", "sections"}
    if set(tpl) != required_top_level:
        log.error(
            "slack_template_top_level_shape_invalid",
            extra={"path": path, "keys": sorted(map(str, tpl))},
        )
        return None
    if not all(isinstance(tpl[key], str) and tpl[key].strip() for key in ("header", "footer", "csv_url")):
        log.error("slack_template_header_footer_invalid", extra={"path": path})
        return None
    required_sections = {"kpis", "dept_leaderboard", "wow_movers", "followup_rollup"}
    sections = tpl["sections"]
    if not isinstance(sections, dict) or set(sections) != required_sections:
        log.error(
            "slack_template_sections_shape_invalid",
            extra={"path": path, "keys": sorted(map(str, sections)) if isinstance(sections, dict) else None},
        )
        return None
    if not all(isinstance(sections[key], str) and sections[key] for key in required_sections):
        log.error("slack_template_section_labels_invalid", extra={"path": path})
        return None
    return tpl


@dataclass(frozen=True)
class DigestConfiguration:
    webhook_url: str
    internal_key: str
    template: dict
    csv_url: str


def _resolve_digest_configuration(
    *,
    api_base_url: str,
    template_path: str,
    log: logging.Logger,
) -> tuple[Optional[DigestConfiguration], Optional[str]]:
    """Resolve every local prerequisite without opening DB/HTTP connections."""

    webhook_url = os.environ.get("ACADEMY_SLACK_WEBHOOK_URL", "").strip()
    if not webhook_url:
        log.error("slack_webhook_url_missing")
        return None, "ACADEMY_SLACK_WEBHOOK_URL not set"
    internal_key = os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip()
    if not internal_key:
        log.error("internal_key_missing")
        return None, "VOC_CT_INTERNAL_API_KEY not set"

    parsed_api = urlparse(api_base_url)
    allowed_api_hosts = {
        host.strip()
        for host in os.environ.get(
            "ACADEMY_API_ALLOWED_HOSTS",
            "voc-ct-academy-api:8024,localhost:8024,127.0.0.1:8024",
        ).split(",")
        if host.strip()
    }
    if parsed_api.scheme not in {"http", "https"} or parsed_api.netloc not in allowed_api_hosts:
        log.error("api_base_url_rejected", extra={"netloc": parsed_api.netloc})
        return None, "api_base_url not in allowlist"

    template = _load_template(template_path, log)
    if template is None:
        return None, f"slack_template load failed: {template_path}"
    csv_url = os.environ.get("ACADEMY_DIGEST_CSV_URL", template["csv_url"]).strip()
    parsed_csv = urlparse(csv_url)
    allowed_csv_hosts = {
        host.strip()
        for host in os.environ.get(
            "ACADEMY_DIGEST_CSV_ALLOWED_HOSTS",
            "app.example.org",
        ).split(",")
        if host.strip()
    }
    if parsed_csv.scheme != "https" or parsed_csv.netloc not in allowed_csv_hosts:
        log.error("csv_url_rejected", extra={"netloc": parsed_csv.netloc})
        return None, "digest CSV URL not in allowlist"
    return (
        DigestConfiguration(
            webhook_url=webhook_url,
            internal_key=internal_key,
            template=template,
            csv_url=csv_url,
        ),
        None,
    )


def validate_digest_configuration(
    *,
    api_base_url: Optional[str] = None,
    template_path: Optional[str] = None,
    log: Optional[logging.Logger] = None,
) -> Optional[str]:
    """Return a safe error string for manual-release admission, else None."""

    _, error = _resolve_digest_configuration(
        api_base_url=api_base_url or os.environ.get("ACADEMY_API_BASE_URL", _DEFAULT_API_BASE_URL),
        template_path=template_path or os.environ.get("ACADEMY_DIGEST_TEMPLATE_PATH", _TEMPLATE_PATH_DEFAULT),
        log=log or logging.getLogger("TrainingAcademy-digest-config"),
    )
    return error


def _fmt_pct(v, log: logging.Logger, *, field_name: str) -> str:
    """Format a 0–100 JSON number; strings (even numeric) are schema drift."""
    if v is None:
        return "—"
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        log.warning("academy_digest_numeric_shape_invalid", extra={"field": field_name, "value_type": type(v).__name__})
        return "—"
    return f"{float(v):.1f}%"


def _fmt_count(v, log: logging.Logger, *, field_name: str) -> str:
    """Format a JSON integer count without silently accepting strings/bools."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        log.warning("academy_digest_numeric_shape_invalid", extra={"field": field_name, "value_type": type(v).__name__})
        return "—"
    return str(int(v))


def _fmt_delta(
    curr,
    prev,
    log: logging.Logger,
    *,
    field_name: str,
    comparison_label: str = "WoW",
) -> str:
    """Format a period delta; log an unexpected non-numeric value, never hide it."""
    if curr is None or prev is None:
        return ""
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (curr, prev)):
        log.warning(
            "academy_digest_numeric_shape_invalid",
            extra={"field": field_name, "current_type": type(curr).__name__, "prior_type": type(prev).__name__},
        )
        return ""
    delta = float(curr) - float(prev)
    sign = "+" if delta >= 0 else ""
    return f" ({sign}{delta:.1f}pp {comparison_label})"


def _by_dept_lookup(summary: dict, log: logging.Logger, *, snapshot: str) -> dict[str, dict]:
    """Index DeptSummary rows by required dept_code, logging malformed rows."""
    out: dict[str, dict] = {}
    rows = summary.get("by_dept")
    if rows is None:
        return out
    if not isinstance(rows, list):
        log.warning(
            "academy_digest_dept_shape_invalid",
            extra={"snapshot": snapshot, "reason": "by_dept_not_list", "value_type": type(rows).__name__},
        )
        return out
    for index, d in enumerate(rows):
        if not isinstance(d, dict) or not isinstance(d.get("dept_code"), str) or not d["dept_code"].strip():
            log.warning(
                "academy_digest_dept_shape_invalid",
                extra={"snapshot": snapshot, "index": index, "reason": "missing_or_invalid_dept_code"},
            )
            continue
        out[d["dept_code"]] = d
    return out


def _compute_wow_movers(
    summary: dict,
    prior_summary: Optional[dict],
    log: logging.Logger,
) -> list[dict]:
    """Top WoW movers by pct_completed across depts. Empty if no prior snapshot.

    Returns all changed depts as {dept_code, dept_name, curr_pct, prev_pct,
    delta_pp}. Formatting chooses the biggest gains and declines separately.
    """
    if not prior_summary:
        return []
    curr_depts = _by_dept_lookup(summary, log, snapshot="current")
    prev_depts = _by_dept_lookup(prior_summary, log, snapshot="prior")
    movers: list[dict] = []
    for code, curr in curr_depts.items():
        prev = prev_depts.get(code)
        if prev is None:
            continue
        curr_pct = curr.get("pct_completed")
        prev_pct = prev.get("pct_completed")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (curr_pct, prev_pct)):
            log.warning(
                "academy_digest_numeric_shape_invalid",
                extra={
                    "field": "by_dept.pct_completed",
                    "dept_code": code,
                    "current_type": type(curr.get("pct_completed")).__name__,
                    "prior_type": type(prev.get("pct_completed")).__name__,
                },
            )
            continue
        delta = float(curr_pct) - float(prev_pct)
        movers.append(
            {
                "dept_code": code,
                "dept_name": curr.get("dept_name") or code,
                "curr_pct": curr.get("pct_completed"),
                "prev_pct": prev.get("pct_completed"),
                "delta_pp": delta,
            }
        )
    movers.sort(key=lambda m: abs(m["delta_pp"]), reverse=True)
    return movers


def _build_slack_message(
    template: dict,
    summary: dict,
    followups: dict,
    legend: dict,
    wow_movers: list[dict],
    prior_summary: Optional[dict],
    as_of: str,
    csv_url: str,
    log: logging.Logger,
    *,
    comparison_label: str = "WoW",
    movers_label: Optional[str] = None,
    header_override: Optional[str] = None,
) -> dict:
    """Build the Slack incoming-webhook payload (text + blocks).

    No learner PII: org/dept/course/location/manager aggregates only. Every
    visual percentage is paired with the exact count available behind it.
    """
    sections = template["sections"]  # _load_template validates exact required keys.
    kpi_label = sections["kpis"]
    dept_label = sections["dept_leaderboard"]
    wow_label = movers_label or sections["wow_movers"]
    followup_label = sections["followup_rollup"]
    header = header_override or template["header"]
    footer = template["footer"]

    prior = prior_summary or {}
    assigned = None
    if all(
        isinstance(summary.get(key), int) and not isinstance(summary.get(key), bool)
        for key in ("learners_adopted", "learners_not_started")
    ):
        assigned = summary["learners_adopted"] + summary["learners_not_started"]

    kpi_lines = [f"*{kpi_label}*"]
    kpi_lines.append(
        f"• Active headcount: {_fmt_count(summary.get('headcount_active'), log, field_name='headcount_active')}"
    )
    kpi_lines.append(
        f"• Adopted: {_fmt_count(summary.get('learners_adopted'), log, field_name='learners_adopted')}"
        f" of {assigned if assigned is not None else '—'} assigned · "
        f"{_fmt_pct(summary.get('pct_adopted'), log, field_name='pct_adopted')}"
        f"{_fmt_delta(summary.get('pct_adopted'), prior.get('pct_adopted'), log, field_name='pct_adopted', comparison_label=comparison_label)}"
    )
    kpi_lines.append(
        f"• Fully complete: {_fmt_count(summary.get('learners_completed'), log, field_name='learners_completed')}"
        f" of {assigned if assigned is not None else '—'} assigned · "
        f"{_fmt_pct(summary.get('pct_completed'), log, field_name='pct_completed')}"
        f"{_fmt_delta(summary.get('pct_completed'), prior.get('pct_completed'), log, field_name='pct_completed', comparison_label=comparison_label)}"
    )
    kpi_lines.append(f"• Avg assessment score: {_fmt_pct(summary.get('avg_score'), log, field_name='avg_score')}")

    dept_rows = [
        row
        for row in (summary.get("by_dept") or [])
        if isinstance(row, dict)
        and isinstance(row.get("pct_completed"), (int, float))
        and not isinstance(row.get("pct_completed"), bool)
    ]
    ranked = sorted(
        dept_rows, key=lambda row: (-float(row["pct_completed"]), str(row.get("dept_name") or row.get("dept_code")))
    )
    top = ranked[:3]
    top_codes = {row.get("dept_code") for row in top}
    worst = [row for row in reversed(ranked) if row.get("dept_code") not in top_codes][:3]
    dept_lines = [f"*{dept_label}*", "_Top 3 by completion_" if top else "_No department data_"]
    if not top:
        dept_lines[-1] = "_No department data_"
    for row in top:
        dept_lines.append(
            f"• {row.get('dept_name') or row.get('dept_code')}: "
            f"{_fmt_pct(row.get('pct_completed'), log, field_name='by_dept.pct_completed')} · "
            f"{_fmt_count(row.get('headcount_assigned'), log, field_name='by_dept.headcount_assigned')} assigned"
        )
    if worst:
        dept_lines.append("_Needs focus (worst 3)_")
        for row in worst:
            dept_lines.append(
                f"• {row.get('dept_name') or row.get('dept_code')}: "
                f"{_fmt_pct(row.get('pct_completed'), log, field_name='by_dept.pct_completed')} · "
                f"{_fmt_count(row.get('headcount_assigned'), log, field_name='by_dept.headcount_assigned')} assigned"
            )

    wow_lines = [f"*{wow_label}*"]
    gains = sorted((m for m in wow_movers if m["delta_pp"] > 0), key=lambda m: -m["delta_pp"])[:3]
    declines = sorted((m for m in wow_movers if m["delta_pp"] < 0), key=lambda m: m["delta_pp"])[:3]
    if not gains and not declines:
        wow_lines.append("• No prior comparable snapshot" if prior_summary is None else "• No department movement")
    for label, rows in (("Biggest gains", gains), ("Biggest declines", declines)):
        if rows:
            wow_lines.append(f"_{label}_")
            for mover in rows:
                wow_lines.append(
                    f"• {mover['dept_name']}: {_fmt_pct(mover['curr_pct'], log, field_name='wow_movers.curr_pct')} "
                    f"({mover['delta_pp']:+.1f}pp)"
                )

    course_counts: dict[str, int] = {}
    for row in followups.get("individuals") or []:
        if not isinstance(row, dict):
            continue
        course = row.get("training_name")
        if isinstance(course, str) and course:
            course_counts[course] = course_counts.get(course, 0) + 1
    followup_lines = [f"*{followup_label}*", f"• Total overdue: {sum(course_counts.values())}"]
    for course, count in sorted(course_counts.items(), key=lambda item: (-item[1], item[0]))[:5]:
        followup_lines.append(f"• Course · {course}: {count}")
    for key, label, name_key in (
        ("location_rollups", "Location", "location"),
        ("manager_rollups", "Manager", "manager_name"),
    ):
        rows = followups.get(key) or []
        for row in rows[:5] if isinstance(rows, list) else []:
            if isinstance(row, dict):
                followup_lines.append(
                    f"• {label} · {row.get(name_key) or '—'}: "
                    f"{_fmt_count(row.get('overdue_count'), log, field_name=f'{key}.overdue_count')}"
                )

    legend_lines = ["*Achievement ladder*"]
    for item in legend.get("levels") or []:
        if isinstance(item, dict):
            legend_lines.append(f"• {item.get('level') or '—'} — {item.get('description') or '—'}")

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"*As of source sync:* {as_of}"}]},
    ]
    for lines in (kpi_lines, dept_lines, wow_lines, followup_lines, legend_lines):
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}})
        blocks.append({"type": "divider"})
    blocks.append(
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"<{csv_url}|Open current CSV export>\n{footer}"},
        }
    )
    return {"text": f"{header} — as of {as_of}", "blocks": blocks}


# ---------------------------------------------------------------------------
# Slack webhook POST
# ---------------------------------------------------------------------------


def _post_to_slack(
    client,
    webhook_url: str,
    message: dict,
    log: logging.Logger,
) -> tuple[bool, Optional[str]]:
    """POST the message to the Slack incoming webhook.

    Returns (ok, error). Slack returns HTTP 200 with body 'ok' on success.
    """
    import httpx  # type: ignore[import]

    try:
        resp = client.post(webhook_url, json=message)
    except httpx.TimeoutException:
        log.error("slack_post_timeout")
        return False, "timeout"
    except httpx.HTTPError as exc:
        # exc str() can embed the webhook URL (a credential) — class name only.
        log.error("slack_post_http_error", extra={"exc_class": type(exc).__name__})
        return False, "http_error"

    if resp.status_code == _HTTP_STATUS_OK:
        log.info("slack_post_ok")
        return True, None
    log.error(
        "slack_post_failed",
        extra={"status": resp.status_code, "body_prefix": (resp.text or "")[:160]},
    )
    return False, f"status_{resp.status_code}"


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


@dataclass
class _RunCounters:
    api_summary_ok: bool = False
    api_followups_ok: bool = False
    api_legend_ok: bool = False
    prior_snapshot_found: bool = False
    snapshot_inserted_id: Optional[int] = None
    slack_posted: bool = False
    wow_mover_count: int = 0
    warnings: list[str] = field(default_factory=list)


def _run(
    mode: str,
    dry_run: bool,
    api_base_url: str,
    template_path: str,
    log: logging.Logger,
) -> AcademyDigestSummary:
    """Core flow: fetch -> same-cadence comparison -> POST -> snapshot.

    Single academy_api GET per endpoint (no pagination). Comparison baseline =
    most recent snapshot with this run's distinct report type.
    """
    counters = _RunCounters()
    today_iso = os.environ.get("ACADEMY_DIGEST_TODAY")  # test override (YYYY-MM-DD)
    today = datetime.now(_IST).date() if not today_iso else date.fromisoformat(today_iso)

    # --- Config gate ---
    digest_config, config_error = _resolve_digest_configuration(
        api_base_url=api_base_url,
        template_path=template_path,
        log=log,
    )
    if digest_config is None:
        summary = AcademyDigestSummary(mode=mode, status="error", error=config_error)
        summary.exit_code = int(ExitCode.CONFIG)
        return summary
    webhook_url = digest_config.webhook_url
    internal_key = digest_config.internal_key
    template = digest_config.template
    csv_url = digest_config.csv_url
    cadence = _digest_cadence(mode, today, template)
    period_date = cadence.period_date
    report_type = cadence.report_type

    # --- DB connection (for same-cadence baseline + snapshot write) ---
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        # DSN (user/pw/host) can appear in psycopg exception text — class name only.
        log.error("db_connect_failed", extra={"exc_class": type(exc).__name__})
        summary = AcademyDigestSummary(mode=mode, status="error", error="DB connect failed")
        summary.exit_code = int(ExitCode.UPSTREAM)
        return summary

    lock_state = _try_acquire_run_lock(conn, log, report_type=report_type)
    if lock_state is None:
        _close(conn)
        summary = AcademyDigestSummary(mode=mode, status="error", error="digest concurrency lock unavailable")
        summary.exit_code = int(ExitCode.UPSTREAM)
        return summary
    if lock_state is False:
        _close(conn)
        summary = AcademyDigestSummary(
            mode=mode,
            status="busy",
            period_date=period_date.isoformat(),
            warnings=["another digest release is already running"],
        )
        summary.exit_code = int(ExitCode.OK)
        return summary

    if not dry_run:
        idempotency_ok, existing_snapshot_id = _find_existing_snapshot(
            conn,
            period_date,
            log,
            report_type=report_type,
        )
        if not idempotency_ok:
            _release_run_lock(conn, log, report_type=report_type)
            _close(conn)
            summary = AcademyDigestSummary(
                mode=mode,
                status="error",
                period_date=period_date.isoformat(),
                error="digest idempotency check unavailable",
            )
            summary.exit_code = int(ExitCode.UPSTREAM)
            return summary
        if existing_snapshot_id is not None:
            _release_run_lock(conn, log, report_type=report_type)
            _close(conn)
            summary = AcademyDigestSummary(
                mode=mode,
                status="already_published",
                period_date=period_date.isoformat(),
                snapshot_inserted_id=existing_snapshot_id,
                warnings=[f"digest already published for this {cadence.idempotency_period}"],
            )
            summary.exit_code = int(ExitCode.OK)
            return summary

    try:
        prior_summary = _load_prior_snapshot(
            conn,
            period_date,
            log,
            report_type=report_type,
        )
    except PriorSnapshotUnavailable:
        _release_run_lock(conn, log, report_type=report_type)
        _close(conn)
        summary = AcademyDigestSummary(
            mode=mode,
            status="error",
            period_date=period_date.isoformat(),
            error="prior digest snapshot unavailable",
        )
        summary.exit_code = int(ExitCode.UPSTREAM)
        return summary
    counters.prior_snapshot_found = prior_summary is not None

    # --- HTTP client (shared for academy_api + Slack) ---
    try:
        client = _build_http_client()
    except Exception as exc:
        log.error("httpx_init_failed", extra={"reason": str(exc)[:200]})
        _release_run_lock(conn, log, report_type=report_type)
        _close(conn)
        summary = AcademyDigestSummary(mode=mode, status="error", error=f"httpx init: {exc}")
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    abort_reason: Optional[str] = None

    try:
        # --- GET /summary ---
        s = _api_get(client, api_base_url, _API_SUMMARY_PATH, internal_key, log, label="summary")
        if s.error == "auth":
            abort_reason = "auth"
        elif s.error in ("upstream", "decode"):
            abort_reason = "upstream"
        elif not _summary_payload_valid(s.payload):
            abort_reason = "data"
        else:
            counters.api_summary_ok = True
            summary_resp = s.payload

        # --- GET /followups (required: course + location + manager rollups) ---
        followups_resp: dict = {}
        if abort_reason is None:
            f = _api_get(
                client,
                api_base_url,
                _API_FOLLOWUPS_PATH,
                internal_key,
                log,
                label="followups",
            )
            if f.error is None and isinstance(f.payload, dict) and f.payload.get("configuration_complete") is True:
                counters.api_followups_ok = True
                followups_resp = f.payload
            elif f.error == "auth":
                abort_reason = "auth"
            elif f.error in ("upstream", "decode"):
                abort_reason = "upstream"
            else:
                abort_reason = "data"

        # --- GET /legend (required: same constants as API/UI/CSV) ---
        legend_resp: dict = {}
        if abort_reason is None:
            legend_result = _api_get(
                client,
                api_base_url,
                _API_LEGEND_PATH,
                internal_key,
                log,
                label="legend",
            )
            if (
                legend_result.error is None
                and isinstance(legend_result.payload, dict)
                and isinstance(legend_result.payload.get("levels"), list)
                and legend_result.payload["levels"]
            ):
                counters.api_legend_ok = True
                legend_resp = legend_result.payload
            elif legend_result.error == "auth":
                abort_reason = "auth"
            elif legend_result.error in ("upstream", "decode"):
                abort_reason = "upstream"
            else:
                abort_reason = "data"

        if abort_reason is None:
            # --- Same-cadence comparison (DoD for daily; WoW otherwise) ---
            wow_movers = _compute_wow_movers(summary_resp, prior_summary, log)
            counters.wow_mover_count = len(wow_movers)
            as_of = summary_resp.get("last_synced_at")
            if not isinstance(as_of, str) or not as_of.strip():
                abort_reason = "data"
            else:
                message = _build_slack_message(
                    template,
                    summary_resp,
                    followups_resp,
                    legend_resp,
                    wow_movers,
                    prior_summary,
                    as_of,
                    csv_url,
                    log,
                    comparison_label=cadence.comparison_label,
                    movers_label=cadence.movers_label,
                    header_override=cadence.header,
                )
                snapshot_payload = {
                    "schema_version": 1,
                    "report_type": report_type,
                    "period_date": period_date.isoformat(),
                    "mode": mode,
                    "as_of": as_of,
                    "summary": summary_resp,
                    "followups": followups_resp,
                    "legend": legend_resp,
                    "csv_url": csv_url,
                    "slack_payload": message,
                }
                snapshot_payload["daily_movers" if mode == "daily" else "wow_movers"] = wow_movers

            if abort_reason is None and dry_run:
                log.info(
                    "digest_dry_run",
                    extra={
                        "period_date": period_date.isoformat(),
                        "wow_movers": counters.wow_mover_count,
                        "text_len": len(message.get("text", "")),
                    },
                )
            elif abort_reason is None:
                delivery = reserve_delivery(
                    conn,
                    report_type=report_type,
                    period_date=period_date,
                    payload=snapshot_payload,
                    log=log,
                )
                if delivery is None:
                    abort_reason = "delivery"
                elif delivery.status in {"posting", "ambiguous"}:
                    abort_reason = "delivery_ambiguous"
                elif delivery.status == "complete":
                    abort_reason = "delivery"
                else:
                    frozen_payload = delivery.payload
                    frozen_slack_payload = frozen_payload.get("slack_payload")
                    if not isinstance(frozen_slack_payload, dict):
                        abort_reason = "delivery"
                    elif delivery.status == "posted":
                        # A previous run confirmed Slack, then failed/crashed
                        # before the immutable snapshot completed. Recover from
                        # the exact frozen payload without another webhook call.
                        counters.slack_posted = True
                        counters.warnings.append("recovered confirmed Slack delivery without reposting")
                    elif not mark_delivery_posting(
                        conn,
                        report_type=report_type,
                        period_date=period_date,
                        log=log,
                    ):
                        abort_reason = "delivery"
                    else:
                        ok, slack_error = _post_to_slack(
                            client,
                            webhook_url,
                            frozen_slack_payload,
                            log,
                        )
                        counters.slack_posted = ok
                        if not ok:
                            mark_delivery_ambiguous(
                                conn,
                                report_type=report_type,
                                period_date=period_date,
                                reason=slack_error or "slack_delivery_unconfirmed",
                                log=log,
                            )
                            abort_reason = "delivery_ambiguous"
                        elif not mark_delivery_posted(
                            conn,
                            report_type=report_type,
                            period_date=period_date,
                            log=log,
                        ):
                            # Slack accepted, but durable confirmation failed.
                            # The committed `posting` row blocks auto-resend.
                            abort_reason = "delivery_ambiguous"

                    if abort_reason is None:
                        sid = _insert_snapshot(
                            conn,
                            period_date,
                            frozen_payload,
                            log,
                            report_type=report_type,
                        )
                        counters.snapshot_inserted_id = sid
                        if sid is None:
                            abort_reason = "snapshot"
                        elif not mark_delivery_complete(
                            conn,
                            report_type=report_type,
                            period_date=period_date,
                            snapshot_id=sid,
                            log=log,
                        ):
                            abort_reason = "delivery_finalize"
    finally:
        try:
            client.close()
        except Exception:
            pass
        _release_run_lock(conn, log, report_type=report_type)
        _close(conn)

    # --- Status mapping ---
    if abort_reason == "auth":
        status = "error"
        exit_code = int(ExitCode.CONFIG)
        error_msg = "academy_api auth failed (401/403)"
    elif abort_reason == "upstream":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "academy_api upstream error (5xx/timeout/decode)"
    elif abort_reason == "data":
        status = "error"
        exit_code = int(ExitCode.DATA)
        error_msg = "academy_api digest payload incomplete (summary/followups/legend/as-of)"
    elif abort_reason == "delivery_ambiguous":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "Slack delivery outcome ambiguous; automatic resend blocked"
    elif abort_reason == "delivery":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "durable report delivery state unavailable"
    elif abort_reason == "snapshot":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "Slack delivery recorded; snapshot INSERT failed and will recover without reposting"
    elif abort_reason == "delivery_finalize":
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = "snapshot saved but report delivery finalization failed"
    elif dry_run:
        status = "dry_run"
        exit_code = int(ExitCode.OK)
        error_msg = None
    else:
        status = "ok"
        exit_code = int(ExitCode.OK)
        error_msg = None

    log.info(
        "academy_digest_completed",
        extra={
            "status": status,
            "period_date": period_date.isoformat(),
            "api_summary_ok": counters.api_summary_ok,
            "api_followups_ok": counters.api_followups_ok,
            "api_legend_ok": counters.api_legend_ok,
            "prior_snapshot_found": counters.prior_snapshot_found,
            "snapshot_inserted_id": counters.snapshot_inserted_id,
            "slack_posted": counters.slack_posted,
            "wow_mover_count": counters.wow_mover_count,
            "exit_code": exit_code,
        },
    )

    summary = AcademyDigestSummary(
        mode=mode,
        status=status,
        period_date=period_date.isoformat(),
        api_summary_ok=counters.api_summary_ok,
        api_followups_ok=counters.api_followups_ok,
        api_legend_ok=counters.api_legend_ok,
        prior_snapshot_found=counters.prior_snapshot_found,
        snapshot_inserted_id=counters.snapshot_inserted_id,
        slack_posted=counters.slack_posted,
        wow_mover_count=counters.wow_mover_count,
        warnings=counters.warnings,
        error=error_msg,
    )
    summary.exit_code = exit_code
    return summary


def run_digest(
    *,
    mode: str = "weekly",
    dry_run: bool = False,
    api_base_url: Optional[str] = None,
    template_path: Optional[str] = None,
    log: Optional[logging.Logger] = None,
) -> AcademyDigestSummary:
    """Public worker entry shared by CLI, systemd, and admin BackgroundTasks."""
    worker_log = log or setup_worker_logging("TrainingAcademy-digest")
    if mode not in {"daily", "weekly", "adhoc"}:
        summary = AcademyDigestSummary(mode=mode, status="error", error=f"invalid digest mode: {mode}")
        summary.exit_code = int(ExitCode.CONFIG)
        return summary
    return _run(
        mode=mode,
        dry_run=dry_run,
        api_base_url=api_base_url or os.environ.get("ACADEMY_API_BASE_URL", _DEFAULT_API_BASE_URL),
        template_path=template_path or os.environ.get("ACADEMY_DIGEST_TEMPLATE_PATH", _TEMPLATE_PATH_DEFAULT),
        log=worker_log,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="TrainingAcademy-digest",
    help=(
        "TrainingAcademy daily/weekly Slack digest (PRD F33/F38). Fetches academy_api "
        "/summary + /followups, computes same-cadence movers vs the prior "
        "frozen snapshot, POSTs to Slack, and INSERTs the snapshot into "
        "TrainingAcademy.published_report_snapshot."
    ),
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "weekly",
        "--mode",
        help="daily | weekly | adhoc (adhoc = admin weekly 'release now').",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch + format + compare with same-cadence prior snapshot; do NOT POST or INSERT. Exits 0.",
    ),
    api_base_url: Optional[str] = typer.Option(
        None,
        "--api-base-url",
        help="academy_api base URL (default: ACADEMY_API_BASE_URL or in-cluster :8024).",
    ),
    template_path: Optional[str] = typer.Option(
        None,
        "--template-path",
        help="Template path (default: ACADEMY_DIGEST_TEMPLATE_PATH or repo config).",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Daily/weekly worker: TrainingAcademy Slack digest + frozen snapshot."""
    log = setup_worker_logging("TrainingAcademy-digest")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"daily", "weekly", "adhoc"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = AcademyDigestSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    log.info(
        "academy_digest_start",
        extra={"mode": mode, "dry_run": dry_run, "api_base_url": api_base_url},
    )

    summary = run_digest(
        mode=mode,
        dry_run=dry_run,
        api_base_url=api_base_url,
        template_path=template_path,
        log=log,
    )
    exit_code = getattr(summary, "exit_code", int(ExitCode.OK))

    if summary.status == "error":
        log.error("academy_digest_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=exit_code)

    emit_summary(summary)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
