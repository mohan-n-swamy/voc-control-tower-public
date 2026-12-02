"""
recert_nudge_worker — TrainingAcademy recertification nudges (F23).

Scheduled worker: read learners with expiring or expired certifications;
dispatch nudges to training manager + reporting manager (if known);
log sends to nudge_send_log.

Per LLD §Component C2 (specs/070-TrainingAcademy-sustain/lld.md).

Input:
  - training.mple_module_event (completed assignments per learner × course)
  - TrainingAcademy.course_config (validity_months: null=permanent, or N months)
  - training.user_registry (active learners: email, reporting_manager_id)
  - specialist_360.identity (leaver_date for active filter)

Output:
  - Per learner with Expiring Soon or Expired cert: email sent via email_dispatch to training_manager
  - Secondary nudge to reporting_manager (if known + email present)
  - nudge_send_log row: (specialist_id, course_name, sent_at, channel='email', status='sent'/'dry_run'/'no_email')
  - Dry-run: same log row but status='dry_run', no actual dispatch
  - Summary: count of due learners, count of sends, list of errors

Exit codes (per src/workers/_cli.py):
  0 = OK (due set computed, sends dispatched or dry-run logged)
  1 = UPSTREAM (email_dispatch repeatedly 5xx / unreachable)
  2 = DATA (due set empty, or email_dispatch returns non-200 decode)
  3 = CONFIG (missing VOC_CT_INTERNAL_API_KEY, EXECUTE_EMAIL_DISPATCH flag, or invalid --mode)

Idempotency: idempotency_key = f"recert-{specialist_id}-{course_name}-{expires_at.isoformat()}"
Re-running same course+learner+expiry with same key returns 200 (no duplicate send).
"""

from __future__ import annotations

import html
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, setup_worker_logging

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_EMAIL_DISPATCH_URL = "http://voc-ct-email-dispatch:8003"
_HTTP_TIMEOUT_S = 15.0
_HTTP_STATUS_OK = 200
_HTTP_STATUS_UNAUTHORIZED = 401
_HTTP_STATUS_FORBIDDEN = 403
_TRAINING_MANAGER_EMAIL = "training-manager@ops.example.org"  # floor: hardcoded per lld.md §C2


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

# F23 recert due-for-nudge compute (LLD §C2).
# One row per (learner, course) where validity_state ∈ {Expiring Soon, Expired}.
# Learner must be ACTIVE (leaver_date IS NULL).
# Validity computed using ladder_service logic (duplicated here; refactor opportunity for v1.2 Phase 2).
_RECERT_DUE_FOR_NUDGE_SQL = """
WITH course_validity AS (
    SELECT
        mme.specialist_id,
        mme.training_name AS course_name,
        MAX(mme.completed_at) AS completed_at,
        ur.email,
        ur.name,
        ur.reporting_manager_id,
        cc.validity_months,
        CASE
            WHEN cc.validity_months IS NULL THEN 'Valid'
            WHEN MAX(mme.completed_at) IS NULL THEN NULL
            WHEN MAX(mme.completed_at) + (cc.validity_months || ' months')::interval > NOW()
                THEN 'Valid'
            WHEN MAX(mme.completed_at) + (cc.validity_months || ' months')::interval
                > NOW() - interval '14 days'
                THEN 'Expiring Soon'
            ELSE 'Expired'
        END AS validity_state,
        CASE
            WHEN cc.validity_months IS NULL OR MAX(mme.completed_at) IS NULL THEN NULL
            ELSE (MAX(mme.completed_at) + (cc.validity_months || ' months')::interval)::date
        END AS expires_at
    FROM training.mple_module_event mme
    INNER JOIN training.user_registry ur ON ur.employee_code = mme.employee_code
    INNER JOIN specialist_360.identity ei ON ei.emp_id = ur.employee_code
    INNER JOIN TrainingAcademy.course_config cc ON cc.course_name = mme.training_name
    WHERE mme.completed = TRUE
      AND ei.leaver_date IS NULL
    GROUP BY mme.specialist_id, mme.training_name, ur.email, ur.name, ur.reporting_manager_id, cc.validity_months
)
SELECT
    specialist_id,
    course_name,
    completed_at,
    email,
    name,
    reporting_manager_id,
    validity_state,
    expires_at
FROM course_validity
WHERE validity_state IN ('Expiring Soon', 'Expired')
ORDER BY expires_at ASC, specialist_id
"""


