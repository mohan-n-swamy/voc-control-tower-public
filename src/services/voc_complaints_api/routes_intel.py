"""voc_complaints_api M23 — incident_intelligence read endpoints.

Three endpoints — all SELECT-only, tier-agnostic for reads (any caller
passing get_ctx is allowed; mutations live in worker only):

  GET /v1/intel/similar-cases/{voc_case_id}?limit=10
       K-NN over case_embedding using the pgvector cosine operator
       (`<=>`). Returns the N most-similar cases excluding the anchor.

  GET /v1/intel/cluster/{cluster_id}
       Cluster meta + up to 20 highest-similarity members.

  GET /v1/intel/clusters/by-specialist/{specialist_id}
       Top-3 clusters tied to an specialist_id by member-overlap.

Spec: docs/plans/module-rebuild-canon-2026-05-13.md row 23 (line 115).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.services.voc_complaints_api.schemas_intel import (
    ClusterDetail,
    ClusterMember,
    ClustersBySpecialistResponse,
    ClusterSummary,
    SimilarCase,
    SimilarCasesResponse,
)
from src.shared.auth_gate import AccessContext, log_access, mask_pii_for_tier

# Service id stamped into rbac.access_log.service.
_SERVICE = "voc-complaints-api"

router = APIRouter(prefix="/v1/intel", tags=["incident_intelligence"])
logger = logging.getLogger("voc-complaints-api.intel")


# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

SIMILAR_DEFAULT_LIMIT = 10
SIMILAR_MAX_LIMIT = 50
CLUSTER_MEMBER_LIMIT = 20
SUMMARY_TRUNCATE_CHARS = 240
SPECIALIST_TOP_CLUSTERS = 3


# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_intel_requests_total",
    "voc-complaints-api M23 intel endpoint request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_intel_request_latency_seconds",
    "M23 intel endpoint request latency seconds",
    ["endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


def _truncate(s: Optional[str], n: int = SUMMARY_TRUNCATE_CHARS) -> Optional[str]:
    if s is None:
        return None
    return s if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------- #
# /v1/intel/similar-cases/{voc_case_id}                                         #
# --------------------------------------------------------------------------- #


@router.get(
    "/similar-cases/{voc_case_id}",
    response_model=SimilarCasesResponse,
    summary="K-NN over case_embedding (pgvector cosine).",
    dependencies=[Depends(require_internal_key)],
)
def get_similar_cases(
    voc_case_id: int = Path(..., ge=1, description="Anchor case id."),
    limit: int = Query(SIMILAR_DEFAULT_LIMIT, ge=1, le=SIMILAR_MAX_LIMIT),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Return up to `limit` most-similar cases by cosine distance.

    Uses pgvector's `<=>` operator (cosine distance). Excludes the anchor
    case from results. If the anchor has no embedding row, returns an
    empty list with has_embedding=False (NOT a 404; callers should still
    be able to render the panel).
    """
    with REQ_LATENCY.labels(endpoint="similar-cases").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Check the anchor has an embedding. Without this guard,
                # the K-NN query returns zero rows silently.
                cur.execute(
                    """
                    SELECT model
                      FROM incident_intelligence.case_embedding
                     WHERE voc_case_id = %s
                    """,
                    (voc_case_id,),
                )
                row = cur.fetchone()
                if row is None:
                    REQ_COUNTER.labels(endpoint="similar-cases", status="no_embedding").inc()
                    log_access(
                        cur,
                        ctx=ctx,
                        service=_SERVICE,
                        endpoint=f"/v1/intel/similar-cases/{voc_case_id}",
                        method="GET",
                        status_code=200,
                        pii_revealed=(ctx.tier != "org_viewer"),
                        notes=f"voc_complaints.intel.similar:{voc_case_id}:no_embedding",
                    )
                    conn.commit()
                    payload = SimilarCasesResponse(
                        voc_case_id=voc_case_id,
                        model=None,
                        items=[],
                        has_embedding=False,
                    ).model_dump(mode="json")
                    return mask_pii_for_tier(payload, ctx.tier)
                anchor_model = row[0]

                # K-NN — pull `limit + 1` so we can drop the self-row safely.
                cur.execute(
                    """
                    WITH anchor AS (
                        SELECT embedding
                          FROM incident_intelligence.case_embedding
                         WHERE voc_case_id = %s
                    )
                    SELECT e.voc_case_id,
                           1.0 - (e.embedding <=> a.embedding) AS similarity,
                           c.voc_category, c.summary, c.received_at
                      FROM incident_intelligence.case_embedding e
                      CROSS JOIN anchor a
                      JOIN voc_complaints.case c ON c.voc_case_id = e.voc_case_id
                     WHERE e.voc_case_id <> %s
                  ORDER BY e.embedding <=> a.embedding ASC
                     LIMIT %s
                    """,
                    (voc_case_id, voc_case_id, int(limit)),
                )
                rows = cur.fetchall()
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=f"/v1/intel/similar-cases/{voc_case_id}",
                    method="GET",
                    status_code=200,
                    pii_revealed=(ctx.tier != "org_viewer"),
                    notes=f"voc_complaints.intel.similar:{voc_case_id}",
                )
            conn.commit()

        items: list[SimilarCase] = []
        for r in rows:
            voc_id, similarity, voc_category, summary, received_at = r
            items.append(
                SimilarCase(
                    voc_case_id=int(voc_id),
                    similarity=float(similarity) if similarity is not None else 0.0,
                    voc_category=voc_category,
                    summary=_truncate(summary),
                    received_at=received_at,
                )
            )

        REQ_COUNTER.labels(endpoint="similar-cases", status="ok").inc()
        payload = SimilarCasesResponse(
            voc_case_id=voc_case_id,
            model=anchor_model,
            items=items,
            has_embedding=True,
        ).model_dump(mode="json")
        return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# /v1/intel/cluster/{cluster_id}                                                #
