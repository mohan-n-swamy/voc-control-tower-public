"""NPS feed extraction — Snowflake → NpsLowRow."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from src.lib.snowflake_transport import (
    _parse_sf_date,
    _parse_sf_datetime,
)

if TYPE_CHECKING:
    from src.lib.snowflake_transport import QueryResult


@dataclass
class NpsLowRow:
    """Row from feeds_nps_low(). Per LLD §11.1.

    Stage-1 widening (2026-05-12): vpp_text + grooming_fail added for the
    composite NPS≤3 OR VPP-pain OR grooming=No flag.  Both fields default so
    existing callers that construct NpsLowRow with positional args still work
    (they must pass `vpp=None` which was already the previous default value).

    Fields:
        vpp_text: Raw SPECIALIST_NEEDLE_PRICK_EXPERIENCE text value, or None when
            the row was not flagged via VPP.  One of the five pain levels:
            'HurtsALittle', 'HurtsALittleMore', 'HurtsEvenMore',
            'HurtsWholeLot', 'HurtsWorst'.  NoPain rows are excluded at the
            SQL layer (treated as legacy / no-data) per locked design.
        grooming_fail: True when SPECIALIST_APPEARANCE = 'No' for this row.
    """

    request_id: str
    specialist_id: int
    customer_phone: str | None
    nps: int
    vpp: int | None  # kept for backwards-compat (was always None before Stage-1 widen)
    order_date: date
    # Stage-1 widening — optional so older call sites that omit them compile
    vpp_text: Optional[str] = None
    grooming_fail: bool = False
    # 2026-05-12-pm: full TIMESTAMPTZ from SPECIALIST_FEEDBACK_RESPONSES.CREATED_AT.
    # Persisted to nps.callback_queue.feedback_created_at and surfaced on the
    # reviewer-queue card. order_date is `date` for legacy watermark compat.
    feedback_created_at: Optional[datetime] = None
    # 2026-05-13: multi-prick trigger widen — SPECIALIST_PRICK_COUNT enum.
    # Values: 'One' / 'Two' / 'MoreThanTwo' / None. Trigger fires on Two|MoreThanTwo.
    prick_count: Optional[str] = None


class NpsFeedsMixin:
    """NPS feed extraction mixin."""

    if TYPE_CHECKING:
        # typing-only view of SnowflakeTransport.query — mixins are composed
        # with SnowflakeTransport in SnowflakeClient (src/lib/snowflake_client.py)
        def query(self, sql: str, timeout_s: int = 30, nocache: bool = False) -> "QueryResult": ...

    def feeds_nps_low(
        self,
        since: datetime,
        days: int = 7,
        nps_max: int = 3,
        include_vpp: bool = True,
    ) -> list[NpsLowRow]:
        """Fetch composite-flag rows from SPECIALIST_FEEDBACK_RESPONSES (Stage-1 widen, 2026-05-12).

        Stage-1 widening (2026-05-12 — mem project_stage1_flagging_columns.md;
        narrowed 2026-05-12-pm; multi-prick widen 2026-05-13): WHERE clause is
        the LOCKED composite OR:

            SPECIALIST_NPS <= {nps_max}
            OR SPECIALIST_APPEARANCE = 'No'           ← grooming fail
            OR SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN (
                 'HurtsEvenMore', 'HurtsWholeLot', 'HurtsWorst'
               )                                  ← VPP painful tier ONLY
                                                    (inverted Wong-Baker 1-2-3).
                                                    Mild tiers (HurtsALittle,
                                                    HurtsALittleMore) + NoPain
                                                    are NOT triggers per canon.
            OR SPECIALIST_PRICK_COUNT IN ('Two','MoreThanTwo')
                                                  ← multi-prick trigger (2026-05-13)
                                                    Captures repeat-needle events;
                                                    86 cases × 74 specialist in 90d
                                                    baseline. Mig 059 persists.

        SELECT now also pulls SPECIALIST_NEEDLE_PRICK_EXPERIENCE (vpp_text),
        SPECIALIST_APPEARANCE (grooming_text), and SPECIALIST_PRICK_COUNT (prick_count)
        so the caller can persist them to nps.callback_queue.

        Schema verified against live Snowflake 2026-05-12:
        - Source table: GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES (NOT SCORECARD)
        - SPECIALIST_NPS: integer 1-5
        - SPECIALIST_NEEDLE_PRICK_EXPERIENCE: text enum (6 levels incl. NoPain)
        - SPECIALIST_APPEARANCE: text 'Yes'/'No'
        - PATIENT_NUMBER (customer phone) comes from SPECIALIST_SCORECARD via REQUEST_ID join

        G-guard G-1 (SQL pinning): unit test in tests/lib/test_snowflake_client.py
        (TestFeedsNpsLowWidened) asserts all three OR conditions are present in the
        SQL string produced by this method.

        Args:
            since: Lower bound datetime for feedback CREATED_AT.
            days: Lookback window (kept for API compat; callers may use it to compute `since`).
            nps_max: Maximum NPS score to flag via the NPS leg (default 3).
            include_vpp: Kept for API compat. Always True since Stage-1 widen.

        Returns:
            List of NpsLowRow with vpp_text + grooming_fail populated.
        """
        _ = include_vpp  # always-on post-widen; parameter kept for API compat
        since_str = since.strftime("%Y-%m-%d %H:%M:%S")
        # G-1 pinned SQL — unit test asserts all three OR legs are present verbatim.
        # DO NOT collapse / rewrite this string without updating the G-1 test.
        sql = f"""
            SELECT
                fr.REQUEST_ID,
                fr.SPECIALIST_ID,
                sc.PATIENT_NUMBER,
                fr.SPECIALIST_NPS,
                fr.CREATED_AT,
                fr.SPECIALIST_NEEDLE_PRICK_EXPERIENCE,
                fr.SPECIALIST_APPEARANCE,
                fr.SPECIALIST_PRICK_COUNT
            FROM GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES fr
            LEFT JOIN GOLD.LOGISTICS.SPECIALIST_SCORECARD sc
                ON fr.REQUEST_ID = sc.REQUEST_ID
            WHERE fr.CREATED_AT >= '{since_str}'
              AND fr.DELETED_AT IS NULL
              AND (
                    fr.SPECIALIST_NPS <= {nps_max}
                 OR fr.SPECIALIST_APPEARANCE = 'No'
                 OR fr.SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN (
                        'HurtsEvenMore', 'HurtsWholeLot', 'HurtsWorst'
                    )
                 OR fr.SPECIALIST_PRICK_COUNT IN ('Two','MoreThanTwo')
              )
            ORDER BY fr.CREATED_AT DESC
        """
        result = self.query(sql)
        rows = []

        # VPP painful-tier values that constitute a flag.
        # Narrowed 2026-05-12-pm: mild tiers (HurtsALittle, HurtsALittleMore)
        # and NoPain are EXCLUDED — only inverted Wong-Baker 1-2-3 = painful
        # tier triggers callback. Defense-in-depth: even if a mild row leaks
        # through upstream, vpp_text stays None and is_vpp stays False.
        _VPP_PAIN_EXACT = frozenset(
            {
                "HurtsEvenMore",
                "HurtsWholeLot",
                "HurtsWorst",
            }
        )

        # Valid SPECIALIST_PRICK_COUNT enum values (defense-in-depth — drop unknowns).
        _PRICK_COUNT_VALID = frozenset({"One", "Two", "MoreThanTwo"})

        for row in result.rows:
            try:
                # col indices: 0=REQUEST_ID, 1=SPECIALIST_ID, 2=PATIENT_NUMBER,
                #              3=SPECIALIST_NPS, 4=CREATED_AT,
                #              5=SPECIALIST_NEEDLE_PRICK_EXPERIENCE, 6=SPECIALIST_APPEARANCE,
                #              7=SPECIALIST_PRICK_COUNT (2026-05-13 widen)
                parsed_date = _parse_sf_date(row[4]) if row[4] is not None else None
                # Full TIMESTAMPTZ for nps.callback_queue.feedback_created_at —
                # `parsed_date` stays `date` for legacy watermark math.
                parsed_dt = _parse_sf_datetime(row[4]) if row[4] is not None else None

                vpp_raw = str(row[5]).strip() if row[5] is not None else None
                vpp_text: Optional[str] = vpp_raw if vpp_raw in _VPP_PAIN_EXACT else None

                grooming_raw = str(row[6]).strip() if row[6] is not None else None
                grooming_fail = grooming_raw == "No"

                # Defense-in-depth: only persist allowlisted enum values.
                prick_raw = str(row[7]).strip() if len(row) > 7 and row[7] is not None else None
                prick_count: Optional[str] = prick_raw if prick_raw in _PRICK_COUNT_VALID else None

                rows.append(
                    NpsLowRow(
                        request_id=str(row[0]) if row[0] is not None else "",
                        specialist_id=int(row[1]) if row[1] is not None else 0,
                        customer_phone=str(row[2]) if row[2] is not None else None,
                        nps=int(row[3]) if row[3] is not None else 0,
                        vpp=None,  # legacy int field — unused post-widen; vpp_text carries the signal
                        order_date=parsed_date if parsed_date else date.today(),
                        vpp_text=vpp_text,
                        grooming_fail=grooming_fail,
                        feedback_created_at=parsed_dt,
                        prick_count=prick_count,
                    )
                )
            except (ValueError, TypeError):
                continue
        return rows
