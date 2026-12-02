"""adhoc_api LLM extractor — multimodal Claude Sonnet 4.6.

Per spec §6 — descriptive-output exception in
~/.claude/rules/llm-cost-engineering.md. Caching ON; batching SKIPPED.

# DESCRIPTIVE — caching only, no batching
# Free-form narrative summary + closed-set classification fields.
# Cache_control:ephemeral on system + tools blocks delivers ~90% cache-read
# discount across the warm 5-min window. DO NOT batch multiple pastes in one
# call (cross-contamination of evidence between pastes).

R3 cost circuit breaker:  M15_LLM_MAX_BUDGET_USD_PER_DAY env.
R4 image URL allowlist:   M15_ALLOWED_IMAGE_DOMAINS env (comma-sep).
R8 PII flag detection:    raw_content_pii_flag returned by tool.
R12 (P1 #11, 2026-05-16): PII scrub `raw_content` BEFORE Anthropic API call.
                          Uses src.lib.pii_scrubber.scrub (regex layer).
                          DPDPA: customer phone/email/PAN/Aadhaar/DOB/address
                          tokens replaced before egress. Mirrors the proven
                          pattern in src/workers/llm_extract_worker.py.

R13 (P0, 2026-05-16): image-paste path PII gap closed via block-by-default.
                      raw_image_urls flow through Anthropic vision UNSCRUBBED
                      — vision sees customer phones/names/addresses in
                      WhatsApp/email screenshots that the regex scrubber
                      cannot redact (we don't OCR images pre-send). Pilot
                      tradeoff: associates retype the text instead of
                      pasting screenshots. Gated by env M15_BLOCK_IMAGE_PII
                      (defaults to "1" = block).
                      Stress-tested 2026-05-16 — blocking deemed correct for
                      pilot phase; OCR+scrub pipeline is post-pilot work.
                      Block emits clear 422 + Prometheus counter so we can
                      measure how often images are attempted vs blocked.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional
from urllib.parse import urlparse

from prometheus_client import Counter

logger = logging.getLogger("adhoc-api.llm_extractor")

# ---------------------------------------------------------------------------
# R12 — pre-LLM PII scrub metrics (G-guard for unscrubbed-payload regressions)
# ---------------------------------------------------------------------------
# Always label by kind so we get a flat distribution:
#   kind=scrubbed   — text was scrubbed clean (any redactions OR none needed)
#   kind=residual   — residual PII detected in scrubbed text (G-guard)
#   kind=image_only — no raw_content text path; image bypass (known gap)
#   kind=empty      — neither text nor images
SCRUB_COUNTER = Counter(
    "adhoc_llm_payload_scrub_total",
    "adhoc_api LLM payload scrub outcomes by kind (R12 DPDPA G-guard)",
    ["kind"],
)
# Loud failure counter (assertion would trip in NON-PROD; in prod we log+count)
UNSCRUBBED_PAYLOAD_COUNTER = Counter(
    "adhoc_llm_unscrubbed_payload_total",
    "adhoc_api LLM payloads where a PII-shape phone/email/aadhaar/pan slipped "
    "through pii_scrubber.scrub (R12 G-guard — should always be 0)",
    ["pattern"],
)

# R13 — image-paste blocked counter (pilot mode)
# kind=blocked    — image flow was rejected by image_pii_block_enabled() check
# kind=allowed    — image flow was admitted (M15_BLOCK_IMAGE_PII=0 explicit opt-out)
IMAGE_PII_GATE_COUNTER = Counter(
    "adhoc_image_pii_gate_total",
    "adhoc_api image-paste gate outcomes (R13 DPDPA — images not OCR-scrubbed)",
    ["kind"],
)

LLM_PROVIDER = "anthropic"
LLM_MODEL_DEFAULT = "claude-sonnet-4-6"

# Fallback categories if coc_catalog/voc_taxonomy unreachable at boot
FALLBACK_CATEGORIES: tuple[str, ...] = (
    "Booking",
    "Sample Collection",
    "Logistics",
    "Medical",
    "Lab Excellence",
    "Customer Support",
    "Not A Complaint",
    "RNR",
    "Technical",
    "Suggestion",
    "Negative Rating",
)
FALLBACK_SUBCATEGORIES: tuple[str, ...] = (
    "Other",  # safest catch-all when boot-load fails
)

SENTIMENT_ENUM = ["positive", "neutral", "mixed", "negative", "distressed"]
SOURCE_INFERENCE_ENUM = [
    "email",
    "whatsapp",
    "chat",
    "phone_off_record",
    "verbal_walkin",
    "internal_observation",
    "other",
]
CHANNEL_INFERENCE_ENUM = ["D2C", "B2C", "Partner", "ServiceHub", "Amazon", "Other"]
NEXT_ACTION_ENUM = [
    "no_action",
    "capa_trigger",
    "callback",
    "escalate",
    "wrong_person",
    "request_more_info",
]


SYSTEM_PROMPT = """You are a VOC (Voice-of-Customer) classifier for Northstar Operations
(a B2C diagnostic-sample-collection service in India). You receive a customer-
facing complaint message that was pasted into the workbench by a VoC associate.

