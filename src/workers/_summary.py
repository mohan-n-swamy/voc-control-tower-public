"""
Pydantic summary models — one per worker.

Source of truth: LLD-DETAILED.md §4.3, §5.3, §6.3, §7.2, §8.3, §9.2.

These are the objects serialised as the LAST stdout line via emit_summary().
Orchestrator captures them into pipeline_step.payload.

All models use Pydantic v2 BaseModel.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# §4 specialist-sync
# ---------------------------------------------------------------------------


class SyncSummary(BaseModel):
    """specialist-sync summary — LLD §4.3."""

    rows_seen: int
    rows_upserted: int
    new_records: int
    history_rows_added: int
    status_changes: list[dict] = Field(
        default_factory=list,
        description="Each entry: {specialist_id, from, to}",
    )
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# §2 nps-callback (the queue feeder)
# ---------------------------------------------------------------------------


class NpsCallbackSummary(BaseModel):
    """nps-callback worker summary — LLD §2.

    Snowflake-direct feeder: pulls low-NPS / VPP-flagged rows from
    GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES and UPSERTs into
    nps.callback_queue with status='pending'. Dedup on feedback_uuid.
    """

    rows_seen: int = 0
    rows_upserted: int = 0
    rows_skipped_dup: int = 0
    rows_phone_backfilled: int = 0
    rows_failed: int = 0
    since_iso: str = ""
    mode: Literal["run", "dry-run"] = "run"
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# §5 cdr-import
# ---------------------------------------------------------------------------


class CdrImportSummary(BaseModel):
    """cdr-import summary — LLD §5.3."""

    file_id: int
    file_sha256: str
    rows_seen: int
    rows_imported: int
    rows_skipped_dup: int
    rows_failed: int
    queue_rows_created: int
    queue_rows_advanced: int = Field(
        description="Rows advanced from pending → recording_received",
    )
    recordings_fetched: int
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# §6 stt-worker
# ---------------------------------------------------------------------------


class TranscriptResult(BaseModel):
    """stt-worker summary — LLD §6.3.

    Note: raw_text_length (int), NOT the raw text itself — text is a PII surface.
    """

    transcript_id: int
    queue_id: int
    raw_text_length: int = Field(
        description="Character length of transcript — never the text itself (PII surface)",
    )
    language: str
    confidence: float = Field(ge=0, le=1)
    stt_provider: Literal["groq", "openai"]
    stt_model: str
    duration_s: int
    cached: bool = Field(
        description="True = file_hash cache hit; no STT API call was made",
    )
    # Cache-hit observability fields (added Wave-3 Slice K)
    cache_hit: bool = Field(
        default=False,
        description="Alias of `cached` — True when file_hash was in TelephonyProvider.transcript already",
    )
    provider_used: Literal["groq", "openai", "cache"] = Field(
        default="groq",
        description="'cache' when result came from DB cache; else the actual STT provider used",
    )
    transcription_seconds: float = Field(
        default=0.0,
        description="Wall-clock seconds spent in STT API call; 0.0 on cache hit",
    )


# ---------------------------------------------------------------------------
# §7 llm-extract-worker
# ---------------------------------------------------------------------------


class ExtractionWorkerSummary(BaseModel):
    """llm-extract-worker stdout summary — LLD §7.2.

    Fields map to nps.extraction columns; full ExtractionResult is in DB.
    """

    extraction_id: Optional[int] = None
    provider: str = Field(description="'anthropic' | 'nvidia_nemotron'")
    violation_domain: Optional[str] = None
    capture_issue_flag: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    error: Optional[str] = None
    # 429 retry observability (Wave-3 §Thing 3)
    retries_attempted: int = Field(
        default=0,
        description="Number of 429 rate-limit retries fired before success or exhaust",
    )


# ---------------------------------------------------------------------------
# §8 pattern-detect
# ---------------------------------------------------------------------------


class PatternRuleResult(BaseModel):
    """Single-rule scan result — LLD §8.3."""

    rule_id: str
    candidates_scanned: int
    alerts_fired: int
    new_alerts: list[int] = Field(
        default_factory=list,
        description="alert_ids of newly inserted pattern.alert rows",
    )


class PatternScanSummary(BaseModel):
    """pattern-detect summary — LLD §8.3."""

    runs: list[PatternRuleResult] = Field(default_factory=list)
    total_alerts_fired: int = 0


# ---------------------------------------------------------------------------
# §9 voc-sheet-sync
# ---------------------------------------------------------------------------


class VocSheetSyncSummary(BaseModel):
    """voc-sheet-sync summary — LLD §9.2."""

    run_id: Optional[int] = None
    mode: Literal["append", "reconcile"]
    rows_appended: int = 0
    rows_reconciled: int = 0
    drift_count: int = 0
    status: str = "ok"
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# §10 specialist-context-recompute
# ---------------------------------------------------------------------------


class SpecialistContextRecomputeSummary(BaseModel):
    """specialist_context_recompute summary."""

    specialists_attempted: int = 0
    specialists_succeeded: int = 0
    specialists_failed: int = 0
    specialists_small_sample: int = 0  # n < 5, percentiles nulled
    duration_seconds: float = 0.0
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# §11 nps-comment-extract (Phase 4 follow-on, 2026-05-09)
# ---------------------------------------------------------------------------


class NpsCommentExtractSummary(BaseModel):
    """nps_comment_extract worker summary.

    Per docs/plans/nps-comments-extractor.md decisions A1 + B1 (now Sonnet
    4.6 + extended thinking, locked 2026-05-09).
    """

    rows_seen: int = 0  # low-NPS scorecard rows pulled from Snowflake
    rows_substantive: int = 0  # rows with comment len >= 10 chars
    rows_classified: int = 0  # successful Sonnet calls + specialist.event INSERTs (new rows)
    rows_updated: int = 0  # UPDATE-merged rows (baseline existed; new keys merged in) — 2026-05-12 A1 fix
    rows_skipped_dup: int = 0  # idempotent skip — fully-classified row OR agent_override-locked row
    rows_failed: int = 0
    capture_issue_flagged: int = 0  # severity ≥4 OR confidence <0.7 OR sensitive mv
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    duration_seconds: float = 0.0
    mode: Literal["batch", "backfill", "single"] = "batch"
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# §12 biweekly-synthesis (Phase 5 follow-on, 2026-05-09)
# ---------------------------------------------------------------------------


class PenaltySyncSummary(BaseModel):
    """penalty-sync-scheduler summary — plan §18.7.1."""

    mode: str  # 'nightly' | 'full_resync'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    run_id: Optional[int] = None  # penalty.ingest_run.run_id (None in dry_run)
    rows_read: int = 0
    rows_upserted: int = 0
    rows_skipped: int = 0  # unmapped category + parse-date failures
    rows_unresolved: int = 0  # FK miss: specialist_id not in specialist.master
    error: Optional[str] = None  # set when status='error'


class OrdersSyncSummary(BaseModel):
    """orders_sync worker summary — plan E4.

    Mirrors orders.b2c_demographics from GOLD.B2C.AT_HOME_ORDERS.
    OV3 BLOCKED: patient_age NULL until column name confirmed via VPS-role DESCRIBE.
    """

    mode: str  # 'nightly' | 'full_resync'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    run_id: Optional[int] = None  # orders.ingest_run.run_id (None in dry_run)
    rows_read: int = 0  # rows returned by feeds_at_home_orders() across all batches
    rows_upserted: int = 0  # successful upserts into orders.b2c_demographics
    rows_skipped: int = 0  # upsert failures (logged, not retried)
    error: Optional[str] = None  # set when status='error'


class MpleSyncSummary(BaseModel):
    """mple-sync worker summary — nightly Mple AI CSV ingest into training.event.

    Per mple_sync.py (worker E2). Run-log in training.ingest_run (migration 032).
    """

    mode: str  # 'nightly' | 'full_resync'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    run_id: Optional[int] = None  # training.ingest_run.run_id (None in dry_run)
    files_processed: int = 0  # number of CSV files attempted
    rows_read: int = 0  # total rows across all CSVs
    rows_upserted: int = 0  # successful upserts (or would-upsert in dry_run)
    rows_skipped: int = 0  # missing required field or upsert error
    rows_unresolved: int = 0  # employee_code not matched to specialist_id
    error: Optional[str] = None  # set when status='error'


class MpleUserRegistrySyncSummary(BaseModel):
    """mple_user_registry_sync summary — M5 bridge populator.

    Per src/workers/mple_user_registry_sync.py. Pulls
    POST /users/organization-users (paginated, ~8 pages × 100 users = 763)
    and UPSERTs into training.user_registry. Prerequisite for the M5 v1.1
    mple_module_sync bridge JOIN (which returns 0 rows until this runs).

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    mode: str  # 'daily' | 'backfill' | 'sample'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    run_id: Optional[int] = None  # training.sync_run.run_id (None in dry_run)
    pages_fetched: int = 0  # pages successfully fetched + parsed
    users_pulled: int = 0  # total user entries seen across all pages
    rows_inserted: int = 0  # fresh INSERTs (xmax=0 branch)
    rows_updated: int = 0  # UPDATE branches (existing rows refreshed)
    rows_skipped_no_id: int = 0  # Mple users missing the 'id' field
    rows_skipped_no_emp_code: int = 0  # Mple users missing 'employeeCode'
    rows_skipped_id_collision: int = 0  # mple_user_id already owned by different employee_code
    history_rows: int = 0  # SCD2 user_registry_history rows emitted
    rows_failed: int = 0  # per-row UPSERT exception count
    max_pages_hit: bool = False  # True when --max-pages cap terminated the walk
    error: Optional[str] = None  # set when status='error' or 'partial'


