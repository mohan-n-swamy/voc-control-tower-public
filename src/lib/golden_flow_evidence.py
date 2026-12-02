"""Snapshot Golden Flow evidence during refresh; export without upstream queries."""
from __future__ import annotations

import csv
import io
import json
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("golden_flow_evidence")

IST = ZoneInfo("Asia/Kolkata")
VERSION = "golden-flow-evidence-2026-10-26-v6-accession-dept-scan"
# Single source for the logistics clock switch. Samples collected (IST) on or after this date are
# timed collected -> RL connector drop; earlier ones collected -> lab accession scan. Ops moved to
# the connector drop once RL was live on all routes (FieldOpsDirector 2026-09-23; drop coverage 88-95% from
# 16 Oct). Rendered into golden_flow_order_grain.sql and golden_flow_evidence.sql as
# {connector_drop_from}; the UI disclaimer states the same date.
CONNECTOR_DROP_FROM_IST = "2026-10-16"
# D2 switch (Mohan 2026-10-26, AnalyticsOwner's 19 Oct definition): samples collected (IST) on or after this
# date measure Accession TAT = DEPARTMENT_ENTRY - COALESCE(SAMPLE_RECEIVED_TIME, RL_CONNECTOR_DROP_TIME)
# over ACCESSION_TAT; earlier ones keep connector drop -> accession scan, so stored weeks do not change.
# Rendered as {accession_dept_from}.
ACCESSION_DEPT_FROM_IST = "2026-10-26"
RULES = {
    "reading": "record_type=order is one order. Evidence rows belong to that request_id; never count evidence rows as orders. Blank means unknown/not applicable, not zero. All timestamps are IST (+05:30). Text beginning with a spreadsheet formula character is prefixed with an apostrophe for safety.",
    "snapshot": "Values are the source values observed at refresh. REPORT_ETA is the stored promise at refresh, including outsourced tests; it is not a history of original/revised promises. Reschedule history not retained by the source cannot be inferred.",
    "units": "Columns ending _minutes or _seconds state their units. Raw *_tat, processing_time, lab_time and logistic_time are source-native values; do not assume they share units. Use lab_processing_elapsed_minutes for accession-to-first-tech-save and approval_elapsed_minutes for first-tech-save-to-doctor-approval. Negative durations remain visible for source-quality review.",
    "denominator": "OMS status=6 and a report was sent. Period is the IST week/month of the latest report sent. CSV contains the selected drilldown only, not the entire denominator.",
    "g1": "Any nonblank RESCHEDULE_REASON excluding case-insensitive substrings Customer initiated, Wanted a different time, Patient rescheduled, Patient request, Patient not available, PPBS, Customer not available, Customer Rescheduled, Walkin- Directly customer. Order Edit counts only if SOURCE is nonnull and not Patient App, Patient Public Form, camp_qr_code, Trf App. NULL reason does not count.",
    "g2": "Any task with descheduled timestamp and nonblank REASSIGNMENT_REASON excluding case-insensitive Customer, Patient or Walkin. NULL reason does not count.",
    "g3": "Any task of the request in GOLD.LOGISTICS.LOGISTICS_ARRIVAL_OT with CX_OT_FLAG=0: the company CX arrival OT verdict, the same one the WBR Cx Arrival OT% (Inc Cancelled) row reads. On-demand is on time within slot+5 min, scheduled within slot+10 min; OTP-validated tasks must complete within 30 min of validation; cancelled/rescheduled tasks are scored by ot_bucket; tasks cancelled before assignment (non-DO) have no flag and do not count. The CX_OT_VAL text is not used. At-Home only: other collection types never fire G3.",
    "g4": "Any Citadel test REPORT_SENT_AT > REPORT_ETA, with both present. Compare the same test, including outsourced tests; no grace. No deletion/duplicate filter is applied by the current flag.",
    "g5": "Any Citadel SAMPLE_METADATA row with REJECTED_AT present and DELETED_AT absent. Lab rejection timestamps alone do not set this flag.",
    "g6": "Any complaint in either store with category/subcategory in the exported fatal_pair rules, OR voc_complaints.case.fatal_flag=true. The historical sheet fatal text is not used.",
    "g7": "Any scorecard row with TASK_STATUS=3 and DELETED_AT absent whose SPECIALIST_NPS<=3 (1-5 source scale). Missing response is not a zero score.",
    "g8": "Any scorecard row with TASK_STATUS=3 and DELETED_AT absent: SPECIALIST_NEEDLE_PRICK_EXPERIENCE in HurtsEvenMore,HurtsWholeLot,HurtsWorst OR SPECIALIST_PRICK_COUNT=MoreThanTwo. Independent of NPS response.",
    "accession": "Per OMS_ORDER_ID + CENTRAL_OMS_TEST_ID, accession is MIN(DEPARTMENT_ENTRY). Valid only when all matching lab rows have the same nonnull accession and report_sent is absent or >= accession. Keep all lab attempt rows to audit this check.",
    "late_arrival_lab": f"Per request, from non-deleted GOLD.LOGISTICS.LOGISTICS_SLA sample rows (row_kind=logistics_sample), the source of the WBR At-Home logistics rows. Each sample uses the data platform's own verdict against its LOGISTIC_TAT: DELAY_FLAG (collected to lab accession scan) when collected before {CONNECTOR_DROP_FROM_IST} IST, DELAY_FLAG_ON_CONNECTOR (collected to RL connector drop; the source falls back to the accession scan when no drop is recorded) from that date. Any late sample makes the request late; otherwise unknown if the request has no logistics rows or any sample has no collection time or no flag; else false.",
    "lab_delay": "Raw lab_delay: any late report with valid accession and report_sent > accession +180 minutes. This is accession-to-report time, not technician processing time.",
    "delivery_delay": "Raw delivery_delay: at least one late report, no lab_delay, and every late report has valid accession and report_sent <= accession +180 minutes.",
    "timing_unknown": "Raw timing_unknown: at least one late report, no lab_delay, and not every late report qualifies for delivery_delay.",
    "d1_transport_late": "Diagnostic only, never part of golden. Any non-deleted LOGISTICS_SLA sample with an RL connector drop where collected to drop exceeds that sample's LOGISTIC_TAT. Equality is on time. Samples without a drop are not measured.",
    "d2_accession_wait": "Diagnostic only, never part of golden. Any non-deleted LOGISTICS_SLA sample whose Accession TAT exceeds its ACCESSION_TAT (30 min; Camps 5 h). Collected on or after the accession_dept_from date: DEPARTMENT_ENTRY minus COALESCE(SAMPLE_RECEIVED_TIME, RL_CONNECTOR_DROP_TIME) (data platform definition, 19 Oct 2026). Earlier: RL connector drop to accession scan, measured only where a drop is recorded. Equality is on time; an end stamped before its start is not a wait.",
    "saved_by_lab": "Raw saved_by_lab: request logistics-late, zero late reports, and every test has report_sent and promised_report present.",
    "mixed_delay": "Raw mixed_delay: lab_delay and late_arrival_lab are both true; these may come from different tests of the request.",
    "stage_gates": "Stored late_arrival_lab requires no g1,g2,g3,g8. Stored saved_by_lab also requires no g5. Stored lab_delay,delivery_delay,timing_unknown,mixed_delay require those same exclusions plus g4=true. Ineligible flags are false. Raw evidence remains exported.",
    "golden": "Golden means no g1..g8. Each broken order drains once, at its first true flag in priority g1,g2,g3,g8,g5,g4,g6,g7. Late-arrival and saved-by-lab diagnostics do not add losses.",
    "display_mapping": "Stored g1=display G1 reschedule; g2=G2 cancellation; g3=G3 customer arrival; g8=G4 prick; late_arrival_lab=G5 information; g5=G6 rejection; lab_delay=G7; delivery_delay=G8; saved_by_lab=G9 information; g6=G10 fatal complaint; g7=G11 NPS. Stored g4 is overall report lateness, including unattributed timing.",
}

