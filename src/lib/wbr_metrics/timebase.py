"""IST calendar anchor — single source.

The registry buckets everything in IST (``e_date`` is the IST date of
``created_at``). Anchoring "today" on the server's clock (UTC in prod, DB
session Etc/UTC) puts every rolling window and deadline a day behind for the
5.5 hours after midnight IST. Every route that needs a calendar "today" uses
these; ``date.today()`` / UTC ``.date()`` anchors are the banned shape
(2026-09-01 audit).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

#: SQL replacement for CURRENT_DATE wherever the comparison is against the
#: IST-bucketed ``e_date``. CURRENT_DATE resolves in the DB session timezone
#: (Etc/UTC in prod).
IST_CURRENT_DATE_SQL = "(now() AT TIME ZONE 'Asia/Kolkata')::date"


def ist_today() -> date:
    return datetime.now(IST).date()
