"""Truthful TrainingAcademy source-freshness queries.

Event ``refreshed_at`` is a write high-water mark, not a successful-sync
watermark: a partial run updates some events before recording its failures.
Only a complete full-scope module-detail run may advance the UI/export
``as of`` timestamp.
"""

from __future__ import annotations

from typing import Any

LAST_SUCCESSFUL_MODULE_SYNC_SQL = """
SELECT MAX(ended_at)
  FROM training.sync_run
 WHERE mode = 'module_detail'
   AND run_scope = 'full'
   AND ended_at IS NOT NULL
   AND exit_code = 0
   AND errors = 0
   AND users_not_found = 0
   AND users_expected > 0
   AND users_pulled = users_expected
   AND users_succeeded = users_expected
""".strip()


def last_successful_module_sync_at(cur: Any):
    """Return exact source watermark or fail closed when no full run exists."""
    cur.execute(LAST_SUCCESSFUL_MODULE_SYNC_SQL)
    synced_at = cur.fetchone()[0]
    if synced_at is None:
        raise RuntimeError("successful training sync freshness unavailable")
    return synced_at


__all__ = ["LAST_SUCCESSFUL_MODULE_SYNC_SQL", "last_successful_module_sync_at"]
