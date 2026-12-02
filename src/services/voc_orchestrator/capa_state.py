"""
CAPA lifecycle state machine — independent of nps.callback_queue.

Maps to workbench.capa_ticket.status CHECK constraint (migration 021):

    issued ─► acknowledged ─► closed
           ─► disputed ─► upheld ─► closed
                       └─► overturned ─► closed

breached_at is a separate timestamp flag set by the SLA-breach worker when
NOW() > sla_due_at AND status='issued'. It is NOT a status — breached CAPAs
remain in 'issued' until the FieldSpecialist acts.

SLA window by severity (hardcoded for v0; configurable later):
    sev 5 / fatal : 12h
    sev 4        : 24h
    sev 3        : 48h
    sev 2        : 72h
    sev 1        : 120h (5d)
"""

from __future__ import annotations

# --------------------------------------------------------------------------- #
# State graph                                                                   #
# --------------------------------------------------------------------------- #

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "issued": frozenset({"acknowledged", "disputed"}),
    "acknowledged": frozenset({"closed"}),
    "disputed": frozenset({"upheld", "overturned"}),
    "upheld": frozenset({"closed"}),
    "overturned": frozenset({"closed"}),
    "closed": frozenset(),  # TERMINAL
}

ALL_STATES: frozenset[str] = frozenset(ALLOWED_TRANSITIONS.keys())
TERMINAL_STATES: frozenset[str] = frozenset(s for s, succ in ALLOWED_TRANSITIONS.items() if not succ)


# --------------------------------------------------------------------------- #
# Exceptions                                                                    #
# --------------------------------------------------------------------------- #


class InvalidCapaTransition(ValueError):
    def __init__(self, from_status: str, to_status: str) -> None:
        self.from_status = from_status
        self.to_status = to_status
        super().__init__(
            f"Invalid CAPA transition: {from_status!r} → {to_status!r}. "
            f"Allowed successors: {sorted(ALLOWED_TRANSITIONS.get(from_status, frozenset()))}"
        )


class UnknownCapaState(ValueError):
    pass


# --------------------------------------------------------------------------- #
# SLA window resolver                                                           #
# --------------------------------------------------------------------------- #

_SLA_HOURS_BY_SEVERITY: dict[int, int] = {
    5: 12,
    4: 24,
    3: 48,
    2: 72,
    1: 120,
}


def sla_window_hours(severity: int, *, is_fatal: bool = False) -> int:
    """Return the SLA window in hours for the given severity. Fatal-tier
    overrides to 12h regardless of numeric severity."""
    if is_fatal:
        return 12
    return _SLA_HOURS_BY_SEVERITY.get(int(severity), 24)


# --------------------------------------------------------------------------- #
# Validator                                                                     #
# --------------------------------------------------------------------------- #


def validate_capa_transition(from_status: str, to_status: str) -> None:
    if from_status not in ALL_STATES:
        raise UnknownCapaState(f"Unknown from_status: {from_status!r}")
    if to_status not in ALL_STATES:
        raise UnknownCapaState(f"Unknown to_status: {to_status!r}")
    if to_status not in ALLOWED_TRANSITIONS[from_status]:
        raise InvalidCapaTransition(from_status, to_status)
