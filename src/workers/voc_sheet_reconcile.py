"""Hourly reconciliation of VOC cases against the Customer VOC sheet."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import typer

try:  # pragma: no cover
    from prometheus_client import Counter
except ImportError:  # pragma: no cover
    Counter = None  # type: ignore[assignment]

from src.lib.sheets_sa_client import fetch_range, get_sheets_token, is_sa_path_configured
from src.services.voc_complaints_api.audit import emit_action_idempotent
from src.workers._cli import ExitCode
from src.workers._voc_complaints_sheet_writer import VOC_SHEET_TAB_NAME, VOC_SHEET_WORKBOOK_ID

ADVISORY_LOCK_KEY = 826
PAGE_SIZE = 500
# docs/voc-sheet-schema.md, Customer VOC: Ticket ID=C and Request ID=E.
TICKET_ID_INDEX = 2
REQUEST_ID_INDEX = 4

app = typer.Typer(add_completion=False)

if Counter is not None:  # pragma: no cover
    _UPDATED = Counter(
        "voc_sheet_reconcile_updated_total",
        "VOC case sheet-presence changes",
        ["presence"],
    )
else:  # pragma: no cover
    _UPDATED = None


@dataclass
class ReconcileResult:
    scanned: int = 0
    updated: int = 0
    presence_counts: dict[str, int] = field(default_factory=lambda: {"writer": 0, "manual": 0, "absent": 0})
    errors: list[str] = field(default_factory=list)


def _metric_updated(presence: str) -> None:
    if _UPDATED is None:
        return
    try:
        _UPDATED.labels(presence=presence).inc()
    except Exception:  # pragma: no cover
        pass


def _read_sheet_keys() -> tuple[set[str], set[str]]:
    if not is_sa_path_configured():
        raise RuntimeError("GOOGLE_APPLICATION_CREDENTIALS not set / SA keyfile not resolvable")

    token = get_sheets_token()
    ticket_ids: set[str] = set()
    request_ids: set[str] = set()
    off = 1
    while True:
        rows = fetch_range(
            token,
            VOC_SHEET_WORKBOOK_ID,
            VOC_SHEET_TAB_NAME,
            f"A{off}:E{off + PAGE_SIZE - 1}",
        )
        if not rows:
            break
        for row_index, row in enumerate(rows):
            if off == 1 and row_index == 0:
                continue
            if len(row) > TICKET_ID_INDEX and str(row[TICKET_ID_INDEX]).strip():
                ticket_ids.add(str(row[TICKET_ID_INDEX]).strip())
            if len(row) > REQUEST_ID_INDEX and str(row[REQUEST_ID_INDEX]).strip():
                request_ids.add(str(row[REQUEST_ID_INDEX]).strip())
        off += PAGE_SIZE
    return ticket_ids, request_ids


def _presence_for(
    *,
    request_id: object,
    ticket_id: object,
    sheet_appended_at: object,
    request_ids: set[str],
    ticket_ids: set[str],
) -> str:
    if sheet_appended_at is not None:
        return "writer"
    if (request_id is not None and str(request_id).strip() in request_ids) or (
        ticket_id is not None and str(ticket_id).strip() in ticket_ids
    ):
        return "manual"
    return "absent"


def reconcile(conn, *, dry_run: bool, log: logging.Logger) -> ReconcileResult:
    """Fetch sheet once, then reconcile every VOC case in one DB transaction."""
    result = ReconcileResult()
    ticket_ids, request_ids = _read_sheet_keys()

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT voc_case_id, request_id, ticket_id, sheet_appended_at, sheet_presence
              FROM voc_complaints.case
             WHERE received_at >= DATE '2026-04-01'
             ORDER BY voc_case_id
            """
        )
        cases = cur.fetchall()

        for voc_case_id, request_id, ticket_id, sheet_appended_at, old_presence in cases:
            presence = _presence_for(
                request_id=request_id,
                ticket_id=ticket_id,
                sheet_appended_at=sheet_appended_at,
                request_ids=request_ids,
                ticket_ids=ticket_ids,
            )
            result.scanned += 1
            result.presence_counts[presence] += 1
            if old_presence == presence or dry_run:
                continue

            cur.execute(
                """
                UPDATE voc_complaints.case
                   SET sheet_presence = %s,
                       sheet_reconciled_at = NOW(),
                       last_action_at = NOW()
                 WHERE voc_case_id = %s
                   AND sheet_presence IS DISTINCT FROM %s
                """,
                (presence, voc_case_id, presence),
            )
            emit_action_idempotent(
                cur,
                voc_case_id=voc_case_id,
                action_type="sheet_reconciled",
                actor="voc_sheet_reconcile",
                actor_role="reflector",
                external_event_id=f"{voc_case_id}:{presence}",
                external_source="sheet_reconcile",
                to_value={"sheet_presence": presence},
            )
            result.updated += 1
            _metric_updated(presence)

    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    log.info(
        "voc_sheet_reconcile_done",
        extra={
            "dry_run": dry_run,
            "scanned": result.scanned,
            "updated": result.updated,
            "presence_counts": result.presence_counts,
        },
    )
    return result


def _get_pg_conn():
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _try_advisory_lock(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
        row = cur.fetchone()
    return bool(row and row[0])


def _release_advisory_lock(conn) -> None:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
    except Exception:  # pragma: no cover
        pass


@app.callback()
def _root() -> None:
    """VOC sheet reconciliation worker."""


@app.command("reconcile")
def reconcile_command(
    dry_run: bool = typer.Option(False, "--dry-run", help="Read and count; write nothing."),
) -> None:
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("voc-sheet-reconcile")
    if not is_sa_path_configured():
        log.error("sheet_sa_config_missing")
        raise typer.Exit(code=ExitCode.CONFIG)

    conn = None
    try:
        conn = _get_pg_conn()
        if not _try_advisory_lock(conn):
            log.info("advisory_lock_not_acquired", extra={"lock_key": ADVISORY_LOCK_KEY})
            raise typer.Exit(code=ExitCode.OK)
        try:
            reconcile(conn, dry_run=dry_run, log=log)
        finally:
            _release_advisory_lock(conn)
    except typer.Exit:
        raise
    except RuntimeError as exc:
        log.error("sheet_config_error", extra={"reason": str(exc)[:200]})
        raise typer.Exit(code=ExitCode.CONFIG) from exc
    except Exception as exc:
        log.error("reconcile_failed", extra={"reason": str(exc)[:200]})
        raise typer.Exit(code=ExitCode.UPSTREAM) from exc
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":  # pragma: no cover
    app()


__all__ = ["ReconcileResult", "reconcile"]
