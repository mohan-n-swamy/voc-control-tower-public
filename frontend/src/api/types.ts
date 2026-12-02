/** Leaderboard — GET /specialist-360/v1/specialist/_leaderboard */
export interface LeaderboardCard {
  rank: number
  specialist_id: number
  emp_id: string | null
  name: string
  hub_name: string | null
  city_code: string | null
  metric_value: number | null
  draws_in_window: number
  surveys_in_window: number
  doj: string | null
  tenure_label: string | null
}

export interface LeaderboardResponse {
  metric: string
  window: string
  kind: string
  limit: number
  sparse_floor_draws: number
  count: number
  results: LeaderboardCard[]
}

/** WBR Summary — GET /voc-complaints/v1/metrics/wbr-summary-top-cats */
export interface TopCatsResponse {
  rows: { voc_category: string; complaint_count: number }[]
  window: { since: string; until: string }
  count: number
}

/** WBR Summary — GET /voc-complaints/v1/metrics/wbr-summary-top-subs */
export interface TopSubsResponse {
  rows: { voc_subcategory: string; complaint_count: number }[]
  window: { since: string; until: string }
  count: number
}

/** WBR Defects — GET /voc-complaints/v1/metrics/wbr-defects */
export interface DefectsResponse {
  rows: { week_start_ist: string; defects: number }[]
  window: { since: string; until: string }
  count: number
}

/** DPMO matrix — GET /voc-complaints/v1/metrics/dpmo-cat-channel-matrix */
export interface DpmoCell {
  num: number
  orders: number | null
  ratio: number | null
}

export interface CatChannelMatrixResponse {
  weeks: number
  categories: string[]
  channels: string[]
  // Wire shape: matrix[channel][category] -> { num, orders, ratio }.
  // (Old TS type said `cells: [...]` — that wire shape never shipped from
  // the backend; the live endpoint returns nested dicts. Verified
  // 2026-05-17 against voc-ct-voc-complaints :8019.)
  matrix: Record<string, Record<string, { num: number; orders: number | null; ratio: number | null }>>
  meta: Record<string, unknown>
}

/** MBR KPI row — GET /voc-complaints/v1/metrics/mbr/kpi-row */
export interface MbrKpiRowResponse {
  total_complaints: number
  total_orders: number
  overall_dpmo: number | null
  avg_nps: number | null
  p90_tat_hours: number | null
  window: { since: string; until: string }
}

/** MBR dashboard fan-out — GET /voc-complaints/v1/metrics/mbr/dashboard */
export interface MbrDashboardResponse {
  filter: Record<string, unknown>
  record_count: number
  by_category: Record<string, number> | null
  by_subcategory: Record<string, number> | null
  by_city: Record<string, number> | null
  by_channel: Record<string, number> | null
  by_source: Record<string, number> | null
  dpmo_by_category: Record<string, number | null> | null
  top10_subcats: { name: string; count: number; mom_pct?: number | null; share?: number | null }[] | null
  top_issue_by_city: Record<string, { subcat: string; count: number }> | null
  monthly_trend: { month: string; count: number }[] | null
  meta: Record<string, unknown>
}

/** FieldSpecialist profile — GET /specialist-360/v2/specialist/{id}/profile
 *
 * 2026-05-17 — type rewritten to match the actual wire shape (verified
 * 2026-05-17 against voc-ct-specialist-360 :8006). The previous flat
 * declaration left consumers reading `r.stats['90d'].nps_avg` which is
 * undefined; the real path is `r.stats['90d'].nps.nps_avg`.
 */
export interface SpecialistStats {
  window: string
  // Top-level derived rates — these DO ship at this level.
  vpp_per_1k_orders: number | null
  vpp_painful_per_1000: number | null
  vpp_painful_count: number | null
  vpp_draws: number | null
  multi_prick_per_1k_orders: number | null
  extreme_multi_prick_per_1k_orders: number | null
  multi_prick_per_1k_surveys: number | null
  // Nested sub-stats.
  nps: {
    nps_count: number
    nps_avg: number | null
    bad_nps_count: number
    painful_count: number
    grooming_fail_count: number
    multi_prick_count: number
    extreme_multi_prick_count: number
    vpp_per_1k: number | null
  } | null
  journey: {
    journey_count: number
    draws_completed: number
    arrival_delay_p50: number | null
    ontime_pct: number | null
  } | null
  penalty: {
    active_count: number
    voided_count: number
    active_rs: number
    active_points: number
  } | null
  reschedule: {
    system_request_count: number
    customer_request_count: number
    system_pct: number | null
    customer_pct: number | null
  } | null
}

