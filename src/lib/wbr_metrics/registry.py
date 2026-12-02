"""WBR metric registry — the single source for every metric definition (MEA-8).

Spec 217 (FieldSpecialist 360 v2). This module is entity 28's "(1) Identity"
(`specs/217-specialist-360-v2/ENTITY-MODEL.md:755-778`): every number-rendering
surface reads THIS file — the in-app definitions screen
(`src/services/specialist_360_api/routes/definitions.py` imports it by name),
the R19 display order (`routes/report.py` re-exports `R19_ORDER` from here),
and the raw-rows fact predicates (`routes/rows.py` imports `FACT_PREDICATES`).

Content sources — every entry cites its pack source in a comment; nothing here
is invented:
- `specs/217-specialist-360-v2/METRIC-REGISTRY.md` (authored 2026-08-28) — rules,
  SQL literals, sources, grains, dimensions, divergences. Rule/SQL strings are
  the LOCKED byte-for-byte strings (§Locked definitions, :102-177), which that
  document itself copied verbatim from `scripts/build_wbr_definitions.py`.
- `specs/217-specialist-360-v2/pack/V2-DEFS/lld.md` §2 — the field names
  (entity 28 needs list, verbatim: metric_id · display_name · family ·
  display_order · rule · numerator · denominator · exclusions · sql_literal ·
  source_tables · grains · dimensions · divergences · unit · precision ·
  state_code). `denominator` is `""` for absolutes (lld §2, locked).
- `specs/217-specialist-360-v2/lld.md` §2.1 "Registry predicates on the fact" —
  the num/den SQL fragments in FACT_PREDICATES (moved verbatim from
  `routes/rows.py`'s `# MOVE TO REGISTRY` dict when this module landed).

Scope note (MEA-8 slice): entries cover the metrics current v2 code renders —
Family A (the WBR core), Family B `painful-prick-events` + `grooming-violations`,
Family E `trainer-incentive-vpp-per-1000`, Family F age segments. METRIC-REGISTRY
Families C/D/G/H (fleet, hub rollups, verdicts, dimension definitions) are
gap-blocked on tables that do not exist yet (G2/G4/G6/G7) and are added when
their slices land — never invented here.

Spelling note: the stored metric_id is `vpp-per-1000-paediatric` /
`-geriatric` / `-normal` (R-15, `specs/217-specialist-360-v2/lld.md`: "stored code
`paediatric`, label may read Pediatric"). METRIC-REGISTRY.md §Family F headings
use the US spelling; METRIC_ALIASES maps those inputs to the stored ids.

E1a: state codes are integers with text aliases (place 28, ENTITY-MODEL
§28 "(4) States", :771-773). 2870 Purged is never returned by any consumer.

stdlib only — no pydantic, no src.services imports (routes import this module;
anything heavier risks a circular import and turns the R69 gate's app import
into exit 2).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from src.lib.wbr_metrics.wire import dv_order_predicate, dv_painful_predicate

# Content as-of: DV VPP definition added from the locked PRD R28/R46.
AS_OF = datetime(2026, 9, 6, tzinfo=timezone.utc)

# ---------------------------------------------------------------------------
# R19 display order — a hard contract (METRIC-REGISTRY.md §Display order,
# :59-98: canonical 12-id sequence at :74-87; "Everything not in that list …
# follows after it"). Positions 13–14 are V2-REPORT asks 5–6: the age-segment
# rates follow the R19 floor (METRIC-REGISTRY §Family F; routes/report.py).
# Byte-for-byte the constant this replaced (routes/report.py, pinned by
# tests/services/test_report_routes.py::test_r19_order_is_registry_verbatim).
# ---------------------------------------------------------------------------
R19_ORDER: tuple[str, ...] = (
    "vpp-per-1000",
    "vpp-absolute",
    "mpp-per-1000",
    "mpp-absolute",
    "hematoma-per-1000",
    "hematoma-absolute",
    "orders-completed",
    "specialist-nps",
    "nps-detractors",
    "nps-surveys",
    "nps-response-rate",
    "painful-prick-events",
    "vpp-per-1000-paediatric",
    "vpp-per-1000-geriatric",
)

# ---------------------------------------------------------------------------
# Fact predicates — the fragments every rate composes over
# specialist_wbr.order_fact (specs/217-specialist-360-v2/lld.md §2.1 table "Registry
# predicates on the fact"). Moved VERBATIM from routes/rows.py's
# `# MOVE TO REGISTRY` dict (pack lld §2.1 + slice lld §8); one dict, never
# scattered per column. Unknown metric_id → 422 at the route, never a
# catch-all.
# ---------------------------------------------------------------------------
FACT_COMPLETED = "f.task_status = 3"  # Snowflake constant 3 = completed (mig 201 CHECK task_status IN (3,10))
FACT_NEITHER = "f.is_paediatric IS FALSE AND f.is_geriatric IS FALSE"

FACT_PREDICATES: dict[str, dict[str, Any]] = {
    # R28 skill signal; R46 floor is 20. Raw drills expose the actual counts
    # even below that display floor, restricted to the same covered rows.
    "vpp-per-1000-difficult-vein": {
        "label": "DV VPP / 1000",
        "num": dv_painful_predicate("f"),
        "den": dv_order_predicate("f"),
        "wire": "dv_wire_state",
        "num_phrase": "painful pricks on covered DV orders",
        "den_phrase": "covered DV completed orders",
    },
    "vpp-per-1000": {
        "label": "VPP / 1000",
        "num": f"f.is_painful IS TRUE AND {FACT_COMPLETED}",
        "den": FACT_COMPLETED,
        "num_phrase": "painful pricks",
        "den_phrase": "completed orders",
    },
    "vpp-per-1000-paediatric": {
        "label": "VPP / 1000 (paediatric)",
        "num": f"f.is_painful IS TRUE AND {FACT_COMPLETED}",
        "den": FACT_COMPLETED,
        "both": "f.is_paediatric IS TRUE",
        "num_phrase": "painful pricks",
        "den_phrase": "completed paediatric orders",
    },
    "vpp-per-1000-geriatric": {
        "label": "VPP / 1000 (geriatric)",
        "num": f"f.is_painful IS TRUE AND {FACT_COMPLETED}",
        "den": FACT_COMPLETED,
        "both": "f.is_geriatric IS TRUE",
        "num_phrase": "painful pricks",
        "den_phrase": "completed geriatric orders",
    },
    "vpp-per-1000-normal": {
        "label": "VPP / 1000 (neither pediatric nor geriatric)",
        "num": f"f.is_painful IS TRUE AND {FACT_COMPLETED}",
        "den": FACT_COMPLETED,
        "both": FACT_NEITHER,
        "num_phrase": "painful pricks",
        "den_phrase": "completed orders, neither pediatric nor geriatric",
    },
    "mpp-per-1000": {
        "label": "MPP / 1000",
        "num": f"f.is_mpp IS TRUE AND {FACT_COMPLETED}",  # MoreThanTwo only — "Two" is not multiple
        "den": FACT_COMPLETED,
        "num_phrase": "MoreThanTwo pricks",
        "den_phrase": "completed orders",
    },
    "hematoma-per-1000": {
        "label": "Hematoma / 1000",
        "num": f"f.is_hematoma IS TRUE AND {FACT_COMPLETED}",
        "den": FACT_COMPLETED,  # per 1000 completed orders, never per prick (R8)
        "wire": "hematoma_wire_state",
        "num_phrase": "hematoma events",
        "den_phrase": "completed orders",
    },
    "orders-completed": {
        "label": "Completed orders",
        "num": FACT_COMPLETED,
        "den": FACT_COMPLETED,
        "num_phrase": "completed orders",
        "den_phrase": "completed orders",
    },
    "specialist-nps": {
        "label": "FieldSpecialist NPS",
        "num": "f.nps_lte3 IS TRUE",
        "den": "f.nps IS NOT NULL",
        "num_phrase": "detractor surveys (NPS ≤ 3)",
        "den_phrase": "surveys with a score",
    },
    "nps-detractors": {
        "label": "NPS detractors",
        "num": "f.nps_lte3 IS TRUE",
        "den": "f.nps IS NOT NULL",
        "num_phrase": "detractor surveys (NPS ≤ 3)",
        "den_phrase": "surveys with a score",
    },
    "nps-surveys": {
        "label": "NPS surveys",
        "num": "f.nps IS NOT NULL",
        "den": FACT_COMPLETED,
        "num_phrase": "surveys with a score",
        "den_phrase": "completed orders",
    },
    "nps-response-rate": {
        "label": "NPS response rate",
        "num": "f.nps IS NOT NULL",
        "den": FACT_COMPLETED,
        "num_phrase": "surveys with a score",
        "den_phrase": "completed orders",
    },
    "painful-prick-events": {
        "label": "Painful prick events",
        "num": "(f.is_painful IS TRUE OR f.nps_lte3 IS TRUE OR f.is_mpp IS TRUE)",
        "den": FACT_COMPLETED,
        "num_phrase": "painful prick events",
        "den_phrase": "completed orders",
    },
    "grooming-violations": {
        "label": "Grooming violations",
        "num": "f.grooming_violation_count > 0",
        "den": "TRUE",
        "num_phrase": "grooming violations",
        "den_phrase": "rows in scope",
    },
    "trainer-incentive-vpp-per-1000": {
        "label": "Trainer-incentive VPP / 1000",
        # METRIC-REGISTRY.md:634 §Family E — the numerator is the VoC team's
        # VETTED complaints (src/lib/voc_painful.py:54-60 over the Customer VOC
        # sheet), deliberately NOT the survey Wong-Baker answer, and
        # specialist_wbr.order_fact carries no VOC-verified complaint column. The
        # raw-rows surface therefore cannot list this metric's events — 503
        # needs_live_wire at the route, never survey rows as an approximation.
        "no_fact_predicate": (
            "specialist_wbr.order_fact — no VOC-verified complaint column "
            "(registry Family E numerator is the Customer VOC sheet)"
        ),
    },
}

# Absolute twins and the R-8 input aliases resolve to the same fact rule
# (moved verbatim from routes/rows.py).
METRIC_ALIASES: dict[str, str] = {
    "vpp-absolute": "vpp-per-1000",
    "mpp-absolute": "mpp-per-1000",
    "hematoma-absolute": "hematoma-per-1000",
    "vpp-per-1000-pediatric": "vpp-per-1000-paediatric",
    "vpp-per-1000-neither": "vpp-per-1000-normal",
}

# ---------------------------------------------------------------------------
# Definition entries — pack/V2-DEFS/lld.md §2 field names, verbatim.
#
# state_code (E1a place 28): 2820 Active for every entry — these definitions
# are LOCKED (2026-06-23, revised 2026-07-01; METRIC-REGISTRY §Locked
# definitions) and live on the production WBR sheet today. 2840 Suspended is
# set when the reconciliation guard goes red (lld §7); 2870 Purged never ships.
#
# unit / precision: ENTITY-MODEL §28 requires the fields; the pack states no
# per-metric values, so they are derived from the cited SQL and the R8 framing
# (per-1000 rates render 1 decimal — the canonical ROUND(...,1) in
# hub_org routes cited at METRIC-REGISTRY §C1a; counts 0; ontime/percent 1;
# NPS 2 on the 0–5 scale, mig 055 CHECK). Flagged for lock in the build report.
# ---------------------------------------------------------------------------

_SCORECARD = "GOLD.LOGISTICS.SPECIALIST_SCORECARD"
_TXN_LOGS = "STAGING.REVENUE_REGISTER.TRANSACTION_LOGS"
_VOC_SHEET = "Customer VOC Google Sheet (1hTC-…, tab 'Customer VOC')"
_PENALTY = "penalty.event"

_DEN_ORDERS = (
    "orders-completed — distinct completed orders, excluding inter-lab transfers (the denominator for every /1000 rate)"
)

# R42 (prd.md, locked 2026-08-28): test entities are excluded everywhere by ONE
# rule at the enriched fact table, never per screen; the excluded counts render
# on the definitions screen.
_EXCL_R42 = "Test hubs and test FieldSpecialist excluded once at the fact table, never per screen (R42); the excluded counts are shown with every number."
# Locked per-metric survey filter (METRIC-REGISTRY §Locked definitions :161-163,
# verbatim from build_wbr_definitions.py:103).
_EXCL_SURVEY = (
    "TASK_STATUS=3 AND DELETED_AT IS NULL apply to every metric; SPECIALIST_NPS IS NOT NULL is NOT required — "
    "an 'autosaved' survey (prick answered, NPS blank) still carries real pain data (locked filter). " + _EXCL_R42
)
_EXCL_NPS = (
    "TASK_STATUS=3 AND DELETED_AT IS NULL, plus SPECIALIST_NPS IS NOT NULL — a NULL NPS cannot be averaged or "
    "bucketed (locked filter; applies ONLY to the NPS metrics, never to VPP/MPP). " + _EXCL_R42
)

_GRAINS_VPP_MPP = ["week", "month", "custom", "rolling-30/60/90d", "since-2026-01-01", "8-week", "6-month"]
_GRAINS_ORDERS_NPS = ["week", "month", "custom", "rolling-30/60/90d", "since-2026-01-01"]
_GRAINS_AGE = ["month", "week", "8-week", "6-month"]
_DIMS_FULL = ["city", "channel", "collection_mode", "hub", "cohort", "tenure", "age_segment", "specialist"]
_DIMS_AGE = ["city", "channel", "cohort", "specialist"]

_ENTRIES: tuple[dict[str, Any], ...] = (
    {
        # PRD R28/R46; MEA-5 request flags originate in difficult_vein_event.
        "metric_id": "vpp-per-1000-difficult-vein",
        "display_name": "DV VPP / 1000 covered DV completed orders",
        "family": "F",
        "display_order": 4,
        "rule": "Painful pricks on DV-flagged completed orders per 1000 covered DV completed orders. Below 20 DV completed orders, show n too low. DV flags come from the operational difficult-vein cancellation signal, not a clinical diagnosis.",
        "numerator": "Covered DV completed orders with is_painful true",
        "denominator": "Covered DV completed orders attributed to this FieldSpecialist by denominator_specialist_id",
        "exclusions": _EXCL_R42
        + " Unwired dates are excluded from both numerator and denominator; a missing feed is never counted as zero.",
        "sql_literal": "(COUNT(*) FILTER (WHERE "
        + dv_painful_predicate("f")
        + "))::numeric / NULLIF(COUNT(*) FILTER (WHERE "
        + dv_order_predicate("f")
        + "),0) * 1000",
        "source_tables": ["specialist_wbr.order_fact", "specialist_wbr.difficult_vein_event"],
        "grains": _GRAINS_VPP_MPP,
        "dimensions": ["city", "channel", "hub", "specialist", "age_segment"],
        "divergences": [
            "DV VPP measures completed flagged requests; DV pushes measure the original FieldSpecialist's cancellation events. They have different populations.",
            "Draws are attributed once per request; painful events retain each FieldSpecialist/request pair. This is the registry's intentional numerator/denominator asymmetry.",
            "Uses covered order facts; complete transaction-log denominator parity remains subject to the fixed-week reconciliation.",
        ],
        "unit": "per 1000 covered DV completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    # ── Family A — core quality metrics (the WBR 8) — METRIC-REGISTRY :180-386
    {
        # METRIC-REGISTRY.md:189-203 `vpp-per-1000` (rule/SQL verbatim :192/:195)
        "metric_id": "vpp-per-1000",
        "display_name": "VPP / 1000 (Very Painful Prick rate)",
        "family": "A",
        "display_order": 1,
        "rule": "Distinct painful-prick EVENTS per 1000 completed orders. Painful = the worst three Wong-Baker faces. Event = (SPECIALIST_ID, REQUEST_ID) — a survey with the prick question answered counts even if NPS was left blank ('autosaved').",
        "numerator": "Distinct painful-prick events — (SPECIALIST_ID, REQUEST_ID) with SPECIALIST_NEEDLE_PRICK_EXPERIENCE in the worst three Wong-Baker faces (HurtsEvenMore / HurtsWholeLot / HurtsWorst — never the *-Little* tiers)",
        "denominator": _DEN_ORDERS,
        "exclusions": _EXCL_SURVEY,
        "sql_literal": "painful = COUNT(DISTINCT CASE WHEN SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ('HurtsEvenMore','HurtsWholeLot','HurtsWorst') THEN SPECIALIST_ID||'|'||REQUEST_ID END);  VPP/1000 = painful / orders * 1000",
        "source_tables": [_SCORECARD, _TXN_LOGS],
        "grains": _GRAINS_VPP_MPP,
        "dimensions": _DIMS_FULL,
        "divergences": [
            # METRIC-REGISTRY §Collisions C3/C4
            "Legacy per-survey twins exist and are NOT this metric: specialist.distribution_90d.vpp_per_1k and composition_v2's proxy vpp_per_1k divide by answered surveys, not completed orders (§Collisions C3/C4). v2 renders the canonical rate only.",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:207-219 `vpp-absolute` (rule/SQL verbatim :210/:213)
        "metric_id": "vpp-absolute",
        "display_name": "VPP absolute (painful pricks)",
        "family": "A",
        "display_order": 2,
        "rule": "Raw count of distinct painful-prick events in the period (the VPP numerator, un-normalised).",
        "numerator": "Distinct painful-prick events — as vpp-per-1000",
        "denominator": "",  # absolute (lld §2: "" for absolutes)
        "exclusions": _EXCL_SURVEY,
        "sql_literal": "COUNT(DISTINCT CASE WHEN SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ('HurtsEvenMore','HurtsWholeLot','HurtsWorst') THEN SPECIALIST_ID||'|'||REQUEST_ID END)",
        "source_tables": [_SCORECARD],
        "grains": _GRAINS_VPP_MPP,
        "dimensions": _DIMS_FULL,
        "divergences": [],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:223-237 `mpp-per-1000` (rule/SQL verbatim :226/:229)
        "metric_id": "mpp-per-1000",
        "display_name": "MPP / 1000 (Multiple Prick rate)",
        "family": "A",
        "display_order": 3,
        "rule": "Distinct 3+-prick events per 1000 completed orders. ONLY 'MoreThanTwo' counts — 'Two' is NOT a multiple prick. Same event-dedup and NPS-not-required rule as VPP.",
        "numerator": "Distinct events with SPECIALIST_PRICK_COUNT = 'MoreThanTwo' (never 'Two')",
        "denominator": _DEN_ORDERS,
        "exclusions": _EXCL_SURVEY,
        "sql_literal": "mpp = COUNT(DISTINCT CASE WHEN SPECIALIST_PRICK_COUNT = 'MoreThanTwo' THEN SPECIALIST_ID||'|'||REQUEST_ID END);  MPP/1000 = mpp / orders * 1000",
        "source_tables": [_SCORECARD, _TXN_LOGS],
        "grains": _GRAINS_VPP_MPP,
        "dimensions": _DIMS_FULL,
        "divergences": [
            # METRIC-REGISTRY.md:237 Notes
            "Migration 134 narrowed is_multi_prick from IN ('Two','MoreThanTwo') to MoreThanTwo on 2026-06-23 — any pre-134 comparison is not like-for-like.",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:241-252 `mpp-absolute` (rule/SQL verbatim :244/:247)
        "metric_id": "mpp-absolute",
        "display_name": "MPP absolute (3+ pricks)",
        "family": "A",
        "display_order": 4,
        "rule": "Raw count of distinct 3+-prick events in the period.",
        "numerator": "Distinct events with SPECIALIST_PRICK_COUNT = 'MoreThanTwo' — as mpp-per-1000",
        "denominator": "",
        "exclusions": _EXCL_SURVEY,
        "sql_literal": "COUNT(DISTINCT CASE WHEN SPECIALIST_PRICK_COUNT = 'MoreThanTwo' THEN SPECIALIST_ID||'|'||REQUEST_ID END)",
        "source_tables": [_SCORECARD],
        "grains": _GRAINS_VPP_MPP,
        "dimensions": _DIMS_FULL,
        "divergences": [],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:256-275 `hematoma-per-1000` (rule/SQL verbatim :259/:262)
        "metric_id": "hematoma-per-1000",
        "display_name": "Hematoma / 1000 completed orders",
        "family": "A",
        "display_order": 5,
        "rule": "VOC-verified hematoma complaints per 1000 completed orders, by city + Overall. The warehouse has NO hematoma column (confirmed 2026-07-06) — the Customer VOC sheet is the only system source, so this is COMPLAINT-REPORTED and undercounts true incidence. City from the Request ID prefix (incl. PNQ; DEL→GGN).",
        "numerator": "VOC-verified hematoma complaints — Issue Identified = 'Hematoma' (case-insensitive), VOC Category != 'Not A Complaint' (src/lib/voc_painful.py:63-68)",
        "denominator": _DEN_ORDERS,
        "exclusions": "'Not A Complaint' rows excluded (VOC-vetted); rows that cannot be bucketed are counted into dropped{no_city,no_date,out_of_range}, never silently swallowed (voc_painful.py:82-91). "
        + _EXCL_R42,
        "sql_literal": "rows with Issue Identified='Hematoma' (case-insensitive, 'Not A Complaint' excluded) ÷ TRANSACTION_LOGS completed orders × 1000",
        "source_tables": [_VOC_SHEET, _TXN_LOGS],
        "grains": ["month"],  # week and custom AFTER the sheet is ingested (gap G3)
        "dimensions": ["city", "overall"],  # hub/specialist not attributable on the sheet row
        "divergences": [
            # METRIC-REGISTRY.md:275 Notes (R8) + §Collisions C7
            "R8 settled: the denominator is per 1000 completed orders — the per-1000-pricks framing is RETIRED and must not appear on any v2 surface.",
            "Overlaps trainer-incentive-vpp-per-1000, whose numerator includes hematoma — the two never appear in the same total (§Collisions C7).",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:279-286 `hematoma-absolute` (rule/SQL verbatim :282/:283)
        "metric_id": "hematoma-absolute",
        "display_name": "Hematoma complaints (absolute)",
        "family": "A",
        "display_order": 6,
        "rule": "Raw count of VOC-verified hematoma complaints in the period, same filter and city derivation as hematoma-per-1000.",
        "numerator": "VOC-verified hematoma complaints — as hematoma-per-1000",
        "denominator": "",
        "exclusions": "'Not A Complaint' rows excluded (VOC-vetted). " + _EXCL_R42,
        "sql_literal": "COUNT(rows WHERE lower(issue_identified)='hematoma' AND lower(voc_category)<>'not a complaint'), bucketed by parse_voc_date(col 0), city from city_from_request_id(col 4) with DEL→GGN",
        "source_tables": [_VOC_SHEET],
        "grains": ["month"],
        "dimensions": ["city", "overall"],
        "divergences": [],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:290-304 `orders-completed` (rule/SQL verbatim :293/:296)
        "metric_id": "orders-completed",
        "display_name": "Orders (completed) — the denominator",
        "family": "A",
        "display_order": 7,
        "rule": "Distinct completed orders, excluding inter-lab transfers. This is the denominator for every /1000 rate.",
        "numerator": "Distinct completed orders — COUNT(DISTINCT oms_alnum_request_id), completion_date half-open [lo, hi+1)",
        "denominator": "",  # it IS the denominator of record; rendered as an absolute count
        "exclusions": "transaction_type != 'interlab_transfer' — inter-lab transfers are not customer orders (locked denominator rule). "
        + _EXCL_R42,
        "sql_literal": "COUNT(DISTINCT oms_alnum_request_id) WHERE transaction_type != 'interlab_transfer' [by completion_date]",
        "source_tables": [_TXN_LOGS],
        "grains": _GRAINS_ORDERS_NPS,
        "dimensions": ["city", "channel", "collection_mode", "hub", "specialist"],
        "divergences": [
            # METRIC-REGISTRY §Collisions C6
            "A second, non-canonical scorecard-derived orders basis exists in the refresher tracker (§Collisions C6). THIS is the denominator of record (TRANSACTION_LOGS); the two differ by about a percent.",
        ],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:324-338 `specialist-nps` (rule/SQL verbatim :327/:330)
        "metric_id": "specialist-nps",
        "display_name": "FieldSpecialist NPS",
        "family": "A",
        "display_order": 8,
        "rule": "Average FieldSpecialist NPS over surveys with a non-null NPS in the period. Aggregated weighted by survey count (sum of scores / count), never an average-of-averages.",
        "numerator": "Sum of NPS scores over surveys with a non-null NPS (rollups: SUM(nps × surveys))",
        "denominator": "nps-surveys — distinct survey events with a non-null NPS",
        "exclusions": _EXCL_NPS,
        "sql_literal": "AVG(CASE WHEN SPECIALIST_NPS IS NOT NULL THEN SPECIALIST_NPS END)  [per cell];  rollups = SUM(nps*surveys) / SUM(surveys)",
        "source_tables": [_SCORECARD, "nps.response_live"],
        "grains": _GRAINS_ORDERS_NPS,
        "dimensions": _DIMS_FULL,
        "divergences": [
            # METRIC-REGISTRY.md:338 Notes
            "The scale is 0–5 (mig 055 CHECK nps >= 0 AND nps <= 5), not 0–10 — any copy that says 'NPS out of 10' is wrong.",
        ],
        "unit": "score (0–5)",
        "precision": 2,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:342-355 `nps-detractors` (rule/SQL verbatim :345/:348)
        "metric_id": "nps-detractors",
        "display_name": "NPS detractors (NPS ≤ 3)",
        "family": "A",
        "display_order": 9,
        "rule": "Count of distinct survey events with FieldSpecialist NPS of 3 or lower.",
        "numerator": "Distinct survey events with SPECIALIST_NPS <= 3",
        "denominator": "",  # absolute; when shown as a rate, per 1000 orders-completed, never per survey
        "exclusions": _EXCL_NPS,
        "sql_literal": "COUNT(DISTINCT CASE WHEN SPECIALIST_NPS <= 3 THEN SPECIALIST_ID||'|'||REQUEST_ID END)",
        "source_tables": [_SCORECARD, "nps.response_live"],
        "grains": _GRAINS_ORDERS_NPS,
        "dimensions": _DIMS_FULL,
        "divergences": [
            # METRIC-REGISTRY.md:355 Notes + §Collisions C8
            "Golden Flow's G7 is per-1000 on the golden-flow denominator — a DIFFERENT completed-order count; the two are not reconciled to each other (§Collisions C8).",
        ],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:359-372 `nps-surveys` (rule/SQL verbatim :362/:365)
        "metric_id": "nps-surveys",
        "display_name": "NPS Surveys",
        "family": "A",
        "display_order": 10,
        "rule": "Count of distinct completed FieldSpecialist survey events with a non-null NPS in the period. Requires SPECIALIST_NPS IS NOT NULL (unlike VPP/MPP — you can't average or bucket a NULL NPS).",
        "numerator": "Distinct survey events with a non-null NPS",
        "denominator": "",
        "exclusions": _EXCL_NPS,
        "sql_literal": "COUNT(DISTINCT CASE WHEN SPECIALIST_NPS IS NOT NULL THEN SPECIALIST_ID||'|'||REQUEST_ID END) WHERE TASK_STATUS=3 AND DELETED_AT IS NULL",
        "source_tables": [_SCORECARD],
        "grains": _GRAINS_ORDERS_NPS,
        "dimensions": _DIMS_FULL,
        "divergences": [],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:376-385 `nps-response-rate` (rule/SQL :379/:380)
        "metric_id": "nps-response-rate",
        "display_name": "NPS response rate",
        "family": "A",
        "display_order": 11,
        "rule": "Surveys with a non-null NPS as a percentage of completed orders in the same period. Shown beside every survey-derived signal so a reader knows how thin the base is.",
        "numerator": "nps-surveys — distinct survey events with a non-null NPS",
        "denominator": _DEN_ORDERS,
        "exclusions": _EXCL_NPS,
        "sql_literal": "100.0 * nps-surveys / orders-completed",
        "source_tables": [_SCORECARD, _TXN_LOGS],
        "grains": _GRAINS_ORDERS_NPS,
        "dimensions": ["city", "channel", "collection_mode", "hub", "specialist"],
        "divergences": [],
        "unit": "percent",
        "precision": 1,
        "state_code": 2820,
    },
    # ── Family B — event lists and governance — METRIC-REGISTRY :389-471
    {
        # METRIC-REGISTRY.md:391-405 `painful-prick-events` (rule/SQL verbatim :394/:397)
        "metric_id": "painful-prick-events",
        "display_name": "Painful-prick events",
        "family": "B",
        "display_order": 1,  # R19 position 12; first in family B
        "rule": "One line per problem survey EVENT (SPECIALIST_ID, REQUEST_ID) — not one line per REQUEST_ID (2 different specialist on the same request are 2 rows). A problem = painful OR low-NPS OR multi-prick; low-NPS still requires SPECIALIST_NPS IS NOT NULL, painful/multi-prick do not. Shows both the survey CREATION date (column 'date' — the bucket/sort key, i.e. SPECIALIST_SCORECARD.CREATED_AT) and the task-completion date (column 'e_date' — SPECIALIST_SCORECARD.E_DATE, reference only) so the two can be compared per row.",
        "numerator": "Problem survey events — painful OR (SPECIALIST_NPS IS NOT NULL AND SPECIALIST_NPS <= 3) OR SPECIALIST_PRICK_COUNT = 'MoreThanTwo', one row per (SPECIALIST_ID, REQUEST_ID)",
        "denominator": "",  # an event list, not a rate
        "exclusions": _EXCL_SURVEY,
        "sql_literal": "WHERE painful OR (SPECIALIST_NPS IS NOT NULL AND SPECIALIST_NPS<=3) OR SPECIALIST_PRICK_COUNT='MoreThanTwo'  QUALIFY ROW_NUMBER() OVER (PARTITION BY REQUEST_ID, SPECIALIST_ID ORDER BY CREATED_AT DESC)=1  -- ORDER BY on survey creation time (CREATED_AT)",
        "source_tables": [_SCORECARD],
        "grains": ["week", "month", "custom", "rolling"],
        "dimensions": _DIMS_FULL,
        "divergences": [],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:421-438 `grooming-violations` (rule/SQL :424/:427-431)
        "metric_id": "grooming-violations",
        "display_name": "Grooming violations (Scheduler penalties)",
        "family": "B",
        "display_order": 2,
        "rule": "Count of active Scheduler penalty events with category = 'grooming' in the period, split by issue_type (FATAL · NON_FATAL · ATTITUDE · INTEGRITY). These are real audited violations, not a survey answer.",
        "numerator": "Active penalty.event rows with category = 'grooming', by issue_type",
        "denominator": "",  # absolute; per-member and per-1000 variants derive from it
        "exclusions": "is_active = true only; rows that failed emp_id resolution land in penalty.enrich_unmatched and are counted as unattributed, never dropped. "
        + _EXCL_R42,
        "sql_literal": "SELECT issue_type, COUNT(*) FROM penalty.event WHERE category = 'grooming' AND is_active = true AND penalty_date >= %(since)s AND penalty_date < %(until)s + 1 GROUP BY issue_type",
        "source_tables": [_PENALTY, "STAGING.PROD_DISPATCH_API.SPECIALIST_PENALTY"],
        "grains": ["week", "month", "custom", "rolling"],
        "dimensions": ["city", "hub", "specialist", "issue_type"],
        "divergences": [
            # METRIC-REGISTRY.md:438 Notes (M5) + §Collisions C1c
            "M5: this RETIRES nps.response.is_grooming_fail (a customer survey answer, appearance='No') as a grooming source; hubs/ranked still reads the survey proxy (§Collisions C1c).",
        ],
        "unit": "count",
        "precision": 0,
        "state_code": 2820,
    },
    # ── Family E — trainer incentives (deliberate divergence) — METRIC-REGISTRY :632-658
    {
        # METRIC-REGISTRY.md:634-657 `trainer-incentive-vpp-per-1000`
        # (rule :637-643; SQL predicate src/lib/voc_painful.py:54-60)
        "metric_id": "trainer-incentive-vpp-per-1000",
        "display_name": "VPP / 1000 — trainer incentive (VOC-verified)",
        "family": "E",
        "display_order": 1,
        "rule": "Painful-prick rate per 1000 completed orders where the numerator is the VoC team's vetted complaints, not the raw survey Wong-Baker answer. A row counts when Issue Identified is 'Painful prick' or 'Hematoma' and VOC Category is not 'Not A Complaint'. Survey-painful over-counts this by roughly 3× because VOC vets each one. Periods run 21st → 20th, not calendar months. This is not vpp-per-1000 and must never be labelled 'VPP' without the qualifier.",
        "numerator": "VOC-verified complaints — Issue Identified IN ('Painful prick','Hematoma'), VOC Category != 'Not A Complaint' (src/lib/voc_painful.py:54-60)",
        "denominator": _DEN_ORDERS + ", over the 21st→20th window",
        "exclusions": "'Not A Complaint' rows excluded by the VOC team's vetting; survey Wong-Baker answers are never counted here (deliberate divergence). "
        + _EXCL_R42,
        "sql_literal": "is_painful_complaint(issue, voc_category) := lower(issue) IN ('painful prick','hematoma') AND lower(voc_category) != 'not a complaint';  rate = voc_painful_count / orders-completed * 1000, both bucketed to the 21st→20th period",
        "source_tables": [_VOC_SHEET, _TXN_LOGS],
        "grains": ["trainer-period (21st→20th)"],  # only — not week, not month
        "dimensions": ["city"],
        "divergences": [
            "VOC-verified complaints, not survey Wong-Baker — never shares a chart, a column header or a sheet row with vpp-per-1000 (METRIC-REGISTRY §Family E).",
            "The numerator includes hematoma, so it overlaps hematoma-absolute; adding this metric to hematoma-per-1000 double-counts — the two never appear in the same total (§Collisions C7).",
            "Periods run 21st → 20th (trainer incentive periods), not calendar months.",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    # ── Family F — age segments (R14) — METRIC-REGISTRY :661-706
    # Stored ids use the repo spelling `paediatric` (R-15); METRIC-REGISTRY §F
    # headings spell `pediatric` — METRIC_ALIASES maps the inputs.
    {
        # METRIC-REGISTRY.md:679-686 `vpp-per-1000-pediatric`; segment rule
        # locked verbatim at METRIC-REGISTRY.md:141 (2026-08-18, mig 212 flags)
        "metric_id": "vpp-per-1000-paediatric",
        "display_name": "VPP / 1000 (pediatric)",
        "family": "F",
        "display_order": 1,  # R19 position 13 (asks 5–6: age rates follow the R19 floor)
        "rule": "vpp-per-1000 restricted to requests where ANY completed order has patient_age < 12. Both numerator and denominator are filtered; the denominator is pediatric orders, not all orders. A REQUEST is pediatric when ANY of its completed orders has patient age < 12 (locked 2026-08-18 — NOT the FieldSpecialist-360 UI's <18 tier; age is the PATIENT's, not the booker's).",
        "numerator": "vpp-per-1000 numerator restricted to paediatric requests (ANY completed order with patient_age < 12)",
        "denominator": "Completed paediatric orders — the same ANY-order age filter applied to the denominator",
        "exclusions": _EXCL_SURVEY
        + " Requests with no recorded patient age (~0.2%) are excluded from all three series, never folded into 'normal' (locked 2026-08-18).",
        "sql_literal": "age_seg = SELECT r.ALNUM_REQUEST_ID, MIN(o.PATIENT_AGE), MAX(o.PATIENT_AGE) FROM PROD_ORDER_DB.ORDERS o JOIN PROD_ORDER_DB.REQUESTS r ON o.REQUEST_ID=r.ID WHERE o.STATUS=6 AND o.PATIENT_AGE IS NOT NULL GROUP BY 1;  pediatric: MIN<12 · geriatric: MAX>=60",
        "source_tables": [
            _SCORECARD,
            "STAGING.PROD_ORDER_DB.ORDERS + REQUESTS",
            "customer_360.order_patient (patient_age raw)",
        ],
        "grains": _GRAINS_AGE,
        "dimensions": _DIMS_AGE,
        "divergences": [
            # METRIC-REGISTRY §Collisions C5
            "Three other pediatric cutoffs ship in production and are NOT this metric — /age-mix (<12, order grain), distribution_segment_* mat views, and mig 122's <18 age_bucket tier (§Collisions C5). v2 reads mig 212's generated request-grain flags only.",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:688-692 `vpp-per-1000-geriatric`
        "metric_id": "vpp-per-1000-geriatric",
        "display_name": "VPP / 1000 (geriatric)",
        "family": "F",
        "display_order": 2,  # R19 position 14
        "rule": "vpp-per-1000 restricted to requests where ANY completed order has patient_age >= 60. A family booking can be both pediatric and geriatric; the two series are not exclusive and do not sum to the total.",
        "numerator": "vpp-per-1000 numerator restricted to geriatric requests (ANY completed order with patient_age >= 60)",
        "denominator": "Completed geriatric orders — the same ANY-order age filter applied to the denominator",
        "exclusions": _EXCL_SURVEY
        + " Requests with no recorded patient age (~0.2%) are excluded from all three series (locked 2026-08-18).",
        "sql_literal": "age_seg CTE as vpp-per-1000-paediatric;  geriatric: MAX(PATIENT_AGE) >= 60",
        "source_tables": [
            _SCORECARD,
            "STAGING.PROD_ORDER_DB.ORDERS + REQUESTS",
            "customer_360.order_patient (patient_age raw)",
        ],
        "grains": _GRAINS_AGE,
        "dimensions": _DIMS_AGE,
        "divergences": [
            # METRIC-REGISTRY §Collisions C2
            "specialist.distribution_segment_* mat views use > 65 at order grain and a per-answered-survey rate basis — three divergences from the locked >= 60 request-grain rule; v2 must not read them (§Collisions C2).",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
    {
        # METRIC-REGISTRY.md:694-702 `vpp-per-1000-normal`
        "metric_id": "vpp-per-1000-normal",
        "display_name": "VPP / 1000 (neither pediatric nor geriatric)",
        "family": "F",
        "display_order": 3,
        "rule": "Requests that are neither pediatric nor geriatric. This is a residual, not a clinical category. It is not 'healthy', not 'standard', not 'adult'. Every label on screen, in the CSV header and in the sheet reads 'neither pediatric nor geriatric'.",
        "numerator": "vpp-per-1000 numerator restricted to requests that are neither pediatric nor geriatric",
        "denominator": "Completed orders in the residual segment — same filter on the denominator",
        "exclusions": _EXCL_SURVEY
        + " Requests with no recorded patient age (~0.2%) are excluded, never folded into this residual (locked 2026-08-18).",
        "sql_literal": "NOT (MIN(patient_age) < 12) AND NOT (MAX(patient_age) >= 60) on the same age_seg CTE",
        "source_tables": [
            _SCORECARD,
            "STAGING.PROD_ORDER_DB.ORDERS + REQUESTS",
            "customer_360.order_patient (patient_age raw)",
        ],
        "grains": _GRAINS_AGE,
        "dimensions": _DIMS_AGE,
        "divergences": [
            "Because pediatric and geriatric overlap and unaged requests are excluded, pediatric + geriatric + normal ≠ total — the three series never partition, and any surface must state it (METRIC-REGISTRY §Family F).",
        ],
        "unit": "per 1000 completed orders",
        "precision": 1,
        "state_code": 2820,
    },
)


def entries() -> list[dict[str, Any]]:
    """The definition entries, one dict per metric (pack/V2-DEFS/lld.md §2 field
    names exactly; `issue_count_open` is derived by the route, never stored
    here). Returns copies so no consumer can mutate the registry."""
    return [dict(e) for e in _ENTRIES]