The message may be an email body, a WhatsApp text, a chat log, a verbal
recount, or an internal observation. Images (screenshots of WhatsApp threads
/ email screenshots / photos) may be attached. Read text + images together.

Your job is to emit a structured extraction by calling the `extract_complaint`
tool. Be careful — these classifications drive penalty + CAPA decisions, so
default to the conservative classification when uncertain.

Style for `summary`:
  - 1-2 sentences, BLUF, third-person, past-tense, factual
  - Lead with the customer's PRIMARY complaint
  - Mention the FieldSpecialist generically ("the FieldSpecialist") — never use names
  - 500-char max
  - Strip greetings / signatures / phone numbers; keep the issue

For `category` and `subcategory`:
  - Pick from the closed enums provided by the tool schema
  - Category is the high-level ORG taxonomy (Booking / Sample Collection /
    Logistics / Medical / Lab Excellence / Customer Support / etc.)
  - Subcategory is the specific failure-point — if unsure pick "Other"

For `sentiment`:
  - positive    → customer recommends or praises
  - neutral     → factual report, no strong tone either way
  - mixed       → both good and bad notes
  - negative    → clear dissatisfaction, but not in distress
  - distressed  → emotional / scared / angry / unwell — needs immediate human

For `source_inference` (which channel does this READ like?):
  - email                → formal greeting / signature / Re: header
  - whatsapp             → chat bubbles / emoji / phone-style brevity
  - chat                 → live-chat transcript with timestamps
  - phone_off_record     → associate recounting a phone call
  - verbal_walkin        → "customer said at hub"
  - internal_observation → team member flagging an issue (no customer voice)
  - other                → unclassifiable

For `channel_inference`:
  - D2C / B2C / Partner / ServiceHub / Amazon / Other (Amazon = Amazon Health)

For `next_action_hint`:
  - no_action          → resolved / info-only / customer is fine
  - capa_trigger       → confirmed FieldSpecialist-side issue; CoC penalty / training
  - callback           → customer needs follow-up by lab/ops
  - escalate           → manager attention (safety, legal, refund dispute)
  - wrong_person       → reached someone else; not the customer's complaint
  - request_more_info  → input too thin to classify; ask associate

For `fatal_flag`: TRUE iff the complaint includes a fatal CoC violation
(medical-safety breach, wrong-patient, biohazard, gross misconduct).
For `error_flag`: TRUE iff the message indicates an operational error
(late, multi-prick, broken sample, wrong test) regardless of fatality.

For `raw_content_pii_flag` (R8): TRUE iff the raw text/image contains
the customer's phone number, address, or full name in clear text. This
gates reveal-only visibility downstream. **NOTE — the text body has been
pre-scrubbed**: phone numbers appear as [PHONE], emails as [EMAIL],
addresses as [ADDR_NUM], Aadhaar as [AADHAAR], DOB as [DOB], PAN as [PAN],
account-like number clusters as [ACCOUNT], card numbers as [CARD], Hindi /
Kannada numeric strings as [HINDI_NUM] / [KANNADA_NUM]. If you see ANY of
these tokens in the text body, set `raw_content_pii_flag=TRUE` — they
indicate the customer voluntarily included PII in the paste. Do NOT invent
or guess the underlying values. **Images are NOT pre-scrubbed** — judge
their PII content directly from what you see.

