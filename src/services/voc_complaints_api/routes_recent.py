"""voc_complaints_api — GET /v1/cases/recent

RBAC v1.1 Search-landing endpoint. Feeds the S8 Search landing card
grid with the richest recent closed / legacy cases so a first-time
viewer immediately sees "what kind of cases live in here" without
typing a query.

Sort: richness score DESC (points per filled-in column — case_summary,
request_id, customer_id, specialist_id, investigation_notes,
customer_promised, voc_category, ticket_id), tie-break by closed_at
DESC.

Filter: pipeline_status='closed' OR source='legacy_sheet'. In-flight
cases (new / triaged / investigating) are excluded from the public-browse
landing — only resolved stories make the grid.

Category filter:
  - `category=null` (default "All") → excludes 'Not A Complaint' from
    the result set. Users who land on Search expect to see complaints,
    not the no-issue noise. Explicit filter for 'Not A Complaint' still
    works.
  - `category=R&R` or `category=RNR` → matches both 'RNR' and lower-case
    'rnr' rows for the 1610+2 case-counts on this taxonomy bucket.
  - `category=Not Complaint` or `category=Not A Complaint` → matches
    only 'Not A Complaint'.
  - Exact match otherwise.

Enrichment:
  - LEFT JOIN nps.response_live on request_id to attach the NPS score so cards
    show "NPS 4" / "NPS 1" pills. nps.response can have multiple rows per
    request_id (different surveys); we take the most recent.

Auth: get_ctx (tier-aware PII masking). org_viewer sees customer
fields masked; voc_agent / stakeholder see raw.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, Query
from psycopg.rows import dict_row

from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import AccessContext, mask_pii_for_tier

log = logging.getLogger("voc-complaints-api.recent")

router = APIRouter(
    tags=["recent"],
    dependencies=[Depends(require_internal_key)],
)


# Hard upper bound on `limit` so a stray client can't ask for the full
# table. The card grid only renders 12-20 at a time anyway.
_MAX_LIMIT = 100

# Category-alias map. Frontend sends short labels; backend normalises to
# the actual voc_category values in the table. The value list is the SQL
# `c.voc_category = ANY(%s::text[])` membership filter when the alias
# resolves; None means no filter applied.
_CATEGORY_ALIASES: dict[str, list[str]] = {
    # Aliases
    "r&r": ["RNR", "rnr"],
    "rnr": ["RNR", "rnr"],
    "not complaint": ["Not A Complaint"],
    "not a complaint": ["Not A Complaint"],
    # Exact pass-through (single-value lists)
    "sample collection": ["Sample Collection"],
    "report": ["Report"],
    "logistics": ["Logistics"],
    "customer service": ["Customer Support", "Customer Service"],
    "lab excellence": ["Lab Excellence"],
    "technical": ["Technical"],
    "medical": ["Medical"],
    "booking": ["Booking"],
    "negative rating": ["Negative Rating"],
}

# Categories the "All" filter (category=null) deliberately hides — these
# are not complaints, they're survey noise. Explicit filters bypass this.
_ALL_FILTER_EXCLUDE: list[str] = ["Not A Complaint"]


def _resolve_category(category: Optional[str]) -> Optional[list[str]]:
    """Map an inbound category label to the list of voc_category values
    to match in SQL. Returns None when no filter should apply.
    """
    if not category:
        return None
    key = category.strip().lower()
    if key in _CATEGORY_ALIASES:
        return _CATEGORY_ALIASES[key]
    # Unknown alias — pass through as exact match so callers can still
    # filter on values not yet in the alias map.
    return [category]


@router.get(
    "/v1/cases/recent",
    summary=(
        "Search-landing card grid. Returns recent closed + legacy cases "
        "scored by data richness, optionally filtered by voc_category, "
        "with NPS score attached when available."
    ),
)
def get_recent_cases(
    ctx: Annotated[AccessContext, Depends(get_ctx)],
    limit: int = Query(20, ge=1, le=_MAX_LIMIT),
    category: Optional[str] = Query(
        None,
        description=(
            "Optional voc_category filter. Accepts short aliases: "
            "'R&R' (= RNR + rnr), 'Not Complaint' (= 'Not A Complaint'), "
            "or the full category name. When omitted, 'Not A Complaint' "
            "rows are hidden by default."
        ),
    ),
) -> dict[str, Any]:
    """Return ranked card list. See module docstring for shape."""
    category_values = _resolve_category(category)
    sql = """
        WITH ranked AS (
            SELECT
                c.voc_case_id,
                c.voc_category,
                c.voc_subcategory,
                c.summary,
                c.pipeline_status,
                c.received_at,
                c.closed_at,
                c.source,
                c.request_id,
                c.customer_id,
                c.specialist_id,
                c.ticket_id,
                c.investigation_notes,
                c.customer_promised,
                -- Most-recent NPS score for this request_id (if any).
                -- nps.response can have N rows per request_id across
                -- repeat surveys; we want the latest. nps column is
                -- nullable in the underlying table.
                (
                    SELECT r.nps
                      FROM nps.response_live r
                     WHERE r.request_id = c.request_id
                       AND r.nps IS NOT NULL
                     ORDER BY r.scheduled_at DESC NULLS LAST
                     LIMIT 1
                ) AS nps,
                (
                    (c.summary             IS NOT NULL AND c.summary             <> '')::int +
                    (c.request_id          IS NOT NULL)::int +
                    (c.customer_id         IS NOT NULL)::int +
                    (c.specialist_id           IS NOT NULL)::int +
                    (c.investigation_notes IS NOT NULL AND c.investigation_notes <> '')::int +
                    (c.customer_promised   IS NOT NULL AND c.customer_promised   <> '')::int +
                    (c.voc_category        IS NOT NULL)::int +
                    (c.ticket_id           IS NOT NULL)::int
                ) AS richness_score
            FROM voc_complaints.case c
            WHERE
                (c.pipeline_status = 'closed' OR c.source = 'legacy_sheet')
                AND (
                    %(category_values)s::text[] IS NULL
                    OR c.voc_category = ANY(%(category_values)s::text[])
                )
                AND (
                    -- Default "All" excludes survey-noise categories.
                    -- Explicit category filter bypasses (handled above).
                    %(category_values)s::text[] IS NOT NULL
                    OR c.voc_category IS NULL
                    OR c.voc_category <> ALL(%(exclude_values)s::text[])
                )
        )
        SELECT
            voc_case_id, voc_category, voc_subcategory,
            COALESCE(summary, '') AS summary,
            pipeline_status, received_at, closed_at, source,
            request_id, customer_id, specialist_id, ticket_id,
            richness_score, nps,
            CASE
                WHEN request_id ~ '^[A-Z]{2,4}[0-9]+' THEN
                    regexp_replace(request_id, '^([A-Z]{2,4}).*', '\\1')
                ELSE NULL
            END AS hub_city
        FROM ranked
        ORDER BY richness_score DESC,
                 closed_at      DESC NULLS LAST,
                 received_at    DESC
        LIMIT %(limit)s
    """

    with pg_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                sql,
                {
                    "category_values": category_values,
                    "exclude_values": _ALL_FILTER_EXCLUDE,
                    "limit": limit,
                },
            )
            rows = cur.fetchall()

    cards: list[dict[str, Any]] = []
    for r in rows:
        cards.append(
            {
                "voc_case_id": r["voc_case_id"],
                "voc_category": r["voc_category"],
                "voc_subcategory": r["voc_subcategory"],
                "summary": r["summary"],
                "pipeline_status": r["pipeline_status"],
                "received_at": r["received_at"].isoformat() if r["received_at"] else None,
                "closed_at": r["closed_at"].isoformat() if r["closed_at"] else None,
                "source": r["source"],
                "request_id": r["request_id"],
                "ticket_id": r["ticket_id"],
                "hub_city": r["hub_city"],
                "richness_score": r["richness_score"],
                "nps": r["nps"],  # 0-5 integer or None
            }
        )

    payload = {
        "count": len(cards),
        "limit": limit,
        "category": category,
        "category_values": category_values,  # surface the resolved filter for debug
        "cards": cards,
    }
    return mask_pii_for_tier(payload, ctx.tier)


__all__ = ["router"]
