"""VPP Concentration analysis endpoint — powers the FieldSpecialist 360 concentration page.

> **What it answers (BLUF):** the network VPP rate is a fiction — most FieldSpecialist cause
> zero VPP; a small tail drives almost all of it. This endpoint computes, LIVE from
> the canonical WBR-aligned mat-views, *where the problem lives* (distribution +
> geographic concentration) and *who to act on* (worsening vs improving cohorts,
> tiered). Mirrors the analysis doc "FieldSpecialist VPP Concentration".

Computed entirely in Postgres + Python from `specialist.vpp_painful_per_1000_{30d,60d,90d}`
(refreshed nightly by vpp_painful_per_1000_sync, canonical WBR query via
src/lib/wbr_queries). NOTHING is hardcoded from the doc — the doc's numbers were a
2026-06-23 snapshot that drifts; this recomputes every call. <50ms (in-memory
aggregation over ~900 rows).

Single source of truth: the same mat-views the profile chip reads, so the
concentration page and the profile page can never show different VPP for an FieldSpecialist.

Test/dummy rows are excluded (name ILIKE %test%/%dummy% OR hub ILIKE %test% OR
painful>0 with draws=0 — a sentinel that polluted NOA, 2026-06-23).
"""

from __future__ import annotations

import math
from typing import Optional

from fastapi import APIRouter, Depends, Query

from src.services.specialist_360_api import pool as pool_module
from src.services.specialist_360_api.auth import verify_internal_key

# Distinct prefix (NOT /v2/specialist/{id}) so the static "concentration" path can
# never be shadowed by the {specialist_id:int} param routes in composition_v2.
router = APIRouter(prefix="/v2/vpp", tags=["concentration"])

# Low-N: below this draw count a VPP rate is statistical noise (wide Poisson CI),
# excluded from intervention ranking. Doc uses <100; WBR sheet flags <30. We use
# 100 for the concentration ranking (the doc's "low-N trap" threshold).
_LOW_N_DRAWS = 100

# Tier-1 absolute-VPP cutoff (doc: VPP >= 4 and rising = critical).
_TIER1_MIN_ABS = 4
# Tier-2 range (doc: VPP 2-3 and rising).
_TIER2_MIN_ABS = 2

# Cities the WBR tracks (DEL folded into GGN upstream).
_CITIES = ("BLR", "HYD", "MUM", "NOA", "GGN")


def _poisson_ci_95(count: int, draws: int) -> tuple[Optional[float], Optional[float]]:
    """95% Poisson CI on the rate-per-1000, no scipy dependency.

    Uses the Garwood exact interval via the chi-square↔gamma relationship,
    approximated with Wilson-Hilferty (good for the small counts we care about).
    For count=0, lower=0. Returns (lower_per_1k, upper_per_1k) or (None,None) if
    no draws.
    """
    if draws <= 0:
        return (None, None)
    if count == 0:
        # Exact upper for 0 events: chi2(0.975, 2)/2 = 3.6889
        upper = 3.6889 / draws * 1000
        return (0.0, round(upper, 1))

    # Wilson-Hilferty approximation of chi-square quantiles for 2k and 2k+2 dof.
    def _chi2_q(p_dof: int, z: float) -> float:
        # chi2 quantile via WH: dof*(1 - 2/(9*dof) + z*sqrt(2/(9*dof)))^3
        d = p_dof
        return d * (1 - 2.0 / (9 * d) + z * math.sqrt(2.0 / (9 * d))) ** 3

    z = 1.959964  # 97.5th percentile
    lower_chi = _chi2_q(2 * count, -z)
    upper_chi = _chi2_q(2 * (count + 1), z)
    lower = (lower_chi / 2.0) / draws * 1000
    upper = (upper_chi / 2.0) / draws * 1000
    return (round(max(lower, 0.0), 1), round(upper, 1))


def _is_test(name: str, hub: str, painful: int, draws: int) -> bool:
    n = (name or "").lower()
    h = (hub or "").lower()
    if "test" in n or "dummy" in n or "test" in h:
        return True
    # "Frontdesk Medic <city>" = per-city system catch-all pseudo-FieldSpecialist
    # (BLR one alone holds ~45k draws — would swamp the distribution). Not real
    # phlebotomists; exclude from VPP/concentration. (found 2026-06-23)
    if "frontdesk" in n or "frontdesk" in h or "front desk" in n:
        return True
    if painful > 0 and draws == 0:  # the NOA-polluting sentinel shape
        return True
    return False


