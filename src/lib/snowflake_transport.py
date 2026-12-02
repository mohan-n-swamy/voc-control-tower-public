# guard:snowflake-alias ignore
# Justification: All Snowflake result rows in this module are consumed via
# POSITIONAL tuple indexing (`row[N]`) or tuple-unpacking — never by lowercase
# dict key. The lowercase aliases (e.g. `AS p50_gte65`) are documentation that
# pair with downstream CTE references (e.g. `nd.p50_gte65`). Quoting the alias
# would force quoting every downstream column reference too, breaking the
# query. Audited 2026-05-12 (task #7).

"""
src/lib/snowflake_transport.py

Snowflake PAT-auth transport layer: REST API client, schema allowlist, 5-min cache.

Per LLD §11 (lines 1620-1665).

Phase 0 implementation:
  - Schema allowlist guard: IMPLEMENTED (raises ValueError pre-network)
  - SELECT/WITH guard: IMPLEMENTED (raises ValueError for non-read SQL)
  - Healthcheck: IMPLEMENTED (distinguishes auth/network/permission errors)
  - 5-min TTL cache: IMPLEMENTED (functools.lru_cache + timestamp wrapper)
  - Actual REST POST to Snowflake: raise NotImplementedError("Phase 1: ...")
"""

import hashlib
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from src.lib import gold_feedback_patch

import httpx

# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class QueryResult:
    """Raw Snowflake query result. Per LLD §11.1."""

    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    elapsed_ms: float
    from_cache: bool = False


# ---------------------------------------------------------------------------
# Parse helpers
# ---------------------------------------------------------------------------


def _parse_sf_date(value: Any) -> "date | None":
    """Parse a Snowflake REST API DATE / TIMESTAMP value to a date.

    Snowflake REST returns timestamps in three observed shapes:
      1. ISO string  'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS[.fff]'
      2. Epoch-days integer (DATE columns can come as '19724' = 2024-01-15)
      3. Epoch-seconds float-string for TIMESTAMP_NTZ ('1705310400.000')

    Bug 2026-05-12: Python 3.11+ `date.fromisoformat` accepts the compact basic
    form `YYYYMMDD` (8 chars, no hyphens). When a TIMESTAMP_NTZ comes back as a
    numeric string like '1629100301.024605000' (epoch-seconds for 2021-08-16),
    `s[:10]` = '1629100301' — which fromisoformat happily parses as the year
    1629-10-03 (it accepts 8+ digits, ignoring trailing). That silently
    corrupted ~95 rows in specialist.master.doj (DOJ values in years 1629-1769).
    Fix: detect epoch-seconds-style numeric strings (contains '.' or pure-digit
    >8 chars) BEFORE attempting ISO parse. ISO branch now only fires when the
    string contains '-' (ISO dates always include a hyphen separator).

    Returns None on null / unparseable.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None

    # ISO date strings always contain '-' (e.g. '2024-01-15', '2024-01-15 10:20:30').
    # Compact form 'YYYYMMDD' (8 digits, no hyphen) is theoretically valid but is
    # NEVER what Snowflake returns — so refusing it here is safe and protects
    # against the numeric-string-as-ISO trap.
    if "-" in s:
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            pass

    # Numeric branch — epoch-seconds (float) for TIMESTAMP_NTZ, OR epoch-days (int) for DATE.
    try:
        n = float(s)
    except (ValueError, OverflowError):
        return None
    # Heuristic: small ints → epoch-days; larger → epoch-seconds.
    # Threshold ~1e6: 1_000_000 days from 1970 = year 4708; 1_000_000 seconds from 1970 = 1970-01-12.
    # No legitimate value sits in (1e5, 1e8) — date 2243 is 100k days; epoch 100k = 1970-01-02.
    # Pragmatic choice: if value > 100_000 treat as seconds (covers all post-1973 timestamps).
    if abs(n) < 100_000:
        from datetime import timedelta as _td

        return date(1970, 1, 1) + _td(days=int(n))
    try:
        return datetime.fromtimestamp(n, tz=timezone.utc).date()
    except (ValueError, OverflowError, OSError):
        return None


def _parse_sf_datetime(value: Any) -> "datetime | None":
    """Parse a Snowflake REST API TIMESTAMP_NTZ value.

    Returns None on null / unparseable. Snowflake returns TIMESTAMP_NTZ as
    either an ISO string OR a unix epoch (seconds, possibly with fractional).
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    s = str(value).strip()
    if not s:
        return None
    # Try ISO first
    try:
        # Strip trailing tz / replace T separator if present
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        pass
    # Try epoch seconds (float or int)
    try:
        epoch = float(s)
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    except (ValueError, OverflowError):
        return None


