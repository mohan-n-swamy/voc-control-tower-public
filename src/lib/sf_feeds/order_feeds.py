"""Order feed extraction — At-Home orders from Snowflake."""

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from src.lib.snowflake_transport import (
    _parse_sf_date,
)

if TYPE_CHECKING:
    from src.lib.snowflake_transport import QueryResult


@dataclass
class AtHomeOrderRow:
    """Row from feeds_at_home_orders(). Per LLD §11.1.

    OV3 resolved 2026-05-12: patient_age + patient_gender confirmed to live on
    GOLD.LOGISTICS.SPECIALIST_SCORECARD (NOT GOLD.B2C.AT_HOME_ORDERS as previously
    hypothesised — that table is GOLD.CRM.B2C_AT_HOME_ORDERS and has no
    age/gender columns). Confirmed via SELECT * LIMIT 1 probe against role
    SYSADMIN: 53-col table includes PATIENT_AGE (INT-as-VARCHAR) and
    PATIENT_GENDER (VARCHAR; 14 distinct values, dominated by 'male' / 'female'
    with mixed-case variants). 3.69M task_status=3 rows, 99.99% with_age,
    AVG=40.45, MIN=0, MAX=1212 (outlier — caller should clamp).

    patient_pincode is NOT available on SPECIALIST_SCORECARD (no PINCODE column in
    the 53-col list) — left None pending a future column source confirmation.
    """

    request_id: str
    customer_phone: str | None
    order_date: date
    specialist_id: int | None
    patient_age: int | None = None
    patient_gender: str | None = None
    patient_pincode: str | None = None


class OrderFeedsMixin:
    """Order feed extraction mixin."""

    if TYPE_CHECKING:
        # typing-only view of SnowflakeTransport.query — mixins are composed
        # with SnowflakeTransport in SnowflakeClient (src/lib/snowflake_client.py)
        def query(self, sql: str, timeout_s: int = 30, nocache: bool = False) -> "QueryResult": ...

    def feeds_at_home_orders(self, request_ids: list[str]) -> list[AtHomeOrderRow]:
        """Fetch at-home order details for a list of request_ids.

        Per LLD §11.1. OV3 resolved 2026-05-12 — the canonical source is
        GOLD.LOGISTICS.SPECIALIST_SCORECARD, NOT GOLD.B2C.AT_HOME_ORDERS (which
        does not exist on the VPS role) nor GOLD.CRM.B2C_AT_HOME_ORDERS (which
        has order metadata but no age/gender columns).

        SPECIALIST_SCORECARD carries all 6 fields we need on one row:
          REQUEST_ID, PATIENT_NUMBER (phone), SCHEDULED_AT (proxy for
          order_date), SPECIALIST_ID, PATIENT_AGE, PATIENT_GENDER. Verified
          2026-05-12: 53-col table, 3.69M task_status=3 rows, 99.99% with_age.

        PATIENT_AGE comes back as VARCHAR digits from the Snowflake REST API;
        we cast to int with a (0, 120] sanity clamp — observed MAX=1212 is a
        data-entry outlier and gets dropped to None.

        patient_pincode stays None — no PINCODE column on this table; future
        work if/when the source surfaces.

        Args:
            request_ids: List of REQUEST_ID strings to look up.

        Returns:
            List of AtHomeOrderRow.
        """
        if not request_ids:
            return []
        # Build IN clause safely (these are UUIDs/alphanumeric, not user-supplied PII)
        id_list = ", ".join(f"'{rid}'" for rid in request_ids)
        sql = f"""
            SELECT
                REQUEST_ID,
                PATIENT_NUMBER,
                CAST(SCHEDULED_AT AS DATE),
                SPECIALIST_ID,
                PATIENT_AGE,
                PATIENT_GENDER
            FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
            WHERE REQUEST_ID IN ({id_list})
              AND TASK_STATUS = 3
            ORDER BY SCHEDULED_AT DESC
        """
        result = self.query(sql)
        rows = []
        for row in result.rows:
            try:
                # Cast PATIENT_AGE (VARCHAR digits) → int with sanity clamp.
                age_raw = row[4]
                age: int | None = None
                if age_raw is not None and str(age_raw).strip() != "":
                    try:
                        candidate = int(float(str(age_raw)))
                        if 0 <= candidate <= 120:
                            age = candidate
                    except (ValueError, TypeError):
                        age = None
                gender_raw = row[5]
                gender: str | None = None
                if gender_raw is not None:
                    g = str(gender_raw).strip().lower()
                    if g in ("m", "male"):
                        gender = "male"
                    elif g in ("f", "female"):
                        gender = "female"
                    elif g == "other":
                        gender = "other"
                    elif g != "":
                        gender = g  # preserve unusual value, downstream can decide
                rows.append(
                    AtHomeOrderRow(
                        request_id=str(row[0]) if row[0] is not None else "",
                        customer_phone=str(row[1]) if row[1] is not None else None,
                        order_date=_parse_sf_date(row[2]) or date.today(),
                        specialist_id=int(row[3]) if row[3] is not None else None,
                        patient_age=age,
                        patient_gender=gender,
                        patient_pincode=None,
                    )
                )
            except (ValueError, TypeError):
                continue
        return rows
