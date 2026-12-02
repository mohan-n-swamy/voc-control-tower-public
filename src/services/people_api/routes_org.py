"""people_api org routes — /org composite, /reports, /manager (spec 210-phone-book C5).

Three signed-in read endpoints over the Darwinbox people spine:

  GET /v1/people/{person_id}/org      — manager|null + peers[] (self INCLUDED —
                                        the UI flags self by person_id match
                                        against the `self` node) + self + reports[]
  GET /v1/people/{person_id}/reports  — direct reports of the person
  GET /v1/people/{person_id}/manager  — resolved manager (expand-one-level-up)

Hard rules (specs/210-phone-book/lld.md §2):
- Nodes are ACTIVE-only (people.employee.status = 'active').
- Manager resolution walks UP the chain with a recursive CTE (mig 188:111-126
  shape; mig 190 same-namespace join m.darwinbox_employee_id =
  c.manager_darwinbox_id): depth cap 10, ARRAY[person_id] path cycle guard.
  Nearest ACTIVE ancestor wins (depth 1 = the direct manager).
- Exited / unresolvable manager chain → people.hierarchy_v.effective_manager_email
  fallback (first non-exited of manager → l2 → HOD, mig 190), resolved to an
  active employee row; a fallback that lands back on the person themself is
  discarded (cycle-to-self guard).
- report_count per node via GROUP BY manager_darwinbox_id over active rows.
- Designation strips the trailing "(DES_...)" code — TrainingAcademy _MOVEMENT_SQL idiom.
- handle = split_part(company_email,'@',1) || '@'; null company_email → null handle.

Response JSON shapes are the lld §2 OrgResponse / OrgNode contracts
(OrgNode = person_id, full_name, handle, designation, report_count),
emitted as plain dicts — the org JSON is owned end-to-end by this module.

Metrics are the deps.py singletons (people_api_requests_total{route},
people_api_request_seconds{route}) — defined in deps, never here, so the
Prometheus registry sees each family exactly once across routes_* modules.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException

from src.services.people_api.deps import (
    get_ctx,
    people_api_request_seconds,
    people_api_requests_total,
    pg_conn,
)
from src.shared.auth_gate import AccessContext

router = APIRouter(prefix="/v1/people", tags=["people_org"])

DEPTH_CAP = 10  # lld §2 hard rule — max upward hops in the manager-chain CTE

# --------------------------------------------------------------------------- #
# SQL — people.employee node projection (active-only, report_count via GROUP BY)
# --------------------------------------------------------------------------- #

# Column order is the _emp_row contract used by tests/people_api/test_org.py:
# (person_id, darwinbox_employee_id, full_name, company_email, designation,
#  manager_darwinbox_id, report_count)
_NODE_SELECT = """
    SELECT e.person_id,
           e.darwinbox_employee_id,
           TRIM(e.first_name || ' ' || e.last_name) AS full_name,
           e.company_email,
           regexp_replace(COALESCE(e.designation, ''), '\\s*\\([A-Z]+_\\d+\\)$', '') AS designation,
           e.manager_darwinbox_id,
           COALESCE(rc.n, 0) AS report_count
    FROM people.employee e
    LEFT JOIN (
        SELECT manager_darwinbox_id, COUNT(*) AS n
        FROM people.employee
        WHERE status = 'active' AND manager_darwinbox_id IS NOT NULL
        GROUP BY manager_darwinbox_id
    ) rc ON rc.manager_darwinbox_id = e.darwinbox_employee_id
    WHERE e.status = 'active'
"""

_SELF_SQL = _NODE_SELECT + "      AND e.person_id = %(person_id)s\n"

_UNDER_MANAGER_SQL = (
    _NODE_SELECT + "      AND e.manager_darwinbox_id = %(manager_darwinbox_id)s\n    ORDER BY full_name, e.person_id\n"
)

_BY_EMAIL_SQL = (
    _NODE_SELECT + "      AND lower(e.company_email) = lower(%(email)s)\n    ORDER BY e.person_id\n    LIMIT 1\n"
)

# Manager-chain walk — mig 188:111-126 dropped-CTE shape, re-anchored on the
# mig 190 same-namespace join (darwinbox → darwinbox). Depth cap + ARRAY path
# cycle guard make termination unconditional even on cyclic manager data.
_MANAGER_CHAIN_SQL = f"""
    WITH RECURSIVE chain AS (
        SELECT e.person_id, 0 AS depth,
               ARRAY[e.person_id] AS path,
               e.manager_darwinbox_id
        FROM people.employee e
        WHERE e.person_id = %(person_id)s
        UNION ALL
        SELECT m.person_id, c.depth + 1,
               c.path || m.person_id,
               m.manager_darwinbox_id
        FROM chain c
        JOIN people.employee m
          ON m.darwinbox_employee_id = c.manager_darwinbox_id
         AND m.darwinbox_employee_id IS NOT NULL
        WHERE c.depth < {DEPTH_CAP}
          AND NOT m.person_id = ANY(c.path)
    )
    SELECT c.person_id
    FROM chain c
    JOIN people.employee a ON a.person_id = c.person_id
    WHERE c.depth > 0 AND a.status = 'active'
    ORDER BY c.depth
    LIMIT 1