# Flat source-column contract, checked against the SQL by regression test.
EVIDENCE_COLUMNS = (
    'accession_delay_seconds',
    'accession_ist',
    'accession_source_consistent',
    'accession_tat',
    'accession_to_report_minutes',
    'accession_to_report_seconds',
    'accession_valid',
    'accession_wait_minutes',
    'accessioned_at_ist',
    'alnum_order_id',
    'alnum_test_id',
    'approval_elapsed_minutes',
    'arrived_at_ist',
    'cancellation_reason',
    'cancelled_on_ist',
    'central_oms_test_id',
    'citadel_sample_id',
    'city_code',
    'collect_later_reason',
    'collected_at_ist',
    'collection_seq',
    'collection_sequence_number',
    'complaint_received_ist',
    'completed_at_ist',
    'completed_on_ist',
    'connector_drop_time_fd_ist',
    'connector_pickup_at_ist',
    'created_at_ist',
    'created_on_ist',
    'cx_ot_flag',
    'cx_slot_ist',
    'd1_transport_late',
    'd2_accession_wait',
    'd3_lab_to_report',
    'delay_flag',
    'delay_flag_on_connector',
    'deleted_at_ist',
    'deleted_on_ist',
    'department',
    'department_entry',
    'department_entry_ist',
    'destination_lab_id',
    'doctor_approved_at_ist',
    'doctor_tat',
    'specialist_dropped_at_ist',
    'specialist_id',
    'specialist_needle_prick_experience',
    'specialist_nps',
    'specialist_prick_count',
    'specialist_single_needle_prick',
    'external_task_id',
    'fatal_pair_match',
    'final_slot_ist',
    'g1_reschedule',
    'g2_cancel',
    'g3_arrival_late',
    'g4_report_late',
    'g5_sample_reject',
    'g6_fatal_complaint',
    'g7_nps_detractor',
    'g8_painful_prick',
    'g8_responded',
    'home_city',
    'hub_name',
    'is_additional_task',
    'is_amended',
    'is_current_task',
    'is_duplicate',
    'is_otp_validated',
    'is_rejected',
    'lab_arrival_cutoff_ist',
    'lab_eta_ist',
    'lab_id',
    'lab_name',
    'lab_processing_deadline_ist',
    'lab_processing_elapsed_minutes',
    'lab_processing_threshold_minutes',
    'lab_tat',
    'lab_time',
    'lab_to_report_minutes',
    'lab_to_report_threshold_minutes',
    'lab_type',
    'lab_type_categories',
    'logistic_tat',
    'logistic_time',
    'logistic_time_on_accession',
    'logistic_time_on_connector',
    'logistics_clock',
    'logistics_late',
    'master_test_id',
    'min_received_time_ist',
    'mins_after_time',
    'not_received_at_ist',
    'not_received_reason',
    'nps_responded',
    'oms_order_id',
    'oms_test_id',
    'opened_at_ist',
    'order_completion_time_ist',
    'order_id',
    'order_status',
    'ot_bucket',
    'outsourced_at_ist',
    'paid_on_ist',
    'parent_sample_id',
    'partner_id',
    'partner_name',
    'processing_lab_id',
    'processing_lab_inhouse',
    'processing_lab_name',
    'processing_lab_type',
    'processing_tat',
    'processing_time',
    'reassignment_reason',
    'received_at_ist',
    'recollection_pending',
    'rejected_at_ist',
    'rejecting_lab',
    'rejection_reason',
    'report_completion_tat',
    'report_delay_minutes',
    'report_delay_seconds',
    'report_eta_ist',
    'report_sent_at_ist',
    'report_status',
    'reschedule_history_scope',
    'reschedule_reason',
    'rl_connector_drop_time_ist',
    'row_kind',
    'sample_collected_on_ist',
    'sample_id',
    'sample_number',
    'sample_received_time_ist',
    'sample_status',
    'sample_transferred_time_ist',
    'sched_task_id',
    'scheduled_on_ist',
    'servicing_lab_id',
    'source',
    'source_alnum_request_id',
    'source_collection_type',
    'source_collection_type_code',
    'source_deleted',
    'source_fatal_flag',
    'source_id',
    'source_table',
    'status',
    'survey_eligible',
    'survey_id',
    'swipe_location_validation',
    'task_acknowledged_date_time_ist',
    'task_arrived_date_time_ist',
    'task_cancellation_reason',
    'task_category',
    'task_completed_date_time_ist',
    'task_id',
    'task_marked_descheduled_time_ist',
    'task_reschedule_reason',
    'task_sequence',
    'task_started_date_time_ist',
    'task_status',
    'task_type',
    'tech_first_saved_at_ist',
    'test_id',
    'test_name',
    'transferred_at_ist',
    'transport_minutes',
    'updated_at_ist',
    'voc_category',
    'voc_subcategory',
)