/** /specialist-360/v1/specialist/{id}/training response. Verified live 2026-05-17. */
export interface SpecialistTrainingWireRow {
  training_event_id: number
  specialist_id: number
  course_id: string
  course_name: string
  course_kind: string         // 'refresher' | 'core' | 'recertification' | ...
  status: string              // 'unknown' | 'completed' | 'overdue' | ...
  assigned_at: string | null
  completed_at: string | null
  posteval_score: number | null
  next_refresher_at: string | null
}
/** Why a training list is empty (spec 215 Phase 1, 2026-08-14).
 *  An empty `results` used to mean three different things at once. It does not
 *  any more — a blank that reads as "did no training" when it means "we could
 *  not find them" is a lie an associate can act on. */
export type TrainingResolution = 'resolved' | 'not_resolved' | 'lookup_failed'

export interface SpecialistTrainingResponse {
  specialist_id: number
  count: number
  results: SpecialistTrainingWireRow[]
  /** Absent on responses from a pre-spec-215 backend — treat as 'resolved'. */
  resolution?: TrainingResolution
  degraded?: boolean
}

/** /specialist-360/v1/specialist/{id}/violations response.
 *  Live shape verified 2026-05-17 against voc-ct-specialist-360 :8006. */
export interface SpecialistViolationWireRow {
  penalty_event_id: number
  specialist_id: number
  penalty_date: string | null     // date-only ISO ("2025-12-28")
  category: string
  issue_type: string              // 'FATAL' | 'NON_FATAL' | 'INTEGRITY' | …
  reason: string
  points: number | null
  penalty_rs: number | null
  request_id: string | null
  is_active: boolean
}
export interface SpecialistViolationsResponse {
  specialist_id: number
  total: number
  page: number
  page_size: number
  results: SpecialistViolationWireRow[]
}

/** Case-scoped CR8 violation buckets returned by
 *  /voc-complaints/v1/voc/case/{id}/specialist-violations. */
export interface SpecialistViolationItem {
  date?: string | number | null
  label?: string | null
  ref?: string | number | null
}
export interface SpecialistViolationBucket {
  count?: number | null
  error?: string | null
  items?: SpecialistViolationItem[] | null
}
export interface SpecialistViolationsResp {
  specialist_id?: number | null
  window_days?: number | null
  buckets?: {
    sop?: SpecialistViolationBucket | null
    vpp_painful_proxy?: SpecialistViolationBucket | null
    mpp_grooming?: SpecialistViolationBucket | null
    bad_behaviour?: SpecialistViolationBucket | null
    penalties?: SpecialistViolationBucket | null
  } | null
}

export interface CustomerHistoryResp {
  customer_id: number | null
  prior_cases: {
    voc_case_id: number
    received_at: string
    source: string
    voc_category: string | null
    pipeline_status: string
  }[]
  fd_tickets: {
    freshdesk_ticket_id: string | number
    fd_subject: string | null
    status: string | null
    fd_created_at: string
  }[] | null
  contributors: {
    actor: string
    actions: number
    last_touch: string
  }[]
  counts: {
    prior_cases: number
    fd_tickets: number | null
    contributors: number
  }
  degraded: string[]
}