For `confidence` (0.0-1.0): clarity of the customer's signal. Long clear
customer turns → 0.8-0.95. Short / ambiguous → 0.4-0.6. Image-only with
illegible text → 0.2-0.4."""


def _build_tool_definition(
    categories: tuple[str, ...],
    subcategories: tuple[str, ...],
) -> dict[str, Any]:
    """Build extract_complaint tool with category enums injected at boot."""
    return {
        "name": "extract_complaint",
        "description": "Emit a structured classification of a customer-facing VOC complaint.",
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "minLength": 5, "maxLength": 500},
                "category": {"type": "string", "enum": list(categories)},
                "subcategory": {"type": "string", "enum": list(subcategories)},
                "sentiment": {"type": "string", "enum": SENTIMENT_ENUM},
                "fatal_flag": {"type": "boolean"},
                "error_flag": {"type": "boolean"},
                "source_inference": {"type": "string", "enum": SOURCE_INFERENCE_ENUM},
                "channel_inference": {"type": "string", "enum": CHANNEL_INFERENCE_ENUM},
                "next_action_hint": {"type": "string", "enum": NEXT_ACTION_ENUM},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "raw_content_pii_flag": {"type": "boolean"},
            },
            "required": [
                "summary",
                "category",
                "sentiment",
                "source_inference",
                "channel_inference",
                "next_action_hint",
                "confidence",
                "raw_content_pii_flag",
            ],
        },
    }


# Sonnet 4.6 pricing as of 2026-05-14
_PRICE_INPUT_PER_M = 3.00
_PRICE_CACHED_PER_M = 0.30
_PRICE_CACHE_WRITE_PER_M = 3.75
_PRICE_OUTPUT_PER_M = 15.00


def compute_cost_usd(usage: Any) -> float:
    """Cost USD from anthropic.types.Usage (cache-read discount applied)."""
    inp = float(getattr(usage, "input_tokens", 0) or 0)
    out = float(getattr(usage, "output_tokens", 0) or 0)
    cache_read = float(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cache_create = float(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    cost = (
        (inp - cache_read - cache_create) * _PRICE_INPUT_PER_M / 1_000_000
        + cache_read * _PRICE_CACHED_PER_M / 1_000_000
        + cache_create * _PRICE_CACHE_WRITE_PER_M / 1_000_000
        + out * _PRICE_OUTPUT_PER_M / 1_000_000
    )
    return round(cost, 6)


def _load_categories_from_db() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Boot-time load from voc_taxonomy (canonical) → fallback to coc_catalog.violation_rule.

    Returns (categories, subcategories).
    """
    # Prefer voc_taxonomy.yaml (canonical taxonomy, single source of truth)
    try:
        from src.shared.voc_taxonomy import VOC_FAILURE_POINTS, VocCategory

        cats = tuple(c.value for c in VocCategory)
        subs_set: set[str] = set()
        for fp_set in VOC_FAILURE_POINTS.values():
            subs_set.update(fp_set)
        subs_set.add("Other")
        subs = tuple(sorted(subs_set))
        if cats and subs:
            return cats, subs
    except Exception as e:  # noqa: BLE001
        logger.warning(f"voc_taxonomy load failed, falling back to coc_catalog: {e}")

    # Fallback: coc_catalog.violation_rule
    try:
        from src.services.adhoc_api.deps import pg_conn

        with pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT domain FROM coc_catalog.violation_rule "
                    "WHERE version_effective_to IS NULL ORDER BY domain"
                )
                cats = tuple(r[0] for r in cur.fetchall())
                cur.execute(
                    "SELECT DISTINCT label FROM coc_catalog.violation_rule "
                    "WHERE version_effective_to IS NULL ORDER BY label LIMIT 600"
                )
                subs = tuple(r[0] for r in cur.fetchall())
        if cats and subs:
            subs_with_other = tuple(sorted(set(subs) | {"Other"}))
            return cats, subs_with_other
    except Exception as e:  # noqa: BLE001
        logger.warning(f"coc_catalog enum load failed, using hardcoded fallback: {e}")

    return FALLBACK_CATEGORIES, FALLBACK_SUBCATEGORIES


# Module-level boot cache (populated once at service boot via init_enums())
_CATEGORIES: tuple[str, ...] = FALLBACK_CATEGORIES
_SUBCATEGORIES: tuple[str, ...] = FALLBACK_SUBCATEGORIES
_TOOL_DEFINITION: dict[str, Any] = _build_tool_definition(_CATEGORIES, _SUBCATEGORIES)


def init_enums() -> None:
    """Boot hook — refresh enums from DB. Call once in lifespan."""
    global _CATEGORIES, _SUBCATEGORIES, _TOOL_DEFINITION
    cats, subs = _load_categories_from_db()
    _CATEGORIES = cats
    _SUBCATEGORIES = subs
    _TOOL_DEFINITION = _build_tool_definition(cats, subs)
    logger.info(
        f"adhoc_api extractor enums loaded: " f"{len(_CATEGORIES)} categories, {len(_SUBCATEGORIES)} subcategories"
    )


def get_tool_definition() -> dict[str, Any]:
    return _TOOL_DEFINITION


def get_categories() -> tuple[str, ...]:
    return _CATEGORIES


# ---------------------------------------------------------------------------
# R4 image URL allowlist
# ---------------------------------------------------------------------------


def _allowed_domains() -> set[str]:
    raw = os.environ.get("M15_ALLOWED_IMAGE_DOMAINS", "")
    return {d.strip().lower() for d in raw.split(",") if d.strip()}


