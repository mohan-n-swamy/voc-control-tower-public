-- 076_voc_complaints_init.sql
-- 2026-05-14  M16 Phase 1a — voc_complaints central case spine
--
-- Purpose
-- -------
-- Central SELECT-able spine for VOC cases. UPSERT target for 6 sources:
--   nps_flagged · social · adhoc · TelephonyProvider · freshdesk_webhook · legacy_sheet
--
-- New schema + role + 5 tables + REVOKE-enforced append-only audit.
-- Phase 1a ships substrate; workers + read API + reflector ship in 1b/1c.
--
-- Spec: docs/plans/m16-voc-complaints-stage1.md
-- Stress-test: .stress-test-temp/2026-05-14-2211-m16-voc-complaints/
-- Real-data probe: docs/audits/2026-05-14-m16-source-probe.md
--
-- Rollback: 076_voc_complaints_init.down.sql
--
-- Probe-real-data tenet applied:
--   - Confirmed 6-source substrate live (M8 / M14 / M15 / M11 / freshdesk-webhook / voc.complaint legacy)
--   - Confirmed strip-prefix collision risk (37 real collisions in prod across cities) → request_id stays TEXT-prefixed at spine
--   - Confirmed customer_360.order_patient.city_code only 0.004% populated → dual-key JOIN deferred to Phase 1c M10 v1.1
--   - Confirmed voc.complaint legacy stale at 2026-03-31 → 6-week gap-backfill via M15 SA-auth Sheet read in Phase 1c

BEGIN;

-- =============================================================================
-- 1. SCHEMA + ROLE
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS voc_complaints;

-- Role creation uses envsubst (ops/migrate.sh REQUIRED_PG_PWD_VARS allowlist).
-- envsubst replaces ${VOC_PG_AGGREGATOR_PASSWORD} before piping to psql.
DO $do$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_aggregator') THEN
        EXECUTE 'CREATE ROLE voc_aggregator LOGIN PASSWORD ' || quote_literal('${VOC_PG_AGGREGATOR_PASSWORD}');
    END IF;
END$do$;

ALTER SCHEMA voc_complaints OWNER TO voc_aggregator;

-- =============================================================================
-- 2. voc_complaints.case — central spine
-- =============================================================================