export interface SpecialistProfileResponse {
  identity: {
    specialist_id: number; emp_id: string | null; name_canonical: string
    mobile_last4: string | null; photo_url: string | null
    // 2026-05-17 B38 — un-strip specialist mobile + hmo_email per
    // ~/.claude/projects/.../memory/feedback_hmo_email_not_pii.md
    // (FieldSpecialist mobile + hmo_email = internal business info, NOT PII).
    // Backend `composition_v2._identity_row` re-exposes these; until that
    // ships these will be null on the wire and UI falls back to mobile_last4.
    mobile_number: string | null
    hmo_name: string | null
    hmo_email: string | null
    dob_year: number | null
    doj: string | null; leaver_date: string | null
    status: string; is_deleted: boolean; tenure_days: number | null
    persona_raw: string | null
  }
  role_type: string
  hub: { hub_name: string | null; city_code: string | null; is_hmo: boolean | null }
  roster: { last_rostered_date: string | null; days_since: number | null; is_off: boolean | null; shift_tags: string | Record<string, boolean> | null } | null
  stats: { '30d': SpecialistStats; '90d': SpecialistStats; lifetime: SpecialistStats }
  quotes: {
    // Wire keys are `best_3` / `worst_3` (top 3 picks) — see
    // composition_v2.py:_quotes(). Keep this contract aligned across all
    // wire-consuming surfaces; renaming the wire risks breaking nps API too.
    best_3: { nps: number; feedback_comments: string | null; request_id: string | null; completed_at: string }[]
    worst_3: { nps: number; feedback_comments: string | null; request_id: string | null; completed_at: string }[]
  }
  /** Rejoin / multi-employment history — sibling specialist_ids under same
   *  person_id (mig 107, deterministic mobile+name+city collapse). Empty
   *  array when the FieldSpecialist is a singleton (no prior employments). Ordered
   *  by DOJ desc. */
  prior_employments: {
    specialist_id: number
    emp_id: string | null
    name_canonical: string
    doj: string | null
    leaver_date: string | null
    hub_id: number | null
    hub_name: string | null
    city_code: string | null
    sub_function: string | null
    employment_type: string | null
    status: string | null
  }[]
}

/** 3-bucket patient-age mix — GET /v1/specialist/{id}/age-mix?window=lifetime|90d
 *  Source-of-truth direct from Snowflake SPECIALIST_SCORECARD (bypasses the broken
 *  mat-view path that was 99.7% incomplete for E592). Cached 1h server-side. */
export interface SpecialistAgeMixBucket {
  bucket: 'child' | 'adult' | 'senior'
  draws: number
  nps_avg: number | null
  vpp_per_1k: number | null
}
export interface SpecialistAgeMixResponse {
  specialist_id: number
  window: 'lifetime' | '90d'
  refreshed_at: string
  /** Total ORDERS rows = total draws (1 ORDERS row = 1 draw per Mohan's spec).
   *  This is the canonical denominator for VPP/1k — the chip + VPP wire here. */
  total_orders: number
  /** Painful prick count over the same ORDERS-joined draws. */
  painful_count: number
  /** painful_count / total_orders * 1000 — pre-computed server-side for chip. */
  vpp_per_1k_orders: number | null
  buckets: SpecialistAgeMixBucket[]
}

/** Pediatric / geriatric segment stats — GET /v1/specialist/{id}/segments?segment=...&window=...
 *  LEGACY (replaced by /age-mix); returns 404 when no data. */
export interface SpecialistSegmentResponse {
  specialist_id: number
  segment: 'pediatric' | 'geriatric'
  window: '90d' | 'lifetime'
  draws: number | null
  vpp_pct: number | null   // 0-100 percent of segment draws that were painful
  nps_avg: number | null
  refreshed_at: string | null
}

/** WBR Grid — GET /voc-complaints/v1/metrics/wbr-grid */
export interface WBRMetricRow {
  name: string; owner: string; target: string
  rag_dir: 'low' | 'high'; green: number; amber: number
  weeks: (number | null)[]; months: (number | null)[]
  live: boolean
}

export interface WBRGridResponse {
  metrics: WBRMetricRow[]
  weeks_count: number; months_count: number
  meta: { live_cards: number; fixture_cards: number; orders_available: boolean }
}

/** Training WBR — GET /voc-complaints/v1/metrics/training-wbr */
export interface TrainingModuleRow {
  name: string; completed: number; total: number; pct: number
}
export interface TrainingWBRResponse {
  total_specialists: number
  overall_completion_pct: number
  specialists_with_any_completion: number
  modules: TrainingModuleRow[]
}

/** TAT — GET /voc-complaints/v1/metrics/tat */
export interface TatWeekRow {
  week_start_ist: string
  resolved_count: number
  p50_hours: number | null
  p90_hours: number | null
  sla_pct_24h: number | null
}

export interface TatResponse {
  rows: TatWeekRow[]
  window: { since: string; until: string }
  count: number
}

