"""M24 RBAC — shared tier-resolution + enforcement lib.

Used by every M16+ FastAPI service. Resolves the X-Auth-Email header
into an AccessContext with tier + scope, then exposes a require_tier()
dependency factory for per-endpoint enforcement.

Composes with the existing auth_gate service (Google SSO + binary
email-allowlist + X-Auth-Email header set via nginx auth_request_set).
M24 adds the per-user tier layer on top — org_viewer is implicit
for any auth_gate-allowed email; voc_agent requires an active row in
rbac.user_role.

Spec: docs/plans/m24-rbac-stage1.md.

Public surface
--------------
- AccessContext      — frozen dataclass; email + tier + scope + grant window
- TIER_ORDER         — ordering map for require_tier()
- make_access_context_dep(pg_conn_factory) -> FastAPI dependency
- require_tier(min_tier) -> FastAPI dependency
- log_access(...)    — INSERT into rbac.access_log (caller controls TX)
- mask_pii_for_tier(payload, tier, revealed_fields=None) -> dict   — always-mask PII helper; pass revealed_fields to exempt specific keys

Usage in a FastAPI service
--------------------------
    from src.services.voc_complaints_api.deps import pg_conn
    from src.shared.auth_gate import make_access_context_dep, require_tier

    get_ctx = make_access_context_dep(pg_conn)

    @router.post(
        "/v1/voc/case/{voc_case_id}/resolve",
        dependencies=[Depends(require_internal_key), Depends(require_tier("voc_agent"))],
    )
    async def resolve(...): ...

The pg_conn_factory is a callable that returns a connection (psycopg
sync or async). The lib only uses .cursor() / .execute() / .fetchone()
so any DB-API-2-like cursor works.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional, Set

from fastapi import Header, HTTPException, Request
from prometheus_client import Counter

# --------------------------------------------------------------------------- #
# Tier model                                                                    #
# --------------------------------------------------------------------------- #

# Higher number = more privileged. org_viewer is the implicit floor.
# stakeholder is PARALLEL to voc_agent (NOT a strict superset) — both are
# above org_viewer but enforce different rights. v1 enforcement only
# uses voc_agent; stakeholder is schema-only.
#
# 2026-05-19 — rbac_admin was missing from this map, causing every
# require_tier("voc_agent") gate to 403 admin users (actual_rank fell back to
# 0 via .get(...,0)). rbac_admin is a STRICT SUPERSET of voc_agent for action
# rights (admins do everything agents do, plus rbac.user_role management).
# Ranks are LOCKED in specs/217-specialist-360-v2/decisions-G9-R6-R49-LOCKED.md §G-9.
# Gaps of 2 are deliberate: insert future tiers into a gap, NEVER renumber an existing
# rank -- every require_tier() call site compares against these integers.
#
# trainer is 5, BELOW voc_agent, on purpose. It is the narrowest role in the system:
# one write (in-session attendee marking) on sessions it owns. Ranking it above
# voc_agent would hand it VoC case rights it must never have. Two consequences that
# look like bugs and are not: a trainer sits below the VOC Workbench nav floor of 10
# (AppShell.tsx:86-93) and sees no VoC rail item, and require_tier("voc_agent")
# correctly rejects a trainer.
#
# Rank gates CAPABILITY only. WHICH ROWS a caller may touch is scope (require_scope
# below), and the two must never be conflated.
TIER_ORDER: dict[str, int] = {
    "org_viewer": 0,
    "trainer": 5,
    "voc_agent": 10,
    "stakeholder": 10,
    "hmo": 12,
    "logistic_manager": 14,
    "city_head": 16,
    "training_team": 18,
    "rbac_admin": 20,
}

# The tiers this resolver owns. Netra's review tiers (reviewer/adjudicator, mig 138)
# live in the same table but belong to a different consumer and must stay excluded --
# a Netra-only user matches nothing here and falls to the org_viewer floor, which
# is correct. Derived from TIER_ORDER so the two can never drift apart.
VOC_TIERS: tuple[str, ...] = tuple(t for t in TIER_ORDER if t != "org_viewer")

rbac_downgrade_counter = Counter(
    "rbac_downgrade_total",
    "RBAC downgrades to org_viewer (tier resolution failure)",
    ["reason"],
)


@dataclass(frozen=True)
class AccessContext:
    """Resolved per-request tier + scope for the calling user.

    Built from X-Auth-Email + a SELECT on rbac.user_role. Returned by
    get_access_context() and consumed by require_tier() / route handlers.
    """

    email: str
    tier: str
    granted_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    scope: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Tier resolution                                                               #
# --------------------------------------------------------------------------- #


# SELECT clause shared between sync + async resolution paths.
#
# A single user may hold BOTH VOC tiers (voc_agent/stakeholder/rbac_admin)
# AND Netra review tiers (reviewer/adjudicator, mig 138) as separate active
# rows in this shared table. VOC and Netra are DIFFERENT consumers: Netra
# reads via its own netra_rbac_ro DSN and unions its own rows. So the VOC
# resolver must pick the user's highest-ranked VOC tier and IGNORE Netra-only
# rows — NOT "the newest row", which let a later Netra grant bury an existing
# rbac_admin (2026-07-09: adjudicator granted 2026-06-29 hid rbac_admin →
# whoami returned 'adjudicator' → unknown to TIER_ORDER → viewer floor →
# admin nav + PII reveal wrongly denied).
#
# Ranked filter keeps TIER_ORDER as the single source of truth for VOC ranks.
# A Netra-only user (no VOC row) matches nothing here → org_viewer floor
# (correct; unchanged).
def _build_tier_query() -> str:
    """Build the tier-resolution SQL from TIER_ORDER.

    DERIVED, not hand-kept. This query used to inline both the tier list and a
    second copy of the ranks -- an IN list naming the three v1 tiers, and an ORDER BY
    CASE repeating each of their rank numbers.

    (The superseded SQL is deliberately NOT reproduced here, in any form.
    ops/lint-voc-tier-set-drift.sh scans this file for tier-membership SQL clauses and
    cannot tell a docstring from code: quoting the old list makes the guard report live
    drift, and even an ellipsised version matches its pattern while yielding no tier
    names, which trips pipefail and aborts the lint before it checks the other sites.)

    That was the same ladder written twice. When 217 G-9 added five tiers, the map
    gained them and this query did not -- so a user granted 'trainer' matched no row
    here and silently fell to the org_viewer floor. The tier would exist in the
    map and grant nothing. Deriving both clauses from TIER_ORDER makes that class of
    drift impossible rather than merely detectable.
    """
    tiers = ", ".join(f"'{t}'" for t in VOC_TIERS)
    cases = " ".join(f"WHEN '{t}' THEN {TIER_ORDER[t]}" for t in VOC_TIERS)
    return (
        "SELECT tier, granted_at, expires_at, scope "
        "FROM rbac.user_role "
        "WHERE email = %s "
        "  AND active = TRUE "
        "  AND (expires_at IS NULL OR expires_at > NOW()) "
        f"  AND tier IN ({tiers}) "
        f"ORDER BY CASE tier {cases} ELSE 0 END DESC, "
        "         granted_at DESC "
        "LIMIT 1"
    )


_TIER_QUERY = _build_tier_query()


def _resolve_tier_sync(pg_conn_factory: Callable[[], Any], email: str) -> AccessContext:
    """Synchronous tier resolution via the caller's psycopg-style pool."""
    try:
        with pg_conn_factory() as conn:
            with conn.cursor() as cur:
                cur.execute(_TIER_QUERY, (email,))
                row = cur.fetchone()
    except Exception:
        # DB miss / role drop / network: degrade to org_viewer rather than
        # 500. Auth_gate has already allow-listed the email — read-only access
        # is the safe default.
        rbac_downgrade_counter.labels(reason="db_error").inc()
        return AccessContext(email=email, tier="org_viewer")

    if row is None:
        rbac_downgrade_counter.labels(reason="role_check_failed").inc()
        return AccessContext(email=email, tier="org_viewer")

    tier, granted_at, expires_at, scope = row[0], row[1], row[2], row[3]
    return AccessContext(
        email=email,
        tier=tier,
        granted_at=granted_at,
        expires_at=expires_at,
        scope=scope if isinstance(scope, dict) else {},
    )