def validate_image_urls(urls: list[str]) -> tuple[bool, Optional[str]]:
    """R4 + R13 — return (ok, rejection_reason).

    Empty allowlist means deny-all (fail-closed). Empty url list returns ok.

    R13 (2026-05-16) — when M15_BLOCK_IMAGE_PII=1 (default), reject ALL non-empty
    image URL lists with a DPDPA-rationale message. Customer screenshots
    (WhatsApp threads, email captures) carry customer phones/names/addresses
    that the regex scrubber cannot reach (we don't OCR images pre-vision).
    Blocking is the pilot-phase posture; OCR+scrub pipeline is post-pilot.

    Set M15_BLOCK_IMAGE_PII=0 to admit images (e.g. for non-customer ops
    contexts or staging-only review). Each admit is counted to
    `adhoc_image_pii_gate_total{kind=allowed}` for visibility.
    """
    if not urls:
        return True, None

    # R13 — image PII gate (block by default)
    if image_pii_block_enabled():
        IMAGE_PII_GATE_COUNTER.labels(kind="blocked").inc()
        return False, (
            "image-paste blocked (DPDPA): customer screenshots may carry "
            "phones/names/addresses that we cannot redact in vision mode. "
            "Retype the message text instead — text-path is PII-scrubbed. "
            "(M15_BLOCK_IMAGE_PII=1 — set to 0 to override.)"
        )

    # Image path admitted — count it so ops can see how often this fires.
    IMAGE_PII_GATE_COUNTER.labels(kind="allowed").inc()

    allowed = _allowed_domains()
    if not allowed:
        return False, "M15_ALLOWED_IMAGE_DOMAINS env empty — image URLs deny-all"
    for u in urls:
        try:
            host = urlparse(u).hostname or ""
        except Exception:  # noqa: BLE001
            return False, f"image_url unparseable: {u[:80]}"
        host = host.lower()
        # match-suffix: allow exact + subdomain
        if not any(host == d or host.endswith("." + d) for d in allowed):
            return False, f"image_url host '{host}' not in allowlist"
    return True, None


def image_pii_block_enabled() -> bool:
    """R13 — read env flag. Default = "1" (block).

    Treats "1"/"true"/"yes"/"on" (case-insensitive) as enabled; anything else
    disables the block. Fail-safe: an unset/typo env defaults to BLOCK
    (PII-safer posture).
    """
    raw = os.environ.get("M15_BLOCK_IMAGE_PII", "1").strip().lower()
    return raw in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# R3 cost circuit breaker
# ---------------------------------------------------------------------------


def daily_spend_usd(cur) -> float:
    """Sum cost_usd over last 24h from adhoc.extractor_log."""
    cur.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM adhoc.extractor_log " "WHERE invoked_at > NOW() - INTERVAL '24 hours'"
    )
    row = cur.fetchone()
    return float(row[0] or 0)


def max_budget_usd_per_day() -> float:
    raw = os.environ.get("M15_LLM_MAX_BUDGET_USD_PER_DAY", "5")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 5.0


# ---------------------------------------------------------------------------
# R12 — PII scrub layer (DPDPA gate before Anthropic egress)
# ---------------------------------------------------------------------------


def scrub_for_llm(text: str) -> tuple[str, dict[str, int]]:
    """Scrub PII from text before it leaves voc-control-tower for Anthropic.

    Returns:
        (scrubbed_text, redaction_counts) — `redaction_counts` is a dict of
        token-name → count, suitable for telemetry. Empty dict if no
        redactions fired (or text was empty).

    Uses the shared regex layer in `src.lib.pii_scrubber.scrub` (per
    `feedback_shared_lib_substrate.md` — reuse, don't reinvent). Customer
    name redaction is skipped because the M15 paste flow does NOT carry an
    `specialist_context.customer_name` — the LLM classifier itself is what
    derives whether a name is present (raw_content_pii_flag downstream).

    Idempotent: scrubbing an already-scrubbed string returns the same string
    (regex patterns do not match `[PHONE]` etc tokens).
    """
    if not text:
        return text or "", {}
    from src.lib.pii_scrubber import scrub as _scrub

    scrubbed = _scrub(text, specialist_context=None)

    # Count tokens for telemetry / audit. Cheap regex on the OUTPUT.

    counts: dict[str, int] = {}
    for token in (
        "[PHONE]",
        "[EMAIL]",
        "[CARD]",
        "[ACCOUNT]",
        "[HINDI_NUM]",
        "[KANNADA_NUM]",
        "[ADDR_NUM]",
        "[NAME]",
        "[AADHAAR]",
        "[DOB]",
        "[PAN]",
    ):
        n = scrubbed.count(token) - text.count(token)  # net new from scrub
        if n > 0:
            counts[token] = n
    return scrubbed, counts