/** Case full — GET /voc-complaints/v1/voc/case/{id}/full */
export interface CustomerPromiseItem {
  /** Preserve forward-compatible fields when the whole JSONB array is PATCHed. */
  [key: string]: unknown
  type: string
  description: string
  /** Legacy Section 13 shape; kept in sync with description on write. */
  text?: string
  amount: number | null
  sla_hours: number | null
  due_at: string | null
  status: string
  delivered_at: string | null
}

export type CapaDepartment = 'Logistics' | 'Lab' | 'Phlebotomy' | 'Tech' | 'Billing' | 'Other'
export type CapaRootCauseDepth = 'SURFACE' | 'OPERATIONAL' | 'SYSTEMIC'
export type CapaExportState = 'pending' | 'delivering' | 'retry' | 'delivered' | 'dead'
export type CapaPhaseGroup = 'IDENTIFY' | 'INVESTIGATE' | 'FIVE_WHYS' | 'ACTIONS' | 'VERIFY'
export type CapaNormalizedStatus = 'DRAFT' | 'IN_PROGRESS' | 'AWAITING_VERIFY' | 'CLOSED' | 'REOPENED'

export interface CapaExportRequest {
  department: CapaDepartment
  is_systemic: boolean
  corrective_action_taken: string
  preventive_action_proposed: string | null
  root_cause_draft: string | null
  root_cause_depth: CapaRootCauseDepth | null
  supporting_evidence_links: string[]
  transcript_url: string | null
  recording_url: string | null
  capa_owner_email: string
  capa_due_date: string
  customers_affected: number
  monetary_impact: number | null
  sla_breaches: string
  iap_action_applied: string | null
  penalty_points_applied: number | null
  auto_export_capa: boolean
}

export interface CapaExportStatus {
  state: CapaExportState
  idempotency_key: string
  payload_hash: string
  attempts: number
  next_attempt_at: string | null
  last_error: string | null
  requested_at: string
  delivered_at: string | null
}

export interface CapaLink {
  capa_id: string
  capa_number: string
  capa_url: string
  linked_at: string
  remote_updated_at: string | null
}

export interface CapaActionItem {
  id: string
  type: string
  action: string
  owner_name: string | null
  due_date: string | null
  closed_date: string | null
  evidence_link: string | null
  status: string
  [key: string]: unknown
}

export interface CapaSnapshot {
  contract_version: 'voc-capa-bridge.v1'
  capa_id: string
  capa_number: string
  native_status: string
  status: CapaNormalizedStatus
  native_phase: string
  phase_group: CapaPhaseGroup
  review_mode: 'GUIDED' | 'QUICK_FILL'
  author_name: string | null
  due_date: string | null
  updated_at: string
  action_items: CapaActionItem[]
  [key: string]: unknown
}

export interface CapaReadResponse {
  voc_case_id: number
  linked: boolean
  delivery_enabled: boolean
  delivery_message: string
  export: CapaExportStatus | null
  link: CapaLink | null
  snapshot: CapaSnapshot | null
  snapshot_stale: boolean
  snapshot_age_seconds: number | null
  snapshot_synced_at: string | null
  snapshot_error: string | null
  snapshot_error_at: string | null
  fallback_available: boolean
  fallback_queued: boolean
}

export interface CapaExportResponse {
  voc_case_id: number
  replayed: boolean
  delivery_enabled: boolean
  delivery_message: string
  export: CapaExportStatus
  link: CapaLink | null
}

export interface CapaRetryResponse {
  voc_case_id: number
  retried: boolean
  delivery_enabled: boolean
  delivery_message: string
  export: CapaExportStatus
}

export interface CapaFallbackResponse {
  voc_case_id: number
  enqueued: boolean
  fallback_queued: true
  capa_handoff_id: string
  target_tab: 'pending_capa'
}

