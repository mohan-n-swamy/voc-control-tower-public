"""
Stage-1 kill-switch for email-dispatch — per LLD §Cross-cutting Stage-1 kill-switch
(lines 1852-1871) and LLD §3.4.

G-3.1 lint requirement: STAGE_1_ALLOWLIST and enforce_stage_allowlist() MUST live
ONLY in this file.  Pre-commit grep enforces this.

This module is a pure function — no imports from FastAPI, no DB, no subprocess.
Fully unit-testable without any server infrastructure.
"""


# --------------------------------------------------------------------------- #
# Stage-1 hardcoded allowlist (load-bearing — per LLD §Cross-cutting)          #
# --------------------------------------------------------------------------- #

STAGE_1_ALLOWLIST: frozenset[str] = frozenset(
    {
        "operator@ops.example.org",
        "staff1@ops.example.org",
    }
)


# --------------------------------------------------------------------------- #
# Exception                                                                     #
# --------------------------------------------------------------------------- #


class StageRecipientBlocked(Exception):
    """
    Raised by enforce_stage_allowlist() when a recipient is outside the
    current stage's allowlist.

    Caller (route handler) should translate this to HTTP 403 + log the
    blocked addresses (per LLD §3.2).
    """

    def __init__(self, message: str, blocked: set[str]) -> None:
        super().__init__(message)
        self.blocked = blocked


# --------------------------------------------------------------------------- #
# Enforcement function                                                          #
# --------------------------------------------------------------------------- #


def enforce_stage_allowlist(stage: int, recipients: set[str]) -> None:
    """
    Raise StageRecipientBlocked if any recipient is outside the allowlist
    for the current stage.

    Stage 1: allowlist = STAGE_1_ALLOWLIST (hardcoded, this file only).
    Stage 2/3/4: allowlist read from email.allowlist table — NOT enforced here;
    caller queries DB and passes the full effective set.

    Per LLD §3.4 + §Cross-cutting Stage-1 kill-switch:
    "effective_recipients ⊂ allowlist[STAGE] — if intersection is empty OR
    effective_recipients ⊄ allowlist → reject 403."

    Args:
        stage: current deployment stage (1 = shadow-review only)
        recipients: set of TO + CC email addresses resolved by rules_engine

    Raises:
        StageRecipientBlocked: if any recipient is outside the stage allowlist
    """
    if stage == 1:
        bad = recipients - STAGE_1_ALLOWLIST
        if bad:
            raise StageRecipientBlocked(
                f"Stage 1 only ships to {sorted(STAGE_1_ALLOWLIST)}; blocked: {sorted(bad)}",
                blocked=bad,
            )
    # Stage 2/3/4: caller supplies allowlist from DB — no hardcoded check here
    # (YAML is NOT the source of truth; per G-3.1 comment)
