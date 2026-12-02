"""Strict server-side client for the frozen VoC -> CAPA Wizard v1 contract.

No browser credential path and no fallback to CAPA Wizard's end-user
``/api/capas`` primitives. The bridge fails closed until the dedicated
integration endpoints exist.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping, Optional, cast
from urllib.parse import quote, urlsplit

import httpx

CONTRACT_VERSION = "voc-capa-bridge.v1"
CREATE_PATH = "/api/integrations/v1/voc-capas"

_PHASE_GROUP_BY_NATIVE = {
    "INITIATION": "IDENTIFY",
    "FACTS_IMPACT": "IDENTIFY",
    "FACTS_INCIDENT": "IDENTIFY",
    "FISHBONE": "INVESTIGATE",
    "FIVE_WHY": "FIVE_WHYS",
    "ACTIONS": "ACTIONS",
    "REVIEW": "ACTIONS",
    "TRACKING": "ACTIONS",
    "IMPACT_ANALYSIS": "VERIFY",
    "CLOSURE": "VERIFY",
}
_STATUS_BY_NATIVE = {
    "DRAFT": "DRAFT",
    "GATHERING_FACTS": "IN_PROGRESS",
    "FISHBONE": "IN_PROGRESS",
    "FIVE_WHYS": "IN_PROGRESS",
    "DESIGNING_ACTIONS": "IN_PROGRESS",
    "IN_REVIEW": "AWAITING_VERIFY",
    "TRACKING": "IN_PROGRESS",
    "MEASURING_IMPACT": "IN_PROGRESS",
    "CLOSED_EFFECTIVE": "CLOSED",
    "CLOSED_FOLLOWUP": "CLOSED",
}
_REVIEW_MODES = frozenset({"GUIDED", "QUICK_FILL"})
_ACTION_TYPES = frozenset({"PREVENTION", "DETECTION"})
_MAX_RESPONSE_BYTES = 1_000_000
_MAX_ACTION_ITEMS = 500
_MAX_TEXT_LENGTH = 8_000
_MAX_URL_LENGTH = 2_048
_MAX_ID_LENGTH = 256
_MAX_SHORT_LENGTH = 128
_MAX_TIMESTAMP_LENGTH = 64
_MAX_ETAG_LENGTH = 512
_MAX_TOKEN_FILE_BYTES = 8 * 1024
_INTERNAL_EMAIL_DOMAINS = frozenset({"ops.example.org", "priority_pass.in"})
_DEPARTMENTS = frozenset({"Logistics", "Lab", "Phlebotomy", "Tech", "Billing", "Other"})
_ROOT_CAUSE_DEPTHS = frozenset({"SURFACE", "OPERATIONAL", "SYSTEMIC"})
_PENALTY_TYPES = frozenset({"Integrity", "Attitude", "Fatal", "Non-Fatal"})
_CREATE_REQUEST_KEYS = frozenset(
    {
        "contract_version",
        "source",
        "voc_case_id",
        "voc_ticket_ids",
        "summary",
        "incident_date",
        "department",
        "author_email",
        "customers_affected",
        "detection_time",
        "monetary_impact",
        "sla_breaches",
        "review_mode",
        "line_head_email",
        "due_date",
        "source_context",
        "initial_action_items",
        "initial_five_why_seed",
        "evidence",
    }
)
_SOURCE_CONTEXT_KEYS = frozenset(
    {
        "corrective_action_taken",
        "iap_action_applied",
        "penalty_type",
        "penalty_points_applied",
        "evidence_excerpt",
        "verdict_summary",
        "clarity_verdict",
    }
)
_INITIAL_ACTION_KEYS = frozenset({"type", "action", "owner_email", "due_date"})
_FIVE_WHY_KEYS = frozenset({"sequence", "answer", "depth_assessment"})
_EVIDENCE_KEYS = frozenset({"transcript_url", "recording_url", "additional_links"})


class CapaWizardError(RuntimeError):
    """Base error safe for worker classification."""


class CapaWizardDisabledError(CapaWizardError):
    """Bridge feature flag is off."""


class CapaWizardRetryableError(CapaWizardError):
    """Temporary network, throttle, or upstream failure."""

    def __init__(self, message: str, *, retry_after_seconds: Optional[int] = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class CapaWizardPermanentError(CapaWizardError):
    """Auth, schema, idempotency, or other non-retryable failure."""

    def __init__(self, message: str, *, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class CapaWizardNotModified(CapaWizardError):
    """Lite snapshot matched the supplied ETag."""


def bridge_enabled(env: Mapping[str, str] | None = None) -> bool:
    values = os.environ if env is None else env
    return values.get("CAPA_BRIDGE_ENABLED", "0").strip() == "1"


def canonical_json(payload: Mapping[str, Any]) -> str:
    """Stable standards-compliant JSON for hashing and replay checks."""

    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_payload_hash(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def idempotency_key_for_case(voc_case_id: int) -> str:
    if voc_case_id < 1:
        raise ValueError("voc_case_id must be positive")
    return f"voc-case:{voc_case_id}:capa:v1"


def _expect_exact_keys(value: Any, expected: frozenset[str], field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CapaWizardPermanentError(f"outbound {field} must be an object")
    actual = frozenset(value)
    if actual != expected:
        missing = ",".join(sorted(expected - actual)) or "none"
        unknown = ",".join(sorted(actual - expected)) or "none"
        raise CapaWizardPermanentError(f"outbound {field} shape mismatch (missing={missing}; unknown={unknown})")
    return value


def _outbound_string(
    value: Any,
    field: str,
    *,
    required: bool = True,
    max_length: int = _MAX_TEXT_LENGTH,
) -> Optional[str]:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise CapaWizardPermanentError(f"outbound {field} is invalid")
    if len(value) > max_length:
        raise CapaWizardPermanentError(f"outbound {field} is too long")
    return value


def _outbound_date(value: Any, field: str) -> str:
    raw = cast(str, _outbound_string(value, field, max_length=10))
    try:
        date.fromisoformat(raw)
    except ValueError as exc:
        raise CapaWizardPermanentError(f"outbound {field} is not an ISO date") from exc
    return raw


def _outbound_timestamp(value: Any, field: str) -> str:
    raw = cast(str, _outbound_string(value, field, max_length=_MAX_TIMESTAMP_LENGTH))
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CapaWizardPermanentError(f"outbound {field} is not an ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CapaWizardPermanentError(f"outbound {field} must include timezone")
    return raw


def _internal_email(value: Any, field: str) -> str:
    raw = cast(str, _outbound_string(value, field, max_length=_MAX_ID_LENGTH))
    if raw.count("@") != 1 or any(character.isspace() for character in raw):
        raise CapaWizardPermanentError(f"outbound {field} is not a valid email address")
    local, separator, domain = raw.lower().rpartition("@")
    if not separator or not local or domain not in _INTERNAL_EMAIL_DOMAINS:
        raise CapaWizardPermanentError(f"outbound {field} must use an approved internal email domain")
    return raw


def _validate_opaque_evidence_url(value: str, *, field: str) -> None:
    """Validate syntax and literal-host safety; callers must never fetch this URL."""

    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise CapaWizardPermanentError(f"{field} is not a valid URL") from exc
    if parsed.scheme not in {"http", "https"} or parsed.hostname is None:
        raise CapaWizardPermanentError(f"{field} must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise CapaWizardPermanentError(f"{field} must not contain credentials")
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost":
        raise CapaWizardPermanentError(f"{field} must not use a private literal host")
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        return
    if not literal_ip.is_global:
        raise CapaWizardPermanentError(f"{field} must not use a private literal host")


def validate_create_payload(payload: Mapping[str, Any]) -> None:
    """Fail closed on any outbound v1 drift before opening a socket."""

    data = _expect_exact_keys(payload, _CREATE_REQUEST_KEYS, "payload")
    if data["contract_version"] != CONTRACT_VERSION:
        raise CapaWizardPermanentError("outbound contract_version mismatch")
    if data["source"] != "voc-control-tower":
        raise CapaWizardPermanentError("outbound source mismatch")
    voc_case_id = data["voc_case_id"]
    if isinstance(voc_case_id, bool) or not isinstance(voc_case_id, int) or voc_case_id < 1:
        raise CapaWizardPermanentError("outbound voc_case_id is invalid")
    if data["voc_ticket_ids"] != [f"VOC-{voc_case_id}"]:
        raise CapaWizardPermanentError("outbound voc_ticket_ids mismatch")
    _outbound_string(data["summary"], "summary")
    _outbound_date(data["incident_date"], "incident_date")
    if data["department"] not in _DEPARTMENTS:
        raise CapaWizardPermanentError("outbound department is invalid")
    _internal_email(data["author_email"], "author_email")
    customers = data["customers_affected"]
    if isinstance(customers, bool) or not isinstance(customers, int) or not 1 <= customers <= 100_000:
        raise CapaWizardPermanentError("outbound customers_affected is invalid")
    _outbound_timestamp(data["detection_time"], "detection_time")
    money = data["monetary_impact"]
    if money is not None and (
        isinstance(money, bool)
        or not isinstance(money, (int, float))
        or not math.isfinite(float(money))
        or not 0 <= float(money) <= 1_000_000_000
    ):
        raise CapaWizardPermanentError("outbound monetary_impact is invalid")
    _outbound_string(data["sla_breaches"], "sla_breaches", required=False, max_length=2000)
    if data["review_mode"] not in _REVIEW_MODES:
        raise CapaWizardPermanentError("outbound review_mode is invalid")
    _internal_email(data["line_head_email"], "line_head_email")
    _outbound_date(data["due_date"], "due_date")

    context = _expect_exact_keys(data["source_context"], _SOURCE_CONTEXT_KEYS, "source_context")
    _outbound_string(context["corrective_action_taken"], "source_context.corrective_action_taken")
    _outbound_string(
        context["iap_action_applied"],
        "source_context.iap_action_applied",
        required=False,
        max_length=256,
    )
    if context["penalty_type"] is not None and context["penalty_type"] not in _PENALTY_TYPES:
        raise CapaWizardPermanentError("outbound source_context.penalty_type is invalid")
    points = context["penalty_points_applied"]
    if points is not None and (isinstance(points, bool) or not isinstance(points, int) or not 0 <= points <= 100_000):
        raise CapaWizardPermanentError("outbound source_context.penalty_points_applied is invalid")
    _outbound_string(
        context["evidence_excerpt"],
        "source_context.evidence_excerpt",
        required=False,
        max_length=4000,
    )
    _outbound_string(context["verdict_summary"], "source_context.verdict_summary")
    _outbound_string(
        context["clarity_verdict"],
        "source_context.clarity_verdict",
        max_length=128,
    )

    actions = data["initial_action_items"]
    if not isinstance(actions, list) or len(actions) > 100:
        raise CapaWizardPermanentError("outbound initial_action_items is invalid")
    for index, raw_action in enumerate(actions):
        action = _expect_exact_keys(raw_action, _INITIAL_ACTION_KEYS, f"initial_action_items[{index}]")
        if action["type"] != "PREVENTION":
            raise CapaWizardPermanentError(f"outbound initial_action_items[{index}].type must be PREVENTION")
        _outbound_string(action["action"], f"initial_action_items[{index}].action")
        _internal_email(action["owner_email"], f"initial_action_items[{index}].owner_email")
        _outbound_date(action["due_date"], f"initial_action_items[{index}].due_date")

    seed = data["initial_five_why_seed"]
    if seed is not None:
        why = _expect_exact_keys(seed, _FIVE_WHY_KEYS, "initial_five_why_seed")
        if why["sequence"] != 1:
            raise CapaWizardPermanentError("outbound initial_five_why_seed.sequence is invalid")
        _outbound_string(why["answer"], "initial_five_why_seed.answer", max_length=500)
        if why["depth_assessment"] not in _ROOT_CAUSE_DEPTHS:
            raise CapaWizardPermanentError("outbound initial_five_why_seed.depth_assessment is invalid")

    evidence = _expect_exact_keys(data["evidence"], _EVIDENCE_KEYS, "evidence")
    for field in ("transcript_url", "recording_url"):
        url = _outbound_string(evidence[field], f"evidence.{field}", required=False, max_length=_MAX_URL_LENGTH)
        if url is not None:
            _validate_opaque_evidence_url(url, field=f"outbound evidence.{field}")
    links = evidence["additional_links"]
    if not isinstance(links, list) or len(links) > 20:
        raise CapaWizardPermanentError("outbound evidence.additional_links is invalid")
    for index, value in enumerate(links):
        url = cast(
            str,
            _outbound_string(
                value,
                f"evidence.additional_links[{index}]",
                max_length=_MAX_URL_LENGTH,
            ),
        )
        _validate_opaque_evidence_url(url, field=f"outbound evidence.additional_links[{index}]")


def _required_string(
    data: Mapping[str, Any],
    key: str,
    *,
    max_length: int = _MAX_TEXT_LENGTH,
) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CapaWizardPermanentError(f"CAPA Wizard response missing {key}")
    if len(value) > max_length:
        raise CapaWizardPermanentError(f"CAPA Wizard response {key} is too long")
    return value


def _optional_string(
    data: Mapping[str, Any],
    key: str,
    *,
    max_length: int = _MAX_TEXT_LENGTH,
) -> Optional[str]:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise CapaWizardPermanentError(f"CAPA Wizard response has invalid {key}")
    if len(value) > max_length:
        raise CapaWizardPermanentError(f"CAPA Wizard response {key} is too long")
    return value


def _iso_tz_timestamp(
    data: Mapping[str, Any],
    key: str,
    *,
    required: bool = True,
) -> Optional[str]:
    value = (
        _required_string(data, key, max_length=_MAX_TIMESTAMP_LENGTH)
        if required
        else _optional_string(data, key, max_length=_MAX_TIMESTAMP_LENGTH)
    )
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CapaWizardPermanentError(f"CAPA Wizard response has invalid {key} timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CapaWizardPermanentError(f"CAPA Wizard response {key} timestamp must include timezone")
    return value


def _iso_date(data: Mapping[str, Any], key: str) -> Optional[str]:
    value = _optional_string(data, key, max_length=10)
    if value is None:
        return None
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise CapaWizardPermanentError(f"CAPA Wizard response has invalid {key} date") from exc
    return value


def _https_host(value: str, *, field: str, base_url: bool) -> str:
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise CapaWizardPermanentError(f"{field} is not a valid URL") from exc
    if parsed.scheme != "https" or parsed.hostname is None:
        raise CapaWizardPermanentError(f"{field} must be an absolute https URL")
    if parsed.username is not None or parsed.password is not None:
        raise CapaWizardPermanentError(f"{field} must not contain credentials")
    if parsed.query or parsed.fragment:
        raise CapaWizardPermanentError(f"{field} must not contain query or fragment")
    if base_url and parsed.path not in {"", "/"}:
        raise CapaWizardPermanentError(f"{field} must not contain a path")
    return parsed.hostname.rstrip(".").lower()


def _allowed_hosts(raw: str) -> frozenset[str]:
    hosts = frozenset(value.strip().rstrip(".").lower() for value in raw.split(",") if value.strip())
    if not hosts:
        raise CapaWizardPermanentError("CAPA_WIZARD_ALLOWED_HOSTS is missing")
    for host in hosts:
        if any(char in host for char in "/:@?#"):
            raise CapaWizardPermanentError("CAPA_WIZARD_ALLOWED_HOSTS contains invalid host")
    return hosts


def _validate_public_url(value: str, *, field: str) -> None:
    _validate_opaque_evidence_url(value, field=f"CAPA Wizard response {field}")


def _validate_action_item(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CapaWizardPermanentError("CAPA Wizard action item is not an object")
    action_id = _required_string(value, "id", max_length=_MAX_ID_LENGTH)
    action_type = _required_string(value, "type", max_length=_MAX_SHORT_LENGTH)
    action_text = _required_string(value, "action", max_length=_MAX_TEXT_LENGTH)
    action_status = _required_string(value, "status", max_length=_MAX_SHORT_LENGTH)
    if action_type not in _ACTION_TYPES:
        raise CapaWizardPermanentError("CAPA Wizard action item type is invalid")
    owner_name = _optional_string(value, "owner_name", max_length=_MAX_ID_LENGTH)
    due_date = _iso_date(value, "due_date")
    closed_date = _iso_date(value, "closed_date")
    evidence_link = _optional_string(
        value,
        "evidence_link",
        max_length=_MAX_URL_LENGTH,
    )
    if evidence_link is not None:
        _validate_public_url(evidence_link, field="action item evidence_link")
    return {
        "id": action_id,
        "type": action_type,
        "action": action_text,
        "owner_name": owner_name,
        "due_date": due_date,
        "closed_date": closed_date,
        "evidence_link": evidence_link,
        "status": action_status,
    }


def _validate_create_response(
    data: Any,
    *,
    status_code: int,
    allowed_hosts: frozenset[str],
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise CapaWizardPermanentError("CAPA Wizard create response is not an object")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise CapaWizardPermanentError("CAPA Wizard create contract_version mismatch")
    if not isinstance(data.get("created"), bool):
        raise CapaWizardPermanentError("CAPA Wizard create response missing created")
    expected_created = status_code == 201
    if data["created"] is not expected_created:
        raise CapaWizardPermanentError("CAPA Wizard create status/created mismatch")
    capa_id = _required_string(data, "capa_id", max_length=_MAX_ID_LENGTH)
    capa_number = _required_string(data, "capa_number", max_length=_MAX_SHORT_LENGTH)
    native_status = _required_string(data, "native_status", max_length=_MAX_SHORT_LENGTH)
    native_phase = _required_string(data, "native_phase", max_length=_MAX_SHORT_LENGTH)
    capa_url = _required_string(data, "capa_url", max_length=_MAX_URL_LENGTH)
    if native_status not in _STATUS_BY_NATIVE:
        raise CapaWizardPermanentError("CAPA Wizard create native_status is invalid")
    if native_phase not in _PHASE_GROUP_BY_NATIVE:
        raise CapaWizardPermanentError("CAPA Wizard create native_phase is invalid")
    updated_at = _iso_tz_timestamp(data, "updated_at")
    capa_host = _https_host(capa_url, field="capa_url", base_url=False)
    if capa_host not in allowed_hosts:
        raise CapaWizardPermanentError("CAPA Wizard capa_url host is not allowlisted")
    return {
        "contract_version": CONTRACT_VERSION,
        "created": data["created"],
        "capa_id": capa_id,
        "capa_number": capa_number,
        "capa_url": capa_url,
        "native_status": native_status,
        "native_phase": native_phase,
        "updated_at": updated_at,
    }


def _validate_lite_response(
    data: Any,
    *,
    requested_capa_id: str,
    expected_capa_number: str,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise CapaWizardPermanentError("CAPA Wizard lite response is not an object")
    if data.get("contract_version") != CONTRACT_VERSION:
        raise CapaWizardPermanentError("CAPA Wizard lite contract_version mismatch")
    capa_id = _required_string(data, "capa_id", max_length=_MAX_ID_LENGTH)
    capa_number = _required_string(data, "capa_number", max_length=_MAX_SHORT_LENGTH)
    native_status = _required_string(data, "native_status", max_length=_MAX_SHORT_LENGTH)
    status = _required_string(data, "status", max_length=_MAX_SHORT_LENGTH)
    native_phase = _required_string(data, "native_phase", max_length=_MAX_SHORT_LENGTH)
    phase_group = _required_string(data, "phase_group", max_length=_MAX_SHORT_LENGTH)
    review_mode = _required_string(data, "review_mode", max_length=_MAX_SHORT_LENGTH)
    if capa_id != requested_capa_id:
        raise CapaWizardPermanentError("CAPA Wizard lite capa_id mismatch")
    if capa_number != expected_capa_number:
        raise CapaWizardPermanentError("CAPA Wizard lite capa_number mismatch")
    expected_status = _STATUS_BY_NATIVE.get(native_status)
    if expected_status is None or status != expected_status:
        raise CapaWizardPermanentError("CAPA Wizard lite normalized status mismatch")
    expected_phase = _PHASE_GROUP_BY_NATIVE.get(native_phase)
    if expected_phase is None or phase_group != expected_phase:
        raise CapaWizardPermanentError("CAPA Wizard lite normalized phase mismatch")
    if review_mode not in _REVIEW_MODES:
        raise CapaWizardPermanentError("CAPA Wizard lite review_mode is invalid")
    author_name = _optional_string(data, "author_name", max_length=_MAX_ID_LENGTH)
    due_date = _iso_date(data, "due_date")
    updated_at = _iso_tz_timestamp(data, "updated_at")
    preventive_at = _iso_tz_timestamp(
        data,
        "preventive_action_published_at",
        required=False,
    )
    all_closed_at = _iso_tz_timestamp(
        data,
        "all_actions_closed_at",
        required=False,
    )
    if status == "CLOSED" and all_closed_at is None:
        raise CapaWizardPermanentError("CAPA Wizard lite CLOSED status requires all_actions_closed_at")
    action_items = data.get("action_items")
    if not isinstance(action_items, list):
        raise CapaWizardPermanentError("CAPA Wizard lite response missing action_items")
    if len(action_items) > _MAX_ACTION_ITEMS:
        raise CapaWizardPermanentError("CAPA Wizard lite response has too many action_items")
    return {
        "contract_version": CONTRACT_VERSION,
        "capa_id": capa_id,
        "capa_number": capa_number,
        "native_status": native_status,
        "status": status,
        "native_phase": native_phase,
        "phase_group": phase_group,
        "review_mode": review_mode,
        "author_name": author_name,
        "due_date": due_date,
        "updated_at": updated_at,
        "preventive_action_published_at": preventive_at,
        "all_actions_closed_at": all_closed_at,
        "action_items": [_validate_action_item(item) for item in action_items],
    }


def _retry_after_seconds(response: httpx.Response) -> Optional[int]:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0, int(raw))
    except ValueError:
        return None


@dataclass(frozen=True)
class CapaWizardConfig:
    base_url: str
    token: str
    timeout_seconds: float = 10.0
    allowed_hosts: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        base_url = self.base_url.strip().rstrip("/")
        host = _https_host(base_url, field="CAPA_WIZARD_BASE_URL", base_url=True)
        if not self.allowed_hosts:
            raise CapaWizardPermanentError("CAPA_WIZARD_ALLOWED_HOSTS is missing")
        if host not in self.allowed_hosts:
            raise CapaWizardPermanentError("CAPA_WIZARD_BASE_URL host is not allowlisted")
        if not self.token.strip():
            raise CapaWizardPermanentError("CAPA_WIZARD_VOC_BRIDGE_TOKEN is missing")
        if not 0 < self.timeout_seconds <= 60:
            raise CapaWizardPermanentError("CAPA_WIZARD_TIMEOUT_SECONDS must be 0-60")
        object.__setattr__(self, "base_url", base_url)
        object.__setattr__(self, "token", self.token.strip())

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "CapaWizardConfig":
        values = os.environ if env is None else env
        if not bridge_enabled(values):
            raise CapaWizardDisabledError("CAPA bridge disabled by CAPA_BRIDGE_ENABLED=0")
        try:
            timeout = float(values.get("CAPA_WIZARD_TIMEOUT_SECONDS", "10"))
        except ValueError as exc:
            raise CapaWizardPermanentError("CAPA_WIZARD_TIMEOUT_SECONDS is invalid") from exc
        token_file = values.get("CAPA_WIZARD_VOC_BRIDGE_TOKEN_FILE", "").strip()
        token = _read_token_file(token_file) if token_file else values.get("CAPA_WIZARD_VOC_BRIDGE_TOKEN", "")
        return cls(
            base_url=values.get("CAPA_WIZARD_BASE_URL", ""),
            token=token,
            timeout_seconds=timeout,
            allowed_hosts=_allowed_hosts(values.get("CAPA_WIZARD_ALLOWED_HOSTS", "app.example.org")),
        )


def _read_token_file(path: str) -> str:
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(_MAX_TOKEN_FILE_BYTES + 1)
    except OSError as exc:
        raise CapaWizardPermanentError("CAPA_WIZARD_VOC_BRIDGE_TOKEN_FILE cannot be read") from exc
    if len(raw) > _MAX_TOKEN_FILE_BYTES:
        raise CapaWizardPermanentError("CAPA_WIZARD_VOC_BRIDGE_TOKEN_FILE exceeds 8 KiB")
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise CapaWizardPermanentError("CAPA_WIZARD_VOC_BRIDGE_TOKEN_FILE is not UTF-8") from exc
    if not token:
        raise CapaWizardPermanentError("CAPA_WIZARD_VOC_BRIDGE_TOKEN_FILE is empty")
    if any(character.isspace() for character in token):
        raise CapaWizardPermanentError("CAPA_WIZARD_VOC_BRIDGE_TOKEN_FILE contains whitespace")
    return token


class CapaWizardClient:
    """Small synchronous adapter used by one-shot workers."""

    def __init__(
        self,
        config: CapaWizardConfig,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=config.timeout_seconds)

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        http_client: httpx.Client | None = None,
    ) -> "CapaWizardClient":
        return cls(CapaWizardConfig.from_env(env), http_client=http_client)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "CapaWizardClient":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _headers(self, *, request_id: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._config.token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Request-Id": request_id,
        }

    def _request(self, method: str, url: str, **kwargs: Any) -> tuple[httpx.Response, bytes]:
        kwargs.pop("timeout", None)
        try:
            request = self._client.build_request(method, url, **kwargs)
            response = self._client.send(request, stream=True)
        except httpx.RequestError as exc:
            raise CapaWizardRetryableError(f"CAPA Wizard network failure: {type(exc).__name__}") from exc

        if response.status_code == 429:
            response.close()
            raise CapaWizardRetryableError(
                "CAPA Wizard throttled request",
                retry_after_seconds=_retry_after_seconds(response),
            )
        if response.status_code >= 500:
            response.close()
            raise CapaWizardRetryableError(f"CAPA Wizard HTTP {response.status_code}")
        if response.status_code in {400, 401, 403, 404, 409, 422}:
            response.close()
            raise CapaWizardPermanentError(
                f"CAPA Wizard HTTP {response.status_code}",
                status_code=response.status_code,
            )
        raw_length = response.headers.get("Content-Length")
        if raw_length is not None:
            try:
                declared_length = int(raw_length)
            except ValueError:
                declared_length = -1
            if declared_length > _MAX_RESPONSE_BYTES:
                response.close()
                raise CapaWizardPermanentError("CAPA Wizard response body is too large")

        chunks: list[bytes] = []
        total = 0
        try:
            try:
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > _MAX_RESPONSE_BYTES:
                        raise CapaWizardPermanentError("CAPA Wizard response body is too large")
                    chunks.append(chunk)
            except (httpx.ReadError, httpx.DecodingError) as exc:
                raise CapaWizardRetryableError(f"CAPA Wizard response read failure: {type(exc).__name__}") from exc
        finally:
            response.close()
        return response, b"".join(chunks)

    def create_or_replay(
        self,
        payload: Mapping[str, Any],
        idempotency_key: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        validate_create_payload(payload)
        voc_case_id = payload["voc_case_id"]
        if idempotency_key != idempotency_key_for_case(voc_case_id):
            raise CapaWizardPermanentError("outbound idempotency_key mismatch")
        request_id = request_id or str(uuid.uuid4())
        headers = self._headers(request_id=request_id)
        headers["Idempotency-Key"] = idempotency_key
        try:
            body = canonical_json(payload).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise CapaWizardPermanentError("outbound payload is not valid JSON") from exc
        response, response_body = self._request(
            "POST",
            f"{self._config.base_url}{CREATE_PATH}",
            headers=headers,
            content=body,
            timeout=self._config.timeout_seconds,
        )
        if response.status_code not in {200, 201}:
            raise CapaWizardPermanentError(
                f"CAPA Wizard unexpected create HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            data = json.loads(response_body)
        except (UnicodeDecodeError, ValueError) as exc:
            raise CapaWizardPermanentError("CAPA Wizard create response is invalid JSON") from exc
        return _validate_create_response(
            data,
            status_code=response.status_code,
            allowed_hosts=self._config.allowed_hosts,
        )

    def get_lite(
        self,
        capa_id: str,
        expected_capa_number: str,
        etag: str | None = None,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        if not capa_id.strip():
            raise CapaWizardPermanentError("capa_id is required")
        if not expected_capa_number.strip():
            raise CapaWizardPermanentError("expected_capa_number is required")
        request_id = request_id or str(uuid.uuid4())
        headers = self._headers(request_id=request_id)
        if etag:
            headers["If-None-Match"] = etag
        response, response_body = self._request(
            "GET",
            f"{self._config.base_url}{CREATE_PATH}/{quote(capa_id, safe='')}/lite",
            headers=headers,
            timeout=self._config.timeout_seconds,
        )
        if response.status_code == 304:
            raise CapaWizardNotModified("CAPA Wizard snapshot unchanged")
        if response.status_code != 200:
            raise CapaWizardPermanentError(
                f"CAPA Wizard unexpected lite HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            data = json.loads(response_body)
        except (UnicodeDecodeError, ValueError) as exc:
            raise CapaWizardPermanentError("CAPA Wizard lite response is invalid JSON") from exc
        etag = response.headers.get("ETag")
        if etag is not None and (not etag or len(etag) > _MAX_ETAG_LENGTH or "\r" in etag or "\n" in etag):
            raise CapaWizardPermanentError("CAPA Wizard ETag is invalid")
        return (
            _validate_lite_response(
                data,
                requested_capa_id=capa_id,
                expected_capa_number=expected_capa_number,
            ),
            etag,
        )


__all__ = [
    "CONTRACT_VERSION",
    "CapaWizardClient",
    "CapaWizardConfig",
    "CapaWizardDisabledError",
    "CapaWizardError",
    "CapaWizardNotModified",
    "CapaWizardPermanentError",
    "CapaWizardRetryableError",
    "bridge_enabled",
    "canonical_json",
    "canonical_payload_hash",
    "idempotency_key_for_case",
    "validate_create_payload",
]
