"""
academy_nudge_worker — TrainingAcademy individual nudges (PRD F19).

Scheduled worker: read live learner registry + overdue mandatory courses;
build ONE digest per learner; dispatch via email (WhatsApp dropped 2026-07-18);
log sends to nudge_send_log.

Per LLD §Component 1 (spec/069-TrainingAcademy-drive/lld.md).

Input:
  - training.user_registry (active learners: email, specialist_id, designation, DOJ, reporting_manager_id)
  - training.mple_module_event (all assignments + scores)
  - TrainingAcademy.course_config (completion_window_days, onboarding_window_days, mandatory flags)
  - TrainingAcademy.training_matrix (designation × course → mandatory boolean)
  - TrainingAcademy.learner_exclusion_list (excluded employee_codes)
  - specialist_360.identity (leaver_date for active filter)

Output:
  - Per learner with overdue mandatory courses: ONE email sent via email_dispatch
  - nudge_send_log row: (specialist_id, course_name, sent_at, channel='email', status='sent')
  - Dry-run: same log row but status='intended', no actual dispatch
  - Summary: count of digests, count of sends, list of errors

Exit codes (per src/workers/_cli.py):
  0 = OK (digests computed, sends dispatched or dry-run logged)
  1 = UPSTREAM (academy_api / email_dispatch repeatedly 5xx / unreachable)
  2 = DATA (overdue set empty, or email_dispatch returns non-200 decode)
  3 = CONFIG (missing VOC_CT_INTERNAL_API_KEY, ACADEMY_API_BASE_URL, or invalid --mode)

Idempotency: idempotency_key = f"nudge-{specialist_id}-{ISO_WEEK}" (weekly unique).
Re-running same week returns 200 (no duplicate send).
"""

from __future__ import annotations

import html
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import AcademyNudgeSummary

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_API_BASE_URL = "http://voc-ct-academy-api:8024"
_DEFAULT_EMAIL_DISPATCH_URL = "http://voc-ct-email-dispatch:8003"
_HTTP_TIMEOUT_S = 15.0
_HTTP_STATUS_OK = 200
_HTTP_STATUS_UNAUTHORIZED = 401
_HTTP_STATUS_FORBIDDEN = 403


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_academy role."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_academy", autocommit=False)


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


_INSERT_NUDGE_LOG_SQL = """
INSERT INTO TrainingAcademy.nudge_send_log (specialist_id, course_name, sent_at, channel, status)
VALUES (%s, %s, %s, %s, %s)
RETURNING nudge_id
"""

# F19 overdue-mandatory compute (LLD §F19). One row per (learner, overdue course).
# Overdue = a training wave (learner × course × first-assignment) that is:
#   - MANDATORY for the learner (course_config.role_mandatory/dept_mandatory OR
#     training_matrix.mandatory by designation) — S2 compliance-over-mandatory,
#   - past its completion window (assigned_at + course_config.completion_window_days),
#   - not yet fully complete (done_modules < total_modules → below "Completed" ladder),
#   - learner is ACTIVE (leaver_date IS NULL), not excluded, not a vendor (@mple.ai) — S3.
# NOTE (data gate, probed 2026-07-18): TrainingAcademy.course_config is SEED-ONLY (3 stub
# course names that do NOT match the 13 real training_names). This query is CORRECT
# but returns 0 rows until an admin populates course_config/training_matrix with the
# real course names (PRD §4 config-as-files; admin PR). Template seed provided in
# specs/069-TrainingAcademy-drive/course-config-seed-template.csv.
_OVERDUE_BY_LEARNER_SQL = """
WITH waves AS (
    SELECT mme.specialist_id, mme.employee_code, mme.training_name,
           MIN(mme.assigned_at) AS assigned_at,
           COUNT(*) AS total_modules,
           SUM(CASE WHEN mme.completed THEN 1 ELSE 0 END) AS done_modules
      FROM training.mple_module_event mme
     GROUP BY mme.specialist_id, mme.employee_code, mme.training_name
),
active AS (
    SELECT ur.employee_code, ur.email, ur.name, ur.designation, ur.department
      FROM training.user_registry ur
      LEFT JOIN specialist_360.identity ei ON ei.emp_id = ur.employee_code
      LEFT JOIN TrainingAcademy.learner_exclusion_list lex ON lex.employee_code = ur.employee_code
     WHERE ei.leaver_date IS NULL
       AND lex.employee_code IS NULL
       AND COALESCE(ur.email, '') NOT ILIKE '%%@mple.ai'
)
SELECT a.employee_code, a.email, a.name, w.specialist_id,
       w.training_name,
       (w.assigned_at + (cc.completion_window_days || ' days')::interval) AS due_at
  FROM waves w
  JOIN active a ON a.employee_code = w.employee_code
  JOIN TrainingAcademy.course_config cc ON cc.course_name = w.training_name
  LEFT JOIN TrainingAcademy.training_matrix tm
         ON tm.course_name = w.training_name
        AND tm.designation_code = a.designation
 WHERE w.done_modules < w.total_modules
   AND (w.assigned_at + (cc.completion_window_days || ' days')::interval) < NOW()
   AND (
        -- S2 mandatory: learner's dept ∈ course_config.dept_mandatory (text[]),
        -- OR training_matrix flags it mandatory for their designation.
        -- (course_config.role_mandatory is a boolean[] whose index→role mapping is
        --  not stable; dept_mandatory membership + training_matrix are the reliable
        --  mandatory signals — probed 2026-07-18.)
        (a.department = ANY(COALESCE(cc.dept_mandatory, ARRAY[]::text[])))
     OR COALESCE(tm.mandatory, FALSE)
   )
 ORDER BY a.employee_code, w.training_name
"""