def make_access_context_dep(
    pg_conn_factory: Callable[[], Any],
) -> Callable[..., AccessContext]:
    """Bind a pg_conn_factory + return the FastAPI dependency function.

    Each service has its own pg_conn factory (different role, different
    pool config) — this closure factory keeps the lib pure while letting
    services wire their connection without circular imports.

    The returned dependency:
      1. reads X-Auth-Email (set by nginx auth_request_set / auth_gate),
      2. lowercases it,
      3. queries rbac.user_role for an active grant,
      4. returns an AccessContext (tier defaults to org_viewer).

    401 if X-Auth-Email is missing — auth_gate should always set it; a
    missing header means the request bypassed auth_gate.
    """

    def get_access_context(
        request: Request,
        x_auth_email: Optional[str] = Header(default=None, alias="X-Auth-Email"),
    ) -> AccessContext:
        # request unused but kept for future per-IP / per-UA enrichment
        _ = request
        if not x_auth_email or not x_auth_email.strip():
            raise HTTPException(
                status_code=401,
                detail=(
                    "X-Auth-Email header missing. auth_gate should set this; "
                    "request appears to have bypassed the auth_request gate."
                ),
            )
        email = x_auth_email.strip().lower()
        return _resolve_tier_sync(pg_conn_factory, email)

    return get_access_context


