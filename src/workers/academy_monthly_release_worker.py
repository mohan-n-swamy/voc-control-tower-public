"""Scheduled TrainingAcademy monthly ladder-bucket release (PRD F22).

On the first day of each month this worker releases the prior closed calendar
month. It reads only live TrainingAcademy API responses:

* ``GET /v1/TrainingAcademy/trainings`` for the complete course inventory and as-of.
* ``GET /v1/TrainingAcademy/legend`` for the live ladder labels/descriptions.
* ``GET /v1/TrainingAcademy/trainings/{training_id}`` for every course's
  ``monthly_buckets``.

The run fails closed before Slack or persistence when any endpoint fails, any
course is absent/duplicated, the requested month lacks one of the five live
ladder rows, or detail as-of differs from the list as-of. A successful run
POSTs exact API percentages and MoM values to the configured Slack webhook,
then appends an immutable ``report_type='monthly_bucket'`` snapshot keyed by
the reported month start. The snapshot also freezes CSV text and deep links.

A session advisory lock serialises timer/manual runs. Existing snapshots make
the period idempotent. No UPDATE/DELETE path exists.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from typing import Optional
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import AcademyMonthlyReleaseSummary
from src.workers.academy_digest_worker import (
    _api_get,
    _build_http_client,
    _close,
    _get_pg_conn,
    _post_to_slack,
)
from src.workers.academy_report_delivery import (
    mark_delivery_ambiguous,
    mark_delivery_complete,
    mark_delivery_posted,
    mark_delivery_posting,
    reserve_delivery,
)

_DEFAULT_API_BASE_URL = "http://voc-ct-academy-api:8024"
_API_TRAININGS_PATH = "/v1/TrainingAcademy/trainings"
_API_LEGEND_PATH = "/v1/TrainingAcademy/legend"
_REPORT_TYPE = "monthly_bucket"
_ADVISORY_LOCK_NAME = "TrainingAcademy.monthly_bucket.release.v1"
_REPORT_URL_DEFAULT = "https://app.example.org/dashboard/v2/#TrainingAcademy/trainings"
_IST = ZoneInfo("Asia/Kolkata")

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


@dataclass
class _Counters:
    api_trainings_ok: bool = False
    api_legend_ok: bool = False
    details_expected: int = 0
    details_ok: int = 0
    csv_row_count: int = 0
    snapshot_inserted_id: Optional[int] = None
    slack_posted: bool = False
    warnings: list[str] = field(default_factory=list)


def _previous_month_start(day: date) -> date:
    """Return first day of the calendar month immediately before ``day``."""
    this_month = day.replace(day=1)
    return (
        date(this_month.year - 1, 12, 1)
        if this_month.month == 1
        else date(
            this_month.year,
            this_month.month - 1,
            1,
        )
    )


def _try_acquire_run_lock(conn, log: logging.Logger) -> Optional[bool]:
    try:
        with conn.cursor() as cur:
            cur.execute(_TRY_ADVISORY_LOCK_SQL, (_ADVISORY_LOCK_NAME,))
            row = cur.fetchone()
        return bool(row and row[0])
    except Exception as exc:
        log.error("monthly_lock_acquire_failed", extra={"exc_class": type(exc).__name__})
        return None


def _release_run_lock(conn, log: logging.Logger) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute(_RELEASE_ADVISORY_LOCK_SQL, (_ADVISORY_LOCK_NAME,))
    except Exception as exc:
        log.warning("monthly_lock_release_failed", extra={"exc_class": type(exc).__name__})


def _find_existing_snapshot(
    conn,
    period_date: date,
    log: logging.Logger,
) -> tuple[bool, Optional[int]]:
    """Return query state separately from absence so idempotency fails closed."""
    try:
        with conn.cursor() as cur:
            cur.execute(_SELECT_EXISTING_SNAPSHOT_SQL, (_REPORT_TYPE, period_date))
            row = cur.fetchone()
        return True, int(row[0]) if row else None
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error("monthly_existing_snapshot_check_failed", extra={"exc_class": type(exc).__name__})
        return False, None


def _insert_snapshot(conn, period_date: date, payload: dict, log: logging.Logger) -> Optional[int]:
    """Append the frozen report. Never update or restate a published period."""
    try:
        encoded = json.dumps(payload, default=str, ensure_ascii=False)
        with conn.cursor() as cur:
            cur.execute(_INSERT_SNAPSHOT_SQL, (period_date, _REPORT_TYPE, encoded))
            snapshot_id: int = cur.fetchone()[0]
        conn.commit()
        return snapshot_id
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error("monthly_snapshot_insert_failed", extra={"exc_class": type(exc).__name__})
        return None


def _allowed_api_url(api_base_url: str) -> bool:
    parsed = urlparse(api_base_url)
    allowed = {
        value.strip()
        for value in os.environ.get(
            "ACADEMY_API_ALLOWED_HOSTS",
            "voc-ct-academy-api:8024,localhost:8024,127.0.0.1:8024",
        ).split(",")
        if value.strip()
    }
    return parsed.scheme in {"http", "https"} and parsed.netloc in allowed


def _allowed_report_url(report_url: str) -> bool:
    parsed = urlparse(report_url)
    allowed = {
        value.strip()
        for value in os.environ.get(
            "ACADEMY_MONTHLY_REPORT_ALLOWED_HOSTS",
            "app.example.org",
        ).split(",")
        if value.strip()
    }
    return parsed.scheme == "https" and parsed.netloc in allowed


def _valid_trainings_payload(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    as_of = payload.get("last_synced_at")
    trainings = payload.get("trainings")
    if not isinstance(as_of, str) or not as_of.strip() or not isinstance(trainings, list) or not trainings:
        return False
    seen: set[str] = set()
    for row in trainings:
        if not isinstance(row, dict):
            return False
        training_id = row.get("training_id")
        training_name = row.get("training_name")
        if (
            not isinstance(training_id, str)
            or not training_id.strip()
            or not isinstance(training_name, str)
            or not training_name.strip()
            or training_id in seen
        ):
            return False
        seen.add(training_id)
    return True


def _legend_levels(payload: object) -> Optional[list[dict]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("levels"), list):
        return None
    levels = payload["levels"]
    if len(levels) != 5:
        return None
    ordered = sorted(levels, key=lambda row: row.get("sort_order", 999) if isinstance(row, dict) else 999)
    names: list[str] = []
    for row in ordered:
        if not isinstance(row, dict):
            return None
        name = row.get("level")
        description = row.get("description")
        if not isinstance(name, str) or not name.strip() or not isinstance(description, str):
            return None
        names.append(name)
    return None if len(set(names)) != 5 else ordered


def _report_month_rows(
    payload: object,
    *,
    training_id: str,
    period_date: date,
    as_of: str,
    ladder_names: list[str],
) -> Optional[list[dict]]:
    """Return unmodified report-month rows in live-legend order, or fail."""
    if not isinstance(payload, dict):
        return None
    if payload.get("training_id") != training_id or payload.get("last_synced_at") != as_of:
        return None
    if not isinstance(payload.get("training_name"), str) or not payload["training_name"].strip():
        return None
    buckets = payload.get("monthly_buckets")
    if not isinstance(buckets, list):
        return None
    target = period_date.isoformat()
    by_level: dict[str, dict] = {}
    for row in buckets:
        if not isinstance(row, dict) or row.get("month_date") != target:
            continue
        level = row.get("ladder_level")
        pct = row.get("pct_of_month")
        delta = row.get("mom_delta_pct_points")
        if (
            not isinstance(level, str)
            or level in by_level
            or "mom_delta_pct_points" not in row
            or isinstance(pct, bool)
            or not isinstance(pct, (int, float))
            or not 0 <= pct <= 100
            or (delta is not None and (isinstance(delta, bool) or not isinstance(delta, (int, float))))
        ):
            return None
        by_level[level] = row
    if set(by_level) != set(ladder_names):
        return None
    ordered = [by_level[level] for level in ladder_names]
    if abs(sum(float(row["pct_of_month"]) for row in ordered) - 100.0) > 0.1:
        return None
    return ordered


def _report_deep_link(report_url: str, training_id: str) -> str:
    return f"{report_url.rstrip('/')}/{quote(training_id, safe='')}"


def _csv_text(period_date: date, as_of: str, courses: list[dict]) -> tuple[str, int]:
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        [
            "report_month",
            "as_of",
            "training_id",
            "training_name",
            "ladder_level",
            "pct_of_month",
            "mom_delta_pct_points",
            "deep_link",
        ]
    )
    count = 0
    for course in courses:
        for row in course["monthly_buckets"]:
            writer.writerow(
                [
                    period_date.isoformat(),
                    as_of,
                    course["training_id"],
                    course["training_name"],
                    row["ladder_level"],
                    row["pct_of_month"],
                    row.get("mom_delta_pct_points"),
                    course["deep_link"],
                ]
            )
            count += 1
    return out.getvalue(), count


def _slack_escape(value: object) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _build_slack_message(
    *,
    period_date: date,
    as_of: str,
    courses: list[dict],
    legend: list[dict],
    report_url: str,
    csv_digest: str,
) -> dict:
    """Format exact API values without re-rounding them."""
    month_label = period_date.strftime("%B %Y")
    blocks: list[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"TrainingAcademy monthly ladder mix — {month_label}"},
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"As of `{_slack_escape(as_of)}` · {len(courses)} courses · frozen report",
                }
            ],
        },
    ]
    sections: list[str] = []
    for course in courses:
        lines = [
            f"*<{course['deep_link']}|{_slack_escape(course['training_name'])}>*",
        ]
        for row in course["monthly_buckets"]:
            delta = row.get("mom_delta_pct_points")
            delta_text = "Not available" if delta is None else f"{delta} pp"
            lines.append(f"• {_slack_escape(row['ladder_level'])}: *{row['pct_of_month']}%* · MoM {delta_text}")
        section = "\n".join(lines)
        if len(section) > 2800:
            raise ValueError("monthly Slack course section exceeds block limit")
        sections.append(section)

    chunks: list[str] = []
    current = ""
    for section in sections:
        candidate = section if not current else f"{current}\n\n{section}"
        if len(candidate) <= 2800:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = section
    if current:
        chunks.append(current)
    if len(chunks) > 45:
        raise ValueError("monthly Slack artifact exceeds block limit")
    blocks.extend({"type": "section", "text": {"type": "mrkdwn", "text": chunk}} for chunk in chunks)

    legend_text = " · ".join(f"{_slack_escape(row['level'])}: {_slack_escape(row['description'])}" for row in legend)
    if len(legend_text) > 3000:
        raise ValueError("monthly Slack legend exceeds block limit")
    blocks.extend(
        [
            {"type": "context", "elements": [{"type": "mrkdwn", "text": legend_text}]},
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"<{report_url}|Open Training Explorer · export CSV/PNG>\n"
                        f"Frozen CSV SHA-256: `{csv_digest}`"
                    ),
                },
            },
        ]
    )
    return {
        "text": f"TrainingAcademy monthly ladder mix — {month_label} — as of {as_of}",
        "blocks": blocks,
    }


def _result(
    *,
    mode: str,
    status: str,
    period_date: date,
    counters: _Counters,
    error: Optional[str] = None,
    exit_code: ExitCode = ExitCode.OK,
) -> AcademyMonthlyReleaseSummary:
    summary = AcademyMonthlyReleaseSummary(
        mode=mode,
        status=status,
        period_date=period_date.isoformat(),
        api_trainings_ok=counters.api_trainings_ok,
        api_legend_ok=counters.api_legend_ok,
        details_expected=counters.details_expected,
        details_ok=counters.details_ok,
        course_count=counters.details_ok,
        csv_row_count=counters.csv_row_count,
        snapshot_inserted_id=counters.snapshot_inserted_id,
        slack_posted=counters.slack_posted,
        warnings=counters.warnings,
        error=error,
    )
    summary.exit_code = int(exit_code)
    return summary


def _run(
    *,
    mode: str,
    dry_run: bool,
    api_base_url: str,
    report_url: str,
    log: logging.Logger,
) -> AcademyMonthlyReleaseSummary:
    counters = _Counters()
    today_override = os.environ.get("ACADEMY_MONTHLY_TODAY")
    today = datetime.now(_IST).date() if not today_override else date.fromisoformat(today_override)
    period_date = _previous_month_start(today)
    webhook_url = (
        os.environ.get("ACADEMY_MONTHLY_SLACK_WEBHOOK_URL") or os.environ.get("ACADEMY_SLACK_WEBHOOK_URL") or ""
    ).strip()
    internal_key = os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip()

    if not webhook_url:
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="ACADEMY_MONTHLY_SLACK_WEBHOOK_URL or ACADEMY_SLACK_WEBHOOK_URL not set",
            exit_code=ExitCode.CONFIG,
        )
    if not internal_key:
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="VOC_CT_INTERNAL_API_KEY not set",
            exit_code=ExitCode.CONFIG,
        )
    if not _allowed_api_url(api_base_url) or not _allowed_report_url(report_url):
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="API or report URL not in allowlist",
            exit_code=ExitCode.CONFIG,
        )

    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("monthly_db_connect_failed", extra={"exc_class": type(exc).__name__})
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="DB connect failed",
            exit_code=ExitCode.UPSTREAM,
        )

    lock_state = _try_acquire_run_lock(conn, log)
    if lock_state is None:
        _close(conn)
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="monthly release concurrency lock unavailable",
            exit_code=ExitCode.UPSTREAM,
        )
    if lock_state is False:
        _close(conn)
        counters.warnings.append("another monthly release is already running")
        return _result(
            mode=mode,
            status="busy",
            period_date=period_date,
            counters=counters,
        )

    if not dry_run:
        idempotency_ok, existing_id = _find_existing_snapshot(conn, period_date, log)
        if not idempotency_ok:
            _release_run_lock(conn, log)
            _close(conn)
            return _result(
                mode=mode,
                status="error",
                period_date=period_date,
                counters=counters,
                error="monthly release idempotency check unavailable",
                exit_code=ExitCode.UPSTREAM,
            )
        if existing_id is not None:
            _release_run_lock(conn, log)
            _close(conn)
            counters.snapshot_inserted_id = existing_id
            counters.warnings.append("monthly bucket report already published for this month")
            return _result(
                mode=mode,
                status="already_published",
                period_date=period_date,
                counters=counters,
            )

    try:
        client = _build_http_client()
    except Exception as exc:
        _release_run_lock(conn, log)
        _close(conn)
        log.error("monthly_http_client_failed", extra={"exc_class": type(exc).__name__})
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="HTTP client init failed",
            exit_code=ExitCode.CONFIG,
        )

    abort: Optional[str] = None
    snapshot_payload: dict = {}
    try:
        trainings_result = _api_get(
            client,
            api_base_url,
            _API_TRAININGS_PATH,
            internal_key,
            log,
            label="trainings",
        )
        if trainings_result.error == "auth":
            abort = "auth"
        elif trainings_result.error is not None:
            abort = "upstream"
        elif not _valid_trainings_payload(trainings_result.payload):
            abort = "data"
        else:
            counters.api_trainings_ok = True
            trainings_payload = trainings_result.payload
            as_of = trainings_payload["last_synced_at"]
            training_rows = trainings_payload["trainings"]
            counters.details_expected = len(training_rows)

        legend_rows: list[dict] = []
        if abort is None:
            legend_result = _api_get(
                client,
                api_base_url,
                _API_LEGEND_PATH,
                internal_key,
                log,
                label="legend",
            )
            legend_rows = _legend_levels(legend_result.payload) or []
            if legend_result.error == "auth":
                abort = "auth"
            elif legend_result.error is not None:
                abort = "upstream"
            elif not legend_rows:
                abort = "data"
            else:
                counters.api_legend_ok = True

        courses: list[dict] = []
        if abort is None:
            ladder_names = [row["level"] for row in legend_rows]
            for training in training_rows:
                training_id = training["training_id"]
                detail_result = _api_get(
                    client,
                    api_base_url,
                    f"{_API_TRAININGS_PATH}/{quote(training_id, safe='')}",
                    internal_key,
                    log,
                    label=f"training:{training_id}",
                )
                if detail_result.error == "auth":
                    abort = "auth"
                    break
                if detail_result.error is not None:
                    abort = "upstream"
                    break
                month_rows = _report_month_rows(
                    detail_result.payload,
                    training_id=training_id,
                    period_date=period_date,
                    as_of=as_of,
                    ladder_names=ladder_names,
                )
                if month_rows is None:
                    abort = "data"
                    break
                courses.append(
                    {
                        "training_id": training_id,
                        "training_name": detail_result.payload["training_name"],
                        "monthly_buckets": month_rows,
                        "deep_link": _report_deep_link(report_url, training_id),
                    }
                )
                counters.details_ok += 1

        if abort is None:
            csv_body, counters.csv_row_count = _csv_text(period_date, as_of, courses)
            csv_digest = sha256(csv_body.encode("utf-8")).hexdigest()
            try:
                message = _build_slack_message(
                    period_date=period_date,
                    as_of=as_of,
                    courses=courses,
                    legend=legend_rows,
                    report_url=report_url,
                    csv_digest=csv_digest,
                )
            except ValueError:
                abort = "data"
            else:
                snapshot_payload = {
                    "schema_version": 1,
                    "report_type": _REPORT_TYPE,
                    "period_date": period_date.isoformat(),
                    "mode": mode,
                    "as_of": as_of,
                    "legend": {"levels": legend_rows},
                    "courses": courses,
                    "csv": csv_body,
                    "csv_sha256": csv_digest,
                    "report_url": report_url,
                    "slack_payload": message,
                }

        if abort is None and not dry_run:
            delivery = reserve_delivery(
                conn,
                report_type=_REPORT_TYPE,
                period_date=period_date,
                payload=snapshot_payload,
                log=log,
            )
            if delivery is None:
                abort = "delivery"
            elif delivery.status in {"posting", "ambiguous"}:
                abort = "delivery_ambiguous"
            elif delivery.status == "complete":
                abort = "delivery"
            else:
                frozen_payload = delivery.payload
                frozen_slack_payload = frozen_payload.get("slack_payload")
                if not isinstance(frozen_slack_payload, dict):
                    abort = "delivery"
                elif delivery.status == "posted":
                    counters.slack_posted = True
                    counters.warnings.append("recovered confirmed Slack delivery without reposting")
                elif not mark_delivery_posting(
                    conn,
                    report_type=_REPORT_TYPE,
                    period_date=period_date,
                    log=log,
                ):
                    abort = "delivery"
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
                            report_type=_REPORT_TYPE,
                            period_date=period_date,
                            reason=slack_error or "slack_delivery_unconfirmed",
                            log=log,
                        )
                        abort = "delivery_ambiguous"
                    elif not mark_delivery_posted(
                        conn,
                        report_type=_REPORT_TYPE,
                        period_date=period_date,
                        log=log,
                    ):
                        abort = "delivery_ambiguous"

                if abort is None:
                    counters.snapshot_inserted_id = _insert_snapshot(
                        conn,
                        period_date,
                        frozen_payload,
                        log,
                    )
                    if counters.snapshot_inserted_id is None:
                        abort = "snapshot"
                    elif not mark_delivery_complete(
                        conn,
                        report_type=_REPORT_TYPE,
                        period_date=period_date,
                        snapshot_id=counters.snapshot_inserted_id,
                        log=log,
                    ):
                        abort = "delivery_finalize"
    finally:
        try:
            client.close()
        except Exception:
            pass
        _release_run_lock(conn, log)
        _close(conn)

    if abort == "auth":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="academy_api auth failed (401/403)",
            exit_code=ExitCode.CONFIG,
        )
    if abort == "upstream":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="academy_api monthly source failed",
            exit_code=ExitCode.UPSTREAM,
        )
    if abort == "data":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="monthly bucket payload incomplete; nothing published",
            exit_code=ExitCode.DATA,
        )
    if abort == "delivery_ambiguous":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="Slack delivery outcome ambiguous; automatic resend blocked",
            exit_code=ExitCode.UPSTREAM,
        )
    if abort == "delivery":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="durable report delivery state unavailable",
            exit_code=ExitCode.UPSTREAM,
        )
    if abort == "snapshot":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="Slack delivery recorded; snapshot INSERT failed and will recover without reposting",
            exit_code=ExitCode.UPSTREAM,
        )
    if abort == "delivery_finalize":
        return _result(
            mode=mode,
            status="error",
            period_date=period_date,
            counters=counters,
            error="snapshot saved but report delivery finalization failed",
            exit_code=ExitCode.UPSTREAM,
        )
    return _result(
        mode=mode,
        status="dry_run" if dry_run else "ok",
        period_date=period_date,
        counters=counters,
    )


def run_monthly_release(
    *,
    mode: str = "monthly",
    dry_run: bool = False,
    api_base_url: Optional[str] = None,
    report_url: Optional[str] = None,
    log: Optional[logging.Logger] = None,
) -> AcademyMonthlyReleaseSummary:
    worker_log = log or setup_worker_logging("TrainingAcademy-monthly-release")
    if mode not in {"monthly", "adhoc"}:
        summary = AcademyMonthlyReleaseSummary(
            mode=mode,
            status="error",
            error=f"invalid monthly release mode: {mode}",
        )
        summary.exit_code = int(ExitCode.CONFIG)
        return summary
    return _run(
        mode=mode,
        dry_run=dry_run,
        api_base_url=api_base_url or os.environ.get("ACADEMY_API_BASE_URL", _DEFAULT_API_BASE_URL),
        report_url=report_url or os.environ.get("ACADEMY_MONTHLY_REPORT_URL", _REPORT_URL_DEFAULT),
        log=worker_log,
    )


app = typer.Typer(
    name="TrainingAcademy-monthly-release",
    help="Publish TrainingAcademy's prior-month ladder buckets to Slack and freeze the snapshot.",
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option("monthly", "--mode", help="monthly | adhoc"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    api_base_url: Optional[str] = typer.Option(None, "--api-base-url"),
    report_url: Optional[str] = typer.Option(None, "--report-url"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    log = setup_worker_logging("TrainingAcademy-monthly-release")
    log.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    summary = run_monthly_release(
        mode=mode,
        dry_run=dry_run,
        api_base_url=api_base_url,
        report_url=report_url,
        log=log,
    )
    emit_summary(summary)
    if summary.status == "error":
        raise typer.Exit(code=getattr(summary, "exit_code", int(ExitCode.UPSTREAM)))


if __name__ == "__main__":
    app()