class MpleModuleSyncSummary(BaseModel):
    """mple_module_sync summary — M5 v1.1 per-module detail ingest.

    Per src/workers/mple_module_sync.py. Pulls
    /users/user-training-detail/{userId} for every active FieldSpecialist with a
    mple_user_id and UPSERTs per-module rows into training.mple_module_event.

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    mode: str  # 'daily' | 'sample'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    run_id: Optional[int] = None  # training.sync_run.run_id (None on dry_run / pre-run)
    bridge_size: int = 0  # active FieldSpecialist with mple_user_id at run start
    users_total: int = 0  # users selected for processing this run
    users_processed: int = 0  # users where we attempted a GET
    users_no_trainings: int = 0  # GET succeeded but data.trainings was empty
    users_not_found: int = 0  # GET returned 404
    users_failed: int = 0  # timeout / 5xx / decode_error / upsert exception
    rows_upserted: int = 0  # per-module rows UPSERTed (or would-upsert in dry_run)
    error: Optional[str] = None  # set when status='error' or 'partial'


class FeedbackPickSummary(BaseModel):
    """feedback_pick_worker summary — specialist-360-service.md §9 (E3).

    Nightly Haiku batch: picks best+worst feedback quotes per FieldSpecialist.
    All 4 LLM cost levers stacked (caching + tool-schema + batch + Batch API).
    """

    mode: Literal["nightly", "batch_backfill"]
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    specialists_attempted: int = 0  # FieldSpecialist with at least one 180d feedback row
    rows_upserted: int = 0  # successful specialist.feedback_pick upserts
    rows_skipped: int = 0  # enum/quote violations + upsert failures
    rows_no_feedback: int = 0  # FieldSpecialist with zero 180d feedback (no LLM call)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    errors: list[str] = Field(default_factory=list)
    error: Optional[str] = None  # set when status='error' (single fatal error)


class BiweeklySynthesisSummary(BaseModel):
    """biweekly_synthesis worker summary — emailed every 2nd Friday at 09:00 IST.

    Per docs/plans/biweekly-synthesis.md.  One DESCRIPTIVE Sonnet 4.6 call
    (~$0.02) generates the executive-summary paragraph; all other sections
    are pure SQL + Python (no LLM cost).
    """

    window_start: str = ""  # ISO date YYYY-MM-DD
    window_end: str = ""  # ISO date YYYY-MM-DD
    rows_total: int = 0  # specialist.event rows in window
    fatal_count: int = 0  # severity=5 rows
    serious_count: int = 0  # severity=4 rows
    suggestion_count: int = 0  # voc_category='Suggestion' rows
    positive_count: int = 0  # severity=1 rows
    exec_summary_cost_usd: float = 0.0  # cost of the single Sonnet exec-summary call
    email_sent: bool = False  # True if gws-gmail send succeeded
    report_path: str = ""  # path to the written .md file
    duration_seconds: float = 0.0
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# vpp_painful_per_1000_sync — safety metric per FieldSpecialist (rolling 90d)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# M14 social_media_sync — Konnect Insights poller + own-LLM sentiment evaluator
# ---------------------------------------------------------------------------


class SocialMediaSyncSummary(BaseModel):
    """social_media_sync worker summary — M14 Stage 7.

    Three modes share the model:
      - refresh / backfill : populate profiles_processed / pages_fetched /
        rows_parsed / rows_upserted / status_counts.
      - evaluate-sentiment : populate sentiment_* + budget_exceeded.
    """

    mode: str  # 'refresh' | 'backfill' | 'evaluate-sentiment'
    ok: bool = True
    dry_run: bool = False
    duration_ms: int = 0

    # Refresh / backfill counters
    profiles_processed: int = 0
    pages_fetched: int = 0
    rows_parsed: int = 0
    rows_upserted: int = 0
    status_counts: dict[str, int] = Field(default_factory=dict)

    # Sentiment-evaluator counters
    sentiment_rows_attempted: int = 0
    sentiment_rows_updated: int = 0
    sentiment_tokens_in: int = 0
    sentiment_tokens_out: int = 0
    sentiment_cost_usd: float = 0.0
    sentiment_batches_run: int = 0
    budget_exceeded: bool = False

    # Sample posts captured in --dry-run (max 3)
    samples: list[dict] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# M5 training-sheet-sync — 4-tab sheet-driven ingest into training.event
# ---------------------------------------------------------------------------


class TrainingSheetSyncSummary(BaseModel):
    """training_sheet_sync worker summary — M5 Sheet → training.event ingest.

    Reads 4 tabs of the "FieldSpecialist Training Tracker" Google Sheet
    (Induction Session Tracker · Refresher Tracker · Recertification tracker ·
    Deroster Tracker) and UPSERTs into training.event with course_kind
    mapped per tab.
    """

    mode: Literal["backfill", "refresh"]
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    run_id: Optional[int] = None  # training.ingest_run.run_id (None in dry_run)
    source_pull_id: str = ""  # stable identifier per worker invocation
    rows_read: int = 0  # data rows seen across all 4 tabs
    rows_upserted: int = 0  # successful upserts (or would-upsert in dry_run)
    rows_skipped: int = 0  # bad_date / missing_emp_id / out-of-window
    rows_unresolved: int = 0  # emp_id not in specialist_360.identity (active)
    per_tab: dict[str, dict] = Field(
        default_factory=dict,
        description="{tab_name: {rows_read, rows_upserted, rows_skipped, rows_unresolved, error}}",
    )
    bridge_size: int = 0  # active FieldSpecialist bridge map size at run start
    error: Optional[str] = None  # set when status='error' or 'partial'


# ---------------------------------------------------------------------------
# M5 cross-link bridges (mig 073) — VPP & MP tracker + WOW Complaints Tracker
# ---------------------------------------------------------------------------


class VppMpSyncSummary(BaseModel):
    """vpp_mp_sync worker summary — training.vpp_mp_event ingest.

    Reads VPP & MP tracker tab from FieldSpecialist Training Tracker workbook.
    UPSERT key: (sheet_source, sheet_row_num).
    """

    mode: Literal["backfill", "refresh"] = "refresh"
    status: str = "ok"  # 'ok' | 'partial' | 'error' | 'dry_run'
    dry_run: bool = False
    sheet_source: str = ""
    source_pull_id: str = ""
    rows_read: int = 0  # rows pulled from sheet (excl. header)
    rows_upserted: int = 0
    rows_skipped: int = 0  # missing required field (prick_type)
    rows_unresolved_specialist: int = 0  # emp_id not active in specialist_360.identity
    bridge_size: int = 0  # active FieldSpecialist bridge map size at run start
    duration_seconds: float = 0.0
    error: Optional[str] = None
    errors: list[str] = Field(default_factory=list)


class WowComplaintsSyncSummary(BaseModel):
    """wow_complaints_sync worker summary — training.complaint_link ingest.

    Reads WOW Complaints Tracker tab from FieldSpecialist Training Tracker workbook.
    UPSERT key: (sheet_source, sheet_row_num).
    """

    mode: Literal["backfill", "refresh"] = "refresh"
    status: str = "ok"
    dry_run: bool = False
    sheet_source: str = ""
    source_pull_id: str = ""
    rows_read: int = 0
    rows_upserted: int = 0
    rows_skipped: int = 0  # completely empty rows
    rows_unresolved_specialist: int = 0
    bridge_size: int = 0
    duration_seconds: float = 0.0
    error: Optional[str] = None
    errors: list[str] = Field(default_factory=list)


class VppPainfulPer1000Summary(BaseModel):
    """vpp_painful_per_1000_sync worker summary.

    Pulls per-FieldSpecialist painful_count + orders_completed in last 90d from
    Snowflake GOLD.LOGISTICS.SPECIALIST_SCORECARD in one GROUP-BY query and
    upserts into specialist.vpp_painful_per_1000_90d. Numerator (painful) is
    counted as TASK_STATUS=3 rows where SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN
    ('HurtsWorst','HurtsWholeLot','HurtsEvenMore'); denominator is all
    TASK_STATUS=3 rows in the same window. Per Mohan 2026-05-12 lock.
    """

    mode: str  # 'nightly' | 'dry_run'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    window: str = "90d"  # '90d' | 'lifetime' (lifetime added 2026-05-12)
    window_days: int = 90  # used only when window='90d'
    rows_read: int = 0  # FieldSpecialist returned by Snowflake (incl. tests)
    rows_upserted: int = 0  # rows written to target table
    rows_skipped: int = 0  # FieldSpecialist not in specialist.master (FK-blocked)
    rows_excluded_tests: int = 0  # test/dummy accounts dropped pre-upsert
    rows_deleted_stale_tests: int = 0  # stale test rows purged from target table
    painful_total: int = 0  # SUM(painful_count) across all FieldSpecialist (pre-filter)
    orders_total: int = 0  # SUM(orders_completed) across all FieldSpecialist (pre-filter)
    duration_seconds: float = 0.0
    error: Optional[str] = None  # set when status='error'


# ---------------------------------------------------------------------------
# M16 voc_complaints_aggregator — central spine UPSERT (Phase 1a)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# M28 m28_rollup_compute — voc_metrics rollup compute (Phase 2)
# ---------------------------------------------------------------------------


class M28RollupComputeSummary(BaseModel):
    """m28_rollup_compute summary — M28 Phase 2 v1-slim.

    Three subcommands share the model:
      - compute-daily   : run all 5 metrics x 6 dimensions for a given date.
      - compute-weekly  : aggregate daily into weekly_rollup for an ISO-Monday.
      - compute-monthly : aggregate weekly into monthly_rollup for a 1st-of-month.

    Per-metric counters in `per_metric` with rows_written + error.
    """

    mode: Literal["compute-daily", "compute-weekly", "compute-monthly"]
    status: str = "ok"  # 'ok' | 'partial' | 'error' | 'dry_run' | 'lock_not_acquired' | 'sentinel_skip'
    dry_run: bool = False
    duration_seconds: float = 0.0

    rollup_target: str = ""  # ISO date — daily=date, weekly=week_start, monthly=month_start
    rows_written: int = 0
    rows_skipped: int = 0  # metric/dimension pairs that returned NULL (insufficient data)

    per_metric: dict[str, dict] = Field(
        default_factory=dict,
        description=("{metric_key: {rows_written, rows_skipped, error, " "dimensions_covered}}"),
    )

    errors: list[str] = Field(default_factory=list)
    error: Optional[str] = None  # single fatal error string (status='error')


class VocComplaintsAggregatorSummary(BaseModel):
    """voc_complaints_aggregator summary — M16 Phase 1a.

    Two subcommands share the model:
      - backfill-legacy : one-shot lift from voc.complaint → voc_complaints.case
        with source='legacy_sheet'.
      - refresh         : 15-min cron path scanning 4 live sources
        (nps_flagged / social / adhoc / TelephonyProvider) UPSERTing with sticky-edit
        semantics per spec §4.3.

    Per-source counters in `per_source` for `refresh` mode. `legacy_*` fields
    populated only by `backfill-legacy`.
    """

    mode: Literal[
        "backfill-legacy",
        "refresh",
        "reflect-external",
        "flush-sheet-queue",
        "backfill-sheet-gap",
    ]
    status: str = "ok"  # 'ok' | 'partial' | 'error' | 'dry_run' | 'lock_not_acquired'
    dry_run: bool = False
    duration_seconds: float = 0.0

    # Refresh-mode rollups (per-source breakdown in per_source)
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_skipped: int = 0
    rows_seen: int = 0
    per_source: dict[str, dict] = Field(
        default_factory=dict,
        description=("{source: {rows_seen, rows_inserted, rows_updated, rows_skipped, " "max_received_at, error}}"),
    )

    # Backfill-legacy specific
    legacy_rows_seen: int = 0
    legacy_rows_inserted: int = 0
    legacy_rows_skipped: int = 0

    # Reflect-external (Phase 1c) — per-event-type counters
    reflector_cases_scanned: int = 0
    reflector_actions_emitted: int = 0
    reflector_actions_skipped_dup: int = 0
    reflector_skipped_event_types: list[str] = Field(default_factory=list)
    reflector_cap_hit_cases: int = 0
    per_event_type: dict[str, dict] = Field(
        default_factory=dict,
        description=("{event_type: {actions_emitted, actions_skipped_dup, " "permission_denied, error}}"),
    )

    # Flush-sheet-queue (Phase 1c)
    sheet_queue_seen: int = 0
    sheet_queue_dry_run_skipped: int = 0
    sheet_queue_appended: int = 0
    sheet_queue_failed: int = 0
    sheet_writer_dry_run_env: bool = True  # value of VOC_CT_SHEET_WRITER_DRY_RUN

    # Backfill-sheet-gap (Phase 1c) — Customer VOC sheet read + voc.complaint UPSERT
    sheet_gap_rows_read: int = 0
    sheet_gap_rows_inserted: int = 0
    sheet_gap_rows_skipped_dup: int = 0
    sheet_gap_rows_skipped_outside_range: int = 0
    sheet_gap_voc_complaint_grant_ok: bool = True
    sheet_gap_tickets_missing_after: int = 0  # T-25: >0 fails the run

    errors: list[str] = Field(default_factory=list)
    error: Optional[str] = None  # single fatal error string (status='error')


# ---------------------------------------------------------------------------
# M23 incident_intelligence — embeddings + clustering
# ---------------------------------------------------------------------------


class VocIntelEmbedSummary(BaseModel):
    """m23_embedding_worker summary — Phase 2 v1-slim.

    Two subcommands share the model:
      - compute-embeddings : 5-min cron path; Ollama bge-m3 primary,
                             voyage-3 fallback (env-gated).
      - recompute-clusters : daily 03:30 UTC k-means over last 90 days.
    """

    mode: Literal["compute-embeddings", "recompute-clusters"]
    status: str = "ok"  # 'ok' | 'partial' | 'error' | 'dry_run' | 'lock_not_acquired' | 'skipped_too_few'
    dry_run: bool = False
    duration_seconds: float = 0.0

    # compute-embeddings
    rows_seen: int = 0
    rows_written: int = 0
    rows_failed: int = 0
    cost_usd_total: float = 0.0
    by_provider: dict[str, int] = Field(
        default_factory=dict,
        description="{provider_model: rows_written}",
    )

    # recompute-clusters
    clusters_created: int = 0
    members_written: int = 0
    k_used: int = 0
    cluster_skipped: bool = False  # True when < min_cases or k_used=0

    errors: list[str] = Field(default_factory=list)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# M20 stakeholder_routing — dispatcher worker
# ---------------------------------------------------------------------------


class M20RoutingDispatcherSummary(BaseModel):
    """m20_routing_dispatcher summary — M20 Phase 2 v1.

    Two subcommands share the model:
      - dispatch-pending  : 5-min cron; scan case_action triggers, match
                            routing_rule, POST to email_dispatch, log
                            notification_log (or unmatched_event on miss).
      - expire-stale      : daily 04:30 UTC; mark dispatched-but-unconfirmed
                            notification_log rows > 72h as 'expired'.

    Per spec docs/plans/m20-stakeholder-routing-stage1.md (post-iter-2 lock).
    """

    mode: Literal["dispatch-pending", "expire-stale"]
    status: str = "ok"  # 'ok' | 'partial' | 'error' | 'dry_run' | 'lock_not_acquired'
    dry_run: bool = False
    duration_seconds: float = 0.0

    # dispatch-pending counters
    triggers_seen: int = 0
    notifications_inserted: int = 0
    notifications_dispatched: int = 0
    notifications_failed: int = 0
    unmatched_inserted: int = 0
    rows_skipped: int = 0

    # expire-stale counters
    notifications_expired: int = 0

    # per-event breakdown
    per_event_type: dict[str, dict] = Field(
        default_factory=dict,
        description="{event_type: {triggers, matched, unmatched, dispatched, failed}}",
    )

    errors: list[str] = Field(default_factory=list)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# M28 orders_count_sync — DPMO denominator worker (2026-05-15)
# Spec: docs/plans/voc_metrics-orders-count-sync-spec.md
# Writes voc_metrics.daily_rollup metric_key='orders_count' from Snowflake
# STAGING.PROD_ORDER_DB.ORDERS. Sibling worker to m28_rollup_compute (numerator).
# ---------------------------------------------------------------------------


class M28OrdersCountSyncSummary(BaseModel):
    """voc_metrics_orders_count_sync summary — M28 DPMO denominator path.

    Single metric_key='orders_count' written to voc_metrics.daily_rollup
    at dimension='overall', dimension_value='_overall_' per existing
    sentinel pattern (mig 086 dimension_value NOT NULL).

    Empty-day convention LOCKED 2026-05-15: every IST date in the worker
    window emits a row, even on 0-orders days (sample_size=0). Downstream
    consumers (DPMO ratio API) need to distinguish "0 orders happened"
    from "data hasn't synced yet".
    """

    mode: Literal["incremental", "backfill"]
    status: str = "ok"  # 'ok' | 'partial' | 'error' | 'dry_run' | 'lock_not_acquired'
    dry_run: bool = False
    duration_seconds: float = 0.0

    window_days: int = 0  # --days value used for the Snowflake pull
    snowflake_rows_returned: int = 0  # rows GROUP BY bucket from Snowflake
    rows_written: int = 0  # voc_metrics.daily_rollup UPSERTs
    rows_zero_filled: int = 0  # buckets in window with no Snowflake match — wrote 0 row
    bucket_filter: Optional[str] = None  # ISO date when --bucket used; None otherwise

    errors: list[str] = Field(default_factory=list)
    error: Optional[str] = None  # set when status='error'


# ---------------------------------------------------------------------------
# spec 068 TrainingAcademy — daily/weekly Slack digest worker (PRD F33/F38)
# ---------------------------------------------------------------------------


class AcademyDigestSummary(BaseModel):
    """academy_digest_worker summary — daily/weekly Slack digest.

    Per src/workers/academy_digest_worker.py. Fetches academy_api /summary +
    /followups, compares against the prior same-cadence frozen snapshot,
    POSTs to Slack, then INSERTs the frozen snapshot (S6 — append-only,
    immutable).

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    mode: str  # 'daily' | 'weekly' | 'adhoc' (adhoc = admin weekly "release now")
    status: str  # 'ok' | 'error' | 'dry_run' | 'busy' | 'already_published'
    period_date: str = ""  # Calendar day (daily) or ISO Monday (weekly/adhoc)
    api_summary_ok: bool = False  # GET /v1/TrainingAcademy/summary succeeded
    api_followups_ok: bool = False  # GET /v1/TrainingAcademy/followups returned all required rollups
    api_legend_ok: bool = False  # GET /v1/TrainingAcademy/legend returned shared live levels
    prior_snapshot_found: bool = False  # True if a prior same-cadence snapshot existed
    snapshot_inserted_id: Optional[int] = (
        None  # TrainingAcademy.published_report_snapshot.snapshot_id (None in dry_run / on insert failure)
    )
    slack_posted: bool = False  # True if Slack webhook returned HTTP 200
    wow_mover_count: int = 0  # top WoW dept movers by pct_completed (0 on first run / no prior)
    warnings: list[str] = Field(default_factory=list)
    error: Optional[str] = None  # set when status='error'