# Keys only historical snapshots carry (evidence v3 and earlier: the TASKS +10 min arrival rule and the
# NEW_LABPROCESSING logistics verdict; v4 and earlier: D1 sample->hub and D2 hub->lab on the FieldSpecialist hub drop). The streaming CSV export builds its header before it reads any
# stored row, so every key ever persisted must stay in the header or old downloads fail mid-stream.
LEGACY_EVIDENCE_COLUMNS = (
    'arrival_delay_minutes',
    'arrival_grace_minutes',
    'd1_sample_to_hub',
    'd2_hub_to_lab',
    'hub_to_lab_minutes',
    'hub_to_lab_threshold_minutes',
    'logistics_channel',
    'logistics_source_channel',
    'logistics_source_deadline_ist',
    'logistics_source_delay_minutes',
    'logistics_source_elapsed_minutes',
    'logistics_source_late',
    'logistics_source_tat_hours',
    'sample_to_hub_minutes',
    'sample_to_hub_threshold_minutes',
)


def ist(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("timestamp must have a timezone before IST conversion")
    return value.astimezone(IST).isoformat()


def validate_evidence(order: dict, rows: list[dict], flags: dict[str, str]) -> None:
    for column, evidence_key in flags.items():
        observed = any(row.get(evidence_key) is True for row in rows)
        if observed != bool(order[column]):
            raise ValueError(f"Golden Flow evidence mismatch: {order['REQUEST_ID']} {column}")


def validate_lab_evidence(order: dict, rows: list[dict]) -> None:
    reports = [r for r in rows if r.get("row_kind") == "report_test"]
    if not reports:
        raise ValueError(f"Missing Golden Flow report evidence: {order['REQUEST_ID']}")
    logistics = [r for r in rows if r.get("row_kind") == "logistics_sample" and not r.get("source_deleted")]
    late_arrival = True if any(r.get("logistics_late") is True for r in logistics) else (
        None if not logistics or any(r.get("logistics_late") is None for r in logistics) else False)
    unknown_outcomes = late_reports = lab_late = delivery_late = 0
    for row in reports:
        accession, eta, sent = [datetime.fromisoformat(row[k]) if row.get(k) else None
                                for k in ("accession_ist", "report_eta_ist", "report_sent_at_ist")]
        valid = row["accession_valid"]
        unknown_outcomes += sent is None or eta is None
        late = bool(sent and eta and sent > eta)
        late_reports += late
        lab_late += bool(late and valid and sent > accession + timedelta(hours=3))
        delivery_late += bool(late and valid and sent <= accession + timedelta(hours=3))
    derived = {
        "LATE_ARRIVAL_LAB": late_arrival,
        "LAB_DELAY": lab_late > 0,
        "DELIVERY_DELAY": late_reports > 0 and lab_late == 0 and delivery_late == late_reports,
        "TIMING_UNKNOWN": late_reports > 0 and lab_late == 0 and delivery_late != late_reports,
        "SAVED_BY_LAB": late_arrival is True and late_reports == 0 and unknown_outcomes == 0,
        "MIXED_DELAY": lab_late > 0 and late_arrival is True,
    }
    for key, value in derived.items():
        if order.get(key) is not value:
            raise ValueError(f"Golden Flow evidence mismatch: {order['REQUEST_ID']} {key}")


def validate_period_evidence(order: dict, rows: list[dict], as_of: datetime) -> None:
    reports = [r for r in rows if r.get("row_kind") == "report_test"]
    sent = [datetime.fromisoformat(r["report_sent_at_ist"]) for r in reports if r.get("report_sent_at_ist")]
    if (not sent or max(sent).astimezone(IST).date() != order["COMPLETED_IST"]
            or max(sent) >= as_of or not any(r.get("order_status") == 6 for r in reports)):
        raise ValueError(f"Golden Flow report period changed during refresh: {order['REQUEST_ID']}")


def evidence_mismatch_mode() -> str:
    """Product default (QualityLead 2026-11-30): quarantine mismatched orders so the week can publish.

    GOLDEN_FLOW_EVIDENCE_MISMATCH_MODE=fail restores the old hard-fail behaviour.
    """
    mode = (os.environ.get("GOLDEN_FLOW_EVIDENCE_MISMATCH_MODE") or "quarantine").strip().lower()
    return mode if mode in ("quarantine", "fail") else "quarantine"


def capture_evidence(sfc, conn, orders: list[dict], fatal_ids: set[str], fatal_pairs: list[tuple[str, str]], as_of: datetime,
                     quarantined: set[str] | None = None):
    """Yield bounded enriched batches; caller persists each before fetching the next.

    When GOLDEN_FLOW_EVIDENCE_MISMATCH_MODE=quarantine (default), grain/evidence flag
    disagreements skip that order (id added to ``quarantined``) instead of aborting the run.
    """
    flags = {f"G{k}_{name.upper()}": f"g{k}_{name}" for k, name in (
        (1, "reschedule"), (2, "cancel"), (3, "arrival_late"), (4, "report_late"),
        (5, "sample_reject"), (7, "nps_detractor"), (8, "painful_prick"),
    )}
    selected = [o for o in orders if any(o[c] for c in flags)
                or str(o["REQUEST_ID"]).strip() in fatal_ids or str(o["ALNUM_REQUEST_ID"]).strip() in fatal_ids
                or any(o.get(c) is True for c in ("LATE_ARRIVAL_LAB", "SAVED_BY_LAB", "LAB_DELAY", "DELIVERY_DELAY", "TIMING_UNKNOWN", "MIXED_DELAY"))]
    template = Path(__file__).parents[1].joinpath("workers/sql/golden_flow_evidence.sql").read_text()
    rules = {**RULES, **{f"fatal_pair_{i + 1}": json.dumps(pair, ensure_ascii=False) for i, pair in enumerate(fatal_pairs)}}
    qset = quarantined if quarantined is not None else set()
    quarantine = evidence_mismatch_mode() == "quarantine"
    for start in range(0, len(selected), 500):
        batch = selected[start:start + 500]
        ids = [str(int(o["REQUEST_ID"])) for o in batch]  # numeric source identity, no SQL interpolation of text
        result = sfc.query(template.format(request_ids=",".join(ids), connector_drop_from=CONNECTOR_DROP_FROM_IST,
                                           accession_dept_from=ACCESSION_DEPT_FROM_IST),
                           timeout_s=300, nocache=True)
        by_id = {}
        for request_id, raw in result.rows:
            key = str(request_id)
            if key in by_id:
                raise ValueError("Duplicate Golden Flow evidence request")
            by_id[key] = json.loads(raw) if isinstance(raw, str) else raw
        aliases = sorted({str(o[k]).strip() for o in batch for k in ("REQUEST_ID", "ALNUM_REQUEST_ID")})
        with conn.cursor() as cur:
            cur.execute('''
                SELECT request_id::text, 'voc_complaints.case', voc_case_id::text,
                       voc_category, voc_subcategory, fatal_flag, received_at
                FROM voc_complaints."case" WHERE trim(request_id::text) = ANY(%s)
                UNION ALL
                SELECT request_id::text, 'analysis.historical_complaints', id::text,
                       voc_category, voc_subcategory, NULL::boolean, NULL::timestamptz
                FROM analysis.historical_complaints WHERE trim(request_id::text) = ANY(%s)
                ORDER BY 1, 2, 3
            ''', (aliases, aliases))
            complaints: dict[str, list[dict]] = {}
            for rid, source, pk, category, subcategory, fatal, received in cur.fetchall():
                complaints.setdefault(rid.strip(), []).append({
                    "row_kind": "complaint", "source_table": source, "source_id": pk,
                    "voc_category": category, "voc_subcategory": subcategory,
                    "source_fatal_flag": fatal, "complaint_received_ist": ist(received),
                    "fatal_pair_match": (category, subcategory) in fatal_pairs,
                    "g6_fatal_complaint": fatal is True or (category, subcategory) in fatal_pairs,
                })
        kept: list[dict] = []
        for order in batch:
            key = str(order["REQUEST_ID"])
            rows = by_id.get(key)
            try:
                if not isinstance(rows, list) or not rows:
                    raise ValueError(f"Missing Golden Flow evidence: {key}")
                validate_evidence(order, rows, {**flags, "NPS_RESPONDED": "nps_responded", "G8_RESPONDED": "g8_responded"})
                validate_lab_evidence(order, rows)
                validate_period_evidence(order, rows, as_of)
                for alias in {key, str(order["ALNUM_REQUEST_ID"]).strip()}:
                    rows.extend(complaints.get(alias, []))
                expected_fatal = key in fatal_ids or str(order["ALNUM_REQUEST_ID"]).strip() in fatal_ids
                if any(r.get("g6_fatal_complaint") is True for r in rows) != expected_fatal:
                    raise ValueError(f"Golden Flow complaint evidence changed during refresh: {key}")
            except ValueError as exc:
                msg = str(exc)
                if quarantine and "Golden Flow evidence mismatch" in msg:
                    qset.add(key)
                    log.warning("evidence_mismatch_quarantined", extra={"request_id": key, "err": msg[:200]})
                    continue
                raise
            order["EVIDENCE"] = {"version": VERSION, "captured_at_ist": ist(datetime.now(IST)),
                                 "refresh_started_at_ist": ist(as_of),
                                 "nps_responded": order["NPS_RESPONDED"],
                                 "prick_responded": order["G8_RESPONDED"], "rules": rules, "rows": rows}
            kept.append(order)
        yield kept
        for order in kept:
            order.pop("EVIDENCE", None)


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, datetime):
        return ist(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def csv_rows(cases: list[dict], order_columns: list[str], context: dict, emitted_rules=None):
    """Flat evidence rows, one summary per order, and embedded versioned rules."""
    snapshots = [c["evidence"] for c in cases if c.get("evidence")]
    evidence_columns = sorted(set(EVIDENCE_COLUMNS) | set(LEGACY_EVIDENCE_COLUMNS)
                              | {k for snapshot in snapshots for row in snapshot["rows"] for k in row})
    metadata = ["record_type", "evidence_status", "rules_version", "captured_at_ist", "refresh_started_at_ist", "computed_at_ist", "order_nps_responded", "order_prick_responded", "rule_key", "rule_description"]
    columns = list(dict.fromkeys([*order_columns, *context, *metadata, *evidence_columns]))

    if emitted_rules is None:
        emitted_rules = set()

    def generate():
        for case in cases:
            snapshot = case.get("evidence")
            common = {**context, **{k: case.get(k) for k in order_columns},
                      "computed_at_ist": ist(case.get("computed_at")),
                      "evidence_status": "captured" if snapshot else "not_captured",
                      "rules_version": snapshot["version"] if snapshot else None,
                      "captured_at_ist": snapshot["captured_at_ist"] if snapshot else None,
                      "refresh_started_at_ist": snapshot.get("refresh_started_at_ist") if snapshot else None,
                      "order_nps_responded": snapshot.get("nps_responded") if snapshot else None,
                      "order_prick_responded": snapshot.get("prick_responded") if snapshot else None}
            if snapshot:
                for key, description in snapshot["rules"].items():
                    rule = (snapshot["version"], key, description)
                    if rule not in emitted_rules:
                        emitted_rules.add(rule)
                        yield {k: _cell(v) for k, v in {**context, "record_type": "rule", "rules_version": rule[0], "rule_key": key, "rule_description": description}.items()}
            yield {k: _cell(v) for k, v in {**common, "record_type": "order"}.items()}
            if snapshot:
                for row in snapshot["rows"]:
                    # Summary identity/flags cannot be replaced by source field names.
                    yield {k: _cell(v) for k, v in {**row, **common, "record_type": "evidence"}.items()}
    return columns, generate()


def csv_chunks(columns, records, *, header=True):
    """Serialize bounded chunks, not the entire download in one string."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns)
    if header:
        writer.writeheader()
    for i, row in enumerate(records, 1):
        writer.writerow(row)
        if i % 100 == 0:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)
    if buf.tell():
        yield buf.getvalue()
