"""
email-dispatch route handlers — per LLD §3.2.

Routes:
  POST /v1/dispatch               — send (or dry-run) an email per rules_engine
  POST /v1/preview                — render subject + body, no log write
  GET  /v1/log/{log_id}           — fetch a single email.log entry
  GET  /v1/log                    — cursor-paginated log list
  POST /v1/rules/reload           — hot-reload email_routing.yaml
  GET  /v1/dl/audit               — distinct recipients seen in email.log

Phase 0: endpoints return 501 with full Pydantic request/response shapes,
a structured log line per request, and a TODO comment per route.
Real dispatch via gws-gmail-send lands in Phase 1.

Stage-1 kill-switch (G-3.1): enforce_stage_allowlist() from guard.py is called
before any send path.  Hardcoded — never in YAML.
"""

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from src.services.email_dispatch.deps import get_db, require_internal_key
from src.services.email_dispatch.guard import (
    STAGE_1_ALLOWLIST,
    StageRecipientBlocked,
    enforce_stage_allowlist,
)
from src.services.email_dispatch.schemas import (
    DLAuditResponse,
    EmailDispatchRequest,
    EmailDispatchResponse,
    EmailLogEntry,
    EmailLogListResponse,
    RulesReloadResponse,
)
from src.shared.logging_setup import get_logger
from src.shared.middleware import request_id_var

router = APIRouter(
    prefix="/v1",
    tags=["email-dispatch"],
    dependencies=[Depends(require_internal_key)],
)
logger = get_logger("email-dispatch")


def _log_and_501(route: str, lld_ref: str, t0: float) -> None:
    """Emit structured log line then raise 501."""
    logger.info(
        "not implemented (Phase 0)",
        extra={
            "request_id": request_id_var.get(),
            "route": route,
            "status": 501,
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        },
    )
    raise HTTPException(
        status_code=501,
        detail={"detail": "Not implemented in Phase 0", "lld_ref": lld_ref},
    )


# --------------------------------------------------------------------------- #
# POST /v1/dispatch                                                              #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — Phase-0 stub - raises 501, no payload; MUST mask when implemented (email log carries customer addresses)
@router.post(
    "/dispatch",
    response_model=EmailDispatchResponse,
    summary="Dispatch (or dry-run) an email per rules_engine",
)
async def dispatch_email(
    body: EmailDispatchRequest,
    db: Annotated[Any, Depends(get_db)],
) -> Any:
    """
    Dispatch an email for a VoC case.

    Stage-1 kill-switch: recipients are checked against STAGE_1_ALLOWLIST
    (enforce_stage_allowlist from guard.py) before any send.  403 if blocked.
    409 if dedupe_key already present in email.log.
    gws-gmail-send invoked with work-account keyring isolation per LLD §3.4.

    Phase 0 stub.  Per LLD §3.2, §3.3, §3.4.

    TODO Phase 1:
    1. Resolve rule_id via rules_engine → get recipients + body template.
    2. Call enforce_stage_allowlist(settings.stage, effective_recipients).
    3. Insert email.log row (sent=false, dry_run=body.dry_run).
    4. If not dry_run: invoke gws gmail send with HOME=$GWS_WORK_HOME.
    5. Update email.log with gmail_message_id / error.
    6. Return EmailDispatchResponse.
    """
    t0 = time.monotonic()
    rid = request_id_var.get()

    # Phase 0: demonstrate Stage-1 enforcement path without real rules_engine
    # This mirrors what Phase 1 will do after resolving recipients from rule_id.
    # For the smoke test, we validate that the guard is wired correctly.
    # TODO Phase 1: replace stub_recipients with actual recipients from rules_engine
    stub_recipients: set[str] = set()
    try:
        from src.services.email_dispatch.config import settings as cfg

        enforce_stage_allowlist(cfg.stage, stub_recipients)
    except StageRecipientBlocked as exc:
        logger.warning(
            "email dispatch blocked by stage allowlist",
            extra={
                "request_id": rid,
                "route": "POST /v1/dispatch",
                "status": 403,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                "blocked_addrs": sorted(exc.blocked),
            },
        )
        raise HTTPException(
            status_code=403,
            detail={
                "detail": "stage1_recipient_blocked",
                "blocked": sorted(exc.blocked),
                "allowlist": sorted(STAGE_1_ALLOWLIST),
            },
        )

    _log_and_501("POST /v1/dispatch", "§3.2", t0)