CREATE TABLE voc_complaints.case (
    voc_case_id                   BIGSERIAL PRIMARY KEY,
    source                        TEXT NOT NULL CHECK (source IN
        ('nps_flagged','social','adhoc','TelephonyProvider','freshdesk_webhook','legacy_sheet')),
    source_pk                     TEXT NOT NULL,

    -- Join keys (TEXT request_id with city prefix; never strip at spine)
    request_id                    TEXT,
    customer_id                   BIGINT REFERENCES customer_360.customer(customer_id) ON DELETE SET NULL,
    specialist_id                     BIGINT REFERENCES specialist_360.identity(specialist_id) ON DELETE SET NULL,
    ticket_id                     TEXT,
    legacy_complaint_id           BIGINT,                                            -- ref voc.complaint.complaint_id when source='legacy_sheet'

    -- Time
    received_at                   TIMESTAMPTZ NOT NULL,

    -- Classification (filled by source; workbench can override)
    voc_category                  TEXT,
    voc_subcategory               TEXT,
    voc_category_source           TEXT CHECK (voc_category_source IN
        ('human_legacy','llm_nps','llm_adhoc','llm_freshdesk','konnect_social','manual_workbench','unclassified')),
    voc_category_confidence       NUMERIC(3,2) CHECK (voc_category_confidence IS NULL OR (voc_category_confidence >= 0.0 AND voc_category_confidence <= 1.0)),
    sentiment                     TEXT,
    summary                       TEXT,

    -- Flags
    fatal_flag                    BOOLEAN,
    error_flag                    BOOLEAN,
    flagged_reasons               TEXT[] NOT NULL DEFAULT '{}',

    -- Pipeline state
    pipeline_status               TEXT NOT NULL DEFAULT 'new' CHECK (pipeline_status IN
        ('new','triaged','investigating','resolved','closed','duplicate','reopened')),
    assigned_to                   TEXT,
    assigned_at                   TIMESTAMPTZ,

    -- Pre-call enrichment + call workflow timestamps
    pre_call_enrichment_at        TIMESTAMPTZ,
    call_attempted_at             TIMESTAMPTZ,
    call_completed_at             TIMESTAMPTZ,

    -- Investigator inputs
    investigation_notes           TEXT,
    customer_sentiment_post_call  TEXT CHECK (customer_sentiment_post_call IS NULL OR customer_sentiment_post_call IN
        ('positive','neutral','mixed','negative','distressed','no_response','wrong_person')),
    corrective_action             TEXT,
    preventive_action             TEXT,
    immediate_corrective_action   TEXT,
    customer_promised             TEXT,                                              -- text of what was promised

    -- CAPA round-trip
    capa_handoff_id               TEXT,
    capa_handoff_at               TIMESTAMPTZ,
    capa_completed_at             TIMESTAMPTZ,
    capa_summary                  TEXT,

    -- Manual entry — investigator pastes when source didn't auto-link
    -- (per memory: project_stage3_s3_paste_workflow.md — S3 paste workflow on Screen 05)
    manual_TelephonyProvider_s3_url        TEXT,                                              -- pasted by associate; triggers M11 STT+summary
    manual_request_id_entered_at  TIMESTAMPTZ,                                       -- when associate manually entered request_id
    manual_customer_id_entered_at TIMESTAMPTZ,
    manual_specialist_id_entered_at   TIMESTAMPTZ,

    -- Clarity verdict (drives downstream Flow B "standard CAPA" vs Flow C "root-cause loop")
    -- Per memory: project_post_case_three_flows.md
    -- Default: derived from voc_category_confidence in workbench (>=0.75 → 'clear')
    clarity_verdict               TEXT CHECK (clarity_verdict IS NULL OR clarity_verdict IN ('clear','unclear','dropped')),
    clarity_decided_at            TIMESTAMPTZ,
    clarity_decided_by            TEXT,

    -- Structured customer-promise items (Flow A delivery tracking input)
    -- Per memory: project_case_page_layout_pdf.md §13d
    -- Shape: [{type, description, amount, sla_hours, due_at, status, delivered_at}]
    customer_promise_items        JSONB,

    -- LLM cost telemetry (PDF §14 footer shows "cost · $X.XXX · cache hit · <model> · <version>")
    -- Aggregated total across extract + summary + rerun events for this case
    llm_cost_usd_total            NUMERIC(10,6) DEFAULT 0,
    llm_model                     TEXT,
    llm_provider                  TEXT,

    -- Capture-issue flag (workflow Stage 4: LLM low-confidence OR sheet contradiction OR unsupported lang)
    capture_issue_flag            BOOLEAN NOT NULL DEFAULT FALSE,
    capture_issue_reasons         TEXT[] NOT NULL DEFAULT '{}',                       -- subset: {low_overall_confidence, sheet_contradiction_touched, residual_pii_in_output, unsupported_transcript_language, no_coc_rule_match}

    -- Send-undo timer (PRD §6.4 "no silent auto-send" — 30s undo per design-review §5.5)
    email_send_undo_until         TIMESTAMPTZ,

    -- Lifecycle terminals
    resolved_at                   TIMESTAMPTZ,
    closed_at                     TIMESTAMPTZ,
    email_sent_at                 TIMESTAMPTZ,

    -- Source-supplied helper context
    city                          TEXT,
    channel                       TEXT,
    complaint_source_label        TEXT,

    -- Sheet write-back terminal
    sheet_appended_at             TIMESTAMPTZ,
    sheet_appended_row            INT,

    -- Sticky-edit invariant (worker UPSERT skips edited fields when not NULL)
    last_human_edit_at            TIMESTAMPTZ,

    -- Audit
    last_action_at                TIMESTAMPTZ DEFAULT NOW(),
    inserted_at                   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    refreshed_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    version                       INT NOT NULL DEFAULT 1,

    -- Direct-link slug (case-page URL component)
    case_url_slug                 TEXT GENERATED ALWAYS AS (source || '/' || source_pk) STORED,

    CONSTRAINT uq_case_source_pk UNIQUE (source, source_pk)
);

