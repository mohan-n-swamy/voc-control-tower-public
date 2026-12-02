"""
Structured JSON logger — per LLD §Conventions.

Fields emitted on every record:
  ts, service, level, request_id, route, status, latency_ms, msg, fields[...]

Usage:
    from src.shared.logging_setup import get_logger
    logger = get_logger("freshdesk-webhook")
    logger.info("event accepted", extra={"route": "/v1/webhooks/freshdesk", "status": 200})
"""

import json
import logging
import sys
from datetime import datetime, timezone


class _JSONFormatter(logging.Formatter):
    """Formats log records as single-line JSON to stdout per LLD §Conventions."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": datetime.now(tz=timezone.utc).isoformat(),
            "service": getattr(record, "service", record.name),
            "level": record.levelname,
            "request_id": getattr(record, "request_id", "-"),
            "route": getattr(record, "route", "-"),
            "status": getattr(record, "status", None),
            "latency_ms": getattr(record, "latency_ms", None),
            "msg": record.getMessage(),
        }
        # Collect arbitrary extra fields
        _standard = {
            "name",
            "msg",
            "args",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "exc_text",
            "stack_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeCreated",
            "thread",
            "threadName",
            "processName",
            "process",
            "service",
            "request_id",
            "route",
            "status",
            "latency_ms",
            "taskName",
        }
        extras = {k: v for k, v in record.__dict__.items() if k not in _standard}
        if extras:
            payload["fields"] = extras
        return json.dumps(payload, default=str)


_PROBE_ENDPOINTS = frozenset({"healthz", "readyz", "livez", "health", "metrics"})


class _ProbeAccessFilter(logging.Filter):
    """Drop uvicorn access lines for kubelet probes and metric scrapes."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        # uvicorn.access args: (client_addr, method, full_path, http_version, status_code)
        if isinstance(args, tuple) and len(args) >= 3:
            path = str(args[2]).split("?", 1)[0].rstrip("/")
            return path.rsplit("/", 1)[-1] not in _PROBE_ENDPOINTS
        return True


def quiet_probe_access_logs() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _ProbeAccessFilter) for f in access.filters):
        access.addFilter(_ProbeAccessFilter())


quiet_probe_access_logs()


def get_logger(service_name: str) -> logging.Logger:
    """Return a structured JSON logger bound to *service_name*."""
    logger = logging.getLogger(service_name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_JSONFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
