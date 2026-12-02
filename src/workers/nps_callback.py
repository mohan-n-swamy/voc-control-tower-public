"""
nps-callback worker — LLD §2.

The MISSING piece: feeds nps.callback_queue from live Snowflake.

Pulls low-NPS (≤ nps_max) and VPP-flagged rows from
GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES via SnowflakeClient.feeds_nps_low()
and INSERTs into nps.callback_queue with status='pending'.

Idempotent via UNIQUE(feedback_uuid). Re-running over the same window =
0 net new rows. Per-day advisory lock prevents concurrent runs.

Invocation (LLD §2.2):
    python -m src.workers.nps_callback [--since ISO] [--days 7]
        [--nps-max 3] [--include-vpp/--no-vpp] [--dry-run] [--limit N]

Exit codes (LLD §Conventions):
    0 = ok | 1 = upstream-error (retry-safe) | 2 = data-error | 3 = config-error

Last stdout line: {"summary": {NpsCallbackSummary as JSON}}.

V-gates (per LLD §2.6):
    V-1 (cold start)   — --dry-run reads Snowflake, returns rows_seen, writes 0
    V-2 (idempotency)  — re-run within 5 min: 0 net INSERTs via ON CONFLICT
    V-3 (advisory lock)— concurrent run: second returns config-error w/ "lock held"
    V-4 (audit log)    — every INSERT writes queue_state_log with from_status=NULL

G-guards:
    G-1 — daily plist (ops/launchd/in.NorthstarOps.voc-ct.nps-callback.plist)
    G-2 — sync.state(source='nps_callback') watermark, monitored by stuck-row job
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import typer

from src.lib.phone_e164 import normalize_to_e164 as _normalize_to_e164
from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import NpsCallbackSummary

app = typer.Typer(
    name="nps-callback",
    help="Feed nps.callback_queue from Snowflake low-NPS rows. See LLD §2.",
    add_completion=False,
)


def _resolve_since(since_arg: Optional[str], days: int) -> datetime:
    """Compute the since-datetime: explicit --since wins, else NOW() - days."""
    if since_arg:
        try:
            dt = datetime.fromisoformat(since_arg)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError as exc:
            raise typer.BadParameter(f"--since must be ISO 8601: {exc}")
    return datetime.now(tz=timezone.utc) - timedelta(days=days)


def _build_feedback_uuid(request_id: str) -> str:
    """Deterministic dedup key. Re-runs MUST collide on this so ON CONFLICT fires."""
    return f"sf-nps-{request_id}"


@app.command()
def main(
    since: Optional[str] = typer.Option(
        None,
        "--since",
        help="ISO 8601 datetime lower bound (UTC assumed if naive). Default: now - days.",
    ),
    days: int = typer.Option(
        7,
        "--days",
        min=1,
        max=90,
        help="Lookback window in days. Ignored if --since is set.",
    ),
    nps_max: int = typer.Option(
        3,
        "--nps-max",
        min=0,
        max=10,
        help="Maximum NPS score to include (≤ this). Default: 3.",
    ),
    include_vpp: bool = typer.Option(
        True,
        "--include-vpp/--no-vpp",
        help="Also include VPP-flagged rows (VPP_SCALE_VALUE ≤ 3).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Fetch Snowflake rows but write nothing to Postgres.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        min=1,
        help="Cap rows processed (debug / smoke).",
    ),
) -> None:
    """Snowflake → nps.callback_queue feeder. See LLD §2."""
    log = setup_worker_logging("nps-callback")
    since_dt = _resolve_since(since, days)

    log.info(
        "nps_callback_start",
        extra={
            "since": since_dt.isoformat(),
            "days": days,
            "nps_max": nps_max,
            "include_vpp": include_vpp,
            "dry_run": dry_run,
            "limit": limit,
        },
    )

    # ── 1. Snowflake fetch ─────────────────────────────────────────────────
    try:
        from src.lib.snowflake_client import SnowflakeClient

        account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
        pat = os.environ.get("SNOWFLAKE_PAT", "")
        warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "")
        role = os.environ.get("SNOWFLAKE_ROLE", "SYSADMIN")
        if not (account and pat and warehouse):
            raise ValueError("Snowflake creds missing — set SNOWFLAKE_ACCOUNT, " "SNOWFLAKE_PAT, SNOWFLAKE_WAREHOUSE.")
        client = SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)
        rows = client.feeds_nps_low(
            since=since_dt,
            days=days,
            nps_max=nps_max,
            include_vpp=include_vpp,
        )
    except Exception as exc:  # broad: Snowflake errors vary (auth / network / 5xx)
        log.error("snowflake_fetch_failed", extra={"reason": str(exc)})
        summary = NpsCallbackSummary(
            rows_seen=0,
            since_iso=since_dt.isoformat(),
            errors=[f"snowflake: {type(exc).__name__}: {exc}"],
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.UPSTREAM)

    if limit is not None:
        rows = rows[:limit]

    rows_seen = len(rows)

    # ── 2. Dry-run: stop before any DB write ──────────────────────────────
    if dry_run:
        summary = NpsCallbackSummary(
            rows_seen=rows_seen,
            rows_upserted=0,
            since_iso=since_dt.isoformat(),
            mode="dry-run",
        )
        log.info("nps_callback_dry_run_ok", extra={"rows_seen": rows_seen})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # ── 3. Config: Postgres DSN ───────────────────────────────────────────
    pg_dsn = os.environ.get("DATABASE_URL")
    if not pg_dsn:
        log.error("config_missing", extra={"var": "DATABASE_URL"})
        summary = NpsCallbackSummary(
            rows_seen=rows_seen,
            since_iso=since_dt.isoformat(),
            errors=["DATABASE_URL env var not set"],
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        import psycopg  # noqa: F401 — availability-probe import
    except ImportError:
        log.error("config_error", extra={"reason": "psycopg not installed"})
        summary = NpsCallbackSummary(
            rows_seen=rows_seen,
            since_iso=since_dt.isoformat(),
            errors=["psycopg not available"],
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    # ── 4. DB connect + per-day advisory lock + UPSERT loop ───────────────
    rows_upserted = 0
    rows_skipped_dup = 0
    rows_phone_backfilled = 0
    rows_failed = 0
    errors: list[str] = []
    # Watermark — max ORDER_DATE we successfully processed
    max_record_dt = since_dt

    try:
        # Substrate move 2026-05-16 — route through src.lib.sync_db. We pass
        # pg_dsn as dsn_override since this worker explicitly requires
        # DATABASE_URL to be set (validated above) and short-circuits on absence.
        from src.lib.sync_db import get_sync_conn

        conn = get_sync_conn("voc_orchestrator", dsn_override=pg_dsn)
    except Exception as exc:
        log.error("db_connect_failed", extra={"reason": str(exc)})
        summary = NpsCallbackSummary(
            rows_seen=rows_seen,
            since_iso=since_dt.isoformat(),
            errors=[f"db connect: {type(exc).__name__}: {exc}"],
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        with conn:
            with conn.cursor() as cur:
                # V-3: per-day advisory lock; second concurrent run gets False
                yyyymmdd = int(datetime.now(tz=timezone.utc).strftime("%Y%m%d"))
                cur.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtext('nps_callback'), %s)",
                    (yyyymmdd,),
                )
                got_lock_row = cur.fetchone()
                got_lock = bool(got_lock_row and got_lock_row[0])
                if not got_lock:
                    log.warning(
                        "advisory_lock_busy",
                        extra={"yyyymmdd": yyyymmdd},
                    )
                    summary = NpsCallbackSummary(
                        rows_seen=rows_seen,
                        since_iso=since_dt.isoformat(),
                        errors=[f"advisory lock for nps_callback day {yyyymmdd} held by another run"],
                    )
                    emit_summary(summary)
                    raise typer.Exit(code=ExitCode.UPSTREAM)

                for row in rows:
                    try:
                        feedback_uuid = _build_feedback_uuid(row.request_id)
                        # Stage-1 widen (2026-05-12): is_vpp derived from vpp_text
                        # (the text enum from SPECIALIST_NEEDLE_PRICK_EXPERIENCE).
                        # Legacy int-based vpp field is always None post-widen.
                        is_vpp = row.vpp_text is not None
                        grooming_fail = row.grooming_fail

                        # A3-E.164: normalize before INSERT/UPDATE binding.
                        raw_phone = row.customer_phone
                        normalized_phone = _normalize_to_e164(raw_phone)
                        if raw_phone and not normalized_phone:
                            log.info(
                                "phone_normalize_dropped",
                                extra={
                                    "request_id": row.request_id,
                                    "raw_len": len(raw_phone),
                                },
                            )

                        cur.execute(
                            """
                            INSERT INTO nps.callback_queue
                                (feedback_uuid, request_id, specialist_id, customer_phone,
                                 nps, is_vpp, vpp_text, grooming_fail, prick_count,
                                 status, scheduled_at, feedback_created_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', NOW(), %s)
                            ON CONFLICT (feedback_uuid) DO UPDATE
                              SET customer_phone = EXCLUDED.customer_phone,
                                  specialist_id      = COALESCE(nps.callback_queue.specialist_id, EXCLUDED.specialist_id),
                                  updated_at     = NOW()
                              WHERE
                                -- self-heal: scorecard often backfills PATIENT_NUMBER hours
                                -- after feedback creation. Only update when current row has
                                -- NULL phone AND new row has a real phone. Status/scheduled_at
                                -- untouched so in-flight callbacks are not disturbed.
                                nps.callback_queue.customer_phone IS NULL
                                AND EXCLUDED.customer_phone IS NOT NULL
                            RETURNING queue_id, (xmax = 0) AS WAS_INSERT
                            """,
                            (
                                feedback_uuid,
                                row.request_id,
                                row.specialist_id if row.specialist_id else None,
                                normalized_phone,
                                row.nps,
                                is_vpp,
                                row.vpp_text,
                                grooming_fail,
                                row.prick_count,
                                row.feedback_created_at,
                            ),
                        )
                        inserted = cur.fetchone()
                        if inserted is not None:
                            queue_id, was_insert = inserted[0], inserted[1]
                            if was_insert:
                                # V-4: initial state audit (from_status=NULL → 'pending').
                                # Only emit on real INSERT — not on phone-backfill UPDATE,
                                # which would falsely log a duplicate state transition.
                                cur.execute(
                                    """
                                    INSERT INTO nps.queue_state_log
                                        (queue_id, from_status, to_status, at,
                                         by_actor, reason)
                                    VALUES (%s, NULL, 'pending', NOW(),
                                            'nps_callback_worker', %s)
                                    """,
                                    (
                                        queue_id,
                                        f"snowflake feeds_nps_low; nps={row.nps} "
                                        f"vpp_text={row.vpp_text} grooming_fail={row.grooming_fail} "
                                        f"prick_count={row.prick_count}",
                                    ),
                                )
                                rows_upserted += 1
                                # Watermark advance — Snowflake order_date is a date
                                try:
                                    rec_dt = datetime(
                                        row.order_date.year,
                                        row.order_date.month,
                                        row.order_date.day,
                                        tzinfo=timezone.utc,
                                    )
                                    if rec_dt > max_record_dt:
                                        max_record_dt = rec_dt
                                except (AttributeError, ValueError):
                                    pass
                            else:
                                # Self-heal UPDATE — phone backfilled on an existing row.
                                # A2-audit: DPDPA compliance — log the reveal of customer_phone
                                # via the single-writer SECURITY DEFINER helper.  This is a
                                # worker (no human accessor), so accessor = 'nps_callback_worker'
                                # and accessor_role = 'worker'.  p_reason documents the backfill
                                # context so auditors understand the automated reveal source.
                                cur.execute(
                                    """
                                    SELECT audit.log_reveal(
                                        p_field         => 'customer_phone',
                                        p_accessor      => 'nps_callback_worker',
                                        p_accessor_role => 'worker',
                                        p_reason        => %s
                                    )
                                    """,
                                    (
                                        f"self-heal phone backfill; queue_id={queue_id}; "
                                        f"request_id={row.request_id}",
                                    ),
                                )
                                rows_phone_backfilled += 1
                                log.info(
                                    "phone_backfilled",
                                    extra={
                                        "queue_id": queue_id,
                                        "request_id": row.request_id,
                                    },
                                )
                        else:
                            rows_skipped_dup += 1
                    except Exception as row_exc:
                        rows_failed += 1
                        errors.append(f"row {row.request_id}: " f"{type(row_exc).__name__}: {row_exc}")
                        log.warning(
                            "row_failed",
                            extra={
                                "request_id": row.request_id,
                                "reason": str(row_exc),
                            },
                        )

                # ── 5. Watermark update ───────────────────────────────────
                # A2-watermark: include rows_phone_backfilled so self-heal-only
                # runs (new rows=0, skipped=0, but phones healed) still advance
                # the watermark.  Without this, G-guard stuck-row alert fires
                # on runs that did real work — a false alarm.
                if rows_upserted > 0 or rows_skipped_dup > 0 or rows_phone_backfilled > 0:
                    cur.execute(
                        """
                        INSERT INTO sync.state
                            (source, last_synced_at, last_record_at,
                             status, records_synced)
                        VALUES ('nps_callback', NOW(), %s, 'ok', %s)
                        ON CONFLICT (source) DO UPDATE
                            SET last_synced_at = EXCLUDED.last_synced_at,
                                last_record_at = EXCLUDED.last_record_at,
                                status         = 'ok',
                                error          = NULL,
                                records_synced = EXCLUDED.records_synced,
                                updated_at     = NOW()
                        """,
                        (max_record_dt, rows_upserted),
                    )
    finally:
        conn.close()

    summary = NpsCallbackSummary(
        rows_seen=rows_seen,
        rows_upserted=rows_upserted,
        rows_skipped_dup=rows_skipped_dup,
        rows_phone_backfilled=rows_phone_backfilled,
        rows_failed=rows_failed,
        since_iso=since_dt.isoformat(),
        mode="run",
        errors=errors,
    )

    # Worst-case fail: rows fetched but ALL inserts failed → data-error
    if rows_seen > 0 and rows_failed == rows_seen:
        log.error("nps_callback_all_failed", extra={"rows_failed": rows_failed})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.DATA)

    log.info(
        "nps_callback_ok",
        extra={
            "rows_seen": rows_seen,
            "rows_upserted": rows_upserted,
            "rows_skipped_dup": rows_skipped_dup,
            "rows_phone_backfilled": rows_phone_backfilled,
            "rows_failed": rows_failed,
        },
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