-- Indexes (10 per spec §2.1)
CREATE INDEX idx_voc_case_received                  ON voc_complaints.case (received_at DESC);
CREATE INDEX idx_voc_case_specialist                    ON voc_complaints.case (specialist_id, received_at DESC) WHERE specialist_id IS NOT NULL;
CREATE INDEX idx_voc_case_customer                  ON voc_complaints.case (customer_id, received_at DESC) WHERE customer_id IS NOT NULL;
CREATE INDEX idx_voc_case_request                   ON voc_complaints.case (request_id) WHERE request_id IS NOT NULL;
CREATE INDEX idx_voc_case_queue                     ON voc_complaints.case (pipeline_status, received_at DESC)
    WHERE pipeline_status IN ('new','triaged','investigating');
CREATE INDEX idx_voc_case_source_received           ON voc_complaints.case (source, received_at DESC);
CREATE INDEX idx_voc_case_ticket                    ON voc_complaints.case (ticket_id) WHERE ticket_id IS NOT NULL;
CREATE INDEX idx_voc_case_city                      ON voc_complaints.case (city);
CREATE INDEX idx_voc_case_category                  ON voc_complaints.case (voc_category, received_at DESC) WHERE voc_category IS NOT NULL;
CREATE INDEX idx_voc_case_sheet_pending             ON voc_complaints.case (closed_at) WHERE sheet_appended_at IS NULL AND pipeline_status = 'closed';
CREATE INDEX idx_voc_case_assigned                  ON voc_complaints.case (assigned_to, pipeline_status) WHERE assigned_to IS NOT NULL;
CREATE INDEX idx_voc_case_unclassified              ON voc_complaints.case (received_at DESC) WHERE voc_category_source = 'unclassified';
CREATE INDEX idx_voc_case_capture_issue             ON voc_complaints.case (received_at DESC) WHERE capture_issue_flag = TRUE;
CREATE INDEX idx_voc_case_clarity                   ON voc_complaints.case (clarity_verdict, received_at DESC) WHERE clarity_verdict IS NOT NULL;
CREATE INDEX idx_voc_case_send_undo                 ON voc_complaints.case (email_send_undo_until) WHERE email_send_undo_until IS NOT NULL;

-- =============================================================================
-- 3. voc_complaints.case_action — append-only audit
-- =============================================================================

CREATE TABLE voc_complaints.case_action (
    action_id            BIGSERIAL PRIMARY KEY,
    voc_case_id          BIGINT NOT NULL REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    action_type          TEXT NOT NULL CHECK (action_type IN (
        'ingested','status_changed','assigned','unassigned','pre_call_enrichment_viewed',
        'classification_edited','summary_edited','corrective_action_edited',
        'preventive_action_edited','immediate_corrective_action_edited',
        'customer_sentiment_recorded','investigation_notes_edited',
        'sheet_appended','call_attempted','call_completed','email_sent',
        'capa_handoff_started','capa_completed','customer_promised',
        'llm_rerun','transcript_edited','reveal_pii','reopened',
        'penalty_imposed','pip_issued','bip_issued','deroster_triggered',
        'training_assigned','specialist_terminated','freshdesk_status_changed',
        'external_email_dispatched','refund_issued','recollection_scheduled',
        'retest_offered','escalated_to_supervisor','external_custom',
        'request_id_linked','customer_linked','specialist_linked',
        'TelephonyProvider_s3_attached','recording_transcribed','call_summary_generated'
    )),
    action_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actor                TEXT NOT NULL,                                    -- email OR 'voc_aggregator' / 'reflector:<module>'
    from_value           JSONB,
    to_value             JSONB,
    notes                TEXT,
    external_event_id    TEXT,                                             -- natural key from reflected source (penalty_event_id, refund_id, etc.)
    external_source      TEXT,                                             -- 'penalty','training','oms_refund','freshdesk_recent','email_dispatch','capa_wizard'
    actor_role           TEXT CHECK (actor_role IS NULL OR actor_role IN ('associate','reviewer','approver','hmo','system','reflector'))
);

