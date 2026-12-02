"""
Prometheus metrics for specialist-360-api.

Counters/histograms defined here are imported by routes to avoid
circular imports.  All metric names are prefixed with `specialist_360_`.
"""

from prometheus_client import Counter, Gauge, Histogram

# Total requests by route + HTTP status code
REQUESTS_TOTAL = Counter(
    "specialist_360_requests_total",
    "Total HTTP requests handled by specialist-360-api",
    labelnames=["route", "status"],
)

# Request latency histogram (seconds) per route
REQUEST_SECONDS = Histogram(
    "specialist_360_request_seconds",
    "HTTP request latency in seconds for specialist-360-api",
    labelnames=["route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)

# PII reveal events by field type (phone, aadhaar, address)
PII_REVEALS_TOTAL = Counter(
    "specialist_360_pii_reveals_total",
    "Total PII reveal events by field type",
    labelnames=["field"],
)

# DB pool size gauge
DB_POOL_SIZE = Gauge(
    "specialist_360_db_pool_size",
    "Current asyncpg connection pool size for specialist-360-api",
)