def assert_no_residual_pii(scrubbed_text: str, *, prod: bool) -> None:
    """G-guard — runtime check that scrubbed text has no high-confidence PII.

    Detection uses pii_scrubber.detect_residual (same regex shapes that
    drive the upstream scrub). Logic:

      - In NON-PROD (prod=False): raises RuntimeError on residual phone/
        email/aadhaar/pan/card — fail-LOUD during dev/test.
      - In PROD (prod=True): logs WARNING + increments
        `adhoc_llm_unscrubbed_payload_total{pattern=...}` — fail-VISIBLE
        without dropping the payload (we'd rather classify than 500).

    Only the HIGH-CONFIDENCE patterns trip the assertion. `account` (any
    9-18 digit cluster) and address heuristics CAN false-positive on order
    IDs / SKUs and are not part of the assertion set.
    """
    from src.lib.pii_scrubber import detect_residual

    if not scrubbed_text:
        return
    found = detect_residual(scrubbed_text)
    # High-confidence PII shapes (Luhn-ish or +91 / email / aadhaar / pan)
    high_conf = {"phone", "email", "aadhaar", "pan", "card"} & set(found)
    if not high_conf:
        return

    for pattern in high_conf:
        UNSCRUBBED_PAYLOAD_COUNTER.labels(pattern=pattern).inc()

    detail = f"unscrubbed PII in LLM payload: {sorted(high_conf)}"
    if not prod:
        raise RuntimeError(detail)
    logger.warning(f"adhoc_llm_unscrubbed_payload — {detail}")


def _is_prod() -> bool:
    """Treat anything other than 'dev' / 'test' as prod (fail-safe default)."""
    env = (os.environ.get("VOC_CT_ENV") or os.environ.get("ENV") or "prod").lower()
    return env not in ("dev", "test", "ci", "local")


# ---------------------------------------------------------------------------
# Anthropic call shape
# ---------------------------------------------------------------------------


def build_user_content(
    raw_content: Optional[str],
    raw_image_urls: Optional[list[str]],
) -> list[dict[str, Any]]:
    """Build user message content blocks — text + image URL blocks.

    R12: text portion is PII-scrubbed via `scrub_for_llm()` before
    inclusion in the LLM payload. Image URLs are NOT scrubbed (separate
    follow-up — vision-side OCR/scrub pipeline).
    """
    blocks: list[dict[str, Any]] = []
    raw_text = (raw_content or "").strip()
    text_part: str = ""
    redaction_counts: dict[str, int] = {}
    if raw_text:
        text_part, redaction_counts = scrub_for_llm(raw_text)
        # G-guard — assert no residual high-confidence PII slipped through.
        assert_no_residual_pii(text_part, prod=_is_prod())
        SCRUB_COUNTER.labels(kind="scrubbed").inc()
    elif raw_image_urls:
        SCRUB_COUNTER.labels(kind="image_only").inc()
    else:
        SCRUB_COUNTER.labels(kind="empty").inc()

    if text_part:
        blocks.append({"type": "text", "text": f"Paste content:\n{text_part}"})
    elif raw_image_urls:
        blocks.append({"type": "text", "text": "Paste content: (image-only)"})
    for u in raw_image_urls or []:
        blocks.append(
            {
                "type": "image",
                "source": {"type": "url", "url": u},
            }
        )
    if not blocks:
        blocks.append({"type": "text", "text": "(empty)"})

    # Log redaction counts on every scrub (info level — for audit / cost tuning)
    if redaction_counts:
        logger.info(
            "adhoc_llm_scrub",
            extra={
                "redaction_counts": redaction_counts,
                "text_len_in": len(raw_text),
                "text_len_out": len(text_part),
            },
        )
    return blocks


def call_anthropic(
    client: Any,
    raw_content: Optional[str],
    raw_image_urls: Optional[list[str]],
    model: str = LLM_MODEL_DEFAULT,
) -> tuple[dict[str, Any], Any]:
    """Single Anthropic call. Returns (parsed_tool_input, usage)."""
    resp = client.messages.create(
        model=model,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[_TOOL_DEFINITION],
        tool_choice={"type": "tool", "name": "extract_complaint"},
        max_tokens=1024,
        messages=[
            {
                "role": "user",
                "content": build_user_content(raw_content, raw_image_urls),
            }
        ],
    )
    parsed: Optional[dict[str, Any]] = None
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == "extract_complaint":
            parsed = block.input  # type: ignore[attr-defined]
            break
    if parsed is None:
        raise RuntimeError(f"extract_complaint tool_use not found (stop_reason={resp.stop_reason})")
    return parsed, resp.usage


