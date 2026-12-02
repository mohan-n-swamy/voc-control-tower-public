"""
Pydantic response models for specialist-360-api.

All specialist_id fields are int (maps to BIGINT in Postgres — verified
against 002_specialist_schema.sql line 12).

Per plan §5 + §6 response shapes.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict


class TrainingResolution(str, Enum):
    """Why a training list is empty — spec 215 Phase 1.

    An empty list is not one fact. Keeping these apart is the whole point:
    a blank that reads as "did no training" when it means "we could not find
    them" is a lie an associate can act on.
    """

    RESOLVED = "resolved"
    """The person was resolved. An empty results list genuinely means no training."""

    NOT_RESOLVED = "not_resolved"
    """No TrainingAcademy learner record resolves to this specialist_id. Says nothing about
    whether they trained — roughly 1 in 4 do not resolve today."""

    LOOKUP_FAILED = "lookup_failed"
    """The training service did not answer. Standing is unknown right now."""


# --------------------------------------------------------------------------- #
# Search                                                                        #
# --------------------------------------------------------------------------- #


class SearchResult(BaseModel):
    """Single FieldSpecialist in a search result list."""

    specialist_id: int
    name: str
    emp_id: Optional[str]
    hub_name: Optional[str]
    city_code: Optional[str]
    # TODO OV2: confirm stripe_level source — currently sourced from sub_function
    # which may be NULL for some FieldSpecialist. Replace with dedicated stripe_level
    # column + HR-CSV seed if sub_function is not the L1/L2/L3 grade.
    stripe_level: Optional[str]
    status: Optional[str]
    photo_url: Optional[str]
    match_score: Optional[float]
    # Person-link surfacing (mig 107). person_id collapses rejoin siblings;
    # rejoin_count is the total sibling specialist_ids under the same person_id
    # (including this row). 1 = singleton, ≥2 = rejoin history present.
    person_id: Optional[int] = None
    rejoin_count: Optional[int] = None
    # E1 search v3 enrichment pills (2026-05-17). All optional — populated
    # for searches that hit specialist.master; the LEFT JOIN to distribution_lifetime
    # mat view + hub_org.hub keeps singletons honest when stats aren't ready.
    tenure_days: Optional[int] = None
    nps_p50: Optional[float] = None
    vpp_per_1k_lifetime: Optional[float] = None
    total_draws_lifetime: Optional[int] = None
    is_hmo: Optional[bool] = None


class SearchResponse(BaseModel):
    """Response shape for GET /v1/specialist/_search."""

    query: Optional[str]
    matched_via: str
    count: int
    results: list[SearchResult]
    total: int = 0
    page: int = 1
    page_size: int = 50


# --------------------------------------------------------------------------- #
# Percentiles (own-distribution)                                                #
# --------------------------------------------------------------------------- #


class PercentileWindow(BaseModel):
    """Per-FieldSpecialist own-distribution percentiles for one time window.

    Note: `vpp_per_1k` from specialist.distribution_90d/lifetime was dropped from
    this response model 2026-05-12 (Mohan). The canonical VPP safety metric is
    now `SpecialistProfile.vpp_painful_per_1000_{90d,lifetime}` sourced from the
    dedicated tables (migrations 036 + 037). The underlying mat-view columns
    are kept (deeper refactor required to drop them) but no longer surfaced.
    """

    specialist_id: int
    window: str  # '90d' | 'lifetime'
    nps_p25: Optional[float]
    nps_p50: Optional[float]
    nps_p75: Optional[float]
    ontime_minutes_p25: Optional[float]
    ontime_minutes_p50: Optional[float]
    ontime_minutes_p75: Optional[float]
    ontime_pct: Optional[float]
    total_draws: Optional[int]
    refreshed_at: Optional[datetime]


# --------------------------------------------------------------------------- #
# Segment (pediatric / geriatric)                                               #
# --------------------------------------------------------------------------- #


class SegmentStats(BaseModel):
    """Segment statistics for one FieldSpecialist + segment + window."""

    specialist_id: int
    segment: str  # 'pediatric' | 'geriatric'
    window: str  # '90d' | 'lifetime'
    draws: Optional[int]
    vpp_pct: Optional[float]
    nps_avg: Optional[float]
    refreshed_at: Optional[datetime]


# --------------------------------------------------------------------------- #
# Violations (penalty.event)                                                    #
# --------------------------------------------------------------------------- #


class ViolationEvent(BaseModel):
    """Single violation row from penalty.event."""

    penalty_event_id: int
    specialist_id: int
    penalty_date: date
    category: str  # grooming | collection_sop | behavioural | inventory | store_handling
    issue_type: str  # FATAL | NON_FATAL | ATTITUDE | INTEGRITY
    reason: str
    points: Optional[int]
    penalty_rs: Optional[int]
    request_id: Optional[str]
    is_active: bool


class ViolationListResponse(BaseModel):
    """Paginated violation list for GET /v1/specialist/{id}/violations."""

    specialist_id: int
    total: int
    page: int
    page_size: int
    results: list[ViolationEvent]


# --------------------------------------------------------------------------- #
# Training                                                                      #
# --------------------------------------------------------------------------- #


class TrainingEvent(BaseModel):
    """Single training event from training.event."""

    training_event_id: int
    specialist_id: int
    course_id: str
    course_name: str
    course_kind: str  # course | roleplay | coach | assessment | activity | recertification
    status: str  # assigned | in_progress | completed | overdue | failed
    assigned_at: Optional[datetime]
    completed_at: Optional[datetime]
    posteval_score: Optional[float]
    next_refresher_at: Optional[date]


class TrainingListResponse(BaseModel):
    """Response for GET /v1/specialist/{id}/training.

    spec 215 Phase 1 (2026-08-14): `resolution` and `degraded` are now carried on
    the wire. Before this, an empty `results` meant three different things —
    "no training", "we could not resolve this person", and "the lookup failed" —
    and the UI could not tell them apart, so it rendered "No training records
    yet" for all three. Roughly one learner in four does not resolve, so that
    empty box was frequently a lie, shown to an associate deciding whether a
    complaint is a training gap.
    """

    specialist_id: int
    count: int
    results: list[TrainingEvent]
    resolution: TrainingResolution = TrainingResolution.RESOLVED
    degraded: bool = False


class TrainingTabResponse(BaseModel):
    """FieldSpecialist 360 training-tab intermediate (lld.md §10 name; maps LearnerProfileResponse).

    Built from academy_api GET /v1/TrainingAcademy/learner/{employee_code} enrollments
    (lld.md §1.6). Projected to TrainingListResponse for the public wire so
    E2Profile / SpecialistTrainingResponse keep working without a frontend change.
    """

    specialist_id: int
    employee_code: str
    completion_pct: float = 0.0
    enrollments_completed: list[dict] = []
    enrollments_in_progress: list[dict] = []
    enrollments_not_started: list[dict] = []
    last_synced_at: Optional[datetime] = None
    degraded: bool = False  # True when academy_api unreachable / non-200
    resolution: TrainingResolution = TrainingResolution.RESOLVED
    results: list[TrainingEvent] = []  # legacy projection for TrainingListResponse

    def to_list_response(self) -> "TrainingListResponse":
        # spec 215: resolution and degraded must survive the projection. They
        # used to be dropped here, which is why the UI could not tell "no
        # training" from "not resolved".
        return TrainingListResponse(
            specialist_id=self.specialist_id,
            count=len(self.results),
            results=self.results,
            resolution=self.resolution,
            degraded=self.degraded,
        )


# --------------------------------------------------------------------------- #
# Feedback picks                                                                #
# --------------------------------------------------------------------------- #


class FeedbackPick(BaseModel):
    """LLM-picked best or worst feedback quote from specialist.feedback_pick."""

    feedback_pick_id: int
    specialist_id: int
    kind: str  # 'best' | 'worst'
    quote: str
    request_id: Optional[str]
    nps_score: Optional[int]
    feedback_date: Optional[date]
    picked_by_model: str


class FeedbackListResponse(BaseModel):
    """Response for GET /v1/specialist/{id}/feedback."""

    specialist_id: int
    kind: Optional[str]
    count: int
    results: list[FeedbackPick]


# --------------------------------------------------------------------------- #
# Draws (completed scorecard rows)                                              #
# --------------------------------------------------------------------------- #


class DrawSummary(BaseModel):
    """One completed draw row from specialist.scorecard (request_id grain)."""

    request_id: str
    specialist_id: int
    patient_name: Optional[str]
    scheduled_at: Optional[datetime]
    arrived_time: Optional[datetime]
    vpp_pain_flag: Optional[bool]
    created_at_sf: Optional[datetime]


class DrawListResponse(BaseModel):
    """Paginated response for GET /v1/specialist/{id}/draws."""

    specialist_id: int
    total: int
    page: int
    page_size: int
    results: list[DrawSummary]


# --------------------------------------------------------------------------- #
# Identity card (subset of specialist.master)                                       #
# --------------------------------------------------------------------------- #


class SpecialistIdentity(BaseModel):
    """Core identity fields for the 360 header card.

    PII-A pass-2 fix 2026-05-14: mobile_number, dob, address_line, hmo_email
    REMOVED from this model. _fetch_identity now returns mobile_last4 (4 digits)
    + dob_year (year only). Full PII via POST /v1/specialist/{id}/reveal-pii
    (audit-logged). Default-payload PII surface eliminated.
    """

    specialist_id: int
    emp_id: Optional[str]
    name_canonical: str
    mobile_last4: Optional[str] = None  # last 4 digits only
    photo_url: Optional[str]
    dob_year: Optional[int] = None  # year only, not full date
    doj: Optional[date]
    # OV2: sub_function used as stripe_level proxy — verify with Mohan
    stripe_level: Optional[str]
    # hub_id added 2026-05-12; default None so older cached payloads
    # (which lack the key) still deserialize without ValidationError.
    hub_id: Optional[int] = None
    hub_name: Optional[str]
    city_code: Optional[str]
    shift_name: Optional[str]
    employment_type: Optional[str]
    status: str
    leaver_date: Optional[date]  # conditional — hidden when status='active'
    address_city: Optional[str]  # coarse-geo OK; street-level removed
    address_state: Optional[str]
    hmo_name: Optional[str]
    # hmo_email removed — operator-PII; use /reveal-pii if needed


# --------------------------------------------------------------------------- #
# Full profile (from specialist.profile_cache or live compute)                      #
# --------------------------------------------------------------------------- #


class SpecialistProfile(BaseModel):
    """Full 360 profile — identity + percentiles + draw counts."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    identity: SpecialistIdentity
    percentiles_90d: Optional[PercentileWindow]
    percentiles_lifetime: Optional[PercentileWindow]
    draw_count_90d: Optional[int]
    draw_count_lifetime: Optional[int]
    # Safety metric — VPP painful pricks per 1000 orders, rolling 90d.
    # Locked Mohan 2026-05-12: painful = inverted scores 1+2+3 (HurtsWorst,
    # HurtsWholeLot, HurtsEvenMore); denominator = completed orders
    # (TASK_STATUS=3) in the same window. NULL = no draw activity in 90d.
    # Source: specialist.vpp_painful_per_1000_90d (migration 036, table refreshed
    # nightly by vpp_painful_per_1000_sync worker).
    # Default None preserves backward-compat with cached payloads pre-036.
    vpp_painful_per_1000_90d: Optional[float] = None
    vpp_painful_count_90d: Optional[int] = None
    vpp_orders_completed_90d: Optional[int] = None
    # Lifetime sibling — same metric, no date filter on the denominator.
    # Added Mohan 2026-05-12 19:12 alongside the 30d-drop decision; sourced
    # from specialist.vpp_painful_per_1000_lifetime (migration 037). Refreshed
    # nightly by the same worker via --window lifetime.
    vpp_painful_per_1000_lifetime: Optional[float] = None
    vpp_painful_count_lifetime: Optional[int] = None
    vpp_orders_completed_lifetime: Optional[int] = None
    # Field selection: remaining panels returned only when requested
    violations: Optional[list[ViolationEvent]] = None
    training: Optional[list[TrainingEvent]] = None
    feedback: Optional[list[FeedbackPick]] = None