CREATE INDEX idx_case_action_case      ON voc_complaints.case_action (voc_case_id, action_at DESC);
CREATE INDEX idx_case_action_at        ON voc_complaints.case_action (action_at DESC);
CREATE INDEX idx_case_action_type      ON voc_complaints.case_action (action_type, action_at DESC);
CREATE INDEX idx_case_action_actor     ON voc_complaints.case_action (actor, action_at DESC) WHERE actor IS NOT NULL;
CREATE UNIQUE INDEX idx_case_action_external
    ON voc_complaints.case_action (voc_case_id, action_type, external_event_id)
    WHERE external_event_id IS NOT NULL;                                   -- reflector idempotency

-- =============================================================================
-- 4. voc_complaints.sync_state — per-source watermark
-- =============================================================================

CREATE TABLE voc_complaints.sync_state (
    source                    TEXT PRIMARY KEY CHECK (source IN
        ('nps_flagged','social','adhoc','TelephonyProvider','freshdesk_webhook','legacy_sheet')),
    last_received_at          TIMESTAMPTZ,
    last_run_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_run_rows_inserted    INT DEFAULT 0,
    last_run_rows_updated     INT DEFAULT 0,
    last_run_status           TEXT NOT NULL DEFAULT 'ok' CHECK (last_run_status IN ('ok','error','running')),
    last_error                TEXT
);

-- Bootstrap watermarks for all 6 sources (NULL means scratch-fill from epoch on first run)
INSERT INTO voc_complaints.sync_state (source, last_received_at, last_run_at)
VALUES
    ('nps_flagged',       NULL, NOW()),
    ('social',            NULL, NOW()),
    ('adhoc',             NULL, NOW()),
    ('TelephonyProvider',          NULL, NOW()),
    ('freshdesk_webhook', NULL, NOW()),
    ('legacy_sheet',      NULL, NOW());

-- =============================================================================
-- 5. voc_complaints.sheet_write_queue — outbox for sheet appends
-- =============================================================================

CREATE TABLE voc_complaints.sheet_write_queue (
    queue_id           BIGSERIAL PRIMARY KEY,
    voc_case_id        BIGINT NOT NULL REFERENCES voc_complaints.case(voc_case_id) ON DELETE CASCADE,
    enqueued_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    attempt_count      INT NOT NULL DEFAULT 0,
    last_attempt_at    TIMESTAMPTZ,
    last_error         TEXT,
    appended_at        TIMESTAMPTZ,
    sheet_row_num      INT
);

CREATE INDEX idx_sheet_queue_pending    ON voc_complaints.sheet_write_queue (enqueued_at) WHERE appended_at IS NULL;
CREATE UNIQUE INDEX idx_sheet_queue_unique
    ON voc_complaints.sheet_write_queue (voc_case_id) WHERE appended_at IS NULL;

-- =============================================================================
-- 6. voc_complaints.stakeholder — CAPA owner / preventive lead / escalation lead matrix
-- =============================================================================

CREATE TABLE voc_complaints.stakeholder (
    stakeholder_id     BIGSERIAL PRIMARY KEY,
    voc_category       TEXT,                            -- NULL = wildcard
    voc_subcategory    TEXT,                            -- NULL = wildcard
    city               TEXT,                            -- NULL = all-city
    channel            TEXT,                            -- NULL = all-channel
    role               TEXT NOT NULL CHECK (role IN (
        'capa_owner','preventive_action_lead','escalation_lead','classification_reviewer',
        -- Email-recipient roles per PRD §6.4 (5 scenarios + supporting)
        'vpp_email_cc','rude_email_cc','hygiene_email_cc','deroster_email_cc','training_email_cc',
        -- Tier roles per workflow Stage-1 email allowlist
        'city_logistics_manager','city_head','trainer','hmo_manager','escalation_review','quality_lead'
    )),
    owner_email        TEXT NOT NULL,
    owner_name         TEXT,
    priority           INT NOT NULL DEFAULT 100,        -- lower wins on tie
    active             BOOLEAN NOT NULL DEFAULT TRUE,
    inserted_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notes              TEXT
);

CREATE INDEX idx_stakeholder_lookup
    ON voc_complaints.stakeholder (role, voc_category, voc_subcategory, city, channel, priority)
    WHERE active;