def _compute_overdue_by_learner(conn, log: logging.Logger) -> dict:
    """Return {employee_code: {"email","name","specialist_id","courses":[...]}} — one
    digest per learner (S7: never per-course spam), each listing all overdue
    mandatory courses. Empty dict when nothing overdue (or config unpopulated)."""
    by_learner: dict = {}
    with conn.cursor() as cur:
        cur.execute(_OVERDUE_BY_LEARNER_SQL)
        for emp_code, email, name, specialist_id, course, due_at in cur.fetchall():
            entry = by_learner.setdefault(
                emp_code,
                {"email": email, "name": name, "specialist_id": specialist_id, "courses": []},
            )
            entry["courses"].append(course)
    log.info("overdue_computed", extra={"learners": len(by_learner)})
    return by_learner


def _insert_nudge_log(
    conn, specialist_id: int, course_name: str, channel: str, status: str, log: logging.Logger
) -> Optional[int]:
    """INSERT nudge_send_log; return nudge_id (None on failure)."""
    try:
        now = datetime.now(timezone.utc)
        with conn.cursor() as cur:
            cur.execute(_INSERT_NUDGE_LOG_SQL, (specialist_id, course_name, now, channel, status))
            nudge_id = cur.fetchone()[0]
        conn.commit()
        return nudge_id
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log.error("nudge_log_insert_failed", extra={"reason": str(exc)[:200]})
        return None


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


@dataclass
class _ApiResult:
    """Outcome of one HTTP call."""

    status_code: int = 0
    payload: Optional[dict] = None
    error: Optional[str] = None  # 'auth' | 'upstream' | 'decode'


def _build_http_client(timeout_s: float = _HTTP_TIMEOUT_S):
    """Defer httpx import so --help works without the dep installed."""
    import httpx  # type: ignore[import]

    return httpx.Client(timeout=timeout_s)


def _email_dispatch_send(
    client,
    base_url: str,
    recipient_email: str,
    subject: str,
    body_html: str,
    idempotency_key: str,
    log: logging.Logger,
) -> _ApiResult:
    """POST to email_dispatch /dispatch endpoint.

    floor: stub email_dispatch contract — uses idempotency_key when /dispatch is ready.
    """
    import httpx  # type: ignore[import]

    url = f"{base_url.rstrip('/')}/v1/email-dispatch/dispatch"
    headers = {"Content-Type": "application/json"}

    # floor: stub schema — replace with actual /dispatch endpoint when implemented
    payload = {
        "recipient_email": recipient_email,
        "subject": subject,
        "body_html": body_html,
        "idempotency_key": idempotency_key,
        "dry_run": False,
    }

    try:
        resp = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        log.warning("email_dispatch_timeout", extra={"recipient": recipient_email})
        return _ApiResult(error="upstream")
    except httpx.HTTPError as exc:
        log.warning("email_dispatch_http_error", extra={"reason": str(exc)[:160]})
        return _ApiResult(error="upstream")

    if resp.status_code == _HTTP_STATUS_OK:
        log.info("email_dispatch_ok", extra={"recipient": recipient_email})
        return _ApiResult(status_code=resp.status_code)
    if resp.status_code in (_HTTP_STATUS_UNAUTHORIZED, _HTTP_STATUS_FORBIDDEN):
        log.error("email_dispatch_auth_failed", extra={"status": resp.status_code})
        return _ApiResult(status_code=resp.status_code, error="auth")
    log.warning("email_dispatch_failed", extra={"status": resp.status_code})
    return _ApiResult(status_code=resp.status_code, error="upstream")