async def _load_rows(conn) -> list[dict]:
    """One row per FieldSpecialist with identity + 30/60/90d painful+draws (canonical mat-views).

    LEFT JOINs the three windowed tables onto master so an FieldSpecialist present in any
    window appears. Active FieldSpecialist only (status filter mirrors
    feedback_active_specialist_definition).
    """
    rows = await conn.fetch(
        """
        SELECT m.specialist_id,
               m.name_canonical          AS name,
               m.hub_name                AS hub,
               m.city_code               AS city,
               m.doj,
               w90.painful_count_90d     AS p90,
               w90.orders_completed_90d  AS d90,
               w60.painful_count_60d     AS p60,
               w60.orders_completed_60d  AS d60,
               w30.painful_count_30d     AS p30,
               w30.orders_completed_30d  AS d30
        FROM specialist.master m
        LEFT JOIN specialist.vpp_painful_per_1000_90d w90 USING (specialist_id)
        LEFT JOIN specialist.vpp_painful_per_1000_60d w60 USING (specialist_id)
        LEFT JOIN specialist.vpp_painful_per_1000_30d w30 USING (specialist_id)
        WHERE m.status = 'active' AND m.is_deleted = FALSE
        """
    )
    out = []
    for r in rows:
        d90 = int(r["d90"] or 0)
        p90 = int(r["p90"] or 0)
        if _is_test(r["name"], r["hub"], p90, d90):
            continue
        # Fold DEL→GGN to match the canonical WBR city set (BLR/HYD/MUM/NOA/GGN).
        city = (r["city"] or "").upper() or "?"
        if city == "DEL":
            city = "GGN"
        out.append(
            {
                "specialist_id": r["specialist_id"],
                "name": r["name"] or "",
                "hub": r["hub"] or "",
                "city": city,
                "p90": p90,
                "d90": d90,
                "p60": int(r["p60"] or 0),
                "d60": int(r["d60"] or 0),
                "p30": int(r["p30"] or 0),
                "d30": int(r["d30"] or 0),
            }
        )
    return out


def _rate(p: int, d: int) -> Optional[float]:
    return round(p / d * 1000, 2) if d else None


def _tenure_label_days(doj_days: Optional[int]) -> str:
    if doj_days is None:
        return "unknown"
    m = doj_days / 30.44
    if m < 1:
        return "<1m"
    if m < 3:
        return "1-3m"
    if m < 6:
        return "3-6m"
    if m < 12:
        return "6-12m"
    if m < 24:
        return "1-2y"
    return "2y+"


def _member(e: dict) -> dict:
    """Per-FieldSpecialist record for tier/list output (90d headline + 30/60d trajectory)."""
    return {
        "specialist_id": e["specialist_id"],
        "name": e["name"],
        "city": e["city"],
        "hub": e["hub"],
        "draws_90d": e["d90"],
        "vpp_absolute": e["p90"],
        "rate_90d": _rate(e["p90"], e["d90"]),
        "rate_60d": _rate(e["p60"], e["d60"]),
        "rate_30d": _rate(e["p30"], e["d30"]),
    }