def _parse_sf_float(value: Any) -> "float | None":
    """Parse a Snowflake REST API FLOAT/VARCHAR-numeric value.

    Returns None for null / empty / unparseable. Used for HUBS.LATITUDE /
    LONGITUDE which are VARCHAR in the source schema.
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (ValueError, TypeError):
        return None


def _parse_sf_bool(value: Any) -> bool:
    """Parse a Snowflake REST API boolean value.

    The Snowflake REST API returns booleans as STRINGS ('true' / 'false').
    Naive `bool('false')` returns True (non-empty string is truthy) — a real
    bug we hit on 2026-05-08 where 3108 FieldSpecialist rows came back labelled
    'leaver' because both IS_ACTIVE and IS_DELETED parsed as True.

    Accepts:
      - None → False
      - bool → as-is
      - str  → 'true' / '1' / 't' / 'yes' (case-insensitive) → True; everything else → False
      - int  → truthy / falsy (Python default)
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "t", "yes", "y")
    # Unknown types: be conservative
    return False


# ---------------------------------------------------------------------------
# OMS canonical step taxonomy + raw → canonical mapping (§7 stepper)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# OMS canonical step taxonomy + raw → canonical mapping (§7 stepper)
# ---------------------------------------------------------------------------
# Truth-verified 2026-05-12 against production distinct values
# (tools/probe_oms_step_names.py). PROD_ORDER_DB.LOGS.CHANGE_TYPE is only CRUD verbs
# and useless on its own; real signal is OMS LOG_TEXT / KEY_NAME +
# SCHEDULER_EVENTS_FLATTENED.EVENT_TYPE. Must stay in lock-step with
# OMS_STEPS_CANONICAL in 05-reviewer-detail-v5.html.

OMS_STEPS_CANONICAL: tuple[str, ...] = (
    "BOOKED",
    "SLOT SCHEDULED",
    "specialist ASSIGNED",
    "EN-ROUTE",
    "ARRIVED",
    "SAMPLE COLLECTED",
    "HANDOVER TO RUNNER",
    "LAB RECEIVED",
    "TESTED",
    "REPORTED",
    "INVOICED",
    "COMPLAINT RAISED",
)

_OMS_EXACT_MAP: dict[str, str] = {
    "TASK_PLANNING": "SLOT SCHEDULED",
    "TASK_CREATION": "SLOT SCHEDULED",
    "TASK_ASSIGNMENT": "specialist ASSIGNED",
    "TASK_START": "EN-ROUTE",
    "TASK_ASSIGNEE_ARRIVAL": "ARRIVED",
    "TASK_COMPLETION": "SAMPLE COLLECTED",
    "DROP_TASK_START": "HANDOVER TO RUNNER",
    "CONNECTOR_SAMPLE_PICKUP": "HANDOVER TO RUNNER",
    "DROP_TASK_COMPLETION": "LAB RECEIVED",
    "CONNECTOR_SAMPLE_DROP": "LAB RECEIVED",
    "SAMPLE_SCANNED": "LAB RECEIVED",
    "specialist Task Acknowledged Time": "specialist ASSIGNED",
    "specialist Started Time": "EN-ROUTE",
    "specialist Arrived Time": "ARRIVED",
    "specialist Task Completed Time": "SAMPLE COLLECTED",
}

