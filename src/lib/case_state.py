"""
case_state.py — section-state derivation helper for the 14-section case page.

Backend is source of truth for section_states (G-6 guard, HLD §5.1a).
Derives per-section visual state from:
  - nps.callback_queue.status   (queue pipeline state)
  - nps.callback_queue.recording_stage (mid-chain S3 progress; migration 024)
  - presence of nps.extraction row
  - presence of workbench.capa_ticket row

Section IDs map to the 14-section layout per HLD §5.1a and memory
project_case_page_layout_pdf.md.  Sections 1 (sticky header) and 4
(absorbed into §5) are omitted from the section_states dict — they
have no gating logic.

Section     What it shows                       Gate
-------     --------------------------          -----
"2"         Case header strip                   Always active/done
"3"         Inline data row (6 fields)          Always active/done
"5"         Customer signal card                Always active/done
"6"         Prior Freshdesk chats               Always active (async fetch)
"7"         Order timeline (OMS stepper)        Always active (async fetch)
"8"         Tests ordered (PII-hashed)          Always active (async fetch)
"9"         Customer record                     Always active (async fetch)
"10"        FieldSpecialist profile (4 sub-cards)        Always active (async fetch)
"11"        "Ready to call >" gating button     active → done after ready_to_call
"12"        S3 paste / recording chain          pending until 11 done; active while chain; done when recording_stage='done'
"13"        Post-conversation (LLM/transcript)  pending until 12 done (extraction exists)
"14"        Recommended action / verdict        pending until extraction exists + capa check

Per-section state values:
  "pending"  — locked; gating section not yet done
  "active"   — current section; user can interact
  "done"     — completed; compact summary card with edit-pencil

Design note: sections 2, 3, 5, 6, 7, 8, 9, 10 are always "active" (or "done"
if the whole case is closed). They are informational sections — not gating steps.
They become "done" only when the case itself reaches a terminal state (email_dispatched
or done). Before that, they stay "active" because the investigator can always
scroll back to them.

The gating progression is:
  Section 11 → Section 12 → Section 13 → Section 14

Per LLD §2.2 state machine (19 states):
  - case_intake_done         → Section 11 active
  - ready_to_call            → Section 11 done, Section 12 active
  - recording_stage = done   → Section 12 done, Section 13 active
  - extracted / case_intake_done (with extraction) → Section 13 active
  - capa_ticket issued       → Section 14 done

Terminal queue states (email_dispatched, done) → all sections done.
"""

from __future__ import annotations

from typing import Any

# States that mean "the whole case has been processed / closed".
_TERMINAL_CASE_STATUSES = frozenset(
    {
        "email_dispatched",
        "done",
        "done_no_callback",
        "wrong_person",
        "skipped_dup",
    }
)

# Always-informational sections (2, 3, 5, 6, 7, 8, 9, 10) — never "pending".
# These are data-display sections, not gating steps.
_ALWAYS_ACTIVE_SECTIONS = frozenset({"2", "3", "5", "6", "7", "8", "9", "10"})

SectionStates = dict[str, str]  # section_id → "pending" | "active" | "done"


