"""
19-state transition validator for nps.callback_queue.status — per LLD §2.2.
State #19 `ready_to_call` added 2026-05-12 for case-page Section 11 gating.

G-2.4 requirement: all status transitions MUST go through transition() in this
module. Direct `UPDATE nps.callback_queue SET status=...` outside this file
is blocked by pre-commit lint.

ALLOWED_TRANSITIONS maps each state to the frozenset of valid successor states,
derived verbatim from LLD §2.2 table (lines 229-253).

Terminal states have an empty successor set — any transition FROM them raises
InvalidTransition.

State #19 `ready_to_call` added 2026-05-12: sits between `case_intake_done` and
`completed_call`; triggered by Section 11 click on the case page workbench.
"""

from datetime import datetime
from typing import Any

# --------------------------------------------------------------------------- #
# 18-state canonical transition graph — per LLD §2.2                           #
# --------------------------------------------------------------------------- #

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    # 1  pending — intake state
    "pending": frozenset({"queued", "skipped_dup", "failed"}),
    # 2  queued
    "queued": frozenset({"dialed", "failed"}),
    # 3  dialed
    "dialed": frozenset({"no_answer", "wrong_person", "completed_call", "failed"}),
    # 4  no_answer
    "no_answer": frozenset({"requeue", "done_no_callback"}),
    # 5  requeue → back to queued (max 3 attempts enforced in handler)
    "requeue": frozenset({"queued"}),
    # 6  wrong_person — TERMINAL
    "wrong_person": frozenset(),
    # 7  completed_call
    "completed_call": frozenset({"recording_received", "failed"}),
    # 8  recording_received
    "recording_received": frozenset({"transcribed", "failed"}),
    # 9  transcribed
    "transcribed": frozenset({"extracted", "failed"}),
    # 10 extracted
    "extracted": frozenset({"case_intake_done", "capture_issue", "failed"}),
    # 11 capture_issue — can loop back to extracted after manual review, or go to done
    "capture_issue": frozenset({"extracted", "done"}),
    # 12 case_intake_done
    #    Stage 1: → email_dispatched directly (no ticket_drafted)
    #    Stage 3 case page: → ready_to_call (Section 11 gate click)
    #    Stage 3+: → ticket_drafted
    "case_intake_done": frozenset({"ready_to_call", "ticket_drafted", "email_dispatched"}),
    # 19 ready_to_call — added 2026-05-12 (LLD §2.2 state #19)
    #    Triggered by Section 11 "Ready to call customer >" click on the case page.
    #    Successor: completed_call (once investigator has done the call) or failed.
    "ready_to_call": frozenset({"completed_call", "failed"}),
    # 13 ticket_drafted (Stage 3+ only path)
    "ticket_drafted": frozenset({"email_dispatched"}),
    # 14 email_dispatched
    "email_dispatched": frozenset({"done"}),
    # 15 done — TERMINAL
    "done": frozenset(),
    # 16 skipped_dup — TERMINAL
    "skipped_dup": frozenset(),
    # 17 failed — TERMINAL
    "failed": frozenset(),
    # 18 done_no_callback — TERMINAL (after 3 no_answer attempts)
    "done_no_callback": frozenset(),
}

# All 19 states (state #19 ready_to_call added 2026-05-12)
ALL_STATES: frozenset[str] = frozenset(ALLOWED_TRANSITIONS.keys())

# Terminal states (empty successor set)
TERMINAL_STATES: frozenset[str] = frozenset(s for s, successors in ALLOWED_TRANSITIONS.items() if not successors)


# --------------------------------------------------------------------------- #
# Exceptions                                                                    #
# --------------------------------------------------------------------------- #


class InvalidTransition(ValueError):
    """Raised when a requested state transition is not in ALLOWED_TRANSITIONS."""

    def __init__(self, from_status: str, to_status: str) -> None:
        self.from_status = from_status
        self.to_status = to_status
        super().__init__(
            f"Invalid transition: {from_status!r} → {to_status!r}. "
            f"Allowed successors: {sorted(ALLOWED_TRANSITIONS.get(from_status, frozenset()))}"
        )


class UnknownState(ValueError):
    """Raised when from_status or to_status is not in the 18-state enum."""