# --------------------------------------------------------------------------- #
# Draw drill-down (/v1/draw/{request_id})                                       #
# --------------------------------------------------------------------------- #


class DrawDrillDown(BaseModel):
    """Full drill-down for one request_id — scorecard + patient + NPS + complaints."""

    request_id: str
    specialist_id: Optional[int]
    patient_name: Optional[str]
    patient_number: Optional[str]  # PII-gated
    scheduled_at: Optional[datetime]
    arrived_time: Optional[datetime]
    vpp_pain_flag: Optional[bool]
    vpp_scale_value: Optional[int]
    nps_score: Optional[int]
    nps_comment: Optional[str]
    voc_complaint_count: int  # count of voc.complaint rows for this request_id
    specialist_name: Optional[str]
    specialist_hub: Optional[str]


# --------------------------------------------------------------------------- #
# Bulk profile                                                                  #
# --------------------------------------------------------------------------- #


class BulkProfileItem(BaseModel):
    """Lightweight profile entry for bulk fan-in (leaderboard use)."""

    specialist_id: int
    name_canonical: str
    hub_name: Optional[str]
    city_code: Optional[str]
    stripe_level: Optional[str]
    status: Optional[str]
    photo_url: Optional[str]
    total_draws_90d: Optional[int]
    ontime_pct: Optional[float]
    nps_p50: Optional[float]


