"""coc_catalog_api routes — /v1/* endpoints.

All endpoints behind X-Internal-Key auth. Read-only by default; admin
write endpoints deferred to Phase 2 (per stress-test final.md residual).
"""

from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from src.services.coc_catalog_api.deps import pg_conn, require_internal_key

router = APIRouter(prefix="/v1", tags=["coc_catalog"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

VALID_CONTEXTS = {"at_home_specialist", "occ_specialist"}
VALID_DOMAINS = {
    "grooming",
    "collection_sop",
    "behavioural",
    "inventory_missing",
    "store_handling",
}
VALID_TIERS = {"Integrity", "Attitude", "Fatal", "Non-Fatal"}


def _normalize_label(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _row_to_dict(cur, row) -> dict[str, Any]:
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row, strict=False))


def _require_context(ctx: str) -> None:
    if ctx not in VALID_CONTEXTS:
        raise HTTPException(
            status_code=400,
            detail=f"context must be one of {sorted(VALID_CONTEXTS)}",
        )


def _resolve_version(cur, context: str, version: str) -> str:
    """Resolve 'current' to the latest published version for the context."""
    if version != "current":
        return version
    cur.execute(
        """
        SELECT version FROM coc_catalog.version_ledger
         WHERE context=%s AND draft_state='published' AND effective_to IS NULL
         ORDER BY effective_from DESC LIMIT 1
        """,
        (context,),
    )
    r = cur.fetchone()
    if not r:
        raise HTTPException(status_code=404, detail=f"no published version for {context}")
    return r[0]


# ---------------------------------------------------------------------------
# /v1/violations  — list rules for context+version
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get("/violations", summary="List violation rules", dependencies=[Depends(require_internal_key)])
async def list_violations(
    context: str = Query(..., description="at_home_specialist or occ_specialist"),
    version: str = Query("current", description="exact version or 'current'"),
    domain: Optional[str] = Query(None, description="filter by domain"),
) -> dict[str, Any]:
    _require_context(context)
    if domain is not None and domain not in VALID_DOMAINS:
        raise HTTPException(status_code=400, detail=f"domain invalid; expected one of {sorted(VALID_DOMAINS)}")
    with pg_conn() as conn:
        with conn.cursor() as cur:
            ver = _resolve_version(cur, context, version)
            sql = """
                SELECT rule_id, context, version, domain, sn, label,
                       type_of_issue, penalty_rs, penalty_points,
                       default_action, iap_tag, observation_period_days,
                       evidence_required, escalation_path, notes
                  FROM coc_catalog.violation_rule
                 WHERE context=%s AND version=%s AND version_effective_to IS NULL
            """
            params: list[Any] = [context, ver]
            if domain:
                sql += " AND domain=%s"
                params.append(domain)
            sql += " ORDER BY domain, sn"
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"context": context, "version": ver, "count": len(rows), "rules": rows}


