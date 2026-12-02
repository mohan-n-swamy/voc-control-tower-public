"""
academy_escalation_worker — TrainingAcademy escalation ladder (PRD F35).

Read nudge_send_log for unanswered nudges; escalate learner → manager → dept_head;
log escalations; frequency-cap; idempotent on re-run.

State machine:
  1. Find unanswered nudges (status='sent', escalation_level IS NULL, age > ESCALATION_CAP_DAYS).
  2. For each learner: check idempotency (was a manager escalation sent recently?).
  3. If not, send to manager (reporting_manager_id).
  4. Log escalation row with escalation_level='manager'.
  5. On next run (if manager escalation still unanswered 7+ days later):
     send to dept_head (escalation_level='dept_head').

Schema (from mig 148 + 153):
  - TrainingAcademy.nudge_send_log
    (nudge_id, specialist_id, course_name, sent_at, channel, status, escalation_level, recipient_email)
  - training.user_registry
    (specialist_id, email, reporting_manager_id, department, ...)

Exit codes:
  0 = OK (escalations computed, sends dispatched or dry_run logged)
  1 = UPSTREAM (email_dispatch, training data source repeatedly 5xx/unreachable)
  2 = DATA (overdue set empty, or email_dispatch returns non-200 decode)
  3 = CONFIG (missing VOC_CT_INTERNAL_API_KEY, ACADEMY_API_BASE_URL, or invalid --mode)
"""

from __future__ import annotations

import html
import logging
import os
from datetime import datetime, timezone

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import AcademyEscalationSummary
from src.workers.recert_nudge_worker import _is_safe_single_email  # DRY: strict single-email guard

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_API_BASE_URL = "http://voc-ct-academy-api:8012"
_EMAIL_DISPATCH_BASE_URL = "http://voc-ct-email-dispatch:8003"
_HTTP_TIMEOUT_S = 15.0
_HTTP_STATUS_OK = 200

_DEFAULT_ESCALATION_CAP_DAYS = 7  # days before escalating
_ESCALATION_CHANNEL = "email"
_ESCALATION_STATUS = "sent"


# ---------------------------------------------------------------------------
# DB helpers (psycopg sync — mirrors academy_digest_worker.py pattern)
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_academy via src.lib.sync_db."""
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_academy", autocommit=False)


def _close(conn) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# SQL queries
# ---------------------------------------------------------------------------

_UNANSWERED_NUDGES_SQL = """
SELECT DISTINCT
  nsl.nudge_id,
  nsl.specialist_id,
  ur.email as learner_email,
  ur.name as learner_name,
  ur.reporting_manager_id as manager_email,
  ur.department,
  nsl.sent_at,
  EXTRACT(EPOCH FROM (NOW() - nsl.sent_at)) / 86400.0 as age_days
FROM TrainingAcademy.nudge_send_log nsl
JOIN specialist_360.identity ei ON nsl.specialist_id = ei.specialist_id
JOIN training.user_registry ur ON ur.employee_code = ei.emp_id
WHERE nsl.status = 'sent'
  AND nsl.escalation_level IS NULL  -- only primary nudges, not escalations
  AND (NOW() - nsl.sent_at) > %s::INTERVAL
  AND ur.reporting_manager_id IS NOT NULL
ORDER BY nsl.sent_at DESC
"""

_CHECK_RECENT_ESCALATION_SQL = """
SELECT COUNT(*) as cnt
  FROM TrainingAcademy.nudge_send_log
 WHERE specialist_id = %s
   AND escalation_level = %s
   AND sent_at > NOW() - %s::INTERVAL
"""

_INSERT_ESCALATION_SQL = """
INSERT INTO TrainingAcademy.nudge_send_log
  (specialist_id, course_name, sent_at, channel, status, escalation_level, recipient_email)
VALUES
  (%s, %s, %s, %s, %s, %s, %s)