# ---------------------------------------------------------------------------
# spec 068 TrainingAcademy — scheduled monthly ladder-bucket release (PRD F22)
# ---------------------------------------------------------------------------


class AcademyMonthlyReleaseSummary(BaseModel):
    """academy_monthly_release_worker summary — monthly Slack report (F22)."""

    model_config = {"extra": "allow"}

    mode: str  # 'monthly' | 'adhoc'
    status: str  # 'ok' | 'error' | 'dry_run' | 'busy' | 'already_published'
    period_date: str = ""  # first day of the closed calendar month reported
    api_trainings_ok: bool = False
    api_legend_ok: bool = False
    details_expected: int = 0
    details_ok: int = 0
    course_count: int = 0
    csv_row_count: int = 0
    snapshot_inserted_id: Optional[int] = None
    slack_posted: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# TrainingAcademy Phase 0 / PW2 / F10 — score backfill (mig 149)
# ---------------------------------------------------------------------------


class BackfillScoresSummary(BaseModel):
    """backfill_scores worker summary — promotes score/max_score/attempts from
    training.mple_module_event.raw_payload JSONB into first-class columns.

    Per src/workers/backfill_scores.py. One-shot, batched, idempotent
    (WHERE score IS NULL ... AND raw_payload ? 'score').

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    mode: str = "backfill"
    status: str  # 'ok' | 'error' | 'dry_run'
    rows_scanned: int = 0  # rows the keyset cursor yielded (eligible for backfill)
    rows_updated: int = 0  # rows where >=1 of score/max_score/attempts was set
    rows_no_score_key: int = 0  # eligible rows whose raw_payload had none of the 3 keys
    batches_committed: int = 0  # number of committed batches (0 in dry_run)
    last_event_id: int = 0  # keyset watermark — resume point if killed mid-run
    error: Optional[str] = None  # set when status='error'


# ---------------------------------------------------------------------------
# spec 069 TrainingAcademy Phase 1.1 DRIVE — nudge worker (PRD F19)
# ---------------------------------------------------------------------------


class AcademyNudgeSummary(BaseModel):
    """academy_nudge_worker summary — individual nudges (PRD F19).

    Per src/workers/academy_nudge_worker.py. Computes overdue mandatory
    courses per learner (via training_matrix + course_config + mple_module_event),
    builds ONE digest per learner, and dispatches via email_dispatch
    (or WhatsApp fallback behind flag). Logs all sends to nudge_send_log.
    Dry-run: logs intended sends with status='intended'.

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    mode: str = "run"  # 'run' | 'scheduled' | 'dry-run'
    status: str = "ok"  # 'ok' | 'error' | 'dry_run'
    digests_computed: int = 0  # learners with ≥1 overdue mandatory course
    sends_attempted: int = 0  # dispatch attempts (one per learner)
    sends_succeeded: int = 0  # email_dispatch returned HTTP 200
    sends_failed: int = 0  # email_dispatch returned non-200 / error
    logs_written: int = 0  # nudge_send_log rows inserted
    warnings: list[str] = Field(default_factory=list)  # non-fatal issues
    errors: list[str] = Field(default_factory=list)  # per-learner send errors
    error: Optional[str] = None  # set when status='error'
    exit_code: int = 0  # ExitCode value (0/1/2/3)