-- Bootstrap stakeholder seed (revise as Mohan locks owners)
-- Pilot-mode: most roles route to operator + quality.lead per workflow Stage-1 allowlist.
-- Locked-in routings flow when Mohan signs off the escalation matrix.
INSERT INTO voc_complaints.stakeholder (voc_category, role, owner_email, owner_name, priority, notes) VALUES
    -- CAPA owners (per VOC category)
    ('Sample Collection', 'capa_owner', 'staff1@ops.example.org', 'QualityLead',           50, 'FieldSpecialist SOP / collection issues — pilot lead'),
    ('Lab Excellence',    'capa_owner', 'staff44@ops.example.org',    'LabLead',            50, 'Lab issues route to Lab lead'),
    ('Logistics',         'capa_owner', 'operator@ops.example.org',        'Mohan',           100, 'Pilot: Logistics owner TBD'),
    ('Support',           'capa_owner', 'operator@ops.example.org',        'Mohan',           100, 'Pilot: route to Mohan'),
    ('Tech',              'capa_owner', 'operator@ops.example.org',        'Mohan',           100, 'Pilot: route to Mohan'),
    ('Booking',           'capa_owner', 'operator@ops.example.org',        'Mohan',           100, 'Pilot: Booking owner TBD'),
    (NULL,                'capa_owner', 'operator@ops.example.org',        'Mohan',           200, 'Default catch-all'),
    -- Reviewer + sign-offs
    (NULL,                'classification_reviewer', 'staff1@ops.example.org', 'QualityLead', 100, 'Reviews LLM classification overrides weekly'),
    -- Email-recipient defaults — pilot routes everything to mohan + QualityLead per workflow Stage-1 allowlist
    (NULL,                'vpp_email_cc',       'operator@ops.example.org',        'Mohan',   200, 'Pilot Stage-1 default — VPP threshold breach emails'),
    (NULL,                'vpp_email_cc',       'staff1@ops.example.org', 'QualityLead',  200, 'Pilot Stage-1 default'),
    (NULL,                'rude_email_cc',      'operator@ops.example.org',        'Mohan',   200, 'Pilot Stage-1 default — rude-behaviour escalation'),
    (NULL,                'rude_email_cc',      'staff1@ops.example.org', 'QualityLead',  200, 'Pilot Stage-1 default'),
    (NULL,                'hygiene_email_cc',   'operator@ops.example.org',        'Mohan',   200, 'Pilot Stage-1 default — hygiene + penalty'),
    (NULL,                'hygiene_email_cc',   'staff1@ops.example.org', 'QualityLead',  200, 'Pilot Stage-1 default'),
    (NULL,                'deroster_email_cc',  'operator@ops.example.org',        'Mohan',   200, 'Pilot Stage-1 default — deroster threshold met'),
    (NULL,                'deroster_email_cc',  'staff1@ops.example.org', 'QualityLead',  200, 'Pilot Stage-1 default'),
    (NULL,                'training_email_cc',  'operator@ops.example.org',        'Mohan',   200, 'Pilot Stage-1 default — training referral (no deroster)'),
    (NULL,                'training_email_cc',  'staff1@ops.example.org', 'QualityLead',  200, 'Pilot Stage-1 default');

-- =============================================================================
-- 7. GRANTS
-- =============================================================================

-- voc_aggregator (sole writer on voc_complaints.*)
GRANT USAGE ON SCHEMA voc_complaints TO voc_aggregator;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA voc_complaints TO voc_aggregator;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA voc_complaints TO voc_aggregator;

-- Source-table SELECT for voc_aggregator (ingest path)
GRANT SELECT ON nps.response                     TO voc_aggregator;
GRANT SELECT ON social.post                      TO voc_aggregator;
GRANT SELECT ON adhoc.complaint                  TO voc_aggregator;
GRANT SELECT ON TelephonyProvider.call_summary            TO voc_aggregator;
GRANT SELECT ON TelephonyProvider.transcript              TO voc_aggregator;
GRANT SELECT ON voc.complaint                    TO voc_aggregator;     -- legacy_sheet path
GRANT SELECT ON customer_360.order_patient       TO voc_aggregator;     -- post-pass enrichment
GRANT SELECT ON specialist_360.identity              TO voc_aggregator;     -- FK target validation

