# guard:snowflake-alias ignore
# Justification (inherited from pre-split snowflake_client.py, audited 2026-05-12
# task #7): result rows consumed via POSITIONAL indexing (row[N]) — lowercase
# aliases are documentation pairing with downstream CTE references; quoting
# would force quoting every downstream column reference.

"""Customer-centric analytics extraction — prior orders, metrics, peer percentiles."""

import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from src.lib.snowflake_transport import _parse_sf_date

if TYPE_CHECKING:
    from src.lib.snowflake_transport import QueryResult


@dataclass
class CustomerRecord:
    """Prior-order summary for a customer keyed by phone hash. Per LLD §11.1 + plan §12.4."""

    prior_orders_count: int
    first_order_at: date | None
    avg_nps: float | None
    prior_complaints_count: int
    risk_pill: str  # 'low' | 'medium' | 'high'


@dataclass
class PeerMetric:
    """One metric's value + cohort comparison. Per LLD §11.1 + plan §12.5."""

    value: float | None
    peer_avg: float | None
    percentile: float | None


@dataclass
class PeerPercentile:
    """Three-metric percentile result for an FieldSpecialist vs their city cohort. Per LLD §11.1."""

    cohort_city: str
    cohort_active_count: int
    window_days: int
    rolling_nps: PeerMetric
    late_arrivals_30d: PeerMetric
    penalty_events_30d: PeerMetric