# ---------------------------------------------------------------------------
# /v1/violation/{rule_id}
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get("/violation/{rule_id}", summary="Get a single rule by id", dependencies=[Depends(require_internal_key)])
async def get_violation(rule_id: str) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT rule_id, context, version, domain, sn, label, label_normalized,
                       type_of_issue, penalty_rs, penalty_points, default_action,
                       iap_tag, observation_period_days, evidence_required,
                       escalation_path, superseded_by, notes, source_url, source_type,
                       version_effective_from, version_effective_to, created_at
                  FROM coc_catalog.violation_rule
                 WHERE rule_id=%s
                """,
                (rule_id,),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail=f"rule_id {rule_id} not found")
            return _row_to_dict(cur, r)


# ---------------------------------------------------------------------------
# /v1/violations/by-label?context=&label=&fuzzy=true
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get(
    "/violations/by-label", summary="Match a free-text label to rules", dependencies=[Depends(require_internal_key)]
)
async def violations_by_label(
    context: str = Query(...),
    label: str = Query(..., min_length=2),
    version: str = Query("current"),
    fuzzy: bool = Query(True, description="enable trigram fuzzy match (threshold 0.45)"),
    limit: int = Query(5, ge=1, le=20),
) -> dict[str, Any]:
    _require_context(context)
    lbl_norm = _normalize_label(label)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            ver = _resolve_version(cur, context, version)
            # 1. Exact normalized match first
            cur.execute(
                """
                SELECT rule_id, domain, label, type_of_issue, penalty_rs, penalty_points,
                       1.0 AS score, 'exact' AS match_type
                  FROM coc_catalog.violation_rule
                 WHERE context=%s AND version=%s AND version_effective_to IS NULL
                   AND label_normalized=%s
                 LIMIT %s
                """,
                (context, ver, lbl_norm, limit),
            )
            matches = [_row_to_dict(cur, r) for r in cur.fetchall()]
            if matches or not fuzzy:
                return {"context": context, "version": ver, "query": label, "matches": matches}
            # 2. Fuzzy via pg_trgm similarity
            cur.execute(
                """
                SELECT rule_id, domain, label, type_of_issue, penalty_rs, penalty_points,
                       similarity(label_normalized, %s) AS score,
                       'fuzzy' AS match_type
                  FROM coc_catalog.violation_rule
                 WHERE context=%s AND version=%s AND version_effective_to IS NULL
                   AND similarity(label_normalized, %s) > 0.45
                 ORDER BY score DESC
                 LIMIT %s
                """,
                (lbl_norm, context, ver, lbl_norm, limit),
            )
            matches = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"context": context, "version": ver, "query": label, "matches": matches}


# ---------------------------------------------------------------------------
# /v1/penalty-rate
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get("/penalty-rate", summary="Get default rates for a tier", dependencies=[Depends(require_internal_key)])
async def penalty_rate(
    context: str = Query(...),
    type_of_issue: str = Query(...),
    version: str = Query("current"),
) -> dict[str, Any]:
    _require_context(context)
    if type_of_issue not in VALID_TIERS:
        raise HTTPException(status_code=400, detail=f"type_of_issue must be one of {sorted(VALID_TIERS)}")
    with pg_conn() as conn:
        with conn.cursor() as cur:
            ver = _resolve_version(cur, context, version)
            cur.execute(
                """
                SELECT context, version, tier, default_penalty_rs, default_penalty_points, default_action
                  FROM coc_catalog.tier
                 WHERE context=%s AND version=%s AND tier=%s
                """,
                (context, ver, type_of_issue),
            )
            r = cur.fetchone()
            if not r:
                raise HTTPException(status_code=404, detail="tier rate not found")
            return _row_to_dict(cur, r)


# ---------------------------------------------------------------------------
# /v1/threshold/{context}
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get(
    "/threshold/{context}", summary="Cumulative thresholds for a context", dependencies=[Depends(require_internal_key)]
)
async def thresholds(context: str, version: str = Query("current")) -> dict[str, Any]:
    _require_context(context)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            ver = _resolve_version(cur, context, version)
            cur.execute(
                """
                SELECT threshold_type, value
                  FROM coc_catalog.threshold
                 WHERE context=%s AND version=%s
                """,
                (context, ver),
            )
            thresholds_map = {row[0]: row[1] for row in cur.fetchall()}
    return {"context": context, "version": ver, "thresholds": thresholds_map}


# ---------------------------------------------------------------------------
# /v1/versions/{context}
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get("/versions/{context}", summary="Version ledger for a context", dependencies=[Depends(require_internal_key)])
async def versions(context: str) -> dict[str, Any]:
    _require_context(context)
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT context, version, effective_from, effective_to, draft_state,
                       approved_by, approved_at, published_by, published_at,
                       rule_count, source_url, notes
                  FROM coc_catalog.version_ledger
                 WHERE context=%s
                 ORDER BY effective_from DESC
                """,
                (context,),
            )
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"context": context, "count": len(rows), "versions": rows}


# ---------------------------------------------------------------------------
# /v1/contradictions
# ---------------------------------------------------------------------------


# pii-mask: not-applicable — CoC rules catalog reference data, no customer or individual data
@router.get("/contradictions", summary="Cross-context contradictions", dependencies=[Depends(require_internal_key)])
async def contradictions(
    unresolved: bool = Query(True, description="filter to pending/null resolution only"),
    label: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            sql = """
                SELECT contradiction_id, label_normalized,
                       rule_id_a, rule_id_b, diff_field, diff_a, diff_b,
                       detected_at, resolution, resolution_at, resolution_by, resolution_notes
                  FROM coc_catalog.contradiction_log
                 WHERE 1=1
            """
            params: list[Any] = []
            if unresolved:
                sql += " AND (resolution IS NULL OR resolution='pending')"
            if label:
                sql += " AND label_normalized ILIKE %s"
                params.append(f"%{_normalize_label(label)}%")
            sql += " ORDER BY detected_at DESC LIMIT %s"
            params.append(limit)
            cur.execute(sql, params)
            rows = [_row_to_dict(cur, r) for r in cur.fetchall()]
    return {"count": len(rows), "contradictions": rows}