# --------------------------------------------------------------------------- #
# require_tier — dependency factory                                             #
# --------------------------------------------------------------------------- #


def require_tier(min_tier: str) -> Callable[..., AccessContext]:
    """Returns a FastAPI dependency that asserts ctx.tier >= min_tier.

    min_tier must be one of TIER_ORDER keys ('org_viewer' | 'voc_agent').
    'stakeholder' as a required min_tier is supported but treated as parallel
    to 'voc_agent' — both rank 10 — so require_tier('voc_agent') accepts
    stakeholder callers too. v1 does NOT enforce stakeholder per-action scope.

    The dependency depends on the AccessContext that the SAME service has
    wired via make_access_context_dep(...). FastAPI resolves the dependency
    graph; require_tier uses get_access_context indirectly via a Depends.

    Usage:
        @router.post(
            "/v1/voc/case/{id}/resolve",
            dependencies=[Depends(require_tier("voc_agent"))],
        )
        async def resolve(...): ...

    403 raised when tier insufficient. 401 raised upstream (in
    get_access_context) when X-Auth-Email is missing.
    """
    if min_tier not in TIER_ORDER:
        raise ValueError(f"Unknown min_tier={min_tier!r}. " f"Allowed: {sorted(TIER_ORDER.keys())}")

    required_rank = TIER_ORDER[min_tier]

    def _checker(request: Request) -> AccessContext:
        # Pull the AccessContext from the request state. FastAPI doesn't
        # have a built-in "Depends on whatever the caller wired" mechanism,
        # so each service stashes its resolved ctx in request.state via a
        # small wrapper dependency (see deps.get_ctx in voc_complaints_api).
        ctx: Optional[AccessContext] = getattr(request.state, "access_context", None)
        if ctx is None:
            raise HTTPException(
                status_code=500,
                detail=(
                    "AccessContext not set on request.state. Service must "
                    "include the get_ctx dependency from make_access_context_dep()."
                ),
            )
        actual_rank = TIER_ORDER.get(ctx.tier, 0)
        if actual_rank < required_rank:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Insufficient tier: required={min_tier} "
                    f"(rank={required_rank}); actual={ctx.tier} "
                    f"(rank={actual_rank})."
                ),
            )
        return ctx

    return _checker


# --------------------------------------------------------------------------- #
# Scope enforcement (spec 217, SCREEN-LIST §2)                                  #
# --------------------------------------------------------------------------- #

# The scope vocabulary. Mirrors the CHECK on rbac.action_scope.scope_type that
# migration 202_v2_gov_governance widens to the J12 list.
#   national -> the whole fleet
#   city     -> one city code (people.hierarchy_v / hub_org.city)
#   hubs     -> an explicit list of hub ids
SCOPE_TYPES: tuple[str, ...] = ("national", "city", "hubs")


