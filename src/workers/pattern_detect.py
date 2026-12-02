"""
pattern-detect worker — LLD §8.

Daily scan over specialist.event for cohort-level pattern fires. Stage 1 = alert-only
(no auto-case-creation; case-api is Stage 3).

Rules loaded via src.lib.rules_engine.RulesEngine.list_pattern_rules().
Rules with `placeholder: true` in YAML are SKIPPED (detection_run.status =
'skipped_placeholder') — safe-by-default until ops validates thresholds.

Invocation (LLD §8.2):
    python -m src.workers.pattern_detect [--rules id1,id2] [--dry-run]
                                         [--rules-dir DIR]

Exit codes: 0 ok / 1 upstream / 2 data / 3 config.
Per-day session advisory lock prevents concurrent runs.
Per-rule statement_timeout = 60s (LLD §8.7).
Per-rule transaction isolation: rule N failure does NOT roll back rules 1..N-1.

V-gates (LLD §8.5):
    V-8.1 chronic_vpp_specialist — fixture rule fires alert
    V-8.2 idempotent re-run — UNIQUE (rule_id, target_type, target_id, fired_at::date)
    V-8.3 window respect — events older than window_days not counted
    V-8.4 placeholder skip — rule with placeholder=true → detection_run skipped_placeholder

G-guards (LLD §8.6):
    G-8.1 cron miss — systemd Persistent=true + sync.state watermark
    G-8.2 alert fatigue — recipient batching (Stage 2)
    G-8.3 rule drift — pre-commit YAML lint (G-10.1 in rules_engine.validate_cli)
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Optional

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import PatternRuleResult, PatternScanSummary

app = typer.Typer(
    name="pattern-detect",
    help="Daily pattern scan over specialist.event. See LLD §8.",
    add_completion=False,
)


def _parse_rule_ids(raw: Optional[str]) -> Optional[list[str]]:
    """Parse comma-separated rule IDs into a list, or None for all rules."""
    if raw is None:
        return None
    ids = [r.strip() for r in raw.split(",") if r.strip()]
    return ids if ids else None


@app.command()
def main(
    rules: Optional[str] = typer.Option(
        None,
        "--rules",
        help="Comma-separated rule IDs to run; omit for all rules in pattern_rules.yaml.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Load + validate YAML only; no DB reads or alert writes.",
    ),
    rules_dir: Optional[str] = typer.Option(
        None,
        "--rules-dir",
        help="Override YAML directory. Default: $VOC_CT_RULES_DIR or /etc/voc-ct.",
    ),
) -> None:
    """Daily pattern scan over specialist.event. See LLD §8."""
    log = setup_worker_logging("pattern-detect")
    rule_ids = _parse_rule_ids(rules)
    log.info("pattern_detect_start", extra={"rule_ids": rule_ids, "dry_run": dry_run})

    # ── 1. Load rules ────────────────────────────────────────────────────────
    try:
        from src.lib.rules_engine import RulesEngine
    except ImportError as exc:
        log.error("config_error", extra={"reason": f"rules_engine import: {exc}"})
        emit_summary(PatternScanSummary())
        raise typer.Exit(code=ExitCode.CONFIG)

    rdir = rules_dir or os.environ.get("VOC_CT_RULES_DIR", "/etc/voc-ct")
    try:
        engine = RulesEngine(rules_dir=rdir)
        all_rules = engine.list_pattern_rules()
    except Exception as exc:  # noqa: BLE001 — YAML / FS errors
        log.error("rules_load_failed", extra={"reason": str(exc), "rules_dir": rdir})
        emit_summary(PatternScanSummary())
        raise typer.Exit(code=ExitCode.CONFIG)

    if rule_ids is not None:
        all_rules = [r for r in all_rules if r.rule_id in rule_ids]
        if not all_rules:
            log.warning("no_matching_rules", extra={"requested": rule_ids})

    log.info("rules_loaded", extra={"count": len(all_rules), "rules_dir": rdir})

    # ── 2. Dry-run: YAML parse only ──────────────────────────────────────────
    if dry_run:
        summary = PatternScanSummary(
            runs=[
                PatternRuleResult(
                    rule_id=r.rule_id,
                    candidates_scanned=0,
                    alerts_fired=0,
                    new_alerts=[],
                )
                for r in all_rules
            ],
            total_alerts_fired=0,
        )
        log.info("pattern_detect_dry_run_ok", extra={"rules": len(all_rules)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # ── 3. DB config ─────────────────────────────────────────────────────────
    pg_dsn = os.environ.get("DATABASE_URL")
    if not pg_dsn:
        log.error("config_missing", extra={"var": "DATABASE_URL"})
        emit_summary(PatternScanSummary())
        raise typer.Exit(code=ExitCode.CONFIG)

    try:
        import psycopg  # noqa: F401 — availability-probe import
    except ImportError:
        log.error("config_error", extra={"reason": "psycopg not installed"})
        emit_summary(PatternScanSummary())
        raise typer.Exit(code=ExitCode.CONFIG)

    # ── 4. Connect (autocommit) + session-level advisory lock ────────────────
    # autocommit=True so per-rule transactions don't block each other AND so
    # the session-level lock survives across multiple commits within this run.
    # Substrate move 2026-05-16 — route through src.lib.sync_db. We pass pg_dsn
    # as dsn_override since this worker strictly requires DATABASE_URL.
    try:
        from src.lib.sync_db import get_sync_conn

        conn = get_sync_conn(
            "voc_pattern_detect",
            autocommit=True,
            dsn_override=pg_dsn,
        )
    except Exception as exc:  # noqa: BLE001
        log.error("db_connect_failed", extra={"reason": str(exc)})
        emit_summary(PatternScanSummary())
        raise typer.Exit(code=ExitCode.UPSTREAM)

    runs: list[PatternRuleResult] = []
    total_alerts = 0
    yyyymmdd = int(datetime.now(tz=timezone.utc).strftime("%Y%m%d"))

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_try_advisory_lock(hashtext('pattern_detect'), %s)",
                (yyyymmdd,),
            )
            got_lock_row = cur.fetchone()
            if not (got_lock_row and got_lock_row[0]):
                log.warning("advisory_lock_busy", extra={"yyyymmdd": yyyymmdd})
                emit_summary(PatternScanSummary())
                raise typer.Exit(code=ExitCode.UPSTREAM)

            try:
                for rule in all_rules:
                    result = _scan_rule(conn, rule, log)
                    runs.append(result)
                    total_alerts += result.alerts_fired
            finally:
                # Always release the session lock before closing.
                try:
                    cur.execute(
                        "SELECT pg_advisory_unlock(hashtext('pattern_detect'), %s)",
                        (yyyymmdd,),
                    )
                except Exception:  # noqa: BLE001
                    pass
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001 — only fatal-fatal at outer level
        log.error("scan_failed_fatal", extra={"reason": str(exc)})
        emit_summary(PatternScanSummary(runs=runs, total_alerts_fired=total_alerts))
        raise typer.Exit(code=ExitCode.DATA)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    summary = PatternScanSummary(runs=runs, total_alerts_fired=total_alerts)
    log.info(
        "pattern_detect_ok",
        extra={"rules_evaluated": len(runs), "total_alerts": total_alerts},
    )
    emit_summary(summary)
    raise typer.Exit(code=ExitCode.OK)


def _scan_rule(conn, rule, log) -> PatternRuleResult:
    """Scan one rule against specialist.event. Returns per-rule result.

    Connection is autocommit=True; each phase below opens its own implicit tx.
    This isolates per-rule failure: a SQL timeout/error in rule N does NOT roll
    back already-committed alerts from rules 1..N-1.

    Phases:
      1. INSERT detection_run (status='running' or 'skipped_placeholder') — own tx
      2. If placeholder → return zero result
      3. SET statement_timeout + scan + insert alerts — own tx via conn.transaction()
      4. UPDATE detection_run with final status (status='error' if step 3 failed)
    """
    # ── Phase 1: open detection_run (own tx) ───────────────────────────────
    if rule.placeholder:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pattern.detection_run
                  (rule_id, started_at, finished_at, status,
                   candidates_scanned, alerts_fired)
                VALUES (%s, NOW(), NOW(), 'skipped_placeholder', 0, 0)
                """,
                (rule.rule_id,),
            )
        log.info("rule_skipped_placeholder", extra={"rule_id": rule.rule_id})
        return PatternRuleResult(rule_id=rule.rule_id, candidates_scanned=0, alerts_fired=0, new_alerts=[])

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO pattern.detection_run
              (rule_id, started_at, status)
            VALUES (%s, NOW(), 'running')
            RETURNING run_id
            """,
            (rule.rule_id,),
        )
        run_id = cur.fetchone()[0]

    # ── Phase 2: scan + insert alerts (own tx; rollback isolates failure) ──
    candidates = 0
    new_alert_ids: list[int] = []
    err: Optional[str] = None

    try:
        with conn.transaction():
            with conn.cursor() as cur:
                # Per-rule SQL timeout (LLD §8.7). statement_timeout scoped to
                # this transaction via SET LOCAL.
                cur.execute("SET LOCAL statement_timeout = '60s'")

                # Canonical active filter: status='active' AND is_deleted=FALSE
                # (per feedback_active_specialist_definition.md — stricter than
                # LLD's 'not leaver' — also excludes paused/inactive).
                cur.execute(
                    """
                    SELECT e.specialist_id, COUNT(*) AS event_count
                      FROM specialist.event e
                      JOIN specialist.master m ON m.specialist_id = e.specialist_id
                     WHERE e.event_type = ANY(%s::text[])
                       AND e.event_date >= (CURRENT_DATE - %s::int)
                       AND m.status = 'active'
                       AND m.is_deleted = FALSE
                     GROUP BY e.specialist_id
                    HAVING COUNT(*) >= %s
                    """,
                    (rule.event_types, rule.window_days, rule.threshold),
                )
                hits = cur.fetchall()
                candidates = len(hits)

                for specialist_id, event_count in hits:
                    payload = json.dumps(
                        {
                            "event_count": int(event_count),
                            "threshold": rule.threshold,
                            "window_days": rule.window_days,
                            "event_types": rule.event_types,
                            "domain": rule.domain,
                        }
                    )
                    cur.execute(
                        """
                        INSERT INTO pattern.alert
                          (rule_id, target_type, target_id, severity, summary, payload)
                        VALUES (%s, 'specialist', %s, %s, %s, %s::jsonb)
                        ON CONFLICT (rule_id, target_type, target_id, fired_on)
                        DO NOTHING
                        RETURNING alert_id
                        """,
                        (
                            rule.rule_id,
                            int(specialist_id),
                            rule.severity,
                            f"{rule.description.strip()} (count={event_count}, threshold={rule.threshold})",
                            payload,
                        ),
                    )
                    row = cur.fetchone()
                    if row is not None:  # ON CONFLICT skipped → NULL
                        new_alert_ids.append(int(row[0]))
    except Exception as exc:  # noqa: BLE001 — timeout / SQL / FK errors
        err = f"{type(exc).__name__}: {exc}"
        log.error("rule_error", extra={"rule_id": rule.rule_id, "reason": err})
        candidates = 0
        new_alert_ids = []

    # ── Phase 3: finalize detection_run (own tx) ─────────────────────────
    with conn.cursor() as cur:
        if err is None:
            cur.execute(
                """
                UPDATE pattern.detection_run
                   SET finished_at = NOW(),
                       status = 'ok',
                       candidates_scanned = %s,
                       alerts_fired = %s
                 WHERE run_id = %s
                """,
                (candidates, len(new_alert_ids), run_id),
            )
            log.info(
                "rule_ok",
                extra={
                    "rule_id": rule.rule_id,
                    "candidates": candidates,
                    "new_alerts": len(new_alert_ids),
                },
            )
        else:
            cur.execute(
                """
                UPDATE pattern.detection_run
                   SET finished_at = NOW(),
                       status = 'error',
                       error = %s
                 WHERE run_id = %s
                """,
                (err[:500], run_id),
            )

    return PatternRuleResult(
        rule_id=rule.rule_id,
        candidates_scanned=candidates,
        alerts_fired=len(new_alert_ids),
        new_alerts=new_alert_ids,
    )


if __name__ == "__main__":
    app()