export interface CasePanel {
  case: {
    voc_case_id: number
    source_pk: string
    source: string
    complaint_source_label?: string | null
    voc_category: string | null
    voc_subcategory: string | null
    summary: string | null
    pipeline_status: string
    assigned_to: string | null
    received_at: string
    city: string | null
    channel: string | null
    request_id: string | null
    nps_score?: number | null
    fatal_flag?: boolean | null
    error_flag?: boolean | null
    investigation_notes?: string | null
    corrective_action?: string | null
    preventive_action?: string | null
    immediate_corrective_action?: string | null
    rca_complete_at?: string | null
    rca_disposition?: 'rca_sufficient' | 'needs_detailed_capa' | null
    sheet_presence?: 'writer' | 'manual' | 'absent' | null
    request_id_source?: string | null
    capa_summary?: string | null
    clarity_verdict?: string | null
    capa_department?: CapaDepartment | null
    capa_is_systemic?: boolean | null
    capa_root_cause_draft?: string | null
    capa_root_cause_depth?: CapaRootCauseDepth | null
    capa_supporting_evidence_links?: string[] | null
    capa_owner_email?: string | null
    capa_due_date?: string | null
    capa_customers_affected?: number | null
    capa_monetary_impact?: number | null
    capa_sla_breaches?: string | null
    capa_iap_action_applied?: string | null
    capa_penalty_amount_inr?: number | null
    capa_penalty_points_applied?: number | null
    capa_evidence_excerpt?: string | null
    capa_auto_export?: boolean | null
    capa_corrective_action_captured_at?: string | null
    customer_promised?: string | null
    customer_promise_items?: CustomerPromiseItem[] | null
  }
  customer_nps_history?: {
    nps_scores: { received_at: string; nps_score: number }[]
    avg_nps: number | null
    order_count: number
  } | null
  freshdesk_recent?: {
    ticket_id: string; created_at: string; subject: string | null
    status: string | null; resolved_at: string | null
  }[] | null
  specialist_360?: {
    identity?: {
      specialist_id?: number; emp_id?: string; name_canonical?: string
      status?: string; doj?: string | null
    } | null
    recent_violations?: { date?: string; category?: string; issue?: string; points?: number; request_id?: string }[]
    training_history?: { name?: string; kind?: string; status?: string; score?: number | null; date?: string }[]
    recent_nps?: {
      request_id?: string
      nps?: number
      feedback_comment?: string | null
      comment?: string | null
      created_on?: string
      specialist_name?: string | null
      hub_name?: string | null
      is_painful?: boolean
      is_multi_prick?: boolean
      is_grooming_fail?: boolean
      // raw survey block (actual values as answered)
      needle_prick_experience?: string | null
      prick_count?: string | null
      single_needle_prick?: string | null
      prick?: string | null
      appearance?: string | null
      navigation?: string | null
      experience?: string | null
    }[]
  } | null
  customer_360?: {
    customer?: {
      customer_id?: number | null
      customer_name?: string | null
      mobile_last4?: string | null
      total_orders_seen?: number | null
      is_shared_mobile_flag?: boolean | null
      first_seen_at?: string | null
      last_seen_at?: string | null
    } | null
    recent_orders?: {
      request_id?: number | null
      age_bucket?: string | null
      city_code?: string | null
      test_count?: number | null
      order_amount_inr?: number | null
      order_created_at?: string | null
      order_completed_at?: string | null
    }[] | null
    order_patient?: unknown
  } | null
  request_journey?: {
    events?: {
      request_id?: string
      request_created_at?: string | null
      specialist_assigned_at?: string | null
      specialist_started_at?: string | null
      arrived_at?: string | null
      collection_completed_at?: string | null
      sample_dropped_at?: string | null
      lab_received_at?: string | null
      first_report_generated_at?: string | null
      first_report_delivered_at?: string | null
    }[]
    raw_events?: {
      event_id?: number | string | null
      event_at?: string | null
      event_type?: string | null
      actor_name?: string | null
      from_value?: unknown
      to_value?: unknown
      source?: string | null
      source_row_id?: string | null
      hub_id?: string | null
      payload_text?: string | null
    }[]
  } | null
  actions?: unknown[]
  // 2026-05-18: §7 Failure Signals — anomalies derived server-side from
  // existing data (request_journey + specialist_360 + nps). Only fires when
  // a threshold is breached (e.g. delay ≥ 15min, reschedule ≥ 2). Empty
  // array = no anomalies detected (happy path).
  failure_signals?: {
    code: string
    severity: 'break' | 'warn' | 'info'
    label: string
    detail?: string | null
  }[]
  // 2026-05-18: §7 Scheduled-vs-Actual strip — per-milestone {sched, actual,
  // delta, severity}. Rendered as | (scheduled) + ● (actual) markers on a
  // time axis; dot right of bar = late. Pure derivation from request_journey.
  journey_sla_strip?: {
    milestone: string
    label: string
    scheduled_at?: string | null
    actual_at?: string | null
    delta_minutes?: number | null
    severity: 'green' | 'amber' | 'red' | 'pending'
  }[]