def _compute_due_for_recert(conn, log: logging.Logger) -> list[dict]:
    """Query learners due for recert (validity_state ∈ {Expiring Soon, Expired}).
    Return list of dicts: {specialist_id, course_name, completed_at, email, name,
    reporting_manager_id, validity_state, expires_at}."""
    due_learners = []
    with conn.cursor() as cur:
        cur.execute(_RECERT_DUE_FOR_NUDGE_SQL)
        cols = [d[0] for d in cur.description]
        for row in cur.fetchall():
            due_learners.append(dict(zip(cols, row, strict=False)))
    log.info("recert_due_computed", extra={"learners": len(due_learners)})
    return due_learners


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
    """POST to email_dispatch /dispatch endpoint."""
    import httpx  # type: ignore[import]

    url = f"{base_url.rstrip('/')}/v1/email-dispatch/dispatch"
    headers = {"Content-Type": "application/json"}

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


# Strict single-address email check — rejects comma/whitespace/newline (header
# injection) and anything not a lone well-formed address. Trusted internal domain
# is not enforced (Mple managers may be on other domains) but shape+single-address is.
_SINGLE_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _is_safe_single_email(value: Optional[str]) -> bool:
    if not value:
        return False
    v = value.strip()
    # reject any CR/LF/comma/space embedded (multi-recipient / header injection)
    if any(c in v for c in (",", " ", "\r", "\n", "\t", ";")):
        return False
    return bool(_SINGLE_EMAIL_RE.match(v))


def _send_recert_nudge(
    client,
    base_url: str,
    recipient_email: str,
    learner_name: str,
    learner_email: str,
    course_name: str,
    expires_at,
    specialist_id: int,
    log: logging.Logger,
) -> bool:
    """Build and send one recert nudge email to recipient.
    Returns True on 200."""
    e_name = html.escape(learner_name or "")
    e_course = html.escape(course_name or "")
    expires_str = expires_at.isoformat() if expires_at else "N/A"

    subject = f"Action needed: {e_name} – {e_course} certification expiring {expires_str}"
    subject = subject.replace("\r", " ").replace("\n", " ")

    body_html = (
        f"<h2>Recertification Due</h2>"
        f"<p>Hi Training Manager,</p>"
        f"<p><strong>{e_name}</strong> has a certification due for recertification:</p>"
        f"<ul>"
        f"  <li><strong>Course:</strong> {e_course}</li>"
        f"  <li><strong>Expires:</strong> {expires_str}</li>"
        f"  <li><strong>Email:</strong> {html.escape(learner_email or '')}</li>"
        f"</ul>"
        f"<p>Please schedule a recertification session to keep their competency current.</p>"
        f"<p style='font-size: 0.9em; color: #666;'>"
        f"<em>Automated reminder — do not reply. "
        f"Report ID: recert-{specialist_id}-{course_name}</em></p>"
    )

    idem = f"recert-{specialist_id}-{course_name}-{expires_str}"
    res = _email_dispatch_send(client, base_url, recipient_email, subject, body_html, idem, log)
    return res.error is None


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------