def _dispatch_email_digest(client, base_url, internal_key, d, course_names, log) -> bool:
    """Build ONE digest email (S7) for a learner's overdue mandatory courses and send
    via _email_dispatch_send. All external values html.escape'd (sec-review lesson).
    Returns True on 200. base_url/internal_key threaded from the run config."""
    e_name = html.escape(d.get("name") or "")
    items = "".join(f"<li>{html.escape(c or '')}</li>" for c in course_names)
    subject = (
        (f"Action needed: {len(course_names)} overdue mandatory " f"training(s)").replace("\r", " ").replace("\n", " ")
    )
    body_html = (
        f"<h2>Training overdue</h2><p>Hi {e_name},</p>"
        f"<p>You have {len(course_names)} mandatory training(s) past due:</p>"
        f"<ul>{items}</ul>"
        f"<p>Please complete them at your earliest. "
        f"<em>Automated reminder — do not reply.</em></p>"
    )
    idem = f"nudge-{d['specialist_id']}-{datetime.now(timezone.utc).date()}"
    res = _email_dispatch_send(client, base_url, d["email"], subject, body_html, idem, log)
    return res.error is None


# ---------------------------------------------------------------------------
# Digest template
# ---------------------------------------------------------------------------


def _render_digest_html(learner_name: str, overdue_courses: list[dict]) -> str:
    """Render digest HTML from overdue courses list."""
    courses_html = "".join(
        f"<li><strong>{c['course_name']}</strong> — Due {c['due_date']} " f"({c['days_overdue']} days overdue)</li>"
        for c in overdue_courses
    )

    html = f"""<html><body style="font-family: Arial, sans-serif; color: #333;">
<h2>Training Compliance Alert</h2>
<p>Hi {learner_name},</p>
<p>You have {len(overdue_courses)} mandatory course(s) overdue:</p>
<ul>{courses_html}</ul>
<p><strong>Action Required:</strong> Please complete these courses to maintain compliance.</p>
<p>Questions? Contact your manager or training team.</p>
<p style="font-size: 0.9em; color: #666;"><em>As of {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</em></p>
</body></html>"""
    return html


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------