class ConcurrentTransitionError(RuntimeError):
    """
    Raised by transition_in_transaction when the optimistic-concurrency UPDATE
    matches 0 rows — meaning another actor already changed the status away from
    the expected from_status before this transaction could commit.

    Callers should surface this as HTTP 409 Conflict.
    """

    def __init__(self, queue_id: int, expected_from: str, to_status: str) -> None:
        self.queue_id = queue_id
        self.expected_from = expected_from
        self.to_status = to_status
        super().__init__(
            f"Concurrent transition conflict on queue_id={queue_id}: "
            f"expected status={expected_from!r} but row was already changed "
            f"(target was {to_status!r})."
        )


# --------------------------------------------------------------------------- #
# Validator                                                                     #
# --------------------------------------------------------------------------- #


def validate_transition(from_status: str, to_status: str) -> None:
    """
    Assert that from_status → to_status is a valid edge in the state graph.

    Raises:
        UnknownState: if either state is not in ALL_STATES
        InvalidTransition: if the edge is not in ALLOWED_TRANSITIONS
    """
    if from_status not in ALL_STATES:
        raise UnknownState(f"Unknown from_status: {from_status!r}")
    if to_status not in ALL_STATES:
        raise UnknownState(f"Unknown to_status: {to_status!r}")
    if to_status not in ALLOWED_TRANSITIONS[from_status]:
        raise InvalidTransition(from_status, to_status)


# --------------------------------------------------------------------------- #
# Atomic transition helper                                                      #
# --------------------------------------------------------------------------- #


async def transition(
    conn: Any,
    queue_id: int,
    from_status: str,
    to_status: str,
    by_actor: str,
    reason: str,
) -> datetime:
    """
    Atomically advance a queue row's status and append to nps.queue_state_log.

    Validates the transition edge first (raises InvalidTransition on bad edge).
    Writes both nps.callback_queue.status AND nps.queue_state_log atomically
    within the caller's transaction — satisfying G-2.4.

    DEPRECATED: Use voc_complaints_api.state_machine.transition() instead.
    The voc_orchestrator callback_queue stack (nps.*) is Phase 0 legacy.
    """
    validate_transition(from_status, to_status)

    raise NotImplementedError(
        "voc_orchestrator.state_machine.transition() is Phase-0 legacy. "
        "Use voc_complaints_api.state_machine (M16 production) instead. "
        "Phase-7 cutover will retire this callback_queue stack."
    )


# --------------------------------------------------------------------------- #
# Atomic DB transition (asyncpg) — G-2.4 enforcement                           #
# --------------------------------------------------------------------------- #


async def transition_in_transaction(
    conn: Any,
    queue_id: int,
    from_status: str,
    to_status: str,
    by_actor: str = "orchestrator",
    reason: str = "",
) -> datetime:
    """
    Atomically advance nps.callback_queue.status using optimistic concurrency.

    Algorithm (within caller's open transaction):
      1. Validate edge in ALLOWED_TRANSITIONS (raises InvalidTransition / UnknownState).
      2. UPDATE nps.callback_queue SET status=$to WHERE queue_id=$id AND status=$from
         RETURNING queue_id.
      3. If RETURNING rowcount == 0 → raise ConcurrentTransitionError (409 upstream).
      4. INSERT into nps.queue_state_log for audit.
      5. Return the UTC timestamp written to queue_state_log.at.

    Caller MUST hold the transaction open (asyncpg connection acquired via
    get_conn()) — this function does NOT commit or rollback.

    Args:
        conn:        asyncpg connection (must be inside a transaction).
        queue_id:    nps.callback_queue.queue_id to advance.
        from_status: Expected current status (optimistic-lock check).
        to_status:   Target status.
        by_actor:    Who is performing the transition (logged in queue_state_log).
        reason:      Human-readable reason (logged in queue_state_log).

    Returns:
        UTC datetime written to queue_state_log.at.

    Raises:
        UnknownState:            either state not in the 18-state enum.
        InvalidTransition:       edge not allowed per ALLOWED_TRANSITIONS.
        ConcurrentTransitionError: row's actual status != from_status (another actor won).

    DEPRECATED: Use voc_complaints_api.state_machine.transition_in_transaction() instead.
    """
    raise NotImplementedError(
        "voc_orchestrator.state_machine.transition_in_transaction() is Phase-0 legacy. "
        "Use voc_complaints_api.state_machine (M16 production) instead."
    )