-- voc_orchestrator (mutation path — workbench writes)
GRANT USAGE ON SCHEMA voc_complaints TO voc_orchestrator;
GRANT SELECT ON ALL TABLES IN SCHEMA voc_complaints TO voc_orchestrator;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA voc_complaints TO voc_orchestrator;

-- voc_orchestrator UPDATE column allowlist on case
-- (workbench mutation surface — supports classification override + investigator workflow + manual entry of missing IDs)
GRANT UPDATE (
    -- Classification + sentiment + summary
    pipeline_status, voc_category, voc_subcategory, voc_category_source, voc_category_confidence,
    summary, sentiment, corrective_action, preventive_action, immediate_corrective_action,
    customer_sentiment_post_call, customer_promised, investigation_notes,
    fatal_flag, error_flag, ticket_id,
    -- Manual ID linking (FD ticket with missing request_id, etc.)
    request_id, customer_id, specialist_id,
    manual_request_id_entered_at, manual_customer_id_entered_at, manual_specialist_id_entered_at,
    -- Manual TelephonyProvider S3 paste entry
    manual_TelephonyProvider_s3_url,
    -- Clarity verdict + structured customer-promise + LLM cost telemetry + capture-issue + send-undo
    clarity_verdict, clarity_decided_at, clarity_decided_by,
    customer_promise_items,
    llm_cost_usd_total, llm_model, llm_provider,
    capture_issue_flag, capture_issue_reasons,
    email_send_undo_until,
    -- Assignment + lifecycle
    assigned_to, assigned_at, pre_call_enrichment_at,
    call_attempted_at, call_completed_at, resolved_at, closed_at,
    capa_handoff_id, capa_handoff_at, capa_completed_at, capa_summary,
    email_sent_at, last_human_edit_at, last_action_at,
    sheet_appended_at, sheet_appended_row, refreshed_at, version
)
    ON voc_complaints.case TO voc_orchestrator;

-- voc_orchestrator INSERT on case_action (workbench-action audit emission)
GRANT INSERT (
    voc_case_id, action_type, action_at, actor, from_value, to_value, notes, external_event_id, external_source, actor_role
)
    ON voc_complaints.case_action TO voc_orchestrator;

-- voc_orchestrator INSERT on sheet_write_queue (close path enqueues)
GRANT INSERT (voc_case_id, enqueued_at) ON voc_complaints.sheet_write_queue TO voc_orchestrator;

-- Read-only consumers
GRANT USAGE ON SCHEMA voc_complaints TO voc_specialist_360;
GRANT SELECT ON ALL TABLES IN SCHEMA voc_complaints TO voc_specialist_360;

GRANT USAGE ON SCHEMA voc_complaints TO voc_customer_360;
GRANT SELECT ON ALL TABLES IN SCHEMA voc_complaints TO voc_customer_360;

GRANT USAGE ON SCHEMA voc_complaints TO voc_case_summary;
GRANT SELECT ON ALL TABLES IN SCHEMA voc_complaints TO voc_case_summary;

-- =============================================================================
-- 8. APPEND-ONLY ENFORCEMENT (mechanism, not honor-system — M15-G2 lesson)
-- =============================================================================
-- case_action is append-only. Even the schema owner cannot UPDATE/DELETE/TRUNCATE.
-- Owner-implicit privileges are revoked, then SELECT+INSERT re-granted.

REVOKE UPDATE, DELETE, TRUNCATE ON voc_complaints.case_action FROM voc_aggregator;
-- voc_aggregator keeps SELECT + INSERT only on case_action
-- voc_orchestrator already restricted to INSERT-only via column GRANT (above)

-- Default privileges: future tables created in voc_complaints by voc_aggregator
-- will NOT auto-grant UPDATE/DELETE on case_action-pattern names (sticky discipline)
ALTER DEFAULT PRIVILEGES FOR ROLE voc_aggregator IN SCHEMA voc_complaints
    REVOKE UPDATE, DELETE, TRUNCATE ON TABLES FROM voc_aggregator;

-- =============================================================================
-- 9. MIGRATION TRACKING
-- =============================================================================

INSERT INTO migrations.applied(name)
    VALUES ('076_voc_complaints_init')
    ON CONFLICT DO NOTHING;

COMMIT;
