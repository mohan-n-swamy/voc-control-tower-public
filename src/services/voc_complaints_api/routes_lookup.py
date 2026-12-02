"""voc_complaints_api Phase 1b — stakeholder + taxonomy lookup endpoints.

3 read endpoints:

  GET /v1/voc/stakeholders         — CAPA-owner dropdown (most-specific-first top-5)
  GET /v1/voc/taxonomy             — 3-level VOC taxonomy hierarchy (1h cache)
  GET /v1/voc/taxonomy/flat        — flat (category, stage?, subcategory, fatal) rows

Stakeholder query is the exact SQL from spec §2.3a lines 252-266.
Taxonomy reads `rules/voc_taxonomy.yaml` and caches in-memory with TTL.

Spec: docs/plans/m16-voc-complaints-stage1.md §7 lines 489-491 + §2.3a.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query
from prometheus_client import Counter, Histogram

from src.services.voc_complaints_api.deps import pg_conn, require_internal_key
from src.services.voc_complaints_api.schemas_lookup import (
    ALLOWED_STAKEHOLDER_ROLES,
    ALLOWED_TAXONOMY_FLAT_LEVELS,
    StakeholderResponse,
    TaxonomyFlatResponse,
    TaxonomyResponse,
)

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_lookup"])
logger = logging.getLogger("voc-complaints-api")

# --------------------------------------------------------------------------- #
# Constants                                                                     #
# --------------------------------------------------------------------------- #

STAKEHOLDER_TOP_N = 5
TAXONOMY_CACHE_TTL_SECONDS = 3600  # 1 hour per spec line 490

# Resolve voc_taxonomy.yaml relative to repo root (project_root/rules/...).
# Allow override via env for tests / VPS layout.
_DEFAULT_TAXONOMY_PATH = Path(__file__).resolve().parents[3] / "rules" / "voc_taxonomy.yaml"

# --------------------------------------------------------------------------- #
# Metrics                                                                       #
# --------------------------------------------------------------------------- #

REQ_COUNTER = Counter(
    "voc_complaints_api_lookup_requests_total",
    "voc_complaints_api lookup request count by endpoint + status",
    ["endpoint", "status"],
)

REQ_LATENCY = Histogram(
    "voc_complaints_api_lookup_request_latency_seconds",
    "voc_complaints_api lookup latency seconds by endpoint",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)


# --------------------------------------------------------------------------- #
# Taxonomy cache — module-level dict (dict assignment atomic in CPython)        #
# --------------------------------------------------------------------------- #

# Single shared in-memory cache. Keys: 'tree' (hierarchical), 'flat_<level>'.
# Each value: {"value": <payload>, "expires_at": <epoch_seconds>}.
_TAXONOMY_CACHE: dict[str, dict[str, Any]] = {}


def _taxonomy_path() -> Path:
    override = os.environ.get("VOC_TAXONOMY_YAML_PATH", "").strip()
    return Path(override) if override else _DEFAULT_TAXONOMY_PATH


def _load_taxonomy_yaml() -> dict[str, Any]:
    """Read voc_taxonomy.yaml from disk. Raises 503 if missing/broken."""
    path = _taxonomy_path()
    if not path.exists():
        raise HTTPException(
            status_code=503,
            detail=f"voc_taxonomy.yaml not found at {path}",
        )
    try:
        with path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    except yaml.YAMLError as e:
        raise HTTPException(
            status_code=503,
            detail=f"voc_taxonomy.yaml parse error: {str(e)[:200]}",
        )
    if not isinstance(raw, dict) or "categories" not in raw:
        raise HTTPException(
            status_code=503,
            detail="voc_taxonomy.yaml missing top-level 'categories' key",
        )
    return raw


def _normalise_failure_point(fp: Any) -> dict[str, Any]:
    if not isinstance(fp, dict):
        return {"name": str(fp), "fatal": False}
    return {
        "name": str(fp.get("name", "")),
        "fatal": bool(fp.get("fatal", False)),
    }


def _normalise_stage(stage: Any) -> dict[str, Any]:
    if not isinstance(stage, dict):
        return {"name": str(stage), "failure_points": []}
    return {
        "name": str(stage.get("name", "")),
        "failure_points": [_normalise_failure_point(fp) for fp in (stage.get("failure_points") or [])],
    }


def _normalise_category(cat: Any) -> dict[str, Any]:
    if not isinstance(cat, dict):
        return {"name": str(cat), "stages": []}
    return {
        "name": str(cat.get("name", "")),
        "stages": [_normalise_stage(s) for s in (cat.get("stages") or [])],
    }


def _build_tree() -> dict[str, Any]:
    raw = _load_taxonomy_yaml()
    cats = [_normalise_category(c) for c in (raw.get("categories") or [])]
    now = time.time()
    return {
        "categories": cats,
        "source_path": str(_taxonomy_path()),
        "cached_at": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
        "expires_at": datetime.fromtimestamp(now + TAXONOMY_CACHE_TTL_SECONDS, tz=timezone.utc).isoformat(),
    }


def _get_tree_cached() -> dict[str, Any]:
    now = time.time()
    entry = _TAXONOMY_CACHE.get("tree")
    if entry and entry["expires_at"] > now:
        return entry["value"]
    tree = _build_tree()
    _TAXONOMY_CACHE["tree"] = {
        "value": tree,
        "expires_at": now + TAXONOMY_CACHE_TTL_SECONDS,
    }
    return tree


def _build_flat(level: str) -> list[dict[str, Any]]:
    """Flatten the cached hierarchical tree to a list of rows.

    Levels:
      - 'category'     — one row per category
      - 'stage'        — one row per (category, stage)
      - 'subcategory'  — one row per (category, stage, failure_point), fatal carried up
    """
    tree = _get_tree_cached()
    rows: list[dict[str, Any]] = []
    for cat in tree["categories"]:
        cat_name = cat["name"]
        if level == "category":
            # fatal at category-level = any failure_point is fatal under it
            any_fatal = any(fp["fatal"] for stage in cat["stages"] for fp in stage["failure_points"])
            rows.append(
                {
                    "category": cat_name,
                    "stage": None,
                    "subcategory": None,
                    "fatal": any_fatal,
                }
            )
            continue
        for stage in cat["stages"]:
            stage_name = stage["name"]
            if level == "stage":
                any_fatal = any(fp["fatal"] for fp in stage["failure_points"])
                rows.append(
                    {
                        "category": cat_name,
                        "stage": stage_name,
                        "subcategory": None,
                        "fatal": any_fatal,
                    }
                )
                continue
            # level == "subcategory"
            for fp in stage["failure_points"]:
                rows.append(
                    {
                        "category": cat_name,
                        "stage": stage_name,
                        "subcategory": fp["name"],
                        "fatal": fp["fatal"],
                    }
                )
    return rows


def _get_flat_cached(level: str) -> list[dict[str, Any]]:
    now = time.time()
    cache_key = f"flat_{level}"
    entry = _TAXONOMY_CACHE.get(cache_key)
    if entry and entry["expires_at"] > now:
        return entry["value"]
    rows = _build_flat(level)
    _TAXONOMY_CACHE[cache_key] = {
        "value": rows,
        "expires_at": now + TAXONOMY_CACHE_TTL_SECONDS,
    }
    return rows


def _clear_taxonomy_cache() -> None:
    """Test helper — flush the cache so reloads see fresh yaml."""
    _TAXONOMY_CACHE.clear()


# --------------------------------------------------------------------------- #
# GET /v1/voc/stakeholders                                                     #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — internal ORG stakeholder directory - employee data, not customer PII
@router.get(
    "/stakeholders",
    summary="CAPA-owner dropdown — top-5 candidates ordered most-specific-first",
    response_model=StakeholderResponse,
    dependencies=[Depends(require_internal_key)],
)
def stakeholders(
    role: str = Query(
        "capa_owner",
        description=("Stakeholder role to look up. " f"Allowed: {', '.join(ALLOWED_STAKEHOLDER_ROLES)}"),
    ),
    voc_category: Optional[str] = Query(None, max_length=128),
    voc_subcategory: Optional[str] = Query(None, max_length=256),
    city: Optional[str] = Query(None, max_length=64),
    channel: Optional[str] = Query(None, max_length=32),
) -> dict[str, Any]:
    if role not in ALLOWED_STAKEHOLDER_ROLES:
        REQ_COUNTER.labels(endpoint="stakeholders", status="400").inc()
        raise HTTPException(
            status_code=400,
            detail=(f"Unknown role='{role}'. " f"Allowed: {', '.join(ALLOWED_STAKEHOLDER_ROLES)}"),
        )

    # SQL is the exact lookup pattern from spec §2.3a lines 252-266.
    sql = """
        SELECT owner_email, owner_name, role,
               voc_category, voc_subcategory, city, channel, priority
        FROM voc_complaints.stakeholder
        WHERE active AND role = %s
          AND (voc_category    = %s OR voc_category    IS NULL)
          AND (voc_subcategory = %s OR voc_subcategory IS NULL)
          AND (city            = %s OR city            IS NULL)
          AND (channel         = %s OR channel         IS NULL)
        ORDER BY
            (voc_category    IS NULL)::int ASC,
            (voc_subcategory IS NULL)::int ASC,
            (city            IS NULL)::int ASC,
            (channel         IS NULL)::int ASC,
            priority ASC
        LIMIT %s
    """
    params = (role, voc_category, voc_subcategory, city, channel, STAKEHOLDER_TOP_N)
    with REQ_LATENCY.labels(endpoint="stakeholders").time():
        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = [
                    {
                        "owner_email": r[0],
                        "owner_name": r[1],
                        "role": r[2],
                        "voc_category": r[3],
                        "voc_subcategory": r[4],
                        "city": r[5],
                        "channel": r[6],
                        "priority": int(r[7]) if r[7] is not None else 100,
                    }
                    for r in cur.fetchall()
                ]
    REQ_COUNTER.labels(endpoint="stakeholders", status="200").inc()
    return {"role": role, "count": len(rows), "candidates": rows}


# --------------------------------------------------------------------------- #
# GET /v1/voc/taxonomy                                                         #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — VOC taxonomy reference data, no customer data
@router.get(
    "/taxonomy",
    summary="VOC 3-level taxonomy {categories: [{stages: [{failure_points: [{fatal}]}]}]}",
    response_model=TaxonomyResponse,
    dependencies=[Depends(require_internal_key)],
)
def taxonomy() -> dict[str, Any]:
    with REQ_LATENCY.labels(endpoint="taxonomy").time():
        tree = _get_tree_cached()
    REQ_COUNTER.labels(endpoint="taxonomy", status="200").inc()
    return tree


# --------------------------------------------------------------------------- #
# GET /v1/voc/taxonomy/flat                                                    #
# --------------------------------------------------------------------------- #


# pii-mask: not-applicable — VOC taxonomy reference data, no customer data
@router.get(
    "/taxonomy/flat",
    summary="Flat taxonomy rows for autocomplete [{category, stage?, subcategory, fatal}, ...]",
    response_model=TaxonomyFlatResponse,
    dependencies=[Depends(require_internal_key)],
)
def taxonomy_flat(
    level: str = Query(
        "subcategory",
        description=f"Flatten level. Allowed: {', '.join(ALLOWED_TAXONOMY_FLAT_LEVELS)}",
    ),
) -> dict[str, Any]:
    if level not in ALLOWED_TAXONOMY_FLAT_LEVELS:
        REQ_COUNTER.labels(endpoint="taxonomy_flat", status="400").inc()
        raise HTTPException(
            status_code=400,
            detail=(f"Unknown level='{level}'. " f"Allowed: {', '.join(ALLOWED_TAXONOMY_FLAT_LEVELS)}"),
        )
    with REQ_LATENCY.labels(endpoint="taxonomy_flat").time():
        rows = _get_flat_cached(level)
    REQ_COUNTER.labels(endpoint="taxonomy_flat", status="200").inc()
    return {"level": level, "count": len(rows), "rows": rows}