_OMS_PATTERN_MAP: list[tuple["re.Pattern[str]", str]] = [
    (re.compile(r"Request\s+#\S+\s+Created", re.I), "BOOKED"),
    (re.compile(r"^Estimation:\s*Order\s*#\S+\s+Created", re.I), "BOOKED"),
    (re.compile(r"Invoices?\s+uploaded\s+to\s+Health\s+API", re.I), "INVOICED"),
    (re.compile(r"Final\s+report.*delivered", re.I), "REPORTED"),
    (re.compile(r"report.*has\s+been\s+delivered", re.I), "REPORTED"),
    (re.compile(r"Request\s+#\S+\s+Completed", re.I), "TESTED"),
    (re.compile(r"Order\s+#\S+\s+Completed", re.I), "TESTED"),
]

_OMS_NOISE_RAW: frozenset[str] = frozenset(
    {
        "",
        "update",
        "Update",
        "create",
        "delete",
        "UNKNOWN",
    }
)


def _map_oms_step_to_canonical(raw: str | None) -> str | None:
    """Map a raw OMS/SCHEDULER step name to the canonical 12-step taxonomy.

    Returns one of OMS_STEPS_CANONICAL on a known step; the raw value
    unchanged if semantically meaningful but unmapped (caller warns); or
    ``None`` if pure CRUD/empty noise that should be dropped silently.
    """
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped or stripped in _OMS_NOISE_RAW:
        return None
    hit = _OMS_EXACT_MAP.get(stripped)
    if hit:
        return hit
    for pat, canonical in _OMS_PATTERN_MAP:
        if pat.search(stripped):
            return canonical
    return stripped


# ---------------------------------------------------------------------------
# Cache entry
# ---------------------------------------------------------------------------


@dataclass
class _CacheEntry:
    result: QueryResult
    cached_at: float  # time.monotonic()


# ---------------------------------------------------------------------------
# Allowed schema prefixes (per LLD §11.1)
# ---------------------------------------------------------------------------

_ALLOWED_SCHEMA_PREFIXES = (
    # RAW layer — full SCD2 history (legacy feeds_scheduler_master)
    "RAW.PROD_DISPATCH_API.",
    # STAGING layer — current-state snapshot; default for all extractor reads
    # per extractor-modules-v0.md §10b (locked 2026-05-08)
    "STAGING.PROD_ORDER_DB.",
    "STAGING.PROD_DISPATCH_API.",
    "STAGING.PROD_HEALTH_API.",
    "STAGING.PROD_PARTNER_API.",
    "STAGING.ETS_LAB.",
    "STAGING.LOGISTICS.",
    # FieldSpecialist survey answers (survey 1) — WBR scorecard source since 2026-10-26 (GOLD load died 10-13).
    "STAGING.PROD_FEEDBACK.",
    # Revenue register — canonical revenue + business-channel (source) spine
    # (transaction_logs); partner dim in PROD_PARTNER_API; test/lab masters in CDS.
    # Added 2026-05-28 for the FieldSpecialist WBR channel-classified re-source.
    "STAGING.REVENUE_REGISTER.",
    "STAGING.CDS.",
    # GOLD layer — pre-calculated analytics
    "GOLD.LOGISTICS.",
    "GOLD.B2C.",
    # CITADEL report/sample masters + LAB processing timeline.
    # Added 2026-07-07 for Golden Flow v2 (spec 061): TEST_DETAILS (report ETA/sent),
    # SAMPLE_METADATA (rejections), NEW_LABPROCESSING (hub/lab TAT).
    "STAGING.PROD_LIMS.",
    "GOLD.LAB.",
)

_CACHE_TTL_SECONDS = 300  # 5 minutes (per LLD §11.2)
_CACHE_MAX_SIZE = 100


# ---------------------------------------------------------------------------
# SnowflakeTransport
# ---------------------------------------------------------------------------