def derive_section_states(
    queue_status: str,
    recording_stage: str | None,
    has_extraction: bool,
    has_capa_ticket: bool,
) -> SectionStates:
    """
    Derive per-section visual state from queue row + related-table presence flags.

    Args:
        queue_status:     nps.callback_queue.status (19-state enum string).
        recording_stage:  nps.callback_queue.recording_stage (migration 024).
                          None when S3 chain hasn't started yet.
        has_extraction:   True if at least one nps.extraction row exists for this queue_id.
        has_capa_ticket:  True if workbench.capa_ticket row exists for this queue_id.

    Returns:
        dict mapping section_id (str) → "pending" | "active" | "done".
        Section IDs included: "2","3","5","6","7","8","9","10","11","12","13","14".
    """
    states: SectionStates = {}

    # ── Always-informational sections ─────────────────────────────────────────
    # These flip to "done" only when the whole case is terminal.
    if queue_status in _TERMINAL_CASE_STATUSES:
        for sid in _ALWAYS_ACTIVE_SECTIONS:
            states[sid] = "done"
    else:
        for sid in _ALWAYS_ACTIVE_SECTIONS:
            states[sid] = "active"

    # ── Section 11: "Ready to call >" gating ──────────────────────────────────
    # pending  : never reaches here (only shown to investigator at case_intake_done+)
    # active   : queue is in a state where the investigator hasn't yet clicked "Ready"
    # done     : queue has advanced past ready_to_call (or is terminal)
    if queue_status in _TERMINAL_CASE_STATUSES:
        states["11"] = "done"
    elif queue_status == "ready_to_call" or _is_post_ready_to_call(queue_status):
        states["11"] = "done"
    else:
        # case_intake_done (or earlier — but bootstrap only returns rows that
        # have at least a callback_queue entry, so pending/queued/earlier states
        # return "active" for Section 11 as a fallback).
        states["11"] = "active"

    # ── Section 12: S3 paste / recording chain ────────────────────────────────
    # pending  : Section 11 not yet done
    # active   : ready_to_call set but chain not yet complete
    # done     : recording_stage = 'done'
    if states["11"] != "done":
        states["12"] = "pending"
    elif recording_stage == "done":
        states["12"] = "done"
    elif recording_stage is not None and recording_stage.startswith("failed_"):
        # Chain failed — section stays active so investigator can re-paste
        states["12"] = "active"
    elif recording_stage in {"fetching_audio", "transcribing", "paraphrasing"}:
        states["12"] = "active"
    elif queue_status in _TERMINAL_CASE_STATUSES:
        states["12"] = "done"
    else:
        # ready_to_call set, no chain started yet
        states["12"] = "active"

    # ── Section 13: Post-conversation (LLM understanding / transcript / notes) -
    # pending  : Section 12 not done
    # active   : extraction exists (LLM has run)
    # done     : capa_ticket issued (Section 14 completed) or terminal
    if states["12"] != "done" and not has_extraction:
        states["13"] = "pending"
    elif queue_status in _TERMINAL_CASE_STATUSES or has_capa_ticket:
        states["13"] = "done"
    else:
        states["13"] = "active"

    # ── Section 14: Recommended action / verdict ──────────────────────────────
    # pending  : Section 13 not yet active/done (no extraction)
    # active   : extraction exists, capa not yet issued
    # done     : capa_ticket exists or terminal
    if states["13"] == "pending":
        states["14"] = "pending"
    elif has_capa_ticket or queue_status in _TERMINAL_CASE_STATUSES:
        states["14"] = "done"
    else:
        states["14"] = "active"

    return states


def _is_post_ready_to_call(status: str) -> bool:
    """Return True for states that come AFTER ready_to_call in the pipeline.

    Excludes case_intake_done (that is BEFORE ready_to_call) and earlier states.
    Pipeline order: case_intake_done → ready_to_call → completed_call → …
    """
    return status in {
        "completed_call",
        "recording_received",
        "transcribed",
        "extracted",
        "capture_issue",
        "ticket_drafted",
        "email_dispatched",
        "done",
    }


def derive_section_states_from_row(
    row: Any,
    has_extraction: bool = False,
    has_capa_ticket: bool = False,
) -> SectionStates:
    """
    Convenience wrapper: derive section states from an asyncpg Record (or dict-like).

    Reads `status` and `recording_stage` from the row.
    `has_extraction` and `has_capa_ticket` are passed in from the caller
    (avoid N+1 by fetching them in the same SELECT COUNT query as the main row).
    """
    queue_status: str = row["status"] if row["status"] is not None else "pending"
    recording_stage: str | None = row["recording_stage"] if "recording_stage" in row else None
    return derive_section_states(
        queue_status=queue_status,
        recording_stage=recording_stage,
        has_extraction=has_extraction,
        has_capa_ticket=has_capa_ticket,
    )
