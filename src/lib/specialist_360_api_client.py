"""
src/lib/specialist_360_api_client.py

Async HTTP client wrapper for the voc-ct-specialist-360 service (:8006).

Design constraints (per brief 2026-05-12):
  - Reads VOC_CT_INTERNAL_API_KEY + SPECIALIST_360_API_BASE from env at construction.
  - All methods are async (mirrors the orchestrator's asyncio model).
  - Retry policy: 1 retry on 5xx (50ms → 200ms backoff). No retry on 404.
  - Per-call timeout: 3s.
  - Returns Pydantic models for success; raises typed exceptions on failure.
  - Test-friendly: injectable httpx.AsyncClient for unit tests.

V-gate: `python -c "from src.lib.specialist_360_api_client import SpecialistAPIClient; print(SpecialistAPIClient)"`
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

from src.shared.middleware import request_id_var

# --------------------------------------------------------------------------- #
# Config defaults                                                               #
# --------------------------------------------------------------------------- #

_DEFAULT_BASE_URL = "http://voc-ct-specialist-360:8006"
_TIMEOUT_S = 3.0  # per call
_RETRY_BACKOFF_MS = (50, 200)  # first retry wait (ms), second (ms)
_MAX_RETRIES = 1  # 1 retry on 5xx


# --------------------------------------------------------------------------- #
# Exceptions                                                                    #
# --------------------------------------------------------------------------- #


class SpecialistAPIError(Exception):
    """Base class for all specialist-360-api client errors."""

    pass


class SpecialistNotFoundError(SpecialistAPIError):
    """Raised when the upstream returns 404 (FieldSpecialist absent from data set)."""

    def __init__(self, specialist_id: int, endpoint: str, detail: str = ""):
        self.specialist_id = specialist_id
        self.endpoint = endpoint
        super().__init__(f"specialist_id={specialist_id} not found at {endpoint}: {detail}")


class SpecialistUpstreamError(SpecialistAPIError):
    """Raised after exhausted retries on 5xx or network failure from specialist-360."""

    def __init__(self, status_code: int | None, endpoint: str, detail: str = ""):
        self.status_code = status_code
        self.endpoint = endpoint
        super().__init__(f"specialist-360 upstream error (status={status_code}) at {endpoint}: {detail}")


# --------------------------------------------------------------------------- #
# Pydantic response models                                                      #
# --------------------------------------------------------------------------- #


class SpecialistProfileResult(BaseModel):
    """
    Projected subset of SpecialistProfile from /v1/specialist/{id} — fields needed
    by the case-page bootstrap (Section 10a SpecialistProfileHeader).
    """

    specialist_id: int
    emp_id: Optional[str] = None
    name_canonical: Optional[str] = None
    hub_name: Optional[str] = None
    hub_id: Optional[int] = None  # may be absent from identity; defaults None
    city_code: Optional[str] = None
    status: Optional[str] = None
    doj: Optional[str] = None  # ISO date string (identity.doj as isoformat)


class ProfileMetricsResult(BaseModel):
    """
    Flat KPI metrics for the case-page §10b 8-chip strip — pulls
    percentiles_90d + percentiles_lifetime + vpp_painful_per_1000_{90d,lifetime}
    out of the SpecialistProfile shape so the consumer doesn't have to walk the
    nested response.

    Locked Mohan 2026-05-12: case-page §10b is the FLAT-number version; the
    full peer-distribution strip lives on the standalone /specialist-360/ page.
    """

    specialist_id: int
    # Chips 1-2: avg NPS (uses nps_p50 as proxy per case-page spec)
    nps_p50_90d: Optional[float] = None
    nps_p50_lifetime: Optional[float] = None
    # Chips 3-4: VPP painful pricks per 1000 orders (safety metric)
    vpp_painful_per_1000_90d: Optional[float] = None
    vpp_painful_per_1000_lifetime: Optional[float] = None
    # Chips 5-6: on-time arrival percentage
    ontime_pct_90d: Optional[float] = None
    ontime_pct_lifetime: Optional[float] = None
    # Provenance / freshness for the consumer
    draw_count_90d: Optional[int] = None
    draw_count_lifetime: Optional[int] = None


class PeerPercentileResult(BaseModel):
    """
    Translated peer-percentile from /v1/specialist/{id}/peer-percentile.
    Preserves the shape expected by the orchestrator's PeerPercentileResponse.
    """

    specialist_id: int
    city_code: Optional[str] = None
    cohort_size: Optional[int] = None
    window_days: int = 30
    # Flat metrics / percentiles (raw from upstream)
    rolling_nps: Optional[float] = None
    late_arrivals_30d: Optional[int] = None
    penalty_events_30d: Optional[int] = None
    nps_pctile: Optional[float] = None
    late_pctile: Optional[float] = None
    pen_pctile: Optional[float] = None
    refreshed_at: Optional[str] = None


class ViolationEventResult(BaseModel):
    """One penalty.event row from /v1/specialist/{id}/violations."""

    penalty_event_id: int
    specialist_id: int
    penalty_date: Optional[str] = None  # ISO date string
    category: Optional[str] = None
    issue_type: Optional[str] = None
    reason: Optional[str] = None
    points: Optional[int] = None
    penalty_rs: Optional[int] = None
    request_id: Optional[str] = None
    is_active: bool = True


class ViolationListResult(BaseModel):
    """Paginated violations from /v1/specialist/{id}/violations."""

    specialist_id: int
    total: int = 0
    page: int = 1
    page_size: int = 20
    results: list[ViolationEventResult] = Field(default_factory=list)


class PriorCapaResultItem(BaseModel):
    """One CAPA record from /v1/specialist/{id}/prior-capas."""

    capa_id: int
    specialist_id: int
    status: str
    issued_at: Optional[str] = None  # ISO datetime string
    summary: Optional[str] = None  # capa_category from upstream
    capa_subcategory: Optional[str] = None
    is_fatal: bool = False
    capa_severity: Optional[int] = None


class PriorCapasResult(BaseModel):
    """Full paginated response from /v1/specialist/{id}/prior-capas."""

    specialist_id: int
    count: int = 0
    page: int = 1
    page_size: int = 20
    results: list[PriorCapaResultItem] = Field(default_factory=list)


class HubContextResult(BaseModel):
    """Hub context from /v1/specialist/{id}/hub-context."""

    specialist_id: int
    hub_id: Optional[int] = None
    hub_name: Optional[str] = None
    city_code: Optional[str] = None
    hub_manager: dict = Field(default_factory=dict)
    hub_peer_count_active: int = 0
    hub_peer_count_rostered: int = 0


class SegmentStatsResult(BaseModel):
    """
    Per-segment exposure stats from /v1/specialist/{id}/segments?segment=&window=.

    Returned by the specialist-360 service for pediatric / geriatric / adult cohorts.
    Phase B placeholder: when Phase A hasn't populated yet, the upstream returns
    404 and this client returns None (handled in get_segments).
    """

    specialist_id: int
    segment: str  # "pediatric" | "geriatric" | "adult"
    window: str = "90d"
    draws: Optional[int] = None
    vpp_pct: Optional[float] = None
    nps_avg: Optional[float] = None
    refreshed_at: Optional[datetime] = None


# --------------------------------------------------------------------------- #
# Client                                                                        #
# --------------------------------------------------------------------------- #


class SpecialistAPIClient:
    """
    Thin async httpx wrapper for voc-ct-specialist-360:8006.

    Usage (production):
        client = SpecialistAPIClient()
        profile = await client.get_profile(40)

    Usage (test — inject mock httpx client):
        client = SpecialistAPIClient(http_client=my_mock_client)
        profile = await client.get_profile(40)

    The constructor reads env vars once; the instance is safe to reuse.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = (base_url or os.environ.get("SPECIALIST_360_API_BASE", _DEFAULT_BASE_URL)).rstrip("/")
        self._api_key = api_key or os.environ.get("VOC_CT_INTERNAL_API_KEY", "")
        self._injected_client = http_client  # test hook

    def _headers(self) -> dict[str, str]:
        return {
            "X-Internal-Key": self._api_key,
            "Accept": "application/json",
            "X-Request-Id": request_id_var.get(),
        }

    async def _get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Perform a GET request with retry on 5xx (max 1 retry).

        Returns parsed JSON dict on 200.
        Raises SpecialistNotFoundError on 404.
        Raises SpecialistUpstreamError on 5xx (after retries) or network error.
        """
        url = f"{self._base_url}{path}"
        headers = self._headers()

        for attempt in range(_MAX_RETRIES + 1):
            try:
                if self._injected_client is not None:
                    resp = await self._injected_client.get(url, headers=headers, params=params)
                else:
                    async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
                        resp = await client.get(url, headers=headers, params=params)

                if resp.status_code == 200:
                    return resp.json()

                if resp.status_code == 404:
                    try:
                        detail = resp.json().get("detail", "")
                    except Exception:
                        detail = resp.text[:200]
                    raise SpecialistNotFoundError(specialist_id=0, endpoint=path, detail=detail)

                # 5xx — retry if attempts remain
                if resp.status_code >= 500 and attempt < _MAX_RETRIES:
                    wait_ms = _RETRY_BACKOFF_MS[attempt]
                    await asyncio.sleep(wait_ms / 1000)
                    continue

                # Non-retryable error or retries exhausted
                try:
                    detail = resp.json().get("detail", resp.text[:200])
                except Exception:
                    detail = resp.text[:200]
                raise SpecialistUpstreamError(
                    status_code=resp.status_code,
                    endpoint=path,
                    detail=detail,
                )

            except (SpecialistNotFoundError, SpecialistUpstreamError):
                raise
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                if attempt < _MAX_RETRIES:
                    wait_ms = _RETRY_BACKOFF_MS[attempt]
                    await asyncio.sleep(wait_ms / 1000)
                    continue
                raise SpecialistUpstreamError(
                    status_code=None,
                    endpoint=path,
                    detail=str(exc)[:200],
                ) from exc

        # Should not be reached — loop always raises or returns
        raise SpecialistUpstreamError(status_code=None, endpoint=path, detail="retries exhausted")

    # ----------------------------------------------------------------------- #
    # Public methods                                                             #
    # ----------------------------------------------------------------------- #

    async def get_profile(self, specialist_id: int) -> SpecialistProfileResult:
        """
        GET /v1/specialist/{specialist_id}

        Returns SpecialistProfileResult with identity fields needed for Section 10a.
        Raises SpecialistNotFoundError on 404.
        Raises SpecialistUpstreamError on 5xx.
        """
        data = await self._get(f"/v1/specialist/{specialist_id}")
        identity = data.get("identity", {})

        # doj comes as ISO date string (post commit 0f227ed fix)
        doj_raw = identity.get("doj")
        doj_str: str | None = None
        if doj_raw is not None:
            doj_str = str(doj_raw) if not isinstance(doj_raw, str) else doj_raw

        return SpecialistProfileResult(
            specialist_id=identity.get("specialist_id", specialist_id),
            emp_id=identity.get("emp_id"),
            name_canonical=identity.get("name_canonical"),
            hub_name=identity.get("hub_name"),
            hub_id=identity.get("hub_id"),
            city_code=identity.get("city_code"),
            status=identity.get("status"),
            doj=doj_str,
        )

    async def get_profile_metrics(self, specialist_id: int) -> ProfileMetricsResult:
        """
        GET /v1/specialist/{specialist_id} — projection of the 6 flat metrics needed
        by case-page §10b. Avoids the heavy violations/training/feedback panels
        by passing fields=identity,percentiles (other panels skipped server-side).

        Raises SpecialistNotFoundError on 404 (FieldSpecialist doesn't exist).
        Raises SpecialistUpstreamError on 5xx.
        """
        data = await self._get(
            f"/v1/specialist/{specialist_id}",
            params={"fields": "identity,percentiles"},
        )

        p90 = data.get("percentiles_90d") or {}
        plt = data.get("percentiles_lifetime") or {}

        return ProfileMetricsResult(
            specialist_id=specialist_id,
            nps_p50_90d=p90.get("nps_p50"),
            nps_p50_lifetime=plt.get("nps_p50"),
            vpp_painful_per_1000_90d=data.get("vpp_painful_per_1000_90d"),
            vpp_painful_per_1000_lifetime=data.get("vpp_painful_per_1000_lifetime"),
            ontime_pct_90d=p90.get("ontime_pct"),
            ontime_pct_lifetime=plt.get("ontime_pct"),
            draw_count_90d=data.get("draw_count_90d"),
            draw_count_lifetime=data.get("draw_count_lifetime"),
        )

    async def peer_percentile(self, specialist_id: int) -> PeerPercentileResult:
        """
        GET /v1/specialist/{specialist_id}/peer-percentile

        Returns PeerPercentileResult.
        Raises SpecialistNotFoundError if FieldSpecialist absent from the 30d MV (no activity).
        Raises SpecialistUpstreamError on 5xx.
        """
        data = await self._get(f"/v1/specialist/{specialist_id}/peer-percentile")
        metrics = data.get("metrics", {})
        percentiles = data.get("percentiles", {})

        return PeerPercentileResult(
            specialist_id=data.get("specialist_id", specialist_id),
            city_code=data.get("city_code"),
            cohort_size=data.get("cohort_size"),
            window_days=data.get("window_days", 30),
            rolling_nps=metrics.get("rolling_nps"),
            late_arrivals_30d=metrics.get("late_arrivals_30d"),
            penalty_events_30d=metrics.get("penalty_events_30d"),
            nps_pctile=percentiles.get("nps_pctile"),
            late_pctile=percentiles.get("late_pctile"),
            pen_pctile=percentiles.get("pen_pctile"),
            refreshed_at=data.get("refreshed_at"),
        )

    async def prior_capas(
        self,
        specialist_id: int,
        page: int = 1,
        status: str | None = None,
    ) -> PriorCapasResult:
        """
        GET /v1/specialist/{specialist_id}/prior-capas?page=&status=

        Returns PriorCapasResult (paginated CAPA list).
        Raises SpecialistUpstreamError on 5xx.
        """
        params: dict[str, Any] = {"page": page}
        if status is not None:
            params["status"] = status

        data = await self._get(f"/v1/specialist/{specialist_id}/prior-capas", params=params)

        items = [
            PriorCapaResultItem(
                capa_id=r["capa_id"],
                specialist_id=r.get("specialist_id", specialist_id),
                status=r.get("status", "unknown"),
                issued_at=r.get("issued_at"),
                summary=r.get("summary"),
                capa_subcategory=r.get("capa_subcategory"),
                is_fatal=r.get("is_fatal", False),
                capa_severity=r.get("capa_severity"),
            )
            for r in data.get("results", [])
        ]
        return PriorCapasResult(
            specialist_id=data.get("specialist_id", specialist_id),
            count=data.get("count", 0),
            page=data.get("page", page),
            page_size=data.get("page_size", 20),
            results=items,
        )

    async def get_violations(
        self,
        specialist_id: int,
        page: int = 1,
        domain: str | None = None,
    ) -> ViolationListResult:
        """
        GET /v1/specialist/{specialist_id}/violations?page=&domain=

        Returns ViolationListResult (paginated penalty.event list, date DESC).
        Raises SpecialistUpstreamError on 5xx. Returns empty list on 404
        (FieldSpecialist without violation history is valid, not an error).
        """
        params: dict[str, Any] = {"page": page}
        if domain is not None:
            params["domain"] = domain

        try:
            data = await self._get(f"/v1/specialist/{specialist_id}/violations", params=params)
        except SpecialistNotFoundError:
            return ViolationListResult(specialist_id=specialist_id, total=0, page=page, results=[])

        items = []
        for r in data.get("results", []):
            # penalty_date arrives as ISO date string; pass through as-is.
            pdate = r.get("penalty_date")
            if pdate is not None and not isinstance(pdate, str):
                pdate = str(pdate)
            items.append(
                ViolationEventResult(
                    penalty_event_id=r.get("penalty_event_id", 0),
                    specialist_id=r.get("specialist_id", specialist_id),
                    penalty_date=pdate,
                    category=r.get("category"),
                    issue_type=r.get("issue_type"),
                    reason=r.get("reason"),
                    points=r.get("points"),
                    penalty_rs=r.get("penalty_rs"),
                    request_id=r.get("request_id"),
                    is_active=r.get("is_active", True),
                )
            )

        return ViolationListResult(
            specialist_id=data.get("specialist_id", specialist_id),
            total=data.get("total", 0),
            page=data.get("page", page),
            page_size=data.get("page_size", 20),
            results=items,
        )

    async def hub_context(self, specialist_id: int) -> HubContextResult:
        """
        GET /v1/specialist/{specialist_id}/hub-context

        Returns HubContextResult.
        Raises SpecialistNotFoundError on 404 (FieldSpecialist not found or no hub assigned).
        Raises SpecialistUpstreamError on 5xx.
        """
        data = await self._get(f"/v1/specialist/{specialist_id}/hub-context")
        return HubContextResult(
            specialist_id=data.get("specialist_id", specialist_id),
            hub_id=data.get("hub_id"),
            hub_name=data.get("hub_name"),
            city_code=data.get("city_code"),
            hub_manager=data.get("hub_manager", {}),
            hub_peer_count_active=data.get("hub_peer_count_active", 0),
            hub_peer_count_rostered=data.get("hub_peer_count_rostered", 0),
        )

    async def get_segments(
        self,
        specialist_id: int,
        segment: str,
        window: str = "90d",
    ) -> SegmentStatsResult | None:
        """
        GET /v1/specialist/{specialist_id}/segments?segment={segment}&window={window}

        Returns SegmentStatsResult on 200.
        Returns None on 404 (Phase A hasn't populated yet — placeholder mode).
        Raises SpecialistUpstreamError on 5xx.

        Used by the case-page bootstrap to populate the §10a pediatric/geriatric
        exposure strip and the §9 segment chip. Per the pediatric/geriatric
        design proposal (2026-05-12, Phase B ship-first-with-placeholders).
        """
        try:
            data = await self._get(
                f"/v1/specialist/{specialist_id}/segments",
                params={"segment": segment, "window": window},
            )
        except SpecialistNotFoundError:
            # Phase A unblocks this later; null surface for now.
            return None

        # refreshed_at may arrive as ISO datetime string OR null
        refreshed_raw = data.get("refreshed_at")
        refreshed_dt: datetime | None = None
        if refreshed_raw is not None:
            if isinstance(refreshed_raw, datetime):
                refreshed_dt = refreshed_raw
            elif isinstance(refreshed_raw, str):
                try:
                    refreshed_dt = datetime.fromisoformat(refreshed_raw.replace("Z", "+00:00"))
                except ValueError:
                    refreshed_dt = None

        return SegmentStatsResult(
            specialist_id=data.get("specialist_id", specialist_id),
            segment=data.get("segment", segment),
            window=data.get("window", window),
            draws=data.get("draws"),
            vpp_pct=data.get("vpp_pct"),
            nps_avg=data.get("nps_avg"),
            refreshed_at=refreshed_dt,
        )