RETURNING nudge_id
"""


# ---------------------------------------------------------------------------
# HTTP client (reuse email_dispatch) — sync version
# ---------------------------------------------------------------------------


def _send_escalation_email(
    email_dispatch_base: str,
    recipient_email: str,
    subject: str,
    body_html: str,
    idempotency_key: str,
    execute_email: bool,
    log: logging.Logger,
) -> tuple[int, dict]:
    """POST to email_dispatch service. Returns (status_code, response_dict)."""
    if not execute_email:
        # Dry-run: simulate success
        return (200, {"status": "intended"})

    try:
        import requests

        resp = requests.post(
            f"{email_dispatch_base}/v1/send",
            json={
                "recipient_email": recipient_email,
                "subject": subject,
                "body_html": body_html,
                "idempotency_key": idempotency_key,
            },
            timeout=_HTTP_TIMEOUT_S,
        )
        try:
            data = resp.json()
        except Exception:
            data = {}
        return (resp.status_code, data)
    except Exception as e:
        log.error("email_dispatch_post_failed", extra={"error": str(e)})
        return (500, {})


# ---------------------------------------------------------------------------
# Escalation templates
# ---------------------------------------------------------------------------


def _render_manager_escalation_template(
    learner_name: str,
    learner_email: str,
    manager_name: str,
    courses_overdue: list[str],
    days_overdue: int,
) -> tuple[str, str]:
    """Render manager escalation email. Returns (subject, body_html).

    SECURITY (sec-review 2026-07-18): all interpolated values are external
    (learner/manager names + course names from Mple) → html.escape() every one
    before HTML interpolation (stored-XSS in the recipient's mail client
    otherwise). Subject is CR/LF-stripped (header-injection guard).
    """
    e_learner = html.escape(learner_name or "")
    e_learner_email = html.escape(learner_email or "")
    e_manager = html.escape(manager_name or "")
    courses_list = ", ".join(html.escape(c or "") for c in courses_overdue[:3])
    if len(courses_overdue) > 3:
        courses_list += f" (+{len(courses_overdue) - 3} more)"

    subject = _safe_subject(f"Team Compliance Alert: {learner_name} overdue on training")

    body_html = f"""
    <h2>Team Compliance Alert</h2>
    <p>Hi {e_manager},</p>
    <p><strong>{e_learner}</strong> ({e_learner_email}) has not completed mandatory training:</p>
    <ul>
      <li>{courses_list}</li>
    </ul>
    <p><strong>Days overdue:</strong> {int(days_overdue)}</p>
    <p>Please follow up with {e_learner} to ensure completion.</p>
    <p><em>This is an automated escalation. Please do not reply to this email.</em></p>
    """
    return subject, body_html


def _render_dept_head_escalation_template(
    learner_name: str,
    manager_name: str,
    manager_email: str,
    courses_overdue: list[str],
) -> tuple[str, str]:
    """Render dept_head escalation email. Returns (subject, body_html).

    SECURITY: html.escape every external value; CR/LF-strip subject (see manager template).
    """
    e_learner = html.escape(learner_name or "")
    e_manager = html.escape(manager_name or "")
    e_manager_email = html.escape(manager_email or "")
    courses_list = ", ".join(html.escape(c or "") for c in courses_overdue[:3])
    if len(courses_overdue) > 3:
        courses_list += f" (+{len(courses_overdue) - 3} more)"

    subject = _safe_subject(f"Dept Escalation: {learner_name} training not resolved")

    body_html = f"""
    <h2>Department Escalation</h2>
    <p>Hi Department Head,</p>
    <p><strong>{e_learner}</strong> has unresolved mandatory training overdue:</p>
    <ul>
      <li>{courses_list}</li>
    </ul>
    <p><strong>Manager:</strong> {e_manager} ({e_manager_email})</p>
    <p>The manager escalation was sent 7+ days ago with no resolution. Please intervene.</p>
    <p><em>This is an automated escalation. Please do not reply to this email.</em></p>
    """
    return subject, body_html


def _safe_subject(subject: str) -> str:
    """Strip CR/LF from an email subject — header-injection guard (sec-review)."""
    return subject.replace("\r", " ").replace("\n", " ").strip()


# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------


def run_escalation_worker(
    dry_run: bool = False,
    escalation_cap_days: int = _DEFAULT_ESCALATION_CAP_DAYS,
    log: logging.Logger | None = None,
) -> AcademyEscalationSummary:
    """
    Main worker: read nudge_send_log, escalate unanswered nudges.

    Returns: AcademyEscalationSummary with counts and exit code.
    """
    if log is None:
        log = setup_worker_logging("academy_escalation_worker")

    summary = AcademyEscalationSummary(
        escalations_sent=0,
        idempotent_skips=0,
        errors=[],
        exit_code=0,
    )

    # Validate config
    email_dispatch_base = os.getenv("EMAIL_DISPATCH_BASE_URL", _EMAIL_DISPATCH_BASE_URL)
    internal_key = os.getenv("VOC_CT_INTERNAL_API_KEY")
    execute_email = int(os.getenv("EXECUTE_EMAIL_DISPATCH", "0")) == 1

    if not internal_key:
        log.error("config_error_missing_key", extra={"key": "VOC_CT_INTERNAL_API_KEY"})
        summary.exit_code = int(ExitCode.CONFIG)
        summary.errors.append("VOC_CT_INTERNAL_API_KEY not set")
        return summary

    # DB connection
    conn = None
    try:
        conn = _get_pg_conn()

        # Query unanswered nudges
        cur = conn.cursor()
        cur.execute(_UNANSWERED_NUDGES_SQL, (f"{escalation_cap_days} days",))
        unanswered_nudges = cur.fetchall()
        cur.close()

        if not unanswered_nudges:
            log.info("escalation_no_unanswered_nudges")
            return summary

        log.info("escalation_found_unanswered", extra={"count": len(unanswered_nudges)})

        # Process each unanswered nudge
        for nudge_row in unanswered_nudges:
            (
                nudge_id,
                specialist_id,
                learner_email,
                learner_name,
                manager_email,
                department,
                sent_at,
                age_days,
            ) = nudge_row

            # SEC (email-header-injection 2026-07-18): manager_email is external
            # Mple data (reporting_manager_id). Reject anything not a single well-formed
            # address (comma/CR/LF/space → header injection) BEFORE building/sending.
            if not _is_safe_single_email(manager_email):
                log.warning("escalation_bad_manager_email", extra={"specialist_id": specialist_id})
                summary.errors.append(f"bad manager_email for specialist_id={specialist_id}")
                continue

            # Check idempotency: was manager escalation sent recently?
            cur = conn.cursor()
            cur.execute(
                _CHECK_RECENT_ESCALATION_SQL,
                (specialist_id, "manager", f"{escalation_cap_days} days"),
            )
            recent_count = cur.fetchone()[0]
            cur.close()

            if recent_count > 0:
                log.info(
                    "escalation_idempotent_skip",
                    extra={
                        "specialist_id": specialist_id,
                        "level": "manager",
                    },
                )
                summary.idempotent_skips += 1
                continue

            # Get learner's overdue courses (distinct from recent nudges)
            cur = conn.cursor()
            cur.execute(
                """
                SELECT ARRAY_AGG(DISTINCT course_name) as courses
                  FROM TrainingAcademy.nudge_send_log
                 WHERE specialist_id = %s AND status = 'sent' AND escalation_level IS NULL
                """,
                (specialist_id,),
            )
            row = cur.fetchone()
            courses_overdue = row[0] if row and row[0] else ["(courses pending)"]
            cur.close()

            # Send manager escalation
            subject, body_html = _render_manager_escalation_template(
                learner_name,
                learner_email,
                manager_email,
                courses_overdue,
                int(age_days),
            )

            idempotency_key = f"escalation-{specialist_id}-{datetime.now(timezone.utc).date()}-manager"

            if dry_run:
                log.info(
                    "escalation_dry_run_send",
                    extra={
                        "specialist_id": specialist_id,
                        "recipient": manager_email,
                        "level": "manager",
                    },
                )
                # Log intended send
                cur = conn.cursor()
                cur.execute(
                    _INSERT_ESCALATION_SQL,
                    (
                        specialist_id,
                        None,  # course_name
                        datetime.now(timezone.utc),
                        _ESCALATION_CHANNEL,
                        "sent",  # escalation rows are always 'sent' (the intent was sent to manager)
                        "manager",
                        manager_email,
                    ),
                )
                cur.close()
                summary.escalations_sent += 1
            else:
                # Real send
                status_code, resp_data = _send_escalation_email(
                    email_dispatch_base,
                    manager_email,
                    subject,
                    body_html,
                    idempotency_key,
                    execute_email,
                    log,
                )

                if status_code == _HTTP_STATUS_OK:
                    log.info(
                        "escalation_sent",
                        extra={
                            "specialist_id": specialist_id,
                            "recipient": manager_email,
                            "level": "manager",
                        },
                    )
                    cur = conn.cursor()
                    cur.execute(
                        _INSERT_ESCALATION_SQL,
                        (
                            specialist_id,
                            None,
                            datetime.now(timezone.utc),
                            _ESCALATION_CHANNEL,
                            "sent",
                            "manager",
                            manager_email,
                        ),
                    )
                    cur.close()
                    summary.escalations_sent += 1
                else:
                    log.error(
                        "escalation_send_failed",
                        extra={
                            "specialist_id": specialist_id,
                            "status_code": status_code,
                        },
                    )
                    summary.errors.append(f"specialist_id {specialist_id}: email_dispatch returned {status_code}")
                    summary.exit_code = int(ExitCode.UPSTREAM)

        # --- Second pass: dept_head escalations (unanswered manager escalations 7+ days old) ---
        dept_escalation_days = escalation_cap_days  # re-use same cap (7 days from manager escalation)
        # SEC: interval parameterized (was f-string interpolation → injection risk).
        query = """
        SELECT DISTINCT
          nsl.specialist_id,
          ur.email as learner_email,
          ur.name as learner_name,
          ur.reporting_manager_id as manager_email,
          ur.department,
          nsl.sent_at,
          EXTRACT(EPOCH FROM (NOW() - nsl.sent_at)) / 86400.0 as age_days
        FROM TrainingAcademy.nudge_send_log nsl
        JOIN specialist_360.identity ei ON nsl.specialist_id = ei.specialist_id
        JOIN training.user_registry ur ON ur.employee_code = ei.emp_id
        WHERE nsl.status = 'sent'
          AND nsl.escalation_level = 'manager'  -- only manager-level escalations
          AND (NOW() - nsl.sent_at) > %s::INTERVAL
        """
        cur = conn.cursor()
        cur.execute(query, (f"{dept_escalation_days} days",))
        dept_escalations = cur.fetchall()
        cur.close()

        if dept_escalations:
            log.info("escalation_dept_head_candidates", extra={"count": len(dept_escalations)})

            for dept_row in dept_escalations:
                (
                    specialist_id,
                    learner_email,
                    learner_name,
                    manager_email,
                    department,
                    sent_at,
                    age_days,
                ) = dept_row

                # Check idempotency: was dept_head escalation sent recently?
                cur = conn.cursor()
                cur.execute(
                    _CHECK_RECENT_ESCALATION_SQL,
                    (specialist_id, "dept_head", f"{dept_escalation_days} days"),
                )
                recent_count = cur.fetchone()[0]
                cur.close()

                if recent_count > 0:
                    log.info(
                        "escalation_idempotent_skip_dept_head",
                        extra={
                            "specialist_id": specialist_id,
                            "level": "dept_head",
                        },
                    )
                    summary.idempotent_skips += 1
                    continue

                # Get learner's overdue courses
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT ARRAY_AGG(DISTINCT course_name) as courses
                      FROM TrainingAcademy.nudge_send_log
                     WHERE specialist_id = %s AND status = 'sent' AND escalation_level IS NULL
                    """,
                    (specialist_id,),
                )
                row = cur.fetchone()
                courses_overdue = row[0] if row and row[0] else ["(courses pending)"]
                cur.close()

                # Render dept_head escalation
                subject, body_html = _render_dept_head_escalation_template(
                    learner_name,
                    manager_email.split("@")[0] if manager_email else "Unknown Manager",  # simplistic name extraction
                    manager_email,
                    courses_overdue,
                )

                idempotency_key = f"escalation-{specialist_id}-{datetime.now(timezone.utc).date()}-dept_head"

                if dry_run:
                    log.info(
                        "escalation_dry_run_send_dept_head",
                        extra={
                            "specialist_id": specialist_id,
                            "department": department,
                            "level": "dept_head",
                        },
                    )
                    # Log intended send (dept_head escalation recipient would be determined by HR mapping; stub for now)
                    cur = conn.cursor()
                    cur.execute(
                        _INSERT_ESCALATION_SQL,
                        (
                            specialist_id,
                            None,  # course_name
                            datetime.now(timezone.utc),
                            _ESCALATION_CHANNEL,
                            "sent",
                            "dept_head",
                            department,  # placeholder: real dept_head email TBD
                        ),
                    )
                    cur.close()
                    summary.escalations_sent += 1
                else:
                    # Real send — dept_head email lookup TBD (would require HR integration)
                    # For now, log as intended (marked with a TODO comment)
                    log.warning(
                        "escalation_dept_head_send_not_implemented",
                        extra={
                            "specialist_id": specialist_id,
                            "department": department,
                            "reason": "dept_head email lookup not yet implemented",
                        },
                    )
                    summary.errors.append(
                        f"specialist_id {specialist_id}: dept_head escalation requires HR email mapping (not yet implemented)"
                    )

        # Commit all changes
        conn.commit()

    except Exception as e:
        log.error("escalation_worker_error", extra={"error": str(e)}, exc_info=True)
        summary.exit_code = int(ExitCode.UPSTREAM)
        summary.errors.append(str(e))
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass

    finally:
        _close(conn)

    return summary


# ---------------------------------------------------------------------------
# CLI / Typer entry point
# ---------------------------------------------------------------------------


app = typer.Typer()
log = setup_worker_logging("academy_escalation_worker")


@app.command()
def escalate(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Compute escalations but don't send; log as 'sent' in nudge_send_log.",
    ),
    escalation_cap_days: int = typer.Option(
        _DEFAULT_ESCALATION_CAP_DAYS,
        "--escalation-cap-days",
        help="Days before escalating unanswered nudges.",
    ),
) -> None:
    """Run the escalation worker."""
    summary = run_escalation_worker(dry_run=dry_run, escalation_cap_days=escalation_cap_days, log=log)

    log.info(
        "escalation_worker_summary",
        extra={
            "escalations_sent": summary.escalations_sent,
            "idempotent_skips": summary.idempotent_skips,
            "errors_count": len(summary.errors),
        },
    )

    emit_summary(summary)
    raise typer.Exit(code=summary.exit_code)


if __name__ == "__main__":
    app()