# --------------------------------------------------------------------------- #


@router.get(
    "/cluster/{cluster_id}",
    response_model=ClusterDetail,
    summary="Cluster meta + up to 20 highest-similarity members.",
    dependencies=[Depends(require_internal_key)],
)
def get_cluster_detail(
    cluster_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="cluster-detail").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT cluster_id, label, voc_category, member_count,
                           first_seen_at, last_seen_at, computed_at
                      FROM incident_intelligence.recurrence_cluster
                     WHERE cluster_id = %s
                    """,
                    (cluster_id,),
                )
                row = cur.fetchone()
                if row is None:
                    REQ_COUNTER.labels(endpoint="cluster-detail", status="not_found").inc()
                    raise HTTPException(status_code=404, detail=f"cluster {cluster_id} not found")
                c_id, label, voc_category, member_count, first_seen, last_seen, computed_at = row

                cur.execute(
                    """
                    SELECT m.voc_case_id, m.similarity,
                           c.voc_category, c.summary, c.received_at
                      FROM incident_intelligence.cluster_membership m
                      JOIN voc_complaints.case c ON c.voc_case_id = m.voc_case_id
                     WHERE m.cluster_id = %s
                  ORDER BY m.similarity DESC NULLS LAST,
                           c.received_at DESC
                     LIMIT %s
                    """,
                    (cluster_id, CLUSTER_MEMBER_LIMIT),
                )
                member_rows = cur.fetchall()
                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=f"/v1/intel/cluster/{cluster_id}",
                    method="GET",
                    status_code=200,
                    pii_revealed=(ctx.tier != "org_viewer"),
                    notes=f"voc_complaints.intel.cluster:{cluster_id}",
                )
            conn.commit()

        members: list[ClusterMember] = []
        for mr in member_rows:
            voc_id, similarity, mcat, msummary, mreceived = mr
            members.append(
                ClusterMember(
                    voc_case_id=int(voc_id),
                    similarity=float(similarity) if similarity is not None else None,
                    voc_category=mcat,
                    summary=_truncate(msummary),
                    received_at=mreceived,
                )
            )

        REQ_COUNTER.labels(endpoint="cluster-detail", status="ok").inc()
        payload = ClusterDetail(
            cluster_id=int(c_id),
            label=label,
            voc_category=voc_category,
            member_count=int(member_count or 0),
            first_seen_at=first_seen,
            last_seen_at=last_seen,
            computed_at=computed_at,
            members=members,
        ).model_dump(mode="json")
        return mask_pii_for_tier(payload, ctx.tier)


# --------------------------------------------------------------------------- #
# /v1/intel/clusters/by-specialist/{specialist_id}                                      #
# --------------------------------------------------------------------------- #


@router.get(
    "/clusters/by-specialist/{specialist_id}",
    response_model=ClustersBySpecialistResponse,
    summary="Top-3 recurring clusters tied to an specialist_id.",
    dependencies=[Depends(require_internal_key)],
)
def get_clusters_by_specialist(
    specialist_id: int = Path(..., ge=1),
    ctx: AccessContext = Depends(get_ctx),
) -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="clusters-by-specialist").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                # Per-specialist top clusters by member overlap.
                cur.execute(
                    """
                    SELECT rc.cluster_id, rc.label, rc.voc_category,
                           rc.member_count, rc.last_seen_at,
                           COUNT(*)::int AS specialist_member_count
                      FROM incident_intelligence.cluster_membership cm
                      JOIN incident_intelligence.recurrence_cluster rc
                            ON rc.cluster_id = cm.cluster_id
                      JOIN voc_complaints.case c ON c.voc_case_id = cm.voc_case_id
                     WHERE c.specialist_id = %s
                  GROUP BY rc.cluster_id, rc.label, rc.voc_category,
                           rc.member_count, rc.last_seen_at
                  ORDER BY specialist_member_count DESC,
                           rc.last_seen_at DESC NULLS LAST
                     LIMIT %s
                    """,
                    (specialist_id, SPECIALIST_TOP_CLUSTERS),
                )
                rows = cur.fetchall()

                # Cases-with-embeddings counter — surfaced for the dashboard.
                cur.execute(
                    """
                    SELECT COUNT(*)::int
                      FROM incident_intelligence.case_embedding e
                      JOIN voc_complaints.case c ON c.voc_case_id = e.voc_case_id
                     WHERE c.specialist_id = %s
                    """,
                    (specialist_id,),
                )
                cwe_row = cur.fetchone()
                cases_with_embeddings = int(cwe_row[0]) if cwe_row else 0

                log_access(
                    cur,
                    ctx=ctx,
                    service=_SERVICE,
                    endpoint=f"/v1/intel/clusters/by-specialist/{specialist_id}",
                    method="GET",
                    status_code=200,
                    pii_revealed=(ctx.tier != "org_viewer"),
                    notes=f"voc_complaints.intel.clusters_by_specialist:{specialist_id}",
                )
            conn.commit()

        top: list[ClusterSummary] = []
        for r in rows:
            cluster_id, label, voc_category, member_count, last_seen, specialist_member_count = r
            top.append(
                ClusterSummary(
                    cluster_id=int(cluster_id),
                    label=label,
                    voc_category=voc_category,
                    member_count=int(member_count or 0),
                    specialist_member_count=int(specialist_member_count or 0),
                    last_seen_at=last_seen,
                )
            )

        REQ_COUNTER.labels(endpoint="clusters-by-specialist", status="ok").inc()
        payload = ClustersBySpecialistResponse(
            specialist_id=specialist_id,
            top_clusters=top,
            cases_with_embeddings=cases_with_embeddings,
        ).model_dump(mode="json")
        return mask_pii_for_tier(payload, ctx.tier)


__all__ = ["router"]