class SnowflakeTransport:
    """PAT-auth Snowflake gateway with schema allowlist + 5-min cache.

    Per LLD §11.1. Lifted from connect-to-snowflake/snowflake_client.py (Phase 1).

    Args:
        account: Snowflake account identifier (e.g. "xy12345.us-east-1").
        pat: Personal Access Token authentication.
        warehouse: Snowflake warehouse name.
        role: Snowflake role to assume.
    """

    def __init__(self, account: str, pat: str, warehouse: str, role: str) -> None:
        self._account = account
        self._pat = pat
        self._warehouse = warehouse
        self._role = role
        self._cache: dict[str, _CacheEntry] = {}

    # ------------------------------------------------------------------
    # Internal HTTP helpers (lifted from connect-to-snowflake/snowflake_client.py)
    # ------------------------------------------------------------------

    def _api_base(self) -> str:
        return f"https://{self._account}.snowflakecomputing.com/api/v2"

    def _headers(self) -> dict:
        """PAT auth headers for Snowflake SQL API v2."""
        return {
            "Authorization": f"Bearer {self._pat}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN",
        }

    def _submit_sql(self, sql: str, timeout_s: int) -> dict:
        """POST sql to Snowflake statements endpoint; return parsed JSON.

        Maps HTTP errors to the typed exception hierarchy:
          401 → SnowflakeAuthError
          403 / permission denied → SnowflakePermissionError
          ConnectionError → SnowflakeConnectionError
        """
        payload: dict = {
            "statement": sql,
            "timeout": timeout_s,
            "warehouse": self._warehouse,
            "role": self._role,
        }
        try:
            resp = httpx.post(
                f"{self._api_base()}/statements",
                headers=self._headers(),
                json=payload,
                timeout=timeout_s + 10,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
            raise SnowflakeConnectionError(str(exc)) from exc

        if resp.status_code == 401:
            raise SnowflakeAuthError(f"Snowflake 401 — PAT invalid or expired. account={self._account}")
        if resp.status_code == 403:
            raise SnowflakePermissionError(f"Snowflake 403 — role '{self._role}' lacks required grants.")

        data = resp.json()
        if not resp.is_success:
            msg = data.get("message", resp.text)
            # Check for permission-denied SQL state (e.g. 0A000 / 42501)
            sql_state = data.get("data", {}).get("sqlState", "")
            if sql_state in ("42501", "0A000"):
                raise SnowflakePermissionError(msg)
            raise SnowflakeClientError(f"Snowflake error {resp.status_code}: {msg}")

        return data

    def _fetch_partition(self, statement_handle: str, partition_idx: int, timeout_s: int) -> dict:
        """Fetch additional result partition (Snowflake SQL API v2 pagination).

        Returns the JSON response, which has the same shape as the initial response
        but `data` contains the rows for this specific partition.
        """
        try:
            resp = httpx.get(
                f"{self._api_base()}/statements/{statement_handle}",
                headers=self._headers(),
                params={"partition": partition_idx},
                timeout=timeout_s + 10,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
            raise SnowflakeConnectionError(
                f"partition fetch failed (handle={statement_handle}, partition={partition_idx}): {exc}"
            ) from exc
        if not resp.is_success:
            raise SnowflakeClientError(
                f"Snowflake error {resp.status_code} fetching partition {partition_idx}: {resp.text[:200]}"
            )
        return resp.json()

    # ------------------------------------------------------------------
    # Public API — per LLD §11.1
    # ------------------------------------------------------------------

    def query(self, sql: str, timeout_s: int = 30, nocache: bool = False) -> QueryResult:
        """Execute a read-only SQL statement via Snowflake REST API.

        Allow-listed schemas only. Enforces SELECT/WITH guard pre-network.

        Guards (per LLD §11.3 V-11.3):
          1. SQL must start with SELECT or WITH (raises ValueError if not).
          2. Any table reference must be in an allowed schema prefix (raises ValueError).

        Cache: 5-min TTL keyed on md5(sql). Bypass with nocache=True (per LLD §11.2).

        Args:
            sql: SQL query string. Must be SELECT or WITH.
            timeout_s: Request timeout in seconds.
            nocache: If True, bypasses cache and forces a fresh network call.

        Returns:
            QueryResult with columns, rows, row_count, elapsed_ms, from_cache.

        Raises:
            ValueError: If SQL is not read-only or references a non-allowed schema.
            NotImplementedError: Phase 1 — actual REST call not yet implemented.
        """
        _assert_read_only(sql)
        # GOLD's FieldSpecialist survey load died 2026-10-13; every reader gets staging surveys from 12 Oct.
        sql = gold_feedback_patch.rewrite(sql)
        _assert_schema_allowed(sql)

        cache_key = hashlib.md5(sql.encode()).hexdigest()

        if not nocache:
            cached = self._cache.get(cache_key)
            if cached is not None:
                age = time.monotonic() - cached.cached_at
                if age < _CACHE_TTL_SECONDS:
                    result = cached.result
                    # Return a copy marked from_cache=True
                    return QueryResult(
                        columns=result.columns,
                        rows=result.rows,
                        row_count=result.row_count,
                        elapsed_ms=result.elapsed_ms,
                        from_cache=True,
                    )

        start = time.monotonic()
        data = self._submit_sql(sql, timeout_s)

        # Parse result set (Snowflake SQL API v2 shape)
        result_set_meta = data.get("resultSetMetaData", {})
        columns = [col["name"] for col in result_set_meta.get("rowType", [])]
        rows_raw = data.get("data", [])
        rows = [tuple(r) for r in rows_raw]
        row_count = int(result_set_meta.get("numRows", len(rows)))

        # Snowflake API v2 paginates: first partition is in `data`, additional
        # partitions are fetched via GET /statements/<handle>?partition=<N>.
        # Walk all partitions to assemble the full result.
        partition_info = result_set_meta.get("partitionInfo", [])
        statement_handle = data.get("statementHandle")
        if statement_handle and len(partition_info) > 1:
            for partition_idx in range(1, len(partition_info)):
                page = self._fetch_partition(statement_handle, partition_idx, timeout_s)
                page_rows = page.get("data", [])
                rows.extend(tuple(r) for r in page_rows)

        elapsed_ms = (time.monotonic() - start) * 1000

        result = QueryResult(
            columns=columns,
            rows=rows,
            row_count=row_count,
            elapsed_ms=elapsed_ms,
            from_cache=False,
        )

        # Evict oldest entry if cache is full, then store
        if len(self._cache) >= _CACHE_MAX_SIZE:
            oldest_key = min(self._cache, key=lambda k: self._cache[k].cached_at)
            del self._cache[oldest_key]
        self._cache[cache_key] = _CacheEntry(result=result, cached_at=time.monotonic())
        return result

    def healthcheck(self) -> bool:
        """Verify Snowflake connectivity. Distinguishes auth/network/permission failures.

        Per LLD §11.1 and V-11.4. Executes SELECT 1 and maps error types:
          - Bad PAT / credentials → raises SnowflakeAuthError
          - Network unreachable → raises SnowflakeConnectionError
          - Missing role grant → raises SnowflakePermissionError

        Returns:
            True if SELECT 1 succeeds.

        Raises:
            SnowflakeAuthError: PAT is invalid or expired.
            SnowflakeConnectionError: Network cannot reach Snowflake endpoint.
            SnowflakePermissionError: Role lacks required privileges.
            NotImplementedError: Phase 1 — actual REST call not yet implemented.
        """
        # _submit_sql maps 401 → SnowflakeAuthError,
        # 403 → SnowflakePermissionError, ConnectionError → SnowflakeConnectionError.
        self._submit_sql("SELECT 1 AS connected", timeout_s=10)
        return True


class SnowflakeClientError(Exception):
    """Base exception for SnowflakeClient."""


class SnowflakeAuthError(SnowflakeClientError):
    """PAT invalid or expired (HTTP 401 from Snowflake)."""


class SnowflakeConnectionError(SnowflakeClientError):
    """Network-level failure reaching Snowflake endpoint."""


class SnowflakePermissionError(SnowflakeClientError):
    """Role lacks required GRANT (HTTP 403 or permission-denied SQL state)."""


def _assert_read_only(sql: str) -> None:
    """Raise ValueError if SQL is not a SELECT or WITH statement.

    Per LLD §11 style rule and V-11.3. Guard runs before any network call.

    KNOWN LIMITATION (accepted 2026-07-07, Mohan): this is a defensive syntax
    check, NOT a full SQL parser. The single-pass lexer handles '...' strings +
    -- / /* */ comments, but does NOT understand Snowflake $$...$$ dollar-quoting
    or backslash escapes. A crafted string like `SELECT $$;$$ ... CALL ...` could
    bypass the read-only / single-statement checks (Codex adversarial found this).
    NOT live-reachable: every caller passes its OWN hardcoded .sql — no user input
    reaches here. If untrusted SQL ever flows in, replace this with an allowlist of
    known query identities (do NOT extend the regex/lexer further — 3 patches on
    this surface already; a real parser is the right substrate then).

    Args:
        sql: SQL string to validate.

    Raises:
        ValueError: If SQL does not start with SELECT or WITH.
    """
    # Remove string literals AND comments in ONE left-to-right pass, so neither can
    # hide inside the other. Layered regex (comments-then-strings, or vice-versa) is
    # leaky: `SELECT '/*'; DELETE …; /*'*/` fools a comment-first stripper into
    # seeing a harmless `SELECT ''` (Codex adversarial 2026-07-07). A tiny lexer
    # that consumes whichever token opens first is the only correct way. It also
    # means a `;` inside a string literal no longer false-trips the guard.
    cleaned = _strip_sql_strings_and_comments(sql)
    stripped = cleaned.strip()
    if not re.match(r"^\s*(SELECT|WITH)\b", stripped, re.IGNORECASE):
        raise ValueError(f"SnowflakeClient only accepts SELECT/WITH queries. Got: {sql.strip()[:60]!r}...")
    # Reject multi-statement SQL: a first SELECT can hide a trailing write after a
    # `;` (e.g. "SELECT 1; DELETE FROM …"). One optional trailing `;` is fine.
    body = stripped.rstrip().rstrip(";").rstrip()
    if ";" in body:
        raise ValueError(f"SnowflakeClient rejects multi-statement SQL (`;` found). Got: {sql.strip()[:60]!r}...")


def _strip_sql_strings_and_comments(sql: str) -> str:
    """Blank out '...' string literals, -- line comments, and /* */ block comments
    in a single left-to-right scan, consuming whichever opens first. Returns SQL
    with those spans replaced by spaces (length-preserving not required). Used only
    to VALIDATE read-only + single-statement — never to build the query that runs."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        two = sql[i : i + 2]
        if c == "'":  # string literal (Snowflake '' escape)
            i += 1
            while i < n:
                if sql[i] == "'" and sql[i : i + 2] == "''":
                    i += 2
                    continue
                if sql[i] == "'":
                    i += 1
                    break
                i += 1
            out.append(" ")
        elif two == "--":  # line comment
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif two == "/*":  # block comment
            i += 2
            while i < n and sql[i : i + 2] != "*/":
                i += 1
            i += 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _assert_schema_allowed(sql: str) -> None:
    """Raise ValueError if SQL references a table outside the allowed schema prefixes.

    Per LLD §11.1 allowlist: RAW.PROD_DISPATCH_API.*, GOLD.LOGISTICS.*, GOLD.B2C.*

    Heuristic: extract schema.table patterns (WORD.WORD.WORD) and check each
    against the allowed prefix list. False negatives are acceptable (Snowflake
    server-side GRANT is the true enforcement per V-11.1); false positives block.

    Args:
        sql: SQL string to scan.

    Raises:
        ValueError: If any table reference is outside the allowed schemas.
    """
    # Match DATABASE.SCHEMA.TABLE patterns (Snowflake 3-part names)
    pattern = re.compile(
        r"\b([A-Z0-9_]+\.[A-Z0-9_]+\.[A-Z0-9_]+)\b",
        re.IGNORECASE,
    )
    matches = pattern.findall(sql)
    for match in matches:
        upper = match.upper()
        if not any(upper.startswith(prefix) for prefix in _ALLOWED_SCHEMA_PREFIXES):
            raise ValueError(
                f"SnowflakeClient schema guard: '{upper}' is not in the allowed list "
                f"({', '.join(_ALLOWED_SCHEMA_PREFIXES)}). "
                "Update the allowlist or use a different query path."
            )