class BulkProfileResponse(BaseModel):
    """Response for GET /v1/specialist/_bulk."""

    count: int
    results: list[BulkProfileItem]


# --------------------------------------------------------------------------- #
# PII reveal                                                                    #
# --------------------------------------------------------------------------- #


class PiiRevealRequest(BaseModel):
    """Body for POST /v1/specialist/{id}/reveal-pii."""

    field: str  # 'phone' | 'aadhaar' | 'address'
    request_id_context: Optional[str] = None  # optional: which case triggered reveal


class PiiRevealResponse(BaseModel):
    """Response for POST /v1/specialist/{id}/reveal-pii."""

    field: str
    value: str


# --------------------------------------------------------------------------- #
# Leaderboard — Best / Worst 10 cards for V2 E1 search page                     #
# Spec: docs/ui-kits/specialist-360-design-handover/L2-spec.html §10                #
# Plan: docs/plans/specialist_360-leaderboard-spec.md                               #
# --------------------------------------------------------------------------- #


class LeaderboardCard(BaseModel):
    """One row of the leaderboard. Card-content contract per L2 §10.6."""

    rank: int  # 1..limit (row position)
    specialist_id: int  # BIGINT PK from specialist.master
    emp_id: Optional[str]  # preferred deep-link contract
    name: str  # name_canonical from specialist.master
    hub_name: Optional[str]  # "BLR-EastHub" style
    city_code: Optional[str]  # "BLR" / "HYD" / "DEL" / "MUM"
    metric_value: Optional[float]  # vpp_per_1000 OR nps_p50 per metric param
    draws_in_window: int  # total_draws_{window} from distribution mat view
    surveys_in_window: int  # NPS responses (completed, scored) in window
    doj: Optional[date]  # ISO date (operator metadata, not PII)
    tenure_label: Optional[str]  # "2y 4m" via tenure_human_readable()


class LeaderboardResponse(BaseModel):
    """Response for GET /v1/specialist/_leaderboard.

    sparse_floor_draws is always 100 in v1. UI consumers can rely on this
    when surfacing empty-state copy.
    """

    metric: str  # 'vpp_per_1000' | 'nps_p50'
    window: str  # '90d' | 'lifetime'
    kind: str  # 'best' | 'worst'
    limit: int  # 5 | 10
    sparse_floor_draws: int  # always 100 in v1
    count: int
    results: list[LeaderboardCard]