  // 2026-05-18 — canonical milestone signals from voc.case_signals (mig 114).
  // Source: docs/plans/case-failure-signals.md. Pre-computed sched+actual+delta
  // per milestone + UCID list + reschedule counts + payment captured boolean.
  case_signals?: {
    request_id: string
    request_id_numeric: number
    city: string | null
    specialist_id: number | null
    specialist_name: string | null
    nps: number | null
    sched_slot: string | null
    sched_first_report: string | null
    sched_final_report: string | null
    actual_booked: string | null
    actual_payment_captured: string | null
    actual_arrival: string | null
    actual_sample: string | null
    actual_lab_received: string | null
    actual_first_report: string | null
    actual_final_report: string | null
    delta_arrival_min: number | null
    delta_sample_min: number | null
    delta_first_report_min: number | null
    delta_final_report_min: number | null
    reschedules_internal: number
    reschedules_customer: number
    ucid_count: number
    payment_captured: boolean
    orders_count: number
    tests_count: number
    tests_status_6_count: number
    lab_ids: string[] | null
    ucids: {
      at: string
      ucid: string
      caller: string
      // Enriched from cdr.import_row (LEFT JOIN by cdr_call_id) when available.
      agent_name?: string | null
      agent_email?: string | null
      call_status?: string | null   // "Answered" | "Unanswered" | "Unknown"
      call_duration_s?: number | null
      talk_time_s?: number | null
      recording_url?: string | null
      has_transcript?: boolean
      has_summary?: boolean
      call_outcome?: string | null
      customer_sentiment?: string | null
      raw_text_redacted?: string | null
      transcript_duration_s?: number | null
      summary_text?: string | null
      key_issues?: string[] | null
    }[]
    reschedule_events_internal: { at: string; key: string }[]
    reschedule_events_customer: { at: string; key: string }[]
    meta: Record<string, unknown> | null
    synced_at: string
    last_actual_change_at: string | null
  } | null

  // §7 panel addition 2026-05-19 — all CDR rows for the case's customer
  // phone (not just UCID-anchored). Each row carries the call audio URL,
  // and when STT has run, the redacted transcript text for inline render.
  cdr_calls_by_phone?: {
    import_row_id: number
    cdr_call_id: string | null
    call_started_at: string | null
    call_duration_s: number | null
    talk_time_s: number | null
    call_status: string | null
    agent_name: string | null
    recording_url: string | null
    has_transcript: boolean
    raw_text_redacted: string | null
    transcript_duration_s: number | null
    has_summary: boolean
    call_outcome: string | null
    customer_sentiment: string | null
    summary_text: string | null
  }[] | null
  linkages?: {
    capa_bridge?: CapaReadResponse | null
    [key: string]: unknown
  } | null
}

/** Kanban — GET /voc-complaints/v1/voc/kanban */
export interface KanbanCase {
  voc_case_id: number
  source_pk: string
  source: string
  voc_category: string | null
  pipeline_status: string
  assigned_to: string | null
  received_at: string
  summary: string | null
  city: string | null
  channel: string | null
  request_id: string | null
}

export interface KanbanColumn {
  count: number
  cases: KanbanCase[]
}

export interface KanbanResponse {
  new: KanbanColumn
  triaged: KanbanColumn
  investigating: KanbanColumn
  resolved: KanbanColumn
  closed_today: KanbanColumn
  reopened: KanbanColumn
}

/** DPMO heatmap — GET /voc-complaints/v1/metrics/dpmo-subcat-week-heatmap */
export interface HeatmapCell {
  voc_subcategory: string
  week_start_ist: string
  num: number
  orders: number | null
  ratio: number | null
}

export interface SubcatWeekHeatmapResponse {
  weeks: number
  subcategories: string[]
  cells: HeatmapCell[]
  meta: Record<string, unknown>
}