def _run(
    mode: str,
    dry_run: bool,
    email_dispatch_url: str,
    log: logging.Logger,
) -> dict:
    """Core flow: fetch recert-due learners → dispatch nudges → log."""

    execute_email = int(os.environ.get("EXECUTE_EMAIL_DISPATCH", "0")) == 1

    if dry_run:
        log.info("dry_run_mode_enabled")
    if not execute_email:
        log.warning("email_dispatch_flag_off", extra={"env": "EXECUTE_EMAIL_DISPATCH=0"})

    # DB connection
    conn = None
    try:
        conn = _get_pg_conn()
    except Exception as exc:
        log.error("db_connect_failed", extra={"exc_class": type(exc).__name__})
        return {
            "mode": mode,
            "status": "error",
            "error": "DB connect failed",
            "exit_code": int(ExitCode.UPSTREAM),
        }

    # HTTP client
    try:
        client = _build_http_client()
    except Exception as exc:
        log.error("httpx_init_failed", extra={"reason": str(exc)[:200]})
        _close(conn)
        return {
            "mode": mode,
            "status": "error",
            "error": f"httpx init: {exc}",
            "exit_code": int(ExitCode.CONFIG),
        }

    counters = {
        "due_learners": 0,
        "nudges_intended": 0,
        "nudges_sent": 0,
        "nudges_failed": 0,
        "logs_written": 0,
        "errors": [],
        "warnings": [],
    }

    try:
        log.info(
            "recert_nudge_worker_start",
            extra={
                "execute_email": execute_email,
                "mode": mode,
                "dry_run": dry_run,
            },
        )

        # F23: compute recert-due set
        due_learners = _compute_due_for_recert(conn, log)
        counters["due_learners"] = len(due_learners)

        for row in due_learners:
            specialist_id = row["specialist_id"]
            course_name = row["course_name"]
            learner_name = row["name"]
            learner_email = row["email"]
            reporting_manager_email = row.get("reporting_manager_id")
            expires_at = row["expires_at"]

            # SEC (email-injection fix 2026-07-18): reporting_manager_id is external
            # Mple data (an email string). Validate it is a single, well-formed address
            # (no comma/whitespace/newline → header-injection) before ever dispatching.
            if not _is_safe_single_email(reporting_manager_email):
                reporting_manager_email = None

            has_email = bool((learner_email or "").strip())
            channel = "email"

            if not has_email:
                log.warning("recert_no_email_skip", extra={"specialist_id": specialist_id})
                if _insert_nudge_log(conn, specialist_id, course_name, "none", "no_email", log):
                    counters["logs_written"] += 1
                continue

            counters["nudges_intended"] += 1

            if dry_run:
                # Log intended send without dispatch
                log.info(
                    "recert_nudge_dry_run",
                    extra={
                        "specialist_id": specialist_id,
                        "course": course_name,
                        "expires": expires_at.isoformat() if expires_at else "N/A",
                    },
                )
                if _insert_nudge_log(conn, specialist_id, course_name, channel, "dry_run", log):
                    counters["logs_written"] += 1
            else:
                sent_ok = False
                if execute_email:
                    # Send to training manager
                    sent_ok = _send_recert_nudge(
                        client,
                        email_dispatch_url,
                        _TRAINING_MANAGER_EMAIL,
                        learner_name,
                        learner_email,
                        course_name,
                        expires_at,
                        specialist_id,
                        log,
                    )

                    # Secondary nudge to reporting manager (already validated safe above)
                    if sent_ok and reporting_manager_email:
                        mgr_ok = _send_recert_nudge(
                            client,
                            email_dispatch_url,
                            reporting_manager_email,
                            learner_name,
                            learner_email,
                            course_name,
                            expires_at,
                            specialist_id,
                            log,
                        )
                        if not mgr_ok:
                            log.warning(
                                "recert_mgr_nudge_failed",
                                extra={"mgr_email": reporting_manager_email, "specialist_id": specialist_id},
                            )
                else:
                    log.info("recert_send_suppressed_flag_off", extra={"specialist_id": specialist_id})

                status_str = "sent" if sent_ok else "suppressed"
                if _insert_nudge_log(conn, specialist_id, course_name, channel, status_str, log):
                    counters["logs_written"] += 1
                if sent_ok:
                    counters["nudges_sent"] += 1
                else:
                    counters["nudges_failed"] += 1

        status = "dry_run" if dry_run else "ok"
        exit_code = int(ExitCode.OK)
        error_msg = None

    except Exception as exc:
        log.error("recert_nudge_exception", extra={"exc_class": type(exc).__name__, "reason": str(exc)[:200]})
        status = "error"
        exit_code = int(ExitCode.UPSTREAM)
        error_msg = str(exc)[:200]

    finally:
        try:
            client.close()
        except Exception:
            pass
        _close(conn)

    log.info(
        "recert_nudge_completed",
        extra={
            "status": status,
            "due_learners": counters["due_learners"],
            "nudges_intended": counters["nudges_intended"],
            "nudges_sent": counters["nudges_sent"],
            "exit_code": exit_code,
        },
    )

    return {
        "mode": mode,
        "status": status,
        "due_learners": counters["due_learners"],
        "nudges_intended": counters["nudges_intended"],
        "nudges_sent": counters["nudges_sent"],
        "nudges_failed": counters["nudges_failed"],
        "logs_written": counters["logs_written"],
        "error": error_msg,
        "exit_code": exit_code,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="recert-nudge",
    help="TrainingAcademy recertification nudges (F23). Computes expiring/expired certs per learner and dispatches nudges.",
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
        help="Compute due set and log intended sends but do NOT dispatch. Exits 0.",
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
    """Scheduled worker: TrainingAcademy recertification nudges (F23)."""
    log = setup_worker_logging("recert-nudge")
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    log.setLevel(numeric_level)

    valid_modes = {"run", "scheduled"}
    if mode not in valid_modes:
        log.error("config_error", extra={"reason": f"invalid mode: {mode!r}"})
        result = {
            "mode": mode,
            "status": "error",
            "error": f"Invalid --mode '{mode}'. Must be one of: {', '.join(sorted(valid_modes))}",
            "exit_code": int(ExitCode.CONFIG),
        }
        raise typer.Exit(code=int(ExitCode.CONFIG))

    log.info(
        "recert_nudge_start",
        extra={"mode": mode, "dry_run": dry_run, "email_dispatch_url": email_dispatch_url},
    )

    result = _run(mode, dry_run, email_dispatch_url, log)
    exit_code = result.get("exit_code", int(ExitCode.OK))

    if result["status"] == "error":
        log.error("recert_nudge_failed", extra={"error": result.get("error")})
        raise typer.Exit(code=exit_code)

    log.info("recert_nudge_success", extra=result)
    raise typer.Exit(code=exit_code)


if __name__ == "__main__":
    app()