class CustomerAnalyticsMixin:
    """Customer analytics extraction mixin."""

    if TYPE_CHECKING:
        # typing-only view of SnowflakeTransport.query — mixins are composed
        # with SnowflakeTransport in SnowflakeClient (src/lib/snowflake_client.py)
        def query(self, sql: str, timeout_s: int = 30, nocache: bool = False) -> "QueryResult": ...

    def customer_record(self, customer_phone_hash: str) -> CustomerRecord | None:
        """Fetch prior-order summary for a customer keyed by phone hash.

        Queries GOLD.LOGISTICS.SPECIALIST_SCORECARD to count prior orders and derive
        the customer's average NPS + complaint count. Returns None if no rows found.

        Phone hash: callers are responsible for hashing the raw phone number (e.g. md5)
        before passing in. This method passes the hash through to the SQL WHERE clause
        so raw PII never appears in query strings.

        Per LLD §11.1 + plan §12.4. Cached 24h at phone_hash grain (uses the standard
        5-min TTL; longer caching must be implemented upstream or via nocache=False
        given the low-change profile of historical orders).

        Args:
            customer_phone_hash: MD5 / SHA-256 hash of the customer's phone number
                (PII scrubbed before this call).

        Returns:
            CustomerRecord or None if the customer has no matching rows.
        """
        safe_hash = re.sub(r"[^A-Za-z0-9_\-]", "", str(customer_phone_hash).strip())
        if not safe_hash:
            return None

        sql = f"""
            WITH orders AS (
                SELECT
                    sc.REQUEST_ID,
                    sc.SCHEDULED_AT,
                    sc.SPECIALIST_NPS
                FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD sc
                WHERE MD5(sc.PATIENT_NUMBER) = '{safe_hash}'
                  AND sc.SCHEDULED_AT IS NOT NULL
            )
            SELECT
                COUNT(*)                                AS prior_orders_count,
                MIN(CAST(SCHEDULED_AT AS DATE))         AS first_order_at,
                AVG(SPECIALIST_NPS)                         AS avg_nps
            FROM orders
        """
        result = self.query(sql, timeout_s=20)
        if not result.rows:
            return None
        row = result.rows[0]
        count = int(row[0]) if row[0] is not None else 0
        if count == 0:
            return None

        first_dt = _parse_sf_date(row[1])
        avg_nps = float(row[2]) if row[2] is not None else None

        # Derive risk pill heuristic: avg_nps + prior order count.
        if avg_nps is not None and avg_nps <= 2.5:
            risk = "high"
        elif avg_nps is not None and avg_nps <= 3.5:
            risk = "medium"
        else:
            risk = "low"

        return CustomerRecord(
            prior_orders_count=count,
            first_order_at=first_dt,
            avg_nps=avg_nps,
            prior_complaints_count=0,  # Complaints table not yet integrated; placeholder.
            risk_pill=risk,
        )

    def peer_percentile(
        self,
        specialist_id: int,
        city: str,
        window_days: int = 30,
    ) -> PeerPercentile:
        """Compute 3-metric percentile for an FieldSpecialist vs active city cohort.

        Metrics:
          - rolling_nps: average SPECIALIST_NPS over window_days vs city-cohort average
          - late_arrivals_30d: count of late arrivals (ARRIVED_TIME > SLOT_TIME) vs cohort
          - penalty_events_30d: count of CAPA / penalty events (from specialist.event) vs cohort
            (NOTE: penalty_events from DB only; Snowflake CAPA table not yet integrated —
            returns 0.0 for all rows until mig 025 capa_ticket populates specialist.event.)

        Active cohort filter: status='active' AND is_deleted=FALSE (mem feedback_active_specialist_definition).
        Cohort is same city (per plan §12.5 recommendation — city-level, not hub-level,
        for meaningful cohort size).

        Per LLD §11.1 + plan §12.5. Uses APPROX_PERCENTILE.

        Args:
            specialist_id: FieldSpecialist to compute percentile for.
            city: City name to define the cohort (e.g. 'Bengaluru').
            window_days: Rolling window for NPS + late arrivals (default 30).

        Returns:
            PeerPercentile with cohort metadata + 3 metric values.
        """
        safe_city = re.sub(r"[^A-Za-z0-9 _\-]", "", str(city).strip())[:100]
        sql = f"""
        WITH cohort AS (
            SELECT
                sc.SPECIALIST_ID,
                AVG(sc.SPECIALIST_NPS)                                                     AS avg_nps,
                SUM(IFF(sc.ARRIVED_TIME > sc.SLOT_TIME, 1, 0))                         AS late_count,
                COUNT(*)                                                                AS task_count
            FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD sc
            JOIN STAGING.PROD_DISPATCH_API.specialist e
              ON e.ID = sc.SPECIALIST_ID
             AND e.IS_ACTIVE = TRUE
             AND e.IS_DELETED = FALSE
            JOIN STAGING.PROD_DISPATCH_API.CITIES c
              ON e.CITY_ID = c.ID
             AND LOWER(c.NAME) = LOWER('{safe_city}')
            WHERE sc.SCHEDULED_AT > DATEADD(day, -{window_days}, CURRENT_TIMESTAMP)
            GROUP BY sc.SPECIALIST_ID
        ),
        target AS (
            SELECT avg_nps, late_count, task_count
            FROM cohort
            WHERE SPECIALIST_ID = {specialist_id}
        ),
        aggs AS (
            SELECT
                COUNT(*)                                                                AS cohort_n,
                AVG(avg_nps)                                                            AS cohort_avg_nps,
                AVG(late_count)                                                         AS cohort_avg_late,
                APPROX_PERCENTILE(avg_nps, 0.5)                                        AS median_nps,
                APPROX_PERCENTILE(late_count, 0.5)                                     AS median_late
            FROM cohort
        )
        SELECT
            a.cohort_n,
            a.cohort_avg_nps,
            a.cohort_avg_late,
            t.avg_nps          AS target_nps,
            t.late_count       AS target_late,
            (SELECT COUNT(*) FROM cohort c2 WHERE c2.avg_nps <= t.avg_nps)
                               AS nps_rank_below,
            (SELECT COUNT(*) FROM cohort c2 WHERE c2.late_count <= t.late_count)
                               AS late_rank_below
        FROM aggs a, target t
        """
        result = self.query(sql, timeout_s=30, nocache=True)

        # Default null-safe response when no cohort rows found.
        null_metric = PeerMetric(value=None, peer_avg=None, percentile=None)
        if not result.rows:
            return PeerPercentile(
                cohort_city=city,
                cohort_active_count=0,
                window_days=window_days,
                rolling_nps=null_metric,
                late_arrivals_30d=null_metric,
                penalty_events_30d=null_metric,
            )

        row = result.rows[0]
        cohort_n = int(row[0]) if row[0] is not None else 0
        cohort_avg_nps = float(row[1]) if row[1] is not None else None
        cohort_avg_late = float(row[2]) if row[2] is not None else None
        target_nps = float(row[3]) if row[3] is not None else None
        target_late = float(row[4]) if row[4] is not None else None
        nps_rank_below = int(row[5]) if row[5] is not None else 0
        late_rank_below = int(row[6]) if row[6] is not None else 0

        def _percentile(rank_below: int, n: int) -> float | None:
            if n <= 0:
                return None
            return round(rank_below / n, 4)

        return PeerPercentile(
            cohort_city=city,
            cohort_active_count=cohort_n,
            window_days=window_days,
            rolling_nps=PeerMetric(
                value=target_nps,
                peer_avg=cohort_avg_nps,
                percentile=_percentile(nps_rank_below, cohort_n),
            ),
            late_arrivals_30d=PeerMetric(
                value=target_late,
                peer_avg=cohort_avg_late,
                percentile=_percentile(late_rank_below, cohort_n),
            ),
            # Penalty events: placeholder zero until mig 025 CAPA events populate specialist.event
            penalty_events_30d=PeerMetric(value=0.0, peer_avg=0.0, percentile=None),
        )