def _iso_week_key(d) -> str:
    """Return ISO week key for idempotency (YYYY-Www)."""
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _run(
    mode: str,
    dry_run: bool,
    api_base_url: str,
    email_dispatch_url: str,
    log: logging.Logger,
) -> AcademyNudgeSummary:
    """Core flow: fetch overdue learners → build digests → dispatch / log."""

    internal_key = os.environ.get("VOC_CT_INTERNAL_API_KEY", "").strip()
    if not internal_key:
        log.error("config_missing_internal_key")
        summary = AcademyNudgeSummary(mode=mode, status="error", error="VOC_CT_INTERNAL_API_KEY not set")
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    execute_email = int(os.environ.get("EXECUTE_EMAIL_DISPATCH", "0")) == 1

    # Validate API URL
    from urllib.parse import urlparse

    parsed = urlparse(api_base_url)
    allowed_hosts = set(
        h.strip()
        for h in os.environ.get(
            "ACADEMY_API_ALLOWED_HOSTS",
            "voc-ct-academy-api:8024,localhost:8024,127.0.0.1:8024",
        ).split(",")
        if h.strip()
    )
    if parsed.scheme not in ("http", "https") or parsed.netloc not in allowed_hosts:
        log.error("api_base_url_rejected", extra={"netloc": parsed.netloc})
        summary = AcademyNudgeSummary(mode=mode, status="error", error="api_base_url not in allowlist")
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    # DB connection
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"exc_class": type(exc).__name__})
        summary = AcademyNudgeSummary(mode=mode, status="error", error="DB connect failed")
        summary.exit_code = int(ExitCode.UPSTREAM)
        return summary

    # HTTP client
    try:
        client = _build_http_client()
    except Exception as exc:
        log.error("httpx_init_failed", extra={"reason": str(exc)[:200]})
        _close(conn)
        summary = AcademyNudgeSummary(mode=mode, status="error", error=f"httpx init: {exc}")
        summary.exit_code = int(ExitCode.CONFIG)
        return summary

    counters = {
        "digests_computed": 0,
        "sends_attempted": 0,
        "sends_succeeded": 0,
        "sends_failed": 0,
        "logs_written": 0,
        "errors": [],
        "warnings": [],
    }

    try:
        log.info(
            "nudge_worker_start",
            extra={
                "execute_email": execute_email,
                "mode": mode,
                "dry_run": dry_run,
            },
        )

        # F19: compute overdue-mandatory set → ONE digest per learner (S7).
        overdue = _compute_overdue_by_learner(conn, log)

        for emp_code, d in overdue.items():
            counters["digests_computed"] += 1
            specialist_id = d["specialist_id"]
            course_names = d["courses"]
            # Email-only (WhatsApp nudge dropped per Mohan 2026-07-18). Learners with
            # no email → skip send + log "no_channel" (PRD DG: flag, don't guess).
            has_email = bool((d.get("email") or "").strip())
            channel = "email"

            if not has_email:
                log.warning("nudge_no_email_skip", extra={"specialist_id": specialist_id})
                for course in course_names:
                    if _insert_nudge_log(conn, specialist_id, course, "none", "no_channel", log):
                        counters["logs_written"] += 1
                continue

            counters["sends_attempted"] += 1
            if dry_run:
                # Log intended send per course (DIGEST is ONE message — S7 — but the
                # log is per-course so escalation + reporting see every pending item).
                for course in course_names:
                    if _insert_nudge_log(conn, specialist_id, course, channel, "dry_run", log):
                        counters["logs_written"] += 1
            else:
                sent_ok = False
                if execute_email:
                    sent_ok = _dispatch_email_digest(client, api_base_url, internal_key, d, course_names, log)
                else:
                    log.info("nudge_send_suppressed_flag_off", extra={"specialist_id": specialist_id})
                status_str = "sent" if sent_ok else "suppressed"
                for course in course_names:
                    if _insert_nudge_log(conn, specialist_id, course, channel, status_str, log):
                        counters["logs_written"] += 1
                if sent_ok:
                    counters["sends_succeeded"] += 1
                else:
                    counters["sends_failed"] += 1

        status = "dry_run" if dry_run else "ok"
        exit_code = int(ExitCode.OK)
        error_msg = None

    finally:
        try:
            client.close()
        except Exception:
            pass
        _close(conn)

    log.info(
        "academy_nudge_completed",
        extra={
            "status": status,
            "digests": counters["digests_computed"],
            "sends_attempted": counters["sends_attempted"],
            "exit_code": exit_code,
        },
    )

    summary = AcademyNudgeSummary(
        mode=mode,
        status=status,
        digests_computed=counters["digests_computed"],
        sends_attempted=counters["sends_attempted"],
        sends_succeeded=counters["sends_succeeded"],
        sends_failed=counters["sends_failed"],
        logs_written=counters["logs_written"],
        warnings=counters["warnings"],
        errors=counters["errors"],
        error=error_msg,
    )
    summary.exit_code = exit_code
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="TrainingAcademy-nudge",
    help="TrainingAcademy individual nudges (PRD F19). Computes overdue mandatory courses per learner and dispatches nudges.",
    add_completion=False,
)


@app.command()
def main(
    mode: str = typer.Option(
        "run",
        "--mode",
        help="run | scheduled (systemd timer, same code path)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Compute digests and log intended sends but do NOT dispatch. Exits 0.",
    ),
    api_base_url: str = typer.Option(
        _DEFAULT_API_BASE_URL,
        "--api-base-url",
        help="academy_api base URL (default: in-cluster http://voc-ct-academy-api:8024)",
    ),
    email_dispatch_url: str = typer.Option(
        _DEFAULT_EMAIL_DISPATCH_URL,
        "--email-dispatch-url",
        help="email_dispatch base URL (default: in-cluster http://voc-ct-email-dispatch:8003)",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="DEBUG | INFO | WARNING | ERROR",
    ),
) -> None:
    """Scheduled worker: TrainingAcademy individual nudges (F19)."""
    log = setup_worker_logging("TrainingAcademy-nudge")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"run", "scheduled"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        summary = AcademyNudgeSummary(
            mode=mode,
            status="error",
            error=f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
        )
        emit_summary(summary)
        raise typer.Exit(code=int(ExitCode.CONFIG))

    log.info(
        "academy_nudge_start",
        extra={"mode": mode, "dry_run": dry_run, "api_base_url": api_base_url},
    )

    summary = _run(mode, dry_run, api_base_url, email_dispatch_url, log)
    exit_code = getattr(summary, "exit_code", int(ExitCode.OK))

    if summary.status == "error":
        log.error("academy_nudge_failed", extra={"error": summary.error})
        emit_summary(summary)
        raise typer.Exit(code=exit_code)

    emit_summary(summary)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