# --------------------------------------------------------------------------- #
# POST /v1/preview                                                               #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — Phase-0 stub - raises 501, no payload; MUST mask when implemented (email log carries customer addresses)
@router.post(
    "/preview",
    summary="Render email subject + body without writing a log row",
)
async def preview_email(
    body: EmailDispatchRequest,
    db: Annotated[Any, Depends(get_db)],
) -> Any:
    """
    Dry-run email render: returns rendered subject + body but does NOT insert
    into email.log.  dry_run is forced True server-side regardless of body value.

    Per LLD §3.2 (V-3.4: /preview does not write email.log).

    TODO Phase 1:
    1. Force dry_run=True (ignore body.dry_run).
    2. Resolve rule_id via rules_engine → get rendered subject + body.
    3. Apply capture_issue_flag banner if extraction_payload.capture_issue_flag.
    4. Return rendered text — NO DB write.
    """
    t0 = time.monotonic()
    _log_and_501("POST /v1/preview", "§3.2", t0)


# --------------------------------------------------------------------------- #
# GET /v1/log/{log_id}                                                          #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — Phase-0 stub - raises 501, no payload; MUST mask when implemented (email log carries customer addresses)
@router.get(
    "/log/{log_id}",
    response_model=EmailLogEntry,
    summary="Fetch a single email.log entry by log_id",
)
async def get_email_log(
    log_id: int,
    db: Annotated[Any, Depends(get_db)],
) -> Any:
    """
    Return the full email.log row for *log_id*.
    404 if not found.

    Per LLD §3.2.

    TODO Phase 1:
    SELECT * FROM email.log WHERE log_id = %s
    """
    t0 = time.monotonic()
    _log_and_501(f"GET /v1/log/{log_id}", "§3.2", t0)


# --------------------------------------------------------------------------- #
# GET /v1/log                                                                   #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — Phase-0 stub - raises 501, no payload; MUST mask when implemented (email log carries customer addresses)
@router.get(
    "/log",
    response_model=EmailLogListResponse,
    summary="Cursor-paginated list of email.log entries",
)
async def list_email_logs(
    seed: str | None = None,
    since: str | None = None,
    sent: bool | None = None,
    cursor: str | None = None,
    limit: int = 50,
    db: Annotated[Any, Depends(get_db)] = None,
) -> Any:
    """
    Return cursor-paginated email.log entries.
    Optional filters: case_seed_id, since (ISO datetime), sent (bool).

    Per LLD §3.2 + §Conventions (cursor-based pagination).

    TODO Phase 1:
    SELECT * FROM email.log
    WHERE (seed IS NULL OR case_seed_id = seed)
      AND (since IS NULL OR inserted_at >= since)
      AND (sent IS NULL OR email.log.sent = sent)
    ORDER BY inserted_at DESC LIMIT limit
    """
    t0 = time.monotonic()
    _log_and_501("GET /v1/log", "§3.2", t0)


# --------------------------------------------------------------------------- #
# POST /v1/rules/reload                                                         #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — Phase-0 stub - raises 501, no payload; MUST mask when implemented (email log carries customer addresses)
@router.post(
    "/rules/reload",
    response_model=RulesReloadResponse,
    summary="Hot-reload email_routing.yaml via rules_engine",
)
async def reload_rules(
    db: Annotated[Any, Depends(get_db)],
) -> Any:
    """
    Hot-reload email routing rules without restarting the process.
    Returns count of loaded rules and any parse errors.

    Per LLD §3.2.

    TODO Phase 1:
    1. Call rules_engine.reload(settings.email_routing_yaml).
    2. Return {rules_loaded: N, errors: [...]}.
    """
    t0 = time.monotonic()
    _log_and_501("POST /v1/rules/reload", "§3.2", t0)


# --------------------------------------------------------------------------- #
# GET /v1/dl/audit                                                              #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — Phase-0 stub - raises 501, no payload; MUST mask when implemented (email log carries customer addresses)
@router.get(
    "/dl/audit",
    response_model=DLAuditResponse,
    summary="Audit distinct recipients seen in email.log",
)
async def dl_audit(
    db: Annotated[Any, Depends(get_db)],
) -> Any:
    """
    Return distinct recipient addresses seen in email.log (TO + CC),
    with last_sent timestamp and total count.

    Used for G-3.3 allowlist-drift audit.  Per LLD §3.2, §3.6.

    TODO Phase 1:
    SELECT unnest(to_addrs || cc_addrs) AS addr,
           max(sent_at) AS last_sent,
           count(*) AS count
    FROM email.log
    WHERE sent = true AND dry_run = false
    GROUP BY addr
    """
    t0 = time.monotonic()
    _log_and_501("GET /v1/dl/audit", "§3.2", t0)