# ---------------------------------------------------------------------------
# spec 069 TrainingAcademy Phase 1.1 DRIVE — escalation worker (PRD F35)
# ---------------------------------------------------------------------------


class AcademyEscalationSummary(BaseModel):
    """academy_escalation_worker summary — escalation ladder (PRD F35).

    Per src/workers/academy_escalation_worker.py. Reads nudge_send_log for
    unanswered nudges (status='sent', age > ESCALATION_CAP_DAYS); escalates
    learner → manager → dept_head; logs escalations; frequency-cap enforced;
    idempotent on re-run.

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    escalations_sent: int = 0  # count of escalation emails dispatched (or intended in dry_run)
    idempotent_skips: int = 0  # learners already escalated recently (frequency cap)
    errors: list[str] = Field(default_factory=list)  # per-learner errors
    exit_code: int = 0  # ExitCode value (0/1/2/3)


# ---------------------------------------------------------------------------
# TrainingAcademy 504 durable fix — learner-course snapshot refresh
# ---------------------------------------------------------------------------


class AcademySnapshotRefreshSummary(BaseModel):
    """academy_snapshot_refresh summary — rebuild of TrainingAcademy.learner_course_snapshot.

    Per src/workers/academy_snapshot_refresh.py. The refresh normally runs
    inside the mple_module_sync finalize transaction; this summary covers the
    standalone CLI path (manual refresh after a config migration).

    `exit_code` is attached at runtime (pydantic-extra-allowed) and read
    by the CLI; default is 0.
    """

    model_config = {"extra": "allow"}

    status: str  # 'ok' | 'error'
    rows_rebuilt: int = 0  # snapshot rows inserted (current assignment waves)
    synced_at: Optional[str] = None  # watermark stamped on every row (ISO)
    error: Optional[str] = None  # set when status='error'


class CollectionTypeSummary(BaseModel):
    """collection_type_sync worker summary.

    Per-FieldSpecialist 30d collection-type split (At-Home / In-Clinic / Camps / ServiceHub)
    from transaction_logs → TASKS → PROD_ORDER_DB.REQUESTS.collection_type,
    upserted into specialist.collection_type_30d (mig 185). Consumed by
    academy_api (training assignment) + specialist_360 profile.
    """

    mode: str  # 'nightly' | 'dry_run'
    status: str  # 'ok' | 'partial' | 'error' | 'dry_run'
    rows_read: int = 0  # FieldSpecialist returned by Snowflake (incl. tests)
    rows_upserted: int = 0  # rows written to specialist.collection_type_30d
    rows_skipped: int = 0  # FK-blocked (specialist_id not in specialist.master)
    rows_excluded_tests: int = 0  # test/dummy accounts dropped pre-upsert
    duration_seconds: float = 0.0
    error: Optional[str] = None  # set when status='error'


class DarwinboxSyncSummary(BaseModel):
    """darwinbox-sync summary — spec 207 lld §3 + spec 208 org-wide fields."""

    fetched: int
    upserted: int
    joiners: int
    leavers_emitted: int
    leavers_pending: int  # absent once, not yet debounced
    changes: int  # employee_history rows written
    conflicts: int
    resolved_by_method: dict[str, int] = Field(default_factory=dict)
    breaker_tripped: bool = False
    dry_run: bool = False
    errors: list[str] = Field(default_factory=list)
    # spec 208: whole-org dataset observability + scope G-guard input
    statuses: dict[str, int] = Field(default_factory=dict)
    scope_specialist: int = 0  # rows matching the FieldSpecialist scope pattern
    scope_changes: int = 0  # transfers in/out of FieldSpecialist scope


# ---------------------------------------------------------------------------
# spec 217 — specialist_wbr_fact_build (MEA-1, R7 fact table)
# ---------------------------------------------------------------------------


class SpecialistWbrFactBuildSummary(BaseModel):
    """specialist_wbr_fact_build summary — spec 217 S1b."""

    mode: str  # 'nightly' | 'backfill' | 'dry_run'
    status: str  # 'running' | 'ok' | 'dry_run' | 'error'
    run_id: Optional[int] = None  # specialist_wbr.build_run.run_id
    window_start: Optional[str] = None
    window_end: Optional[str] = None
    test_rule: Optional[str] = None  # 'flag+name_pattern' | 'name_pattern_interim'
    rows_read: int = 0
    rows_upserted: int = 0
    rows_unresolved: int = 0  # completed rows with no request_id_numeric
    test_excluded_specialists: int = 0
    test_excluded_hubs: int = 0
    join_resolution: float = 0.0
    duration_seconds: float = 0.0
    error: Optional[str] = None


class SpecialistWbrHematomaWireSummary(BaseModel):
    """specialist_wbr_hematoma_wire summary — spec 217 MEA-4."""

    mode: str  # 'apply' | 'dry_run'
    status: str  # 'running' | 'ok' | 'dry_run' | 'error'
    window_start: Optional[str] = None
    window_end: Optional[str] = None  # capped at MAX(voc.complaint.date) — never past coverage
    source_rows: int = 0  # total voc.complaint rows (row-count guard input)
    source_max_date: Optional[str] = None
    rows_set_true: int = 0
    rows_set_false: int = 0
    rows_live_total: int = 0  # order_fact rows with hematoma_wire_state='live' after the run
    duration_seconds: float = 0.0
    error: Optional[str] = None


class SpecialistWbrDifficultVeinSyncSummary(BaseModel):
    """specialist_wbr_difficult_vein_sync summary — spec 217 MEA-5."""

    mode: str  # 'nightly' | 'full_resync' | 'dry_run'
    status: str  # 'running' | 'ok' | 'dry_run' | 'error'
    watermark: Optional[str] = None  # sync.state last_record_at used for the incremental pull
    source_rows: int = 0  # total 2026+ DV tasks at source (row-count guard input)
    source_max_insert_at: Optional[str] = None  # TASKS MAX(INSERT_TIMESTAMP) — staleness input
    rows_fetched: int = 0
    rows_inserted: int = 0
    rows_skipped_unassigned: int = 0  # DV cancellation with no FieldSpecialist ever assigned — no pusher
    rows_already_present: int = 0  # anti-join / natural-key idempotency hits
    duration_seconds: float = 0.0
    error: Optional[str] = None


class SpecialistWbrDvFlagWireSummary(BaseModel):
    """specialist_wbr_dv_flag_wire summary — spec 217 MEA-5 fact wire (migration 222 split)."""

    mode: str  # 'apply' | 'dry_run'
    status: str  # 'running' | 'ok' | 'dry_run' | 'error'
    window_start: Optional[str] = None
    window_end: Optional[str] = None  # capped at the DV sync's last successful run date
    source_events: int = 0  # difficult_vein_event rows in state 2420/2430
    rows_set_true: int = 0
    rows_set_false: int = 0
    rows_live_total: int = 0  # order_fact rows with dv_wire_state='live' after the run
    duration_seconds: float = 0.0
    error: Optional[str] = None
