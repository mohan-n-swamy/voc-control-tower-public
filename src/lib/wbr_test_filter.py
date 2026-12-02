"""Test-entity exclusion for the FieldSpecialist WBR sheet — one rule, applied at the client.

Rule (Mohan, 2026-09-16): a scorecard row is TEST when its hub name contains
'test', 'sandbox_hub' or 'frontdesk', or its FieldSpecialist name contains 'test', 'dummy' or
'frontdesk'. An order (TRANSACTION_LOGS request) is TEST when any scorecard row
for that request is TEST.

Why a hub pattern is safe here although 'HYD - Test Hub' once held real FieldSpecialist:
in 2026 that hub had 204 completed orders, 202 by test-named accounts
(probed 2026-09-16). Nothing before Jan 2026 is in scope.

Second rule (Mohan, 2026-09-21 on the channel tabs; every tab 2026-09-29): nothing
counts until its order is completed, OMS order status 6 — the gate in
docs/channel-source-classification.sql (`JOIN orders o ON o.alnum_order_id =
tl.oms_alnum_order_id AND o.status = 6`). A transaction_logs row counts when its
order is status 6; a scorecard row counts when its request has such a non-interlab
row (COMPLETED_REQUESTS, the channel CTE's request population, all time).

Mechanism: wrap(client) rewrites every `FROM|JOIN GOLD.LOGISTICS.SPECIALIST_SCORECARD`
and `FROM|JOIN staging.revenue_register.transaction_logs` into a derived table
filtered by both rules before the SQL is sent, so no query in a WBR script can miss
either.
"""
from __future__ import annotations

import re

_SC = "GOLD.LOGISTICS.SPECIALIST_SCORECARD"
_TL = "staging.revenue_register.transaction_logs"

# GOLD's survey columns after 2026-10-12 are filled from staging by src/lib/gold_feedback_patch.py,
# inside the Snowflake transport, so the GOLD name below is patched for every query (PR #311).

# The rule's words, case-insensitive substrings (ILIKE '%w%'). The only copy.
TEST_HUB_WORDS = ("test", "sandbox_hub", "frontdesk")
TEST_SPECIALIST_WORDS = ("test", "dummy", "frontdesk")


def test_names(hub_col: str, specialist_col: str, hub_words: tuple[str, ...] = TEST_HUB_WORDS,
               specialist_words: tuple[str, ...] = TEST_SPECIALIST_WORDS) -> str:
    """Snowflake predicate: TRUE when the hub or FieldSpecialist name is a test name."""
    q = lambda words: ", ".join(f"'%{w}%'" for w in words)  # noqa: E731
    return (f"(COALESCE({hub_col},'') ILIKE ANY ({q(hub_words)}) "
            f"OR COALESCE({specialist_col},'') ILIKE ANY ({q(specialist_words)}))")


TEST_ROW = test_names("t_.HUB_NAME", "t_.SPECIALIST_NAME")

# Request ids of TEST orders: any scorecard row of the request is TEST.
TEST_REQUESTS = f"(SELECT t_.REQUEST_ID FROM {_SC} t_ WHERE t_.REQUEST_ID IS NOT NULL AND {TEST_ROW})"

# Completed (OMS status 6) orders, and the requests that have one — see the second rule above.
COMPLETED_ORDERS = "(SELECT o_.alnum_order_id FROM staging.prod_order_db.orders o_ WHERE o_.status = 6)"
COMPLETED_REQUESTS = (f"(SELECT c_.oms_alnum_request_id FROM {_TL} c_ WHERE c_.transaction_type != 'interlab_transfer'"
                      f" AND c_.oms_alnum_order_id IN {COMPLETED_ORDERS})")

SC_CLEAN = f"(SELECT * FROM {_SC} t_ WHERE NOT {TEST_ROW} AND t_.REQUEST_ID IN {COMPLETED_REQUESTS})"
TL_CLEAN = (f"(SELECT * FROM {_TL} WHERE oms_alnum_request_id NOT IN {TEST_REQUESTS}"
            f" AND oms_alnum_order_id IN {COMPLETED_ORDERS})")

# "Who" and "since when" lookups — an Emp ID's FieldSpecialist id, the first-ever sample behind tenure and
# new joiners — must see every order, or a tenure starts late and an ambiguous id looks unique.
# Write ALL_ORDERS right after the table name; that reference keeps the test rule only. Counts never
# carry it.
ALL_ORDERS = "/*all_orders*/"
SC_TEST_ONLY = f"(SELECT * FROM {_SC} t_ WHERE NOT {TEST_ROW})"
TL_TEST_ONLY = f"(SELECT * FROM {_TL} WHERE oms_alnum_request_id NOT IN {TEST_REQUESTS})"

# Every reference is rewritten, whatever its alias.
_REF = re.compile(r"\b(FROM|JOIN)(\s+)(" + re.escape(_SC) + "|" + re.escape(_TL) + r")\b", re.IGNORECASE)


_NEXT_WORD = re.compile(r"\s+([A-Za-z_][A-Za-z0-9_]*)")
_ALL_ORDERS = re.compile(r"\s*" + re.escape(ALL_ORDERS))
_NOT_ALIAS = {"WHERE", "GROUP", "ORDER", "LEFT", "RIGHT", "INNER", "OUTER", "FULL", "CROSS", "JOIN",
              "ON", "LIMIT", "QUALIFY", "HAVING", "UNION", "WINDOW", "NATURAL", "USING"}


def rewrite(sql: str) -> str:
    """Single pass, so the tables named inside the injected subqueries are not rewritten again.
    A reference with no alias keeps its table name as the alias, so qualified columns
    like `transaction_logs.oms_city` (docs/channel-source-classification.sql) still resolve."""
    def sub(m):
        is_sc = m.group(3).upper() == _SC.upper()
        every = _ALL_ORDERS.match(sql, m.end())  # the marker stays in the SQL as a comment
        nxt = _NEXT_WORD.match(sql, every.end() if every else m.end())
        has_alias = bool(nxt) and nxt.group(1).upper() not in _NOT_ALIAS
        alias = "" if has_alias else " " + m.group(3).split(".")[-1]
        clean = (SC_TEST_ONLY if is_sc else TL_TEST_ONLY) if every else (SC_CLEAN if is_sc else TL_CLEAN)
        return m.group(1) + m.group(2) + clean + alias
    return _REF.sub(sub, sql)


class _Filtered:
    def __init__(self, inner):
        self._inner = inner

    def query(self, sql, *args, **kwargs):
        return self._inner.query(rewrite(sql), *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def wrap(client):
    return _Filtered(client)