"""

_EFFECTIVE_MANAGER_SQL = """
    SELECT h.effective_manager_email
    FROM people.hierarchy_v h
    WHERE h.person_id = %(person_id)s
"""

# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _node(row: tuple) -> dict[str, Any]:
    """Map a _NODE_SELECT row to the lld §2 OrgNode JSON shape."""
    person_id, _dbx_id, full_name, company_email, designation, _mgr_dbx, report_count = row
    handle: Optional[str] = None
    if company_email:
        handle = company_email.split("@", 1)[0] + "@"
    return {
        "person_id": person_id,
        "full_name": full_name,
        "handle": handle,
        "designation": designation or None,
        "report_count": int(report_count or 0),
    }


def _fetch_self_row(cur: Any, person_id: int) -> Optional[tuple]:
    cur.execute(_SELF_SQL, {"person_id": person_id})
    return cur.fetchone()


def _resolve_manager(cur: Any, person_id: int) -> Optional[dict[str, Any]]:
    """Nearest ACTIVE ancestor via the cycle-guarded CTE; hierarchy_v fallback.

    Returns an OrgNode dict or None (orphan root / unresolvable chain).
    """
    cur.execute(_MANAGER_CHAIN_SQL, {"person_id": person_id})
    chain_row = cur.fetchone()
    if chain_row is not None and chain_row[0] != person_id:
        node_row = _fetch_self_row(cur, chain_row[0])
        if node_row is not None:
            return _node(node_row)
    # Fallback: exited/unresolvable chain → hierarchy_v.effective_manager_email
    cur.execute(_EFFECTIVE_MANAGER_SQL, {"person_id": person_id})
    h_row = cur.fetchone()
    email = h_row[0] if h_row else None
    if not email:
        return None
    cur.execute(_BY_EMAIL_SQL, {"email": email})
    node_row = cur.fetchone()
    if node_row is None or node_row[0] == person_id:
        # cycle-to-self / dangling fallback email — no manager rather than a loop
        return None
    return _node(node_row)


# --------------------------------------------------------------------------- #
# Routes                                                                        #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get(
    "/{person_id}/org",
    summary="Org composite — manager + peers (self included) + reports",
)
def get_org(person_id: int, ctx: AccessContext = Depends(get_ctx)) -> dict:
    _ = ctx  # signed-in gate only — org data is not tiered
    people_api_requests_total.labels(route="org").inc()
    t0 = time.perf_counter()
    with pg_conn() as conn:
        cur = conn.cursor()
        self_row = _fetch_self_row(cur, person_id)
        if self_row is None:
            raise HTTPException(status_code=404, detail="person not found or not active")
        self_node = _node(self_row)
        self_dbx_id = self_row[1]
        manager_dbx_id = self_row[5]

        manager = _resolve_manager(cur, person_id)

        if manager_dbx_id is not None:
            cur.execute(_UNDER_MANAGER_SQL, {"manager_darwinbox_id": manager_dbx_id})
            peers = [_node(r) for r in cur.fetchall()]
            if all(p["person_id"] != person_id for p in peers):
                # self must always be present among peers (design lock)
                peers.append(self_node)
        else:
            # orphan root — no manager id; the person is their only "peer"
            peers = [self_node]

        if self_dbx_id is not None:
            cur.execute(_UNDER_MANAGER_SQL, {"manager_darwinbox_id": self_dbx_id})
            reports = [_node(r) for r in cur.fetchall()]
        else:
            reports = []

    people_api_request_seconds.labels(route="org").observe(time.perf_counter() - t0)
    return {"manager": manager, "peers": peers, "self": self_node, "reports": reports}


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get(
    "/{person_id}/reports",
    summary="Direct reports (active only) of a person",
)
def get_reports(person_id: int, ctx: AccessContext = Depends(get_ctx)) -> dict:
    _ = ctx
    people_api_requests_total.labels(route="reports").inc()
    t0 = time.perf_counter()
    with pg_conn() as conn:
        cur = conn.cursor()
        self_row = _fetch_self_row(cur, person_id)
        if self_row is None:
            raise HTTPException(status_code=404, detail="person not found or not active")
        self_dbx_id = self_row[1]
        if self_dbx_id is not None:
            cur.execute(_UNDER_MANAGER_SQL, {"manager_darwinbox_id": self_dbx_id})
            reports = [_node(r) for r in cur.fetchall()]
        else:
            reports = []
    people_api_request_seconds.labels(route="reports").observe(time.perf_counter() - t0)
    return {"reports": reports}


# pii-mask: not-applicable — authenticated employee directory uses its own owner/breakglass policy, not customer-tier masking.
@router.get(
    "/{person_id}/manager",
    summary="Resolved manager (expand-one-level-up), null when orphan root",
)
def get_manager(person_id: int, ctx: AccessContext = Depends(get_ctx)) -> dict:
    _ = ctx
    people_api_requests_total.labels(route="manager").inc()
    t0 = time.perf_counter()
    with pg_conn() as conn:
        cur = conn.cursor()
        self_row = _fetch_self_row(cur, person_id)
        if self_row is None:
            raise HTTPException(status_code=404, detail="person not found or not active")
        manager = _resolve_manager(cur, person_id)
    people_api_request_seconds.labels(route="manager").observe(time.perf_counter() - t0)
    return {"manager": manager}
