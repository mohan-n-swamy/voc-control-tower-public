"""FieldSpecialist master data extraction — scheduler, hubs, cities, daily."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from src.lib.snowflake_transport import (
    _parse_sf_bool,
    _parse_sf_date,
    _parse_sf_datetime,
    _parse_sf_float,
)

if TYPE_CHECKING:
    from src.lib.snowflake_transport import QueryResult


@dataclass
class SchedulerSpecialistRow:
    """Row from feeds_scheduler_master(). Per LLD §11.1.

    Phase 1.1 additions (2026-05-09): hub_id, city_id, doj, leaver_date.
    DOJ source = STAGING.specialist.CREATED_AT::DATE — proxy until HR-CSV ingest
    overwrites with canonical date. Tagged via _DOJ_SOURCE_SF in specialist_sync.
    """

    specialist_id: int
    emp_id: str
    name: str
    mobile_number: str | None
    hub_name: str | None
    city_code: str | None
    status: str
    # Phase 1.1 additions — defaults preserve backward-compat with Phase 1.0 callers
    hub_id: int | None = None
    city_id: int | None = None
    city_name: str | None = None
    doj: date | None = None
    leaver_date: date | None = None


@dataclass
class HubRow:
    """Row from feeds_hubs(). Mirrors STAGING.PROD_DISPATCH_API.HUBS — Phase 1.1.

    11 mirrored columns per migration 009. city_code/city_name resolved via
    in-memory lookup from feeds_cities() (not a SQL join — 15-row table).
    """

    hub_id: int
    hub_name: str
    city_id: int | None
    is_active: bool
    address: str | None
    lat: float | None
    lng: float | None
    hmo_specialist_id: int | None
    occ_id: int | None
    created_at: datetime | None
    updated_at: datetime | None


@dataclass
class CityRow:
    """Row from feeds_cities(). Mirrors STAGING.PROD_DISPATCH_API.CITIES — Phase 1.1.

    Used as in-memory lookup (city_id → (city_code, city_name)) by hubs upsert.
    """

    city_id: int
    city_name: str
    city_code: str | None  # SHORTENED_NAME — may be NULL for some cities


@dataclass
class DailySpecialistRow:
    """Row from feeds_daily_specialist_data(). Per LLD §11.1."""

    specialist_id: int
    emp_id: str
    mobile_number: str | None
    photo_url: str | None
    hub_name: str | None


class SpecialistFeedsMixin:
    """FieldSpecialist master data feeds extraction mixin."""

    if TYPE_CHECKING:
        # typing-only view of SnowflakeTransport.query — mixins are composed
        # with SnowflakeTransport in SnowflakeClient (src/lib/snowflake_client.py)
        def query(self, sql: str, timeout_s: int = 30, nocache: bool = False) -> "QueryResult": ...

    def feeds_scheduler_master(self, since: datetime) -> list[SchedulerSpecialistRow]:
        """Fetch FieldSpecialist master rows from STAGING.PROD_DISPATCH_API.specialist since a given datetime.

        Per LLD §11.1 + locked DB-layer doctrine (2026-05-08): STAGING is the
        default for current-state reads (RAW carries SCD2 history; we don't want
        every historical revision when seeding specialist.master). Drops PII columns
        per snowflake_mirror_columns.yaml: EXTERNAL_PASSWORD, EXTERNAL_USERNAME,
        DOB, GPS_LATITUDE, GPS_LONGITUDE, DEVICE_ID, DEVICE_FINGERPRINT, H3_HEX.

        Phase 1.1 (2026-05-09): SELECT extended to 15 cols + LEFT JOIN CITIES;
        adds hub_id, city_id, city_code/city_name (from CITIES.SHORTENED_NAME/NAME),
        doj (CREATED_AT::DATE), leaver_date (LAST_WORKING_DAY).

        Phase 1.2 (2026-05-09): SELECT extended to 16 cols. LAST_WORKING_DAY is
        dead-on-arrival upstream (0/3108 rows in STAGING; 1/123K in RAW SCD2).
        DELETED_AT is the de-facto leaver signal (2021/3108). Parser now uses
        LAST_WORKING_DAY when present, falls back to DELETED_AT::DATE for rows
        with IS_DELETED=true. See docs/inputs/snowflake-schema-2026-05-09-phase1.1-probe.md
        + PROGRESS-2026-05-09.md §"#10 — STAGING.LAST_WORKING_DAY is dead-on-arrival".

        Args:
            since: Lower bound for sync window.

        Returns:
            List of SchedulerSpecialistRow.
        """
        since_str = since.strftime("%Y-%m-%d %H:%M:%S")
        # Locked SQL — see docs/inputs/snowflake-schema-2026-05-09-phase1.1-probe.md
        sql = f"""
            SELECT
                E.ID,
                E.EMP_ID,
                E.NAME,
                E.MOBILE_NUMBER,
                E.HUB_ID,
                E.HUB_NAME,
                E.CITY_ID,
                C.SHORTENED_NAME AS CITY_CODE,
                C.NAME AS CITY_NAME,
                E.IS_ACTIVE,
                E.IS_DELETED,
                E.IS_PTE,
                E.CREATED_AT,
                E.LAST_WORKING_DAY,
                E.UPDATED_AT,
                E.DELETED_AT
            FROM STAGING.PROD_DISPATCH_API.specialist E
            LEFT JOIN STAGING.PROD_DISPATCH_API.CITIES C
                   ON E.CITY_ID = C.ID
                  AND C.IS_DELETED = FALSE
            WHERE E.UPDATED_AT >= '{since_str}'
            ORDER BY E.UPDATED_AT ASC
        """
        result = self.query(sql)
        rows = []
        for row in result.rows:
            try:
                # Derive canonical status from IS_ACTIVE + IS_DELETED.
                # NOTE: Snowflake's REST API returns booleans as STRINGS ('true' /
                # 'false') — `bool('false')` is `True` (non-empty string is truthy).
                is_active = _parse_sf_bool(row[9])
                is_deleted = _parse_sf_bool(row[10])
                derived_status = "active" if (is_active and not is_deleted) else "leaver"

                # Phase 1.2 leaver_date strategy:
                #   1. LAST_WORKING_DAY (canonical) if present — almost never is upstream.
                #   2. DELETED_AT::DATE if IS_DELETED=true — covers 2021/3108 rows.
                #   3. NULL otherwise (active FieldSpecialist OR is_deleted=false leaver).
                last_working_day = _parse_sf_date(row[13])
                deleted_at_date = _parse_sf_date(row[15]) if is_deleted else None
                leaver_date = last_working_day or deleted_at_date

                rows.append(
                    SchedulerSpecialistRow(
                        specialist_id=int(row[0]) if row[0] is not None else 0,
                        emp_id=str(row[1]) if row[1] is not None else "",
                        name=str(row[2]) if row[2] is not None else "",
                        mobile_number=str(row[3]) if row[3] is not None else None,
                        hub_id=int(row[4]) if row[4] is not None else None,
                        hub_name=str(row[5]) if row[5] is not None else None,
                        city_id=int(row[6]) if row[6] is not None else None,
                        city_code=str(row[7]) if row[7] is not None else None,
                        city_name=str(row[8]) if row[8] is not None else None,
                        doj=_parse_sf_date(row[12]),  # CREATED_AT::DATE proxy (Decision B1)
                        leaver_date=leaver_date,
                        status=derived_status,
                    )
                )
            except (ValueError, TypeError):
                continue
        return rows

    def feeds_hubs(self, since: datetime) -> list[HubRow]:
        """Fetch hub master rows from STAGING.PROD_DISPATCH_API.HUBS — Phase 1.1.

        Mirror set: 11 cols per migration 009.
        Watermark column: UPDATED_AT.
        Source-of-truth for specialist.hubs population.

        Args:
            since: Lower bound for sync window (UPDATED_AT >= since).

        Returns:
            List of HubRow.
        """
        since_str = since.strftime("%Y-%m-%d %H:%M:%S")
        sql = f"""
            SELECT
                ID,
                NAME,
                CITY_ID,
                IS_ACTIVE,
                ADDRESS,
                LATITUDE,
                LONGITUDE,
                HMO_SPECIALIST_ID,
                OCC_ID,
                CREATED_AT,
                UPDATED_AT
            FROM STAGING.PROD_DISPATCH_API.HUBS
            WHERE UPDATED_AT >= '{since_str}'
            ORDER BY UPDATED_AT ASC
        """
        result = self.query(sql)
        rows: list[HubRow] = []
        for row in result.rows:
            try:
                rows.append(
                    HubRow(
                        hub_id=int(row[0]) if row[0] is not None else 0,
                        hub_name=str(row[1]) if row[1] is not None else "",
                        city_id=int(row[2]) if row[2] is not None else None,
                        is_active=_parse_sf_bool(row[3]),
                        address=str(row[4]) if row[4] is not None else None,
                        lat=_parse_sf_float(row[5]),
                        lng=_parse_sf_float(row[6]),
                        hmo_specialist_id=int(row[7]) if row[7] is not None else None,
                        occ_id=int(row[8]) if row[8] is not None else None,
                        created_at=_parse_sf_datetime(row[9]),
                        updated_at=_parse_sf_datetime(row[10]),
                    )
                )
            except (ValueError, TypeError):
                continue
        return rows

    def feeds_cities(self) -> list[CityRow]:
        """Fetch city lookup table from STAGING.PROD_DISPATCH_API.CITIES — Phase 1.1.

        Full table fetch (15-row, no watermark). Filter IS_DELETED = FALSE.
        Used as in-memory map by hubs upsert to populate city_code/city_name.

        Returns:
            List of CityRow.
        """
        sql = """
            SELECT
                ID,
                NAME,
                SHORTENED_NAME
            FROM STAGING.PROD_DISPATCH_API.CITIES
            WHERE IS_DELETED = FALSE
            ORDER BY ID
        """
        result = self.query(sql)
        rows: list[CityRow] = []
        for row in result.rows:
            try:
                rows.append(
                    CityRow(
                        city_id=int(row[0]) if row[0] is not None else 0,
                        city_name=str(row[1]) if row[1] is not None else "",
                        city_code=str(row[2]) if row[2] is not None else None,
                    )
                )
            except (ValueError, TypeError):
                continue
        return rows

    def feeds_daily_specialist_data(self, date: date) -> list[DailySpecialistRow]:
        """Fetch daily FieldSpecialist roster data from STAGING.PROD_DISPATCH_API.specialist for a date.

        Per LLD §11.1 + locked DB-layer doctrine (2026-05-08): STAGING for
        current-state reads (RAW returns SCD2 history rows; we want latest only).

        Table choice: STAGING.PROD_DISPATCH_API.specialist is the canonical source for
        per-FieldSpecialist identity data (MOBILE_NUMBER, PROFILE_URL photo, HUB_NAME, EMP_ID).
        GOLD.LOGISTICS.SPECIALIST_SCORECARD is a per-task scorecard table — it has SPECIALIST_PHOTO
        and HUB_NAME but lacks MOBILE_NUMBER entirely. DAILY_SPECIALIST_DATA is referenced in
        the architecture diagram but does not appear in the 2026-05-07 schema introspection
        (snowflake-schema-2026-05-07.md), which lists only 6 PROD_DISPATCH_API tables.
        Decision: use specialist (verified 53-col schema) as it has all three required fields.
        (Verified 2026-05-08 against docs/inputs/snowflake-schema-2026-05-07.md.)

        Args:
            date: The date to fetch data for (filters on UPDATED_AT date for recency).

        Returns:
            List of DailySpecialistRow.
        """
        date_str = date.isoformat()
        # Use specialist — the verified master roster table with MOBILE_NUMBER + PROFILE_URL + HUB_NAME.
        # Filter IS_ACTIVE = TRUE to return only active FieldSpecialist for this date's roster.
        # UPDATED_AT watermark is used for incremental sync; for a daily snapshot we fetch
        # all active FieldSpecialist (no UPDATED_AT filter) — the caller controls date context.
        sql = f"""
            SELECT
                ID,
                EMP_ID,
                MOBILE_NUMBER,
                PROFILE_URL,
                HUB_NAME
            FROM STAGING.PROD_DISPATCH_API.specialist
            WHERE IS_ACTIVE = TRUE
              AND IS_DELETED = FALSE
              AND CAST(UPDATED_AT AS DATE) <= '{date_str}'
            ORDER BY ID
        """
        result = self.query(sql)
        rows = []
        for row in result.rows:
            try:
                rows.append(
                    DailySpecialistRow(
                        specialist_id=int(row[0]) if row[0] is not None else 0,
                        emp_id=str(row[1]) if row[1] is not None else "",
                        mobile_number=str(row[2]) if row[2] is not None else None,
                        photo_url=str(row[3]) if row[3] is not None else None,
                        hub_name=str(row[4]) if row[4] is not None else None,
                    )
                )
            except (ValueError, TypeError):
                continue
        return rows