def _normalise_grants(granted: Any) -> list[tuple[str, Any]]:
    """Normalise whatever we were handed into [(scope_type, scope_value), ...].

    The authoritative grant store is rbac.action_scope ROWS -- flat scope_type /
    scope_value columns, MANY per user, soft-deleted via active=false (C15j; table in
    084_m24_rbac.sql, CHECK widened by 202). It is NOT a single JSONB blob, which is
    what the first version of this function assumed. Accepted inputs:

        {"scope_type": "city", "scope_value": "BLR"}      one action_scope row
        [{...}, {...}]                                     several rows (the real case)
        {"type": "city", "value": "BLR"}                    short form, used in tests
        {"grants": [...]}                                   wrapped

    Rows with active=false are dropped here, not later -- a revoked grant must never
    reach the comparison. Anything unrecognised yields no grants, i.e. deny.
    """
    if granted is None:
        return []
    if isinstance(granted, dict):
        if "grants" in granted:
            return _normalise_grants(granted.get("grants"))
        granted = [granted]
    if not isinstance(granted, (list, tuple)):
        return []

    out: list[tuple[str, Any]] = []
    for row in granted:
        if not isinstance(row, dict):
            continue
        if row.get("active") is False:  # explicit revoke; absent means active
            continue
        g_type = row.get("scope_type", row.get("type"))
        g_value = row.get("scope_value", row.get("value"))
        if isinstance(g_type, str) and g_type in SCOPE_TYPES:
            out.append((g_type, g_value))
    return out


def _hub_set(scope_value: Any) -> set[str]:
    """Hub ids from a 'hubs' grant value.

    202_v2_gov_governance.sql:73 records the storage as 'hub id list (JSON array text
    for hubs)' -- so the value arrives as a STRING like '["12","37"]', not a list.
    Accept the text form, a real list, and a comma-separated fallback. None yields the
    EMPTY set, never {"None"}: the naive str(h) over [None] made a request for the
    literal hub "None" succeed.
    """
    if scope_value is None:
        return set()
    if isinstance(scope_value, (list, tuple, set)):
        return {str(h) for h in scope_value if h is not None}
    if isinstance(scope_value, str):
        text = scope_value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                return set()
            if isinstance(parsed, list):
                return {str(h) for h in parsed if h is not None}
            return set()
        return {part.strip() for part in text.split(",") if part.strip()}
    return set()


def scope_allows(granted: Any, req_type: str, req_value: Optional[str]) -> bool:
    """Does any active grant in `granted` permit (req_type, req_value)?

    DENY BY DEFAULT. No grants, malformed grants, or an unknown scope type permit
    nothing. Every live rbac.user_role.scope is {} (18 active rows, 2026-08-30), so
    this returns False for every scoped request until grants are actually written --
    the correct failure direction.

    Only `national` widens. A city grant does not satisfy a national request; a hubs
    grant does not satisfy a city request -- hub->city membership lives in hub_org and
    inferring it here would be an authorisation decision made on absent data.
    """
    if req_type not in SCOPE_TYPES:
        return False
    grants = _normalise_grants(granted)
    if not grants:
        return False

    # Exact type match, with `national` the ONLY widening grant. An earlier version also
    # carried a breadth ladder (hubs < city < national) as defence in depth; a broken
    # fixture proved it unobservable -- deleting it changed no test, because the explicit
    # pair matching below already rejects every cross-type case. Unobservable code in an
    # authorisation path is worse than no code: it reads as a guard and cannot fail.
    for g_type, g_value in grants:
        if g_type == "national":
            return True
        if req_type == "city" and g_type == "city":
            if req_value and g_value is not None and str(g_value) == req_value:
                return True
        elif req_type == "hubs" and g_type == "hubs":
            if req_value and req_value in _hub_set(g_value):
                return True
    return False