@router.get(
    "/concentration",
    summary="VPP concentration analysis (distribution, cohorts, geography)",
    dependencies=[Depends(verify_internal_key)],
)
async def concentration(
    window: str = Query("90d", pattern="^(30d|60d|90d)$", description="Headline window"),
) -> dict:
    """Live VPP concentration analysis. Headline window selects the rate used for
    distribution + city/hub aggregation; worsening/improving always use 30d-vs-60d."""
    pool = pool_module.get()
    async with pool.acquire() as conn:
        rows = await _load_rows(conn)

    # Pick headline window columns.
    pw, dw = {"30d": ("p30", "d30"), "60d": ("p60", "d60"), "90d": ("p90", "d90")}[window]
    with_draws = [e for e in rows if e[dw] > 0]
    n = len(with_draws)
    total_painful = sum(e[pw] for e in with_draws)
    total_draws = sum(e[dw] for e in with_draws)
    zero = [e for e in with_draws if e[pw] == 0]
    nonzero = [e for e in with_draws if e[pw] > 0]

    # Concentration: rank by absolute painful (desc), share of top deciles.
    ranked = sorted(with_draws, key=lambda e: -e[pw])
    n10 = max(1, round(n * 0.10))
    n20 = max(1, round(n * 0.20))
    top10_painful = sum(e[pw] for e in ranked[:n10])
    top20_painful = sum(e[pw] for e in ranked[:n20])

    def pct(a, b):
        return round(a / b * 100, 1) if b else 0.0

    # Isolation scenarios (illustrative — labelled estimate).
    def rate_after_remove(k):
        removed = ranked[:k]
        rp = total_painful - sum(e[pw] for e in removed)
        rd = total_draws - sum(e[dw] for e in removed)
        return round(rp / rd * 1000, 2) if rd else None

    network_rate = round(total_painful / total_draws * 1000, 2) if total_draws else None

    # Geography: by city + hub hotspots (90d basis — the doc uses 90d for geo).
    by_city: dict[str, dict] = {}
    by_hub: dict[tuple, dict] = {}
    for e in rows:
        if e["d90"] <= 0:
            continue
        c = e["city"]
        cc = by_city.setdefault(c, {"city": c, "specialist_count": 0, "vpp_events": 0, "draws": 0})
        cc["specialist_count"] += 1
        cc["vpp_events"] += e["p90"]
        cc["draws"] += e["d90"]
        hk = (e["city"], e["hub"])
        hh = by_hub.setdefault(
            hk, {"city": e["city"], "hub": e["hub"], "specialist_count": 0, "with_vpp": 0, "vpp_events": 0, "draws": 0}
        )
        hh["specialist_count"] += 1
        hh["vpp_events"] += e["p90"]
        hh["draws"] += e["d90"]
        if e["p90"] > 0:
            hh["with_vpp"] += 1

    total_vpp_90 = sum(c["vpp_events"] for c in by_city.values())
    city_list = []
    for c in sorted(by_city.values(), key=lambda x: -x["vpp_events"]):
        city_list.append(
            {
                **c,
                "rate_per_1k": round(c["vpp_events"] / c["draws"] * 1000, 2) if c["draws"] else None,
                "pct_of_network_vpp": pct(c["vpp_events"], total_vpp_90),
            }
        )
    hub_hotspots = []
    for h in by_hub.values():
        if h["vpp_events"] < 1 or h["draws"] <= 0:
            continue
        hub_hotspots.append(
            {
                **h,
                "rate_per_1k": round(h["vpp_events"] / h["draws"] * 1000, 2),
                "pct_with_vpp": pct(h["with_vpp"], h["specialist_count"]),
            }
        )
    hub_hotspots.sort(key=lambda x: -x["rate_per_1k"])

    # Worsening / improving (always 30d-vs-60d; low-N excluded from action lists).
    actionable = [e for e in nonzero if e["d90"] >= _LOW_N_DRAWS]
    worsening, improving = [], []
    for e in actionable:
        r30 = _rate(e["p30"], e["d30"])
        r60 = _rate(e["p60"], e["d60"])
        if r30 is not None and r60 is not None and r30 > r60:
            worsening.append(e)
        elif (e["p30"] == 0) or (r30 is not None and r60 is not None and r30 <= r60):
            improving.append(e)
    # Tier the worsening by 90d absolute.
    tier1 = [_member(e) for e in worsening if e["p90"] >= _TIER1_MIN_ABS]
    tier2 = [_member(e) for e in worsening if _TIER2_MIN_ABS <= e["p90"] < _TIER1_MIN_ABS]
    tier3 = [_member(e) for e in worsening if e["p90"] == 1]
    for t in (tier1, tier2, tier3):
        t.sort(key=lambda m: -(m["rate_30d"] or 0))
    improving_sorted = sorted(improving, key=lambda e: -e["p90"])
    improving_members = [_member(e) for e in improving_sorted]

    # Low-N exclusions (had a VPP but too few draws to trust).
    low_n = []
    for e in nonzero:
        if e["d90"] < _LOW_N_DRAWS:
            lo, hi = _poisson_ci_95(e["p90"], e["d90"])
            low_n.append(
                {
                    "specialist_id": e["specialist_id"],
                    "name": e["name"],
                    "city": e["city"],
                    "hub": e["hub"],
                    "draws_90d": e["d90"],
                    "vpp_absolute": e["p90"],
                    "rate_90d": _rate(e["p90"], e["d90"]),
                    "ci_lower_95": lo,
                    "ci_upper_95": hi,
                }
            )
    low_n.sort(key=lambda x: -(x["rate_90d"] or 0))

    return {
        "meta": {
            "window": window,
            "low_n_threshold_draws": _LOW_N_DRAWS,
            "specialists_with_draws": n,
            "test_rows_excluded": True,
            "note": "Computed live from WBR-aligned mat-views; numbers drift as the rolling window moves.",
        },
        "distribution": {
            "zero_vpp_count": len(zero),
            "zero_vpp_pct": pct(len(zero), n),
            "nonzero_vpp_count": len(nonzero),
            "network_vpp_per_1k": network_rate,
            "total_painful_events": total_painful,
            "total_draws": total_draws,
        },
        "concentration": {
            "top_10_pct_count": n10,
            "top_10_pct_painful_events": top10_painful,
            "top_10_pct_share_pct": pct(top10_painful, total_painful),
            "top_20_pct_count": n20,
            "top_20_pct_painful_events": top20_painful,
            "top_20_pct_share_pct": pct(top20_painful, total_painful),
        },
        "isolation_scenarios": {
            "baseline_rate": network_rate,
            "remove_top_10_pct_rate": rate_after_remove(n10),
            "remove_top_20_pct_rate": rate_after_remove(n20),
            "note": "Removal scenarios subtract the FieldSpecialist's draws from the denominator. Illustrative.",
        },
        "geography": {"by_city": city_list, "hub_hotspots": hub_hotspots[:20]},
        "worsening": {
            "total": len(worsening),
            "tier_1_critical": {"count": len(tier1), "specialist": tier1},
            "tier_2_high_risk": {"count": len(tier2), "specialist": tier2},
            "tier_3_watch": {"count": len(tier3), "specialist": tier3},
        },
        "improving": {"count": len(improving_members), "specialist": improving_members},
        "low_n_exclusions": {"count": len(low_n), "specialist": low_n},
    }