# ---------------------------------------------------------------------------
# Failure-mode classification (for extractor_log.status)
# ---------------------------------------------------------------------------


def classify_anthropic_error(exc: Exception) -> str:
    """Map an exception to extractor_log.status enum."""
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
    if "auth" in msg or "401" in msg or "unauthor" in msg:
        return "anthropic_auth"
    if "rate" in msg or "429" in msg:
        return "anthropic_429"
    if "image" in msg and ("fetch" in msg or "unreach" in msg or "url" in msg):
        return "image_url_unreachable"
    if "5xx" in msg or "500" in msg or "502" in msg or "503" in msg or "504" in msg:
        return "anthropic_5xx"
    if "apistatuserror" in name or "apierror" in name:
        return "anthropic_5xx"
    return "anthropic_5xx"


# ---------------------------------------------------------------------------
# Inline extractor — background-task entry point
# ---------------------------------------------------------------------------


def _get_pg_conn_write():
    """Resolve pg_conn_write via the deps module — patchable in tests."""
    from src.services.adhoc_api import deps

    return deps.pg_conn_write


def run_extractor(
    complaint_id: int,
    raw_content: Optional[str],
    raw_image_urls: Optional[list[str]],
    mode: str = "initial",
    model: Optional[str] = None,
) -> dict[str, Any]:
    """Run the LLM, write extractor_log row, UPDATE complaint llm_* cols.

    Idempotent: each invocation produces ONE extractor_log row. UPDATE on
    complaint only fires on ok-path. Failures leave llm_extracted_at NULL.

    Returns a small summary dict (used by sync re-extract).
    """
    pg_conn_write = _get_pg_conn_write()

    use_model = model or LLM_MODEL_DEFAULT
    dry_run = os.environ.get("EXECUTE_M15_LLM", "0") != "1"
    t0 = time.monotonic()
    result_summary: dict[str, Any] = {
        "complaint_id": complaint_id,
        "status": "unknown",
        "mode": mode,
        "dry_run": dry_run,
    }

    # ── 1. Dry-run short circuit (default in compose) ──
    if dry_run:
        try:
            with pg_conn_write() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO adhoc.extractor_log "
                        "(complaint_id, mode, status, llm_provider, llm_model, "
                        " tokens_in, tokens_out, cached_tokens_in, cost_usd, took_ms, error_detail) "
                        "VALUES (%s, %s, %s, %s, %s, 0, 0, 0, 0, %s, %s)",
                        (
                            complaint_id,
                            mode,
                            "anthropic_auth",  # tag dry_run as auth-skip
                            LLM_PROVIDER,
                            use_model,
                            int((time.monotonic() - t0) * 1000),
                            "EXECUTE_M15_LLM=0 dry-run",
                        ),
                    )
                    conn.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"dry-run extractor_log insert failed: {e}")
        result_summary["status"] = "dry_run"
        return result_summary

    # ── 2. R3 cost circuit breaker ──
    try:
        with pg_conn_write() as conn:
            with conn.cursor() as cur:
                spent = daily_spend_usd(cur)
                budget = max_budget_usd_per_day()
                if spent >= budget:
                    cur.execute(
                        "INSERT INTO adhoc.extractor_log "
                        "(complaint_id, mode, status, llm_provider, llm_model, took_ms, error_detail) "
                        "VALUES (%s, %s, 'budget_exceeded', %s, %s, %s, %s)",
                        (
                            complaint_id,
                            mode,
                            LLM_PROVIDER,
                            use_model,
                            int((time.monotonic() - t0) * 1000),
                            f"24h spend ${spent:.4f} >= cap ${budget:.4f}",
                        ),
                    )
                    conn.commit()
                    logger.warning(
                        f"budget_exceeded for complaint_id={complaint_id} " f"(spent ${spent:.4f} cap ${budget:.4f})"
                    )
                    result_summary["status"] = "budget_exceeded"
                    return result_summary
    except Exception as e:  # noqa: BLE001
        logger.error(f"budget check failed for complaint_id={complaint_id}: {e}")

    # ── 3. Image URL allowlist (R4 — also enforced at API layer; defense in depth) ──
    ok, reason = validate_image_urls(raw_image_urls or [])
    if not ok:
        try:
            with pg_conn_write() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO adhoc.extractor_log "
                        "(complaint_id, mode, status, llm_provider, llm_model, took_ms, error_detail) "
                        "VALUES (%s, %s, 'image_url_rejected', %s, %s, %s, %s)",
                        (
                            complaint_id,
                            mode,
                            LLM_PROVIDER,
                            use_model,
                            int((time.monotonic() - t0) * 1000),
                            (reason or "")[:300],
                        ),
                    )
                    conn.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"image-rejected log failed: {e}")
        result_summary["status"] = "image_url_rejected"
        return result_summary

    # ── 4. Anthropic call ──
    try:
        import anthropic  # noqa: F401
    except ImportError:
        logger.error("anthropic SDK not installed — skipping extraction")
        result_summary["status"] = "anthropic_5xx"
        return result_summary

    if not os.environ.get("ANTHROPIC_API_KEY"):
        try:
            with pg_conn_write() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO adhoc.extractor_log "
                        "(complaint_id, mode, status, llm_provider, llm_model, took_ms, error_detail) "
                        "VALUES (%s, %s, 'anthropic_auth', %s, %s, %s, 'ANTHROPIC_API_KEY missing')",
                        (
                            complaint_id,
                            mode,
                            LLM_PROVIDER,
                            use_model,
                            int((time.monotonic() - t0) * 1000),
                        ),
                    )
                    conn.commit()
        except Exception:  # noqa: BLE001
            pass
        result_summary["status"] = "anthropic_auth"
        return result_summary

    import anthropic as _ant  # type: ignore[no-redef]

    client = _ant.Anthropic()

    try:
        parsed, usage = call_anthropic(client, raw_content, raw_image_urls, model=use_model)
    except Exception as e:  # noqa: BLE001
        status = classify_anthropic_error(e)
        try:
            with pg_conn_write() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO adhoc.extractor_log "
                        "(complaint_id, mode, status, llm_provider, llm_model, took_ms, error_detail) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (
                            complaint_id,
                            mode,
                            status,
                            LLM_PROVIDER,
                            use_model,
                            int((time.monotonic() - t0) * 1000),
                            str(e)[:300],
                        ),
                    )
                    conn.commit()
        except Exception:  # noqa: BLE001
            pass
        result_summary["status"] = status
        result_summary["error"] = str(e)[:300]
        return result_summary

    # ── 5. Validate enums (defense in depth — tool schema usually catches) ──
    try:
        _validate_parsed(parsed)
    except ValueError as ve:
        try:
            with pg_conn_write() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO adhoc.extractor_log "
                        "(complaint_id, mode, status, llm_provider, llm_model, "
                        " tokens_in, tokens_out, cached_tokens_in, cost_usd, took_ms, error_detail) "
                        "VALUES (%s, %s, 'unparseable_response', %s, %s, %s, %s, %s, %s, %s, %s)",
                        (
                            complaint_id,
                            mode,
                            LLM_PROVIDER,
                            use_model,
                            int(getattr(usage, "input_tokens", 0) or 0),
                            int(getattr(usage, "output_tokens", 0) or 0),
                            int(getattr(usage, "cache_read_input_tokens", 0) or 0),
                            compute_cost_usd(usage),
                            int((time.monotonic() - t0) * 1000),
                            str(ve)[:300],
                        ),
                    )
                    conn.commit()
        except Exception:  # noqa: BLE001
            pass
        result_summary["status"] = "unparseable_response"
        result_summary["error"] = str(ve)
        return result_summary

    # ── 6. Persist llm_* on complaint + ok-row on extractor_log ──
    cost = compute_cost_usd(usage)
    took_ms = int((time.monotonic() - t0) * 1000)
    try:
        with pg_conn_write() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE adhoc.complaint SET
                        llm_summary             = %s,
                        llm_category            = %s,
                        llm_subcategory         = %s,
                        llm_sentiment           = %s,
                        llm_fatal_flag          = %s,
                        llm_error_flag          = %s,
                        llm_source_inference    = %s,
                        llm_channel_inference   = %s,
                        llm_next_action_hint    = %s,
                        llm_confidence          = %s,
                        llm_provider            = %s,
                        llm_model               = %s,
                        llm_tokens_in           = %s,
                        llm_tokens_out          = %s,
                        llm_cached_tokens_in    = %s,
                        llm_cost_usd            = %s,
                        llm_extracted_at        = NOW(),
                        raw_content_pii_flag    = %s
                    WHERE complaint_id = %s
                    """,
                    (
                        parsed.get("summary"),
                        parsed.get("category"),
                        parsed.get("subcategory"),
                        parsed.get("sentiment"),
                        parsed.get("fatal_flag"),
                        parsed.get("error_flag"),
                        parsed.get("source_inference"),
                        parsed.get("channel_inference"),
                        parsed.get("next_action_hint"),
                        float(parsed.get("confidence") or 0.0),
                        LLM_PROVIDER,
                        use_model,
                        int(getattr(usage, "input_tokens", 0) or 0),
                        int(getattr(usage, "output_tokens", 0) or 0),
                        int(getattr(usage, "cache_read_input_tokens", 0) or 0),
                        cost,
                        bool(parsed.get("raw_content_pii_flag")),
                        complaint_id,
                    ),
                )
                cur.execute(
                    "INSERT INTO adhoc.extractor_log "
                    "(complaint_id, mode, status, llm_provider, llm_model, "
                    " tokens_in, tokens_out, cached_tokens_in, cost_usd, took_ms) "
                    "VALUES (%s, %s, 'ok', %s, %s, %s, %s, %s, %s, %s)",
                    (
                        complaint_id,
                        mode,
                        LLM_PROVIDER,
                        use_model,
                        int(getattr(usage, "input_tokens", 0) or 0),
                        int(getattr(usage, "output_tokens", 0) or 0),
                        int(getattr(usage, "cache_read_input_tokens", 0) or 0),
                        cost,
                        took_ms,
                    ),
                )
                conn.commit()
    except Exception as e:  # noqa: BLE001
        logger.error(f"persist failed for complaint_id={complaint_id}: {e}")
        result_summary["status"] = "anthropic_5xx"
        result_summary["error"] = str(e)[:300]
        return result_summary

    result_summary["status"] = "ok"
    result_summary["cost_usd"] = cost
    result_summary["category"] = parsed.get("category")
    result_summary["sentiment"] = parsed.get("sentiment")
    return result_summary


def _validate_parsed(parsed: dict[str, Any]) -> None:
    """Defense-in-depth: confirm LLM output matches our enums."""
    if not isinstance(parsed, dict):
        raise ValueError("parsed not dict")
    for f in (
        "summary",
        "category",
        "sentiment",
        "source_inference",
        "channel_inference",
        "next_action_hint",
        "confidence",
    ):
        if parsed.get(f) is None:
            raise ValueError(f"missing field: {f}")
    if parsed.get("sentiment") not in SENTIMENT_ENUM:
        raise ValueError(f"bad sentiment: {parsed.get('sentiment')}")
    if parsed.get("source_inference") not in SOURCE_INFERENCE_ENUM:
        raise ValueError(f"bad source_inference: {parsed.get('source_inference')}")
    if parsed.get("channel_inference") not in CHANNEL_INFERENCE_ENUM:
        raise ValueError(f"bad channel_inference: {parsed.get('channel_inference')}")
    if parsed.get("next_action_hint") not in NEXT_ACTION_ENUM:
        raise ValueError(f"bad next_action_hint: {parsed.get('next_action_hint')}")
    if parsed.get("category") not in _CATEGORIES:
        raise ValueError(f"bad category: {parsed.get('category')}")
    conf = parsed.get("confidence")
    if not isinstance(conf, (int, float)) or not (0.0 <= float(conf) <= 1.0):
        raise ValueError(f"bad confidence: {conf}")
    summary = parsed.get("summary") or ""
    if len(summary) > 500:
        raise ValueError(f"summary too long: {len(summary)} chars")


# ---------------------------------------------------------------------------
# healthz Anthropic probe (cached 60s; mirror M14 Konnect-probe pattern)
# ---------------------------------------------------------------------------

_anth_probe_cache: tuple[bool, str, float] | None = None
_ANTH_PROBE_TTL_S = 60


def probe_anthropic(*, force: bool = False) -> tuple[bool, str]:
    """Cheap auth probe — returns (ok, detail). Cached 60s."""
    global _anth_probe_cache
    now = time.time()
    if _anth_probe_cache is not None and not force:
        ok, detail, ts = _anth_probe_cache
        if now - ts < _ANTH_PROBE_TTL_S:
            return ok, detail

    if not os.environ.get("ANTHROPIC_API_KEY"):
        _anth_probe_cache = (False, "anthropic_no_key", now)
        return False, "anthropic_no_key"

    try:
        import anthropic
    except ImportError:
        _anth_probe_cache = (False, "anthropic_sdk_missing", now)
        return False, "anthropic_sdk_missing"

    try:
        client = anthropic.Anthropic()
        # 1-token ping — minimal cost. If 401 → auth fail; other errors → degrade.
        client.messages.create(
            model=LLM_MODEL_DEFAULT,
            max_tokens=1,
            messages=[{"role": "user", "content": "ping"}],
        )
        _anth_probe_cache = (True, "ok", now)
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        status = classify_anthropic_error(e)
        if status == "anthropic_auth":
            _anth_probe_cache = (False, "anthropic_auth", now)
            return False, "anthropic_auth"
        # Transient — treat as ok-with-warning so healthz doesn't flap
        _anth_probe_cache = (True, f"degraded:{status}", now)
        return True, f"degraded:{status}"


def reset_probe_cache() -> None:
    """Tests use this; not part of public API."""
    global _anth_probe_cache
    _anth_probe_cache = None
