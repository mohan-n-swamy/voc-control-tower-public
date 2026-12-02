"""
capa-sla-breach — scans workbench.capa_ticket for breached SLAs and flags them.

Runs every 15 min via launchd / systemd timer. For each row where:

    status = 'issued'
  AND breached_at IS NULL
  AND NOW() > sla_due_at

we set `breached_at = NOW()` and append a 'breached' row to
workbench.capa_event_log. Optional email notification (FieldSpecialist + their manager)
is gated by env EXECUTE_EMAIL_DISPATCH=1; default dry-run logs only.

Invocation:
  python -m src.workers.capa_sla_breach              # full sweep
  python -m src.workers.capa_sla_breach --dry-run    # log breaches but do not write
  python -m src.workers.capa_sla_breach --max-rows 200

Exit codes:
  0 = ok | 1 = upstream-error (DB) | 3 = config-error
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Optional

import typer
from pydantic import BaseModel

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging


class CapaSlaBreachSummary(BaseModel):
    """capa-sla-breach worker summary line."""

    worker: str = "capa-sla-breach"
    ok: bool = True
    rows_scanned: int = 0
    rows_changed: int = 0
    error: str | None = None
    note: str | None = None
    started_at: str = ""
    finished_at: str = ""


app = typer.Typer(add_completion=False, help="Scan capa_ticket for SLA breaches.")


def _build_dsn() -> Optional[str]:
    """Resolve DATABASE_URL from env, with sensible voc-orchestrator fallback."""
    return os.environ.get("DATABASE_URL")


@app.command()
def main(
    dry_run: bool = typer.Option(False, "--dry-run", help="Detect but do not flag rows."),
    max_rows: int = typer.Option(500, "--max-rows", min=1, max=5000, help="Cap per sweep."),
) -> None:
    """Mark breached CAPAs in workbench.capa_ticket.

    Idempotent: re-running same minute is safe — only rows with
    breached_at IS NULL are picked up.
    """
    log = setup_worker_logging("capa-sla-breach")

    # Lazy import — keeps --help working without psycopg in venv
    try:
        import psycopg  # noqa: F401 — availability-probe import
        from psycopg.rows import dict_row
    except ImportError as exc:
        log.error("psycopg_missing", extra={"error": str(exc)})
        emit_summary(CapaSlaBreachSummary(ok=False, error="psycopg missing"))
        raise typer.Exit(code=ExitCode.CONFIG)

    dsn = _build_dsn()
    if not dsn:
        log.error("dsn_missing", extra={"env": "DATABASE_URL"})
        emit_summary(CapaSlaBreachSummary(ok=False, error="DATABASE_URL unset"))
        raise typer.Exit(code=ExitCode.CONFIG)

    started_at = datetime.now(tz=timezone.utc)
    scanned = 0
    breached = 0

    try:
        # Substrate move 2026-05-16 — route through src.lib.sync_db. We pass
        # dsn as dsn_override since this worker strictly requires DATABASE_URL.
        from src.lib.sync_db import sync_conn

        with sync_conn(
            "voc_orchestrator",
            autocommit=False,
            dsn_override=dsn,
            connect_kwargs={"row_factory": dict_row},
        ) as conn:
            with conn.cursor() as cur:
                # 1. Identify breach candidates (left-join specialist.master for notify metadata,
                #    specialist.hubs to exclude test hubs — flagged 2026-05-12, 21 hubs).
                cur.execute(
                    """
                    SELECT  c.capa_id,
                            c.queue_id,
                            c.specialist_id,
                            c.sla_due_at,
                            c.capa_severity,
                            c.capa_category,
                            m.name_canonical AS specialist_name,
                            m.hub_name,
                            m.hmo_name,
                            m.hmo_email
                      FROM  workbench.capa_ticket c
                      LEFT JOIN specialist.master m ON m.specialist_id = c.specialist_id
                      LEFT JOIN specialist.hubs   h ON h.hub_id     = m.hub_id
                     WHERE  c.status = 'issued'
                       AND  c.breached_at IS NULL
                       AND  NOW() > c.sla_due_at
                       AND  (h.is_test_hub IS NOT TRUE)
                     ORDER BY c.sla_due_at ASC
                     LIMIT %s
                    """,
                    (max_rows,),
                )
                candidates = cur.fetchall()
                scanned = len(candidates)
                log.info("breach_scan", extra={"candidates": scanned, "max_rows": max_rows})

                if not candidates:
                    emit_summary(
                        CapaSlaBreachSummary(
                            worker="capa-sla-breach",
                            ok=True,
                            rows_scanned=0,
                            rows_changed=0,
                            started_at=started_at.isoformat(),
                            finished_at=datetime.now(tz=timezone.utc).isoformat(),
                        )
                    )
                    raise typer.Exit(code=ExitCode.OK)

                if dry_run:
                    for row in candidates:
                        log.info(
                            "breach_dry_run",
                            extra={
                                "capa_id": row["capa_id"],
                                "queue_id": row["queue_id"],
                                "sla_due_at": row["sla_due_at"].isoformat(),
                                "overdue_seconds": int(
                                    (datetime.now(tz=timezone.utc) - row["sla_due_at"]).total_seconds()
                                ),
                            },
                        )
                    emit_summary(
                        CapaSlaBreachSummary(
                            worker="capa-sla-breach",
                            ok=True,
                            rows_scanned=scanned,
                            rows_changed=0,
                            started_at=started_at.isoformat(),
                            finished_at=datetime.now(tz=timezone.utc).isoformat(),
                            note="dry-run",
                        )
                    )
                    raise typer.Exit(code=ExitCode.OK)

                # 2. Flip breached_at + audit-log in one transaction
                ids = [r["capa_id"] for r in candidates]
                cur.execute(
                    """
                    UPDATE workbench.capa_ticket
                       SET breached_at = NOW(), updated_at = NOW()
                     WHERE capa_id = ANY(%s)
                       AND breached_at IS NULL
                    RETURNING capa_id
                    """,
                    (ids,),
                )
                updated_ids = [r["capa_id"] for r in cur.fetchall()]
                breached = len(updated_ids)

                # Append event-log rows (one per breached capa)
                cur.executemany(
                    """
                    INSERT INTO workbench.capa_event_log (capa_id, event_type, by_actor, payload)
                    VALUES (%s, 'breached', 'capa-sla-breach', %s::jsonb)
                    """,
                    [(cid, '{"trigger": "sla-worker"}') for cid in updated_ids],
                )

                conn.commit()
                log.info(
                    "breach_committed",
                    extra={"breached": breached, "scanned": scanned},
                )

                # 3. Notification (flag-gated). When EXECUTE_EMAIL_DISPATCH=1
                #    AND hmo_email is present, POST to email-dispatch service
                #    which shells out to `gws gmail +send` on the work account.
                #    On success: UPDATE breach_alert_sent_at so the row isn't
                #    re-mailed on the next 15-min sweep.
                flag_on = os.environ.get("EXECUTE_EMAIL_DISPATCH", "0") == "1"
                email_dispatch_url = os.environ.get(
                    "EMAIL_DISPATCH_URL",
                    "http://voc-ct-email-dispatch:8003",
                )
                # Pilot test-mode: when VOC_EMAIL_TEST_RECIPIENTS is set (comma-
                # separated allowlist addresses), route ALL breach mails to that
                # list instead of hmo_email. Used during Stage-1 pilot so real
                # HMO inboxes aren't touched until ops greenlights Stage-2.
                # Set/clear via .env on VPS; takes effect on next worker fire.
                test_recipients_raw = os.environ.get("VOC_EMAIL_TEST_RECIPIENTS", "").strip()
                test_recipients: list[str] = [r.strip() for r in test_recipients_raw.split(",") if r.strip()]

                breached_set = set(updated_ids)
                for row in candidates:
                    if row["capa_id"] not in breached_set:
                        continue
                    # Test-mode override wins over hmo_email
                    to = test_recipients[0] if test_recipients else row["hmo_email"]
                    to_list = test_recipients if test_recipients else ([to] if to else [])
                    subject = (
                        "[SLA breach] CAPA on REQ-"
                        + str(row["queue_id"])
                        + " · "
                        + (row["specialist_name"] or "FieldSpecialist " + str(row["specialist_id"] or "?"))
                        + " · "
                        + (row["hub_name"] or "—")
                        + " · sev "
                        + str(row["capa_severity"])
                    )
                    body = (
                        "Heads up — the 24h CAPA acknowledgement SLA has lapsed.\n\n"
                        "Visit:    REQ-" + str(row["queue_id"]) + "\n"
                        "FieldSpecialist:   " + (row["specialist_name"] or "—") + " (id " + str(row["specialist_id"] or "?") + ")\n"
                        "Hub:      " + (row["hub_name"] or "—") + "\n"
                        "Manager:  " + (row["hmo_name"] or "—") + "\n"
                        "Category: " + (row["capa_category"] or "—") + " · sev " + str(row["capa_severity"]) + "\n"
                        "SLA due:  " + row["sla_due_at"].isoformat() + "\n\n"
                        "Open in VoC Control Tower:\n"
                        "https://app.example.org/dashboard/05-reviewer-detail-v5.html?case_id="
                        + str(row["queue_id"])
                        + "\n"
                    )
                    will_send = bool(flag_on and to_list)
                    log.warning(
                        "breach_email_intent",
                        extra={
                            "capa_id": row["capa_id"],
                            "queue_id": row["queue_id"],
                            "to": ",".join(to_list) if to_list else "(no recipient)",
                            "test_mode": bool(test_recipients),
                            "subject": subject,
                            "execute_email_dispatch": flag_on,
                            "would_send": will_send,
                            "body_preview": body[:500],
                        },
                    )
                    if not will_send:
                        continue
                    # Actually POST to email-dispatch.
                    try:
                        import json as _json
                        import urllib.request

                        payload = _json.dumps(
                            {
                                "capa_id": row["capa_id"],
                                "queue_id": row["queue_id"],
                                "to": to_list,
                                "subject": subject,
                                "body": body,
                                "dry_run": False,
                            }
                        ).encode("utf-8")
                        req = urllib.request.Request(
                            email_dispatch_url + "/v1/dispatch/capa-breach",
                            data=payload,
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=70) as resp:
                            resp_body = _json.loads(resp.read().decode("utf-8") or "{}")
                        if resp_body.get("sent"):
                            cur.execute(
                                """
                                UPDATE workbench.capa_ticket
                                   SET breach_alert_sent_at = NOW(), updated_at = NOW()
                                 WHERE capa_id = %s
                                """,
                                (row["capa_id"],),
                            )
                            cur.execute(
                                """
                                INSERT INTO workbench.capa_event_log (capa_id, event_type, by_actor, payload)
                                VALUES (%s, 'reminder_sent', 'capa-sla-breach', %s::jsonb)
                                """,
                                (row["capa_id"], '{"to": "' + to.replace('"', "") + '"}'),
                            )
                            log.info(
                                "breach_email_sent",
                                extra={"capa_id": row["capa_id"], "to": to},
                            )
                        else:
                            log.error(
                                "breach_email_send_failed",
                                extra={"capa_id": row["capa_id"], "error": resp_body.get("error")},
                            )
                    except Exception as exc:  # noqa: BLE001
                        log.error(
                            "breach_email_post_failed",
                            extra={"capa_id": row["capa_id"], "error": str(exc)[:300]},
                        )
                conn.commit()

    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        log.error("breach_db_error", extra={"error": str(exc)[:300]})
        emit_summary(
            CapaSlaBreachSummary(
                worker="capa-sla-breach",
                ok=False,
                rows_scanned=scanned,
                rows_changed=breached,
                error=str(exc)[:300],
                started_at=started_at.isoformat(),
                finished_at=datetime.now(tz=timezone.utc).isoformat(),
            )
        )
        raise typer.Exit(code=ExitCode.UPSTREAM)

    emit_summary(
        CapaSlaBreachSummary(
            worker="capa-sla-breach",
            ok=True,
            rows_scanned=scanned,
            rows_changed=breached,
            started_at=started_at.isoformat(),
            finished_at=datetime.now(tz=timezone.utc).isoformat(),
        )
    )
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