def require_scope(
    req_type_param: str = "scope",
    req_value_param: str = "scope_value",
) -> Callable[..., AccessContext]:
    """FastAPI dependency asserting the CALLER'S GRANT covers the REQUESTED scope.

    This is the missing half of authorisation. require_tier answers "may this caller
    do this kind of thing"; require_scope answers "may they do it to THESE rows".
    Before this existed the shell resolved a scope and the API served whatever scope
    the request asked for -- so an HMO could edit the hash to ?scope=national and
    every scoped read would serve the whole fleet (risks.md:78).

    Reads the requested scope from query params, compares against ctx.scope, 403s on
    anything not granted. rbac_admin is NOT auto-national: an admin with no scope grant
    is denied like anyone else, because tier and scope are orthogonal and conflating
    them is the exact bug this guards.
    """

    def _checker(request: Request) -> AccessContext:
        ctx: Optional[AccessContext] = getattr(request.state, "access_context", None)
        if ctx is None:
            raise HTTPException(
                status_code=500,
                detail=(
                    "AccessContext not set on request.state. Service must "
                    "include the get_ctx dependency from make_access_context_dep()."
                ),
            )
        req_type = request.query_params.get(req_type_param)
        req_value = request.query_params.get(req_value_param)
        if req_type is None:
            raise HTTPException(
                status_code=422,
                detail=f"Missing required scope parameter {req_type_param!r}.",
            )
        if req_type not in SCOPE_TYPES:
            raise HTTPException(
                status_code=422,
                detail=(f"Unknown scope={req_type!r}. Allowed: {sorted(SCOPE_TYPES)}."),
            )
        if not scope_allows(ctx.scope or {}, req_type, req_value):
            raise HTTPException(
                status_code=403,
                detail=(f"Scope not granted: requested {req_type}" f"{'=' + req_value if req_value else ''}."),
            )
        return ctx

    return _checker


# --------------------------------------------------------------------------- #
# Access-log insert                                                             #
# --------------------------------------------------------------------------- #


def log_access(
    cur,
    *,
    ctx: AccessContext,
    service: str,
    endpoint: str,
    method: str,
    status_code: Optional[int] = None,
    pii_revealed: bool = False,
    notes: Optional[str] = None,
    purpose: Optional[str] = None,
    subject_specialist_id: Optional[int] = None,
) -> Optional[int]:
    """INSERT one row into rbac.access_log. Caller controls the TX.

    purpose / subject_specialist_id (spec 217 entity 35, migration 202) are added to the
    column list ONLY when passed, so callers that predate 202 keep today's INSERT and
    keep working on a database where 202 is not applied. V2-EXIT / V2-GOV always pass
    both — purpose is a closed list ('capacity review' | 'grievance' | 'audit') and is
    never written into notes.

    Synchronous psycopg cursor pattern (matches voc-complaints-api's
    audit.emit_action style). Failure to insert is the caller's problem;
    this lib does NOT swallow exceptions.

    Returns the inserted access_id, or None if the cursor did not return.
    """
    columns = ["email", "resolved_tier", "service", "endpoint", "method", "status_code", "pii_revealed", "notes"]
    values: list[Any] = [ctx.email, ctx.tier, service, endpoint, method, status_code, pii_revealed, notes]
    if purpose is not None:
        columns.append("purpose")
        values.append(purpose)
    if subject_specialist_id is not None:
        columns.append("subject_specialist_id")
        values.append(subject_specialist_id)
    cur.execute(
        f"""
        INSERT INTO rbac.access_log
            ({", ".join(columns)})
        VALUES ({", ".join(["%s"] * len(columns))})
        RETURNING access_id
        """,
        tuple(values),
    )
    row = cur.fetchone()
    return row[0] if row else None


# --------------------------------------------------------------------------- #
# PII masking for org_viewer                                                 #
# --------------------------------------------------------------------------- #

# Field names that hold customer PII. Match is case-sensitive; payloads use
# snake_case throughout this codebase.
#
# 2026-05-19 (Mohan): customer / patient NAME relaxed — investigators need
# the name on the case header to address the customer professionally.
# Number + tests + addresses STILL mask by default; reveal via POST /reveal
# (audit-logged). Social-media handles + actor names stay masked because
# they are not standard "address-the-customer-by-name" fields and may carry
# more identifying context (handle + region + bio fragments).
_NAME_FIELDS: frozenset[str] = frozenset(
    {
        # NOTE: customer_name + patient_name + name intentionally NOT here.
        # If you re-add them, update docs/plans/m18-pii-mask.md and audit-log
        # the policy change.
        # Pass-3 Axis 7 — social_media_api customer-identity fields (customer
        # PII; FieldSpecialist/internal names stay out per feedback_hmo_email_not_pii.md)
        "user_name",  # social_media customer social handle
        "profile_name",  # social_media customer profile name
        "user_unique_name",  # social_media customer social username
        # Pass-3 Axis 7 — request_journey actor can be a customer
        "actor_name",
        # Task #18 — test_name from PROD_ORDER_DB.TESTS (diagnostic test name = patient health PII)
        "test_name",
    }
)
_ADDRESS_FIELDS: frozenset[str] = frozenset(
    {
        "address",
        "delivery_address",
        "patient_address",
    }
)
_PHONE_FIELDS: frozenset[str] = frozenset(
    {
        "mobile_full",
        "mobile",
        "phone",
        "requester_phone",
        "customer_phone",
        "patient_mobile",
        # Pass-3 Axis 7 — social_media customer-mobile match field
        "matched_phone",
        # specialist_360_api /v1/draw drilldown — patient_number is a raw phone
        # number, unlike patient_name (deliberately excluded above, 2026-05-19).
        # Was returned fully unmasked (manufacturing-doctrine audit finding F3).
        "patient_number",
    }
)
_EMAIL_FIELDS: frozenset[str] = frozenset(
    {
        "email",
        "requester_email",
        "customer_email",
    }
)

