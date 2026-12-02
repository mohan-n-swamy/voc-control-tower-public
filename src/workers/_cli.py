"""
Shared CLI helpers for all cron workers.

Every worker imports:
  - ExitCode        (IntEnum — 0/1/2/3 per LLD §Conventions)
  - emit_summary    (writes {"summary": ...} as the final stdout line)
  - setup_worker_logging (thin wrapper around src.shared.logging_setup)

Design contract (LLD §Conventions):
  - 0 = ok
  - 1 = upstream-error  (retry-safe)
  - 2 = data-error      (do not retry; surface)
  - 3 = config-error    (do not retry; alert)

Last stdout line MUST be the JSON summary — orchestrator captures it into
pipeline_step.payload.

CONTRACT: call log.xxx() BEFORE emit_summary(), then raise typer.Exit(code=N).
Logging goes to stdout (structured JSON). If log comes after emit_summary,
the log line becomes the last line and the orchestrator JSON-parse fails.

Correct order in every branch:
    log.info/error("event_name", ...)   # 1. structured log
    emit_summary(summary)               # 2. summary JSON — LAST LINE
    raise typer.Exit(code=N)           # 3. exit
"""

from __future__ import annotations

import json
import sys
from enum import IntEnum

from pydantic import BaseModel


class ExitCode(IntEnum):
    OK = 0
    UPSTREAM = 1
    DATA = 2
    CONFIG = 3
    SCHEMA = 4  # header / schema validation error (voc-sheet-sync strict-header)


def emit_summary(model: BaseModel) -> None:
    """Print the canonical summary line to stdout.

    MUST be called as the very last print before raising typer.Exit.
    Orchestrator reads the last stdout line and JSON-parses it.
    """
    print(json.dumps({"summary": model.model_dump(mode="json")}), flush=True)


def setup_worker_logging(service_name: str) -> "logging.Logger":  # noqa: F821 — deferred import, string annotation  # type: ignore[name-defined]
    """Thin wrapper — deferred import so --help works without all deps installed."""
    # Defer the import so --help doesn't blow up when src.shared isn't wired yet.
    try:
        from src.shared.logging_setup import get_logger  # type: ignore[import]

        return get_logger(service_name)
    except ImportError:
        import logging

        logging.basicConfig(
            stream=sys.stdout,
            format='{"ts":"%(asctime)s","service":"%(name)s","level":"%(levelname)s","msg":"%(message)s"}',
            level=logging.INFO,
        )
        return logging.getLogger(service_name)
