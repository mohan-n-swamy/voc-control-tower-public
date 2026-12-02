# guard:snowflake-alias ignore
# Justification: All Snowflake result rows in this module are consumed via
# POSITIONAL tuple indexing (`row[N]`) or tuple-unpacking — never by lowercase
# dict key. The lowercase aliases (e.g. `AS p50_gte65`) are documentation that
# pair with downstream CTE references (e.g. `nd.p50_gte65`). Quoting the alias
# would force quoting every downstream column reference too, breaking the
# query. Audited 2026-05-12 (task #7).

"""
src/lib/snowflake_client.py

Public re-export façade for Snowflake transport and domain feeds.

This module maintains backward compatibility: all public names that were
previously in snowflake_client.py are still importable from here, despite
being implemented in snowflake_transport.py and sf_feeds/*.py.

Splitting was done for code clarity: separating low-level Snowflake API
access (transport) from business-logic extraction (feeds) per audit M7.
"""

# Transport layer + core types + errors
# Customer analytics
from src.lib.sf_feeds.customer_analytics import (
    CustomerAnalyticsMixin,
    CustomerRecord,
    PeerMetric,
    PeerPercentile,
)

# FieldSpecialist context
from src.lib.sf_feeds.specialist_context import (
    SpecialistContextMixin,
    OmsEvent,
)

# FieldSpecialist master-data feeds
from src.lib.sf_feeds.specialist_feeds import (
    CityRow,
    DailySpecialistRow,
    SpecialistFeedsMixin,
    HubRow,
    SchedulerSpecialistRow,
)

# NPS feeds
from src.lib.sf_feeds.nps_feeds import (
    NpsFeedsMixin,
    NpsLowRow,
)

# Order feeds
from src.lib.sf_feeds.order_feeds import (
    AtHomeOrderRow,
    OrderFeedsMixin,
)

# Re-export httpx for backwards compatibility (tests may reference it)
from src.lib.snowflake_transport import (
    OMS_STEPS_CANONICAL,
    QueryResult,
    SnowflakeAuthError,
    SnowflakeClientError,
    SnowflakeConnectionError,
    SnowflakePermissionError,
    SnowflakeTransport,
    _assert_read_only,
    _assert_schema_allowed,
    _map_oms_step_to_canonical,
    _parse_sf_bool,
    _parse_sf_date,
    _parse_sf_datetime,
    _parse_sf_float,
    httpx,  # noqa: F401
)


class SnowflakeClient(
    NpsFeedsMixin,
    SpecialistFeedsMixin,
    OrderFeedsMixin,
    SpecialistContextMixin,
    CustomerAnalyticsMixin,
    SnowflakeTransport,
):
    """Composed Snowflake client: transport + all domain feeds.

    Inherits from:
    - SnowflakeTransport: low-level REST API, schema validation, caching
    - NpsFeedsMixin: NPS feedback extraction
    - SpecialistFeedsMixin: FieldSpecialist master data (scheduler, hubs, cities, daily)
    - OrderFeedsMixin: at-home order extraction
    - SpecialistContextMixin: FieldSpecialist context + OMS timeline + case page data
    - CustomerAnalyticsMixin: customer analytics + peer percentiles

    All methods from mixins call self.query() to access the transport layer.
    """

    pass


__all__ = [
    # Transport + core
    "SnowflakeClient",
    "SnowflakeTransport",
    "QueryResult",
    "SnowflakeClientError",
    "SnowflakeAuthError",
    "SnowflakeConnectionError",
    "SnowflakePermissionError",
    # Parse helpers (exported for internal use + tests)
    "_parse_sf_date",
    "_parse_sf_datetime",
    "_parse_sf_float",
    "_parse_sf_bool",
    "_map_oms_step_to_canonical",
    "_assert_read_only",
    "_assert_schema_allowed",
    # OMS constants
    "OMS_STEPS_CANONICAL",
    # NPS feeds
    "NpsLowRow",
    # FieldSpecialist feeds
    "SchedulerSpecialistRow",
    "HubRow",
    "CityRow",
    "DailySpecialistRow",
    # Order feeds
    "AtHomeOrderRow",
    # FieldSpecialist context
    "OmsEvent",
    # Customer analytics
    "CustomerRecord",
    "PeerMetric",
    "PeerPercentile",
]
