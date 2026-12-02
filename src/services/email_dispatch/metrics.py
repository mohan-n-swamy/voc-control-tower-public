"""
Prometheus metric definitions for email-dispatch.

Isolated module to avoid circular imports between main.py and routes.py.
Phase 0: counters declared; incremented at call-sites as each route goes live.
"""

from prometheus_client import Counter, Gauge

EMAILS_SENT_TOTAL = Counter(
    "voc_email_dispatch_emails_sent_total",
    "Total emails successfully dispatched (non-dry-run), by pipeline stage",
    ["stage"],  # stage1 | stage2 | stage3
)

RECIPIENTS_RESOLVED_TOTAL = Counter(
    "voc_email_dispatch_recipients_resolved_total",
    "Total recipient addresses resolved from rules_engine",
)

DRY_RUN_BLOCKED_TOTAL = Counter(
    "voc_email_dispatch_dry_run_blocked_total",
    "Total dispatch attempts blocked by Stage-1 allowlist guard",
)

ROUTING_FAILURES_TOTAL = Counter(
    "voc_email_dispatch_routing_failures_total",
    "Total failures in rules_engine routing (rule not found, parse error, etc.)",
)

DB_POOL_SIZE = Gauge(
    "voc_email_dispatch_db_pool_size",
    "Current database connection pool size (0 in Phase 0 — pool initialised in Phase 1)",
)
