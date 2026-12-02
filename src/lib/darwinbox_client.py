"""Darwinbox Employee Master API client — spec 207 / 208.

Access surface (verified live 2026-07-31): exactly TWO calls are allowed by
our OAuth client — token mint and the employee-master dataset pull. Everything
else returns 401 "Not Allowed to use this API". Request-body filters are
ignored; the dataset is fixed server-side.

Enablement 2026-08-03 (verified by live probe): dataset widened to the WHOLE
org — 6,082 rows (Active + Inactive + Pending), 21 fields, incl. the person's
own employee_id (100% populated), l2/HOD manager fields and date_of_birth.
NOT granted: date_of_activation, latest_modified_any_attribute (still
full-snapshot pulls).

Auth shape (settled by live permutation test):
    GET  {base}/oauth/v2token   json {client_id, client_secret, grant_type}
    POST {base}/masterapi/employee
         headers Authorization: Bearer <token>
         json    {"datasetKey": <key>}

Secrets via env only. The token and secrets are never logged.
"""

from __future__ import annotations

import os
import time

import httpx

from src.shared.logging_setup import get_logger

logger = get_logger("darwinbox-client")

# The 21 fields the ORG dataset returned on 2026-08-03 (post-enablement).
# MISSING expected fields abort the sync (schema drift = diff would emit
# garbage events). NEW unknown fields are fine — the worker routes them to
# employee.extra.
EXPECTED_FIELDS = frozenset(
    {
        "first_name",
        "last_name",
        "employee_status",
        "date_of_joining",
        "date_of_exit",
        "departments_hierarchy",
        "sub-function",
        "designation",
        "company_email_id",
        "personal_email_id",
        "direct_manager_employee_id",
        "direct_manager_name",
        "primary_mobile_number",
        "office_city",
        "office_state",
        # enablement 2026-08-03
        "employee_id",
        "date_of_birth",
        "hod_email_id",
        "hod_employee_id",
        "l2_manager",
        "l2_manager_employee_id",
    }
)


class DarwinboxError(RuntimeError):
    """Upstream/auth failure (exit-code 1 territory)."""


class DarwinboxShapeError(RuntimeError):
    """Dataset shape drift (exit-code 2 territory — halt before diffing)."""


class DarwinboxClient:
    def __init__(
        self,
        base_url: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        dataset_key: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("DARWINBOX_BASE_URL", "https://NorthstarOps.darwinbox.in")).rstrip(
            "/"
        )
        self.client_id = client_id or os.environ.get("DARWINBOX_CLIENT_ID", "")
        self.client_secret = client_secret or os.environ.get("DARWINBOX_CLIENT_SECRET", "")
        self.dataset_key = dataset_key or os.environ.get("DARWINBOX_DATASET_KEY", "")
        self.timeout = timeout
        if not (self.client_id and self.client_secret and self.dataset_key):
            raise DarwinboxError("Darwinbox credentials missing from environment")

    def _mint_token(self) -> str:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                resp = httpx.request(
                    "GET",
                    f"{self.base_url}/oauth/v2token",
                    json={
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "grant_type": "client_credentials",
                    },
                    headers={"Content-Type": "application/json"},
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                token = resp.json().get("access_token", "")
                if not token:
                    raise DarwinboxError("token mint returned no access_token")
                return token
            except (httpx.HTTPError, ValueError) as exc:  # noqa: PERF203
                last_exc = exc
                time.sleep(2**attempt)
        raise DarwinboxError(f"token mint failed after 3 attempts: {last_exc!r}")

    def fetch_employees(self) -> list[dict]:
        token = self._mint_token()
        resp = httpx.post(
            f"{self.base_url}/masterapi/employee",
            json={"datasetKey": self.dataset_key},
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            raise DarwinboxError(f"masterapi/employee HTTP {resp.status_code}")
        body = resp.json()
        if body.get("status") != 1 or "employee_data" not in body:
            raise DarwinboxError(f"masterapi/employee status={body.get('status')!r}")
        rows = body["employee_data"]
        assert_shape(rows)
        logger.info("darwinbox fetch ok rows=%d", len(rows))
        return rows


def assert_shape(rows: list[dict]) -> None:
    if not rows:
        raise DarwinboxShapeError("dataset returned 0 rows")
    seen = set(rows[0].keys())
    missing = EXPECTED_FIELDS - seen
    if missing:
        raise DarwinboxShapeError(f"dataset missing expected fields: {sorted(missing)}")
