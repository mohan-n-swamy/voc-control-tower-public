"""
Prometheus metric definitions for freshdesk-webhook.

Isolated in a separate module to avoid circular imports:
  main.py imports routes.py → both import this module (no cycle).

Counters are module-level singletons — prometheus_client deduplicates
by name, so importing this module twice is safe.
"""

from prometheus_client import Counter, Gauge

REQUESTS_TOTAL = Counter(
    "voc_freshdesk_webhook_requests_total",
    "Total HTTP requests to freshdesk-webhook, by outcome",
    ["result"],  # success | 400 | 401 | 409 | 500
)

EVENTS_PERSISTED_TOTAL = Counter(
    "voc_freshdesk_webhook_events_persisted_total",
    "Total webhook events successfully persisted to webhook.event",
)

ENQUEUED_TOTAL = Counter(
    "voc_freshdesk_webhook_enqueued_total",
    "Total events enqueued into nps.callback_queue, by trigger type",
    ["trigger"],  # nps | vpp
)

SIGNATURE_FAILURES_TOTAL = Counter(
    "voc_freshdesk_webhook_signature_failures_total",
    "Total requests rejected due to missing or invalid X-Freshdesk-Signature",
)

DB_POOL_SIZE = Gauge(
    "voc_freshdesk_webhook_db_pool_size",
    "Current asyncpg connection pool size (max_size configured at startup)",
)
