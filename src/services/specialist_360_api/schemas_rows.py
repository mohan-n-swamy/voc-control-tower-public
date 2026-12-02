"""Wire types for GET /v1/rows (spec 217 V2-RAW, pack lld §2).

Field names are verbatim from ENTITY-MODEL §30 / the V2-RAW slice lld §2. The
ONLY patient-contact field any of these models carries is `patient_number_masked`;
an unmasked patient number has no field here, on purpose (GOV-2).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel


class RowContext(BaseModel):
    """The echo — what this list was opened from. Values only, no prose (R43)."""

    metric_id: str
    metric_label: str
    definition_url: str
    side: Literal["numerator", "denominator"]
    scope: str
    scope_label: str
    period_type: str
    period_start: date
    period_end: Optional[date]
    period_label: str
    filters_applied: dict[str, Any]
    saved_filter: Optional[str]
    is_provisional: bool
    as_of: Optional[datetime]
    test_excluded: dict[str, int]
    sentence_slots: dict[str, Any]
    numerator_n: int
    denominator_n: int


class EnrichedRow(BaseModel):
    # Event
    request_id: str
    alnum_request_id: Optional[str]
    created_at: datetime
    completed_at: Optional[datetime]
    e_date: date
    # FieldSpecialist
    specialist_id: int
    emp_id: Optional[str]
    name: str
    tenure_months: Optional[int]
    doj: Optional[date]
    # Placement
    hub_id: Optional[int]
    hub_name: Optional[str]
    city: Optional[str]
    channel: Optional[str]
    collection_type: Optional[str]
    # Leadership
    hmo_name: Optional[str]
    hmo_emp_id: Optional[str]
    area_manager_name: Optional[str]
    area_manager_emp_id: Optional[str]
    # Signal
    nps: Optional[int]
    needle_prick_experience: Optional[str]
    prick_count: Optional[str]
    is_painful: bool
    is_mpp: bool
    nps_lte3: bool
    is_hematoma: Optional[bool]
    feedback_comment: Optional[str]
    # Patient
    patient_age: Optional[int]
    patient_age_min: Optional[int]
    patient_age_max: Optional[int]
    age_segment: Optional[str]
    is_paediatric: Optional[bool]
    is_geriatric: Optional[bool]
    # Governance
    grooming_violation_count: int
    penalty_issue_type: Optional[str]
    # Complaint
    voc_case_id: Optional[int]
    case_status: Optional[str]
    # Cohort
    cohort_name: Optional[str]
    wave: Optional[str]
    trained_at: Optional[date]
    in_cohort_at_event_time: Optional[bool]
    # PII — the ONLY patient-contact field the endpoint ever returns
    patient_number_masked: Optional[str]
    row_state_code: int
    row_state_alias: str


class SavedFilter(BaseModel):
    key: str
    label: str
    wire_state: Literal["live", "needs_live_wire"]
    reason: Optional[str] = None


class DegradedInfo(BaseModel):
    state_code: int
    state_alias: str
    message: str
    partitions: list[date]


class RowsResponse(BaseModel):
    context: RowContext
    rows: list[EnrichedRow]
    total_rows: int
    page: int
    page_size: int
    saved_filters: list[SavedFilter]
    degraded: Optional[DegradedInfo]
    superseded_note: Optional[str]
    inactive_note: Optional[str]


class ExportLogBody(BaseModel):
    kind: Literal["png"]
    purpose: Literal["capacity review", "grievance", "audit"]
    metric_id: str
    side: Literal["numerator", "denominator"]
    scope: str
    period_label: str
    filters: str = ""