# Already-masked fields produced by _safe views (M10 customer_360 etc.) —
# leave them alone. They are pre-masked at the DB layer and are SAFE for
# org_viewer to see.
_PREMASKED_FIELDS: frozenset[str] = frozenset(
    {
        "mobile_last4",
        "patient_mobile_last4",
        "pincode_prefix",
        "age_bucket",
        "city_code",
    }
)

# Free-text fields where LLM or upstream sources can regurgitate customer
# PII. Field name alone is not enough — the VALUE is prose. For
# org_viewer we run a conservative regex scrub for phone numbers + email
# addresses on these specific fields. voc_agent / stakeholder see the raw
# narrative unchanged.
#
# Why this allowlist (not blanket): we deliberately ONLY scrub fields that
# are KNOWN to carry free-form narrative. Applying the regex to every
# string in the payload would false-positive on request_id (10-digit
# numeric prefixed with city code), ticket_id, and other identifier
# columns that share digit-shape with phone numbers.
_FREETEXT_FIELDS: frozenset[str] = frozenset(
    {
        "summary",
        "text",
        "description",
        "action",
        "investigation_notes",
        "customer_promised",
        "capa_summary",
        "corrective_action",
        "preventive_action",
        "immediate_corrective_action",
        "corrective_action_taken",
        "preventive_action_proposed",
        "evidence_excerpt",
        "capa_evidence_excerpt",
        "root_cause_draft",
        "capa_root_cause_draft",
        "synthesis_text",
        "post_body",
        "message_text",
        "post_title",
        "notes",
        "description_text",
        # 2026-05-15 Axis 7 Pass-2 — 4 sibling services PII guard:
        "fd_subject",  # freshdesk_recent.interaction — customer-typed ticket subject
        "raw_content",  # adhoc.complaint — customer chat/email/social text
        "llm_summary",  # adhoc.complaint — LLM extract over raw_content (regurgitation)
        "override_summary",  # adhoc.complaint — associate override summary
        "effective_summary",  # adhoc.complaint_effective view — COALESCE(override, llm)
        "call_summary_text",  # TelephonyProvider.call_summary alias surface
        "summary_text",  # TelephonyProvider.call_summary native column
        # Pass-3 Axis 7 — LIVE-confirmed leaks across 4 sibling services:
        "feedback_comments",  # Pass-3 Axis 7 — LIVE leak in nps_api response (customer prose; emails seen)
        "key_quote",  # Pass-3 Axis 7 — TelephonyProvider LLM-extracted customer-voice highlight
        "raw_text",  # Pass-3 Axis 7 — TelephonyProvider STT transcript verbatim
        "next_action_hint",  # Pass-3 Axis 7 — TelephonyProvider LLM next-step hint (regurgitates customer phrasing)
        "payload_text",  # Pass-3 Axis 7 — request_journey free-text payload
        "raw_payload",  # Pass-3 Axis 7 — social_media full Konnect API payload echo
    }
)

# External evidence surfaces are useful only after an explicit reveal policy
# exists. Default responses must not expose URLs that can contain signed
# tokens, customer identifiers, transcripts, or recordings.
_SENSITIVE_LINK_FIELDS: frozenset[str] = frozenset(
    {
        "evidence_link",
        "supporting_evidence_links",
        "capa_supporting_evidence_links",
    }
)

