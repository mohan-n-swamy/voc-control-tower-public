"""
CRM API Client for NorthstarOps.

Base URL: https://api.ops.example.org/api/v2/crm
Auth:     static api-key + service-name headers (no expiry)

Env vars (same names as freshchat-bot TS source):
  CRM_API_URL       — default https://api.ops.example.org/api/v2/crm
  CRM_API_KEY       — required
  CRM_SERVICE_NAME  — default FRESHCHAT_CRM_AUTOMATION
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_DEFAULT_BASE_URL = "https://api.ops.example.org/api/v2/crm"
_DEFAULT_SERVICE_NAME = "FRESHCHAT_CRM_AUTOMATION"
_DEFAULT_TIMEOUT = 5.0
_MAX_RETRIES = 2  # 1 initial attempt + 2 retries = 3 total on 5xx
_BACKOFF_BASE = 1.0  # seconds; doubles each retry


def _get_config() -> tuple[str, str, str]:
    """Return (base_url, api_key, service_name) from env."""
    base_url = os.environ.get("CRM_API_URL", _DEFAULT_BASE_URL).rstrip("/")
    api_key = os.environ.get("CRM_API_KEY", "")
    service_name = os.environ.get("CRM_SERVICE_NAME", _DEFAULT_SERVICE_NAME)
    return base_url, api_key, service_name


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CRMClientError(Exception):
    """Raised for non-retryable HTTP errors (4xx) or exhausted retries."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Response models (Pydantic v2)
# ---------------------------------------------------------------------------


class CRMCustomer(BaseModel):
    customer_name: str = ""
    customer_number: str = ""


class CRMRequestDetail(BaseModel):
    """Response model for GET /request-detail/."""

    registered: bool
    customer: CRMCustomer = Field(default_factory=CRMCustomer)
    request: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class CRMClient:
    """Thin HTTP client for the NorthstarOps CRM API."""

    def __init__(self, timeout: float = _DEFAULT_TIMEOUT) -> None:
        self._timeout = timeout

    def _headers(self, api_key: str, service_name: str) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "api-key": api_key,
            "service": service_name,
        }

    def get_request_detail(
        self,
        mobile_number: str,
        request_id: str,
    ) -> CRMRequestDetail:
        """
        GET /request-detail/?mobile_number={mobile_number}&request_id={request_id}

        Returns CRMRequestDetail on 200.
        Raises CRMClientError on 4xx (no retry) or 5xx after _MAX_RETRIES retries.
        Exponential backoff: 1s, 2s between retries.
        """
        base_url, api_key, service_name = _get_config()
        url = f"{base_url}/request-detail/"
        params = {"mobile_number": mobile_number, "request_id": request_id}
        headers = self._headers(api_key, service_name)

        # Ax2 P2-3 fix 2026-05-20: mask phone in log line — was full E.164 at
        # DEBUG, which leaks customer PII to stdout/journald whenever an operator
        # enables LOG_LEVEL=DEBUG (common during CRM-path debugging).
        _phone_masked = f"****{mobile_number[-4:]}" if mobile_number and len(mobile_number) >= 4 else "***"
        logger.debug("[CRM] get_request_detail phone=%s request_id=%s", _phone_masked, request_id)

        last_exc: CRMClientError | None = None
        for attempt in range(_MAX_RETRIES + 1):
            try:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.get(url, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                raise CRMClientError(f"CRM request timed out: {exc}") from exc
            except httpx.RequestError as exc:
                raise CRMClientError(f"CRM request failed: {exc}") from exc

            if response.status_code == 200:
                logger.debug("[CRM] get_request_detail success phone=%s", _phone_masked)
                return CRMRequestDetail.model_validate(response.json())

            label = {
                400: "Bad request",
                401: "Auth failed",
                403: "Auth failed",
                404: "Not found",
                429: "Rate limited",
            }.get(
                response.status_code,
                "Server error" if response.status_code >= 500 else f"HTTP {response.status_code}",
            )
            logger.error(
                "[CRM] get_request_detail %s (%s) phone=%s attempt=%d",
                label,
                response.status_code,
                _phone_masked,
                attempt,
            )
            exc = CRMClientError(
                f"CRM get_request_detail: {label} ({response.status_code})",
                status_code=response.status_code,
            )

            # 4xx — non-retryable
            if response.status_code < 500:
                raise exc

            # 5xx — retry with backoff
            last_exc = exc
            if attempt < _MAX_RETRIES:
                time.sleep(_BACKOFF_BASE * (2**attempt))

        assert last_exc is not None  # noqa: S101 — internal invariant, not input validation
        raise last_exc
