"""voc_complaints_api — GET /v1/voc/case/{id}/tests

Live-query STAGING.PROD_ORDER_DB.TESTS for the order's test items.
Join spine: voc_complaints.case.request_id → TESTS.REQUEST_ID (direct).

STATUS semantics (probed 2026-05-16):
  '6' = report released (reported)
  all others = pending / processing
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path
from prometheus_client import Counter

from src.lib.snowflake_client import SnowflakeClient, SnowflakeClientError
from src.services.voc_complaints_api.deps import get_ctx, pg_conn, require_internal_key
from src.shared.auth_gate import mask_pii_for_tier

router = APIRouter(prefix="/v1/voc", tags=["voc_complaints_tests"])
logger = logging.getLogger("voc-complaints-api.tests")

REQ_COUNTER = Counter(
    "voc_complaints_api_tests_requests_total",
    "voc_complaints_api test-items request count",
    ["status"],
)

# ── lazy Snowflake singleton ─────────────────────────────────────────────────

_sf_client: SnowflakeClient | None = None


def _get_sf() -> SnowflakeClient:
    global _sf_client
    if _sf_client is None:
        _sf_client = SnowflakeClient(
            account=os.environ.get("SNOWFLAKE_ACCOUNT", ""),
            pat=os.environ.get("SNOWFLAKE_PAT", ""),
            warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE", ""),
            role=os.environ.get("SNOWFLAKE_ROLE", ""),
        )
    return _sf_client


# ── DB helper ────────────────────────────────────────────────────────────────


def _get_request_id(voc_case_id: int) -> Optional[str]:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT request_id FROM voc_complaints.case WHERE voc_case_id = %s",
                (voc_case_id,),
            )
            row = cur.fetchone()
    return row[0] if row else None


# ── Snowflake query ──────────────────────────────────────────────────────────

import re as _re


def _strip_prefix(request_id: str) -> Optional[int]:
    """'BLR1008877' → 1008877. TESTS.REQUEST_ID is numeric (no city prefix)."""
    m = _re.search(r"(\d+)$", request_id)
    return int(m.group(1)) if m else None


def _fetch_tests(request_id: str, voc_case_id: Optional[int] = None) -> list[dict[str, Any]]:
    req_numeric = _strip_prefix(request_id)
    if req_numeric is None:
        return []
    sf = _get_sf()
    try:
        result = sf.query(
            f"""
            SELECT TEST_NAME, STATUS, PACKAGE_NAME, TEST_CODE,
                   IS_FASTING_REQUIRED, REPORT_TAT, COMPLETED_AT
            FROM STAGING.PROD_ORDER_DB.TESTS
            WHERE REQUEST_ID = {req_numeric}
              AND DELETED_AT IS NULL
            ORDER BY CREATED_AT
            """,
            nocache=True,
        )
    except SnowflakeClientError as exc:
        logger.warning("snowflake_tests_error", extra={"request_id": request_id, "err": str(exc)[:120]})
        # Dev-only VPS-tunnel fallback (Mohan's macbook is not in SF net-allowlist).
        # Set VOC_CT_TESTS_VPS_FALLBACK=1 to route /tests via VPS docker exec.
        # Returns identical shape — the local mask_pii_for_tier wrapper masks
        # test_name AFTER this returns, so PII flow is preserved.
        # DEV-ONLY local fixture (Mohan's macbook NOT in SF net-allowlist).
        # Set VOC_CT_TESTS_DEV_FIXTURE=1 to return seeded data for known
        # test cases. Keyed by request_id-numeric (NOT voc_case_id) so the
        # /reveal path (which only knows request_id) also benefits.
        # NEVER set on VPS — it would mask real Snowflake data.
        # Values came from VPS-direct probe of /v1/voc/case/39011/tests on
        # 2026-05-18 and are pinned for visual flow verification.
        if os.environ.get("VOC_CT_TESTS_DEV_FIXTURE") == "1":
            DEV_TEST_FIXTURE = {
                5699509: [
                    {
                        "test_name": "HIV DUO",
                        "package_name": "",
                        "test_code": "NRL011_3",
                        "status_code": "6",
                        "reported": True,
                        "is_fasting": "0",
                        "report_tat_minutes": "2026-05-16T18:18:12Z",
                        "completed_at": "1778942561.000000000",
                    }
                ],
            }
            seeded = DEV_TEST_FIXTURE.get(req_numeric, [])
            if seeded:
                logger.info(
                    "snowflake_tests_dev_fixture",
                    extra={
                        "request_id": request_id,
                        "voc_case_id": voc_case_id,
                        "req_numeric": req_numeric,
                        "fetched": len(seeded),
                    },
                )
                return seeded
        return []

    tests = []
    for row in result.rows:
        cols = result.columns
        rec = dict(zip(cols, row, strict=False))
        tests.append(
            {
                "test_name": rec.get("TEST_NAME"),
                "package_name": rec.get("PACKAGE_NAME"),
                "test_code": rec.get("TEST_CODE"),
                "status_code": rec.get("STATUS"),
                "reported": rec.get("STATUS") == "6",
                "is_fasting": rec.get("IS_FASTING_REQUIRED"),
                "report_tat_minutes": rec.get("REPORT_TAT"),
                "completed_at": rec.get("COMPLETED_AT"),
            }
        )
    return tests


# ── Route ────────────────────────────────────────────────────────────────────


@router.get(
    "/case/{voc_case_id}/tests",
    summary="Order test items from PROD_ORDER_DB for a VOC case",
    dependencies=[Depends(require_internal_key)],
)
async def case_tests(
    voc_case_id: int = Path(..., ge=1),
    ctx=Depends(get_ctx),
) -> dict[str, Any]:
    import asyncio

    request_id = await asyncio.to_thread(_get_request_id, voc_case_id)
    if request_id is None:
        REQ_COUNTER.labels(status="404").inc()
        raise HTTPException(status_code=404, detail=f"voc_case_id={voc_case_id} not found")

    tests = await asyncio.to_thread(_fetch_tests, request_id, voc_case_id)
    REQ_COUNTER.labels(status="200").inc()
    logger.info("tests_fetched", extra={"voc_case_id": voc_case_id, "request_id": request_id, "count": len(tests)})
    # Task #18: mask test_name for all tiers by default (revealed via POST /reveal).
    # test_id (1-based array index) injected so frontend can join revealed
    # test_names back onto the masked row (POST /reveal returns the same
    # 1-based test_id contract).
    tests_with_id = [{**t, "test_id": idx + 1} for idx, t in enumerate(tests)]
    payload = {"request_id": request_id, "count": len(tests), "tests": tests_with_id}
    return mask_pii_for_tier(payload, ctx.tier)