# JSONB columns that arrive as parsed dict via psycopg3's default loader,
# but COULD arrive as a JSON-string under non-default adapter setups (or
# from tests / non-psycopg payloads). Defense-in-depth for case_action's
# from_value/to_value diffs which carry free-text fields nested 1 level
# deep ({"customer_promised": "Call mom at +91..."}). If the value is a
# string when a key in this set is hit, json.loads-then-walk so embedded
# _FREETEXT_FIELDS still get scrubbed.
#
# Added 2026-05-15 Axis 7 Pass-2 P0 — case_actions / case_linkages PII fix.
_JSONB_FIELDS: frozenset[str] = frozenset(
    {
        "from_value",
        "to_value",
        "customer_promise_items",
    }
)

# Indian mobile pattern — 10 digits starting 6-9, optionally prefixed
# +91 / 91, with optional [- . space] separators ANYWHERE between digits.
# Matches: "9876543210", "+91 9876543210", "+91-9876543210", "91-9876543210",
# "9876 543 210", "9876-543-210", "98765-43210", "+91 98765 43210",
# "9876.543.210". Conservative: leading digit must be 6-9 (Indian mobile);
# 10-digit numerics starting 0-5 (many request_id suffixes) are NOT matched.
# Word boundaries on both ends ensure alphanumeric-prefixed identifiers
# (e.g. request_id "BLR1007556") never match — \b only fires between a
# word + non-word char, and "RBLR..." carries no \b before the digits.
# Pass-3 Axis 7 — extended to catch spaced/dashed obfuscated mobiles seen
# in live customer prose (feedback_comments, raw_text, post_body).
_PHONE_RE = re.compile(r"\b(?:\+?91[-.\s]?)?[6-9](?:[-.\s]?\d){9}\b")

# Email pattern — local@domain.tld shape, tolerant of whitespace around the
# `@` (realistic chat-shape obfuscation: "foo @ bar.com"). Still requires a
# TLD of 2+ alpha chars; "foo@bar" (no TLD) intentionally NOT matched.
# Pass-3 Axis 7 — extended for spaced-@ obfuscation in customer prose.
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+\s*@\s*[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_NAME_MASK = "[CUSTOMER]"
_TEST_NAME_MASK = "[TEST]"
_ADDRESS_MASK = "[REDACTED]"


def _scrub_freetext(value: Any) -> Any:
    """Regex-scrub phones + emails out of a free-text string.

    Called for keys in `_FREETEXT_FIELDS` when tier='org_viewer'.
    Non-strings pass through unchanged (covers None + JSONB values that
    happen to have non-string values via Postgres -> Pydantic projection).
    """
    if not isinstance(value, str):
        return value
    value = _PHONE_RE.sub("[PHONE]", value)
    value = _EMAIL_RE.sub("[EMAIL]", value)
    return value


def _mask_phone(value: Any) -> Any:
    """Mask a phone field — keep last 4 digits if recognizable."""
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) >= 4:
        return f"****{digits[-4:]}"
    return "[REDACTED]"


def _mask_email(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str) or "@" not in value:
        return "[REDACTED]"
    local, _, domain = value.partition("@")
    if not local:
        return "[REDACTED]"
    return f"{local[0]}***@{domain}"


def _mask_value_for_field(field_name: str, value: Any) -> Any:
    """Apply the right mask for a known PII field name. Returns value unchanged
    for any field not in the PII set."""
    if field_name in _PREMASKED_FIELDS:
        return value
    if field_name in _NAME_FIELDS:
        # test_name uses a distinct sentinel so the UI can show "[TEST]" rather
        # than "[CUSTOMER]" — keeps the masking reason legible.
        mask = _TEST_NAME_MASK if field_name == "test_name" else _NAME_MASK
        return mask if value is not None else None
    if field_name in _ADDRESS_FIELDS:
        return _ADDRESS_MASK if value is not None else None
    if field_name in _PHONE_FIELDS:
        return _mask_phone(value)
    if field_name in _EMAIL_FIELDS:
        return _mask_email(value)
    return value


def _walk_mask(node: Any) -> Any:
    """Recursive PII mask — returns a NEW object; never mutates the input.

    Walks dicts + lists; primitive leaves pass through. dict keys are
    matched verbatim against _NAME_FIELDS / _ADDRESS_FIELDS / _PHONE_FIELDS
    / _EMAIL_FIELDS / _FREETEXT_FIELDS / _SENSITIVE_LINK_FIELDS.

    Free-text fields receive a regex scrub (phones + emails) rather than a
    blanket mask — the narrative remains readable while embedded PII is
    redacted. Field-name-keyed PII fields (customer_name, mobile_full,
    etc.) get the full blanket mask as before.
    """
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k in _SENSITIVE_LINK_FIELDS:
                out[k] = [] if isinstance(v, list) else None
            elif k in _NAME_FIELDS | _ADDRESS_FIELDS | _PHONE_FIELDS | _EMAIL_FIELDS:
                # Mask AT this level — do NOT recurse into the value
                # (a string value is the leaf; a dict here would be unusual
                # and gets blanket-masked anyway).
                out[k] = _mask_value_for_field(k, v)
            elif k in _FREETEXT_FIELDS:
                # Free-text: regex-scrub phones + emails out of the prose.
                # If the value is a list (e.g. investigation_notes can be
                # a JSON array in some payloads), scrub each string element.
                if isinstance(v, list):
                    out[k] = [_scrub_freetext(item) for item in v]
                else:
                    out[k] = _scrub_freetext(v)
            elif k in _JSONB_FIELDS:
                # JSONB diff fields (case_action.from_value / to_value, etc.)
                # psycopg3 returns these as parsed dict by default — fall
                # through to _walk_mask which descends and scrubs nested
                # _FREETEXT_FIELDS keys. Defense-in-depth: if a non-default
                # adapter or test payload feeds a JSON-string, parse it
                # before walking so embedded PII still gets scrubbed.
                if isinstance(v, str):
                    try:
                        parsed = json.loads(v)
                    except (ValueError, TypeError):
                        # Not valid JSON — treat the string as free-text
                        # rather than leaking it raw.
                        out[k] = _scrub_freetext(v)
                        continue
                    out[k] = _walk_mask(parsed)
                else:
                    out[k] = _walk_mask(v)
            else:
                out[k] = _walk_mask(v)
        return out
    if isinstance(node, list):
        return [_walk_mask(item) for item in node]
    # tuple / set / primitive: return unchanged
    return node


def mask_pii_for_tier(
    payload: dict,
    tier: str,
    revealed_fields: Optional[Set[str]] = None,
) -> dict:
    """Return a deep-copy of payload with PII fields masked.

    Task #18 semantics (2026-05-18): ALWAYS mask regardless of tier, UNLESS
    caller passes `revealed_fields` containing the specific field keys to
    exempt.  Prior behaviour — voc_agent received payload unchanged — is
    removed.  voc_agent now sees masked output by default; revealed values
    are returned only through the explicit POST /reveal endpoint which
    audit-logs each field access.

    Args:
        payload:         Top-level dict to mask.
        tier:            Caller tier (retained for signature compat + future
                         per-tier reveal policy).
        revealed_fields: Set of top-level field KEY NAMES to pass through
                         unmasked.  Currently honoured at the _walk_mask
                         call boundary — callers are expected to pass only
                         the exact field names they have fetched via the
                         reveal endpoint.  None (default) = mask everything.

    Returns a new dict tree with:
        names      → '[CUSTOMER]' (test_name → '[TEST]')
        addresses  → '[REDACTED]'
        phones     → '****<last4>'
        emails     → '<f>***@<domain>'
        free-text  → phone/email regex-scrubbed
        evidence links → null (lists → [])

    Pre-masked fields (mobile_last4, pincode_prefix, age_bucket, city_code)
    are left alone — they come from the M10 _safe views and are already safe.
    """
    if not isinstance(payload, dict):
        return payload
    masked = _walk_mask(payload)
    # _walk_mask returns a dict because payload is a dict on the top level.
    assert isinstance(masked, dict)  # noqa: S101 — internal invariant, not input validation
    # Overlay any caller-revealed fields back onto the masked result.
    # Only top-level keys are exempted (reveal endpoint fetches and returns
    # them directly; nesting-level reveal is not needed today).
    if revealed_fields:
        for key in revealed_fields:
            if key in payload:
                masked[key] = payload[key]
    return masked


__all__ = [
    "AccessContext",
    "TIER_ORDER",
    "make_access_context_dep",
    "require_tier",
    "log_access",
    "mask_pii_for_tier",
    "_TEST_NAME_MASK",
]
