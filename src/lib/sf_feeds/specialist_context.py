# guard:snowflake-alias ignore
# Justification (inherited from pre-split snowflake_client.py, audited 2026-05-12
# task #7): result rows consumed via POSITIONAL indexing (row[N]) — lowercase
# aliases are documentation pairing with downstream CTE references; quoting
# would force quoting every downstream column reference.

"""FieldSpecialist-specific context extraction — OMS timeline, context builder."""

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from src.lib.snowflake_transport import (
    OMS_STEPS_CANONICAL,
    QueryResult,
    SnowflakeClientError,
    _map_oms_step_to_canonical,
    _parse_sf_bool,
    _parse_sf_datetime,
)

if TYPE_CHECKING:
    from src.lib.snowflake_transport import QueryResult


@dataclass
class OmsEvent:
    """Single timeline event from oms_timeline(). Per LLD §11.1 + plan §12.3."""

    step: str
    at: datetime | None
    sla_due: datetime | None
    delayed: bool


class SpecialistContextMixin:
    """FieldSpecialist context extraction mixin."""

    if TYPE_CHECKING:
        # typing-only view of SnowflakeTransport.query — mixins are composed
        # with SnowflakeTransport in SnowflakeClient (src/lib/snowflake_client.py)
        def query(self, sql: str, timeout_s: int = 30, nocache: bool = False) -> "QueryResult": ...

    def compute_specialist_context(self, specialist_id: int, days: int = 150) -> dict:
        """Compute percentile-based context metrics for one FieldSpecialist over last `days` days.

        Source: GOLD.LOGISTICS.SPECIALIST_SCORECARD (M5a confirmed; only layer with NPS data).
        Per specialist-context-percentiles.md §4 — locked 2026-05-08.

        Small-sample edge cases (n < 5):
          - n == 0: all metrics are None (no data at all).
          - n in [1, 4]: nps_p25 / nps_p50 / nps_p75 / arrival_late_p50_min /
            arrival_late_p75_min / arrival_late_p95_min set to None; all count-based
            metrics still populated. Logs a warning.
          - Segment cut n_gte65 < 5: nps_p50_age_gte_65 / nps_p50_age_lt_65 set to None
            (segment is too thin to trust percentile). nps_n_age_gte_65 still populated.

        Returns:
            dict with keys matching specialist.context_aggregate columns (30 columns).
            Missing / null values → None. `source_db` always set to 'GOLD'.
            `payload` = copy of the full dict (for replay).

        Raises:
            SnowflakeClientError: On network / auth / permission failure.
            ValueError: On schema guard violation (non-GOLD table reference).
        """
        import json as _json
        import logging as _logging

        _log = _logging.getLogger(__name__)

        # -------------------------------------------------------------------
        # 1. NPS + pain + latency + trend in one query
        # -------------------------------------------------------------------
        sql = f"""
WITH win AS (
    SELECT *
    FROM GOLD.LOGISTICS.SPECIALIST_SCORECARD
    WHERE SPECIALIST_ID = {specialist_id}
      AND SCHEDULED_AT > DATEADD(day, -{days}, CURRENT_TIMESTAMP)
),
nps_dist AS (
    SELECT
        COUNT(*)                                              AS n,
        APPROX_PERCENTILE(SPECIALIST_NPS, 0.25)                  AS p25,
        APPROX_PERCENTILE(SPECIALIST_NPS, 0.50)                  AS p50,
        APPROX_PERCENTILE(SPECIALIST_NPS, 0.75)                  AS p75,
        SUM(IFF(SPECIALIST_NPS = 5, 1, 0))                       AS count_5,
        SUM(IFF(SPECIALIST_NPS <= 3, 1, 0))                      AS count_low
    FROM win
    WHERE SPECIALIST_NPS IS NOT NULL
),
nps_age_cut AS (
    SELECT
        APPROX_PERCENTILE(
            IFF(PATIENT_AGE >= 65, SPECIALIST_NPS, NULL), 0.50)  AS p50_gte65,
        COUNT(IFF(PATIENT_AGE >= 65, 1, NULL))                AS n_gte65,
        APPROX_PERCENTILE(
            IFF(PATIENT_AGE < 65,  SPECIALIST_NPS, NULL), 0.50)  AS p50_lt65
    FROM win
    WHERE SPECIALIST_NPS IS NOT NULL
),
last_3_raw AS (
    SELECT SCHEDULED_AT, SPECIALIST_NPS, SPECIALIST_NEEDLE_PRICK_EXPERIENCE
    FROM win
    WHERE SPECIALIST_NPS IS NOT NULL
    ORDER BY SCHEDULED_AT DESC
    LIMIT 3
),
last_3_agg AS (
    SELECT ARRAY_AGG(
        OBJECT_CONSTRUCT(
            'ts',    TO_VARCHAR(SCHEDULED_AT, 'YYYY-MM-DD HH24:MI:SS'),
            'nps',   SPECIALIST_NPS,
            'prick', SPECIALIST_NEEDLE_PRICK_EXPERIENCE
        )
    ) AS recent
    FROM last_3_raw
),
prick_counts AS (
    SELECT
        SUM(IFF(SPECIALIST_PRICK_COUNT = 'One', 1, 0))         AS one_prick,
        SUM(IFF(SPECIALIST_PRICK_COUNT = 'Two', 1, 0))         AS two_prick,
        SUM(IFF(SPECIALIST_PRICK_COUNT = 'MoreThanTwo', 1, 0)) AS multi_prick,
        SUM(IFF(SPECIALIST_SINGLE_NEEDLE_PRICK = 'Yes', 1, 0)) AS single_prick,
        SUM(IFF(SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN (
                'HurtsEvenMore', 'HurtsTheMost'), 1, 0))    AS high_pain,
        SUM(IFF(SPECIALIST_NEEDLE_PRICK_EXPERIENCE = 'NoPain',        1, 0)) AS no_pain,
        SUM(IFF(SPECIALIST_NEEDLE_PRICK_EXPERIENCE = 'HurtsALittle',  1, 0)) AS hurts_little,
        SUM(IFF(SPECIALIST_NEEDLE_PRICK_EXPERIENCE = 'HurtsEvenMore', 1, 0)) AS hurts_more,
        SUM(IFF(SPECIALIST_NEEDLE_PRICK_EXPERIENCE = 'HurtsTheMost',  1, 0)) AS hurts_most,
        COUNT(*) AS total_rows
    FROM win
),
last_3_prick AS (
    SELECT ARRAY_AGG(
        OBJECT_CONSTRUCT(
            'ts',    TO_VARCHAR(SCHEDULED_AT, 'YYYY-MM-DD HH24:MI:SS'),
            'prick', SPECIALIST_NEEDLE_PRICK_EXPERIENCE
        )
    ) AS recent_prick
    FROM (
        SELECT SCHEDULED_AT, SPECIALIST_NEEDLE_PRICK_EXPERIENCE
        FROM win
        ORDER BY SCHEDULED_AT DESC
        LIMIT 3
    )
),
late_stats AS (
    SELECT
        SUM(IFF(ARRIVED_TIME > SLOT_TIME, 1, 0))             AS late_n,
        APPROX_PERCENTILE(
            IFF(ARRIVED_TIME > SLOT_TIME,
                DATEDIFF(minute, SLOT_TIME, ARRIVED_TIME),
                NULL), 0.50)                                  AS late_p50,
        APPROX_PERCENTILE(
            IFF(ARRIVED_TIME > SLOT_TIME,
                DATEDIFF(minute, SLOT_TIME, ARRIVED_TIME),
                NULL), 0.75)                                  AS late_p75,
        APPROX_PERCENTILE(
            IFF(ARRIVED_TIME > SLOT_TIME,
                DATEDIFF(minute, SLOT_TIME, ARRIVED_TIME),
                NULL), 0.95)                                  AS late_p95,
        SUM(IFF(RESCHEDULE_REASON IS NOT NULL
                AND RESCHEDULE_REASON != '', 1, 0))           AS resched_n,
        COUNT(*) AS total_rows
    FROM win
),
trend AS (
    SELECT
        APPROX_PERCENTILE(
            IFF(SCHEDULED_AT > DATEADD(day, -30, CURRENT_TIMESTAMP),
                SPECIALIST_NPS, NULL), 0.50) -
        APPROX_PERCENTILE(
            IFF(SCHEDULED_AT BETWEEN DATEADD(day, -{days}, CURRENT_TIMESTAMP)
                             AND     DATEADD(day, -30,    CURRENT_TIMESTAMP),
                SPECIALIST_NPS, NULL), 0.50)                      AS nps_30d_delta,
        APPROX_PERCENTILE(
            IFF(SCHEDULED_AT > DATEADD(day, -30, CURRENT_TIMESTAMP)
                AND SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ('HurtsEvenMore','HurtsTheMost'),
                1.0, IFF(SCHEDULED_AT > DATEADD(day, -30, CURRENT_TIMESTAMP), 0.0, NULL)),
            0.50) -
        APPROX_PERCENTILE(
            IFF(SCHEDULED_AT BETWEEN DATEADD(day, -{days}, CURRENT_TIMESTAMP)
                             AND     DATEADD(day, -30,    CURRENT_TIMESTAMP)
                AND SPECIALIST_NEEDLE_PRICK_EXPERIENCE IN ('HurtsEvenMore','HurtsTheMost'),
                1.0, IFF(SCHEDULED_AT BETWEEN DATEADD(day, -{days}, CURRENT_TIMESTAMP)
                         AND DATEADD(day, -30, CURRENT_TIMESTAMP), 0.0, NULL)),
            0.50)                                             AS pain_pct_30d_delta
    FROM win
    WHERE SPECIALIST_NPS IS NOT NULL
)
SELECT
    nd.n,
    nd.p25,
    nd.p50,
    nd.p75,
    nd.count_5,
    nd.count_low,
    nac.p50_gte65,
    nac.n_gte65,
    nac.p50_lt65,
    l3.recent,
    pc.one_prick,
    pc.two_prick,
    pc.multi_prick,
    pc.single_prick,
    pc.high_pain,
    pc.no_pain,
    pc.hurts_little,
    pc.hurts_more,
    pc.hurts_most,
    pc.total_rows,
    l3p.recent_prick,
    ls.late_n,
    ls.late_p50,
    ls.late_p75,
    ls.late_p95,
    ls.resched_n,
    tr.nps_30d_delta,
    tr.pain_pct_30d_delta
FROM nps_dist nd, nps_age_cut nac, last_3_agg l3, prick_counts pc,
     last_3_prick l3p, late_stats ls, trend tr
"""

        result = self.query(sql, timeout_s=60, nocache=True)

        if not result.rows:
            # Zero rows returned — FieldSpecialist has no scorecard data in window at all
            _log.warning(
                "specialist_context_no_data",
                extra={"specialist_id": specialist_id, "days": days},
            )
            return _build_null_context(specialist_id, days)

        row = result.rows[0]
        (
            n,  # 0
            p25,  # 1
            p50,  # 2
            p75,  # 3
            count_5,  # 4
            count_low,  # 5
            p50_gte65,  # 6
            n_gte65,  # 7
            p50_lt65,  # 8
            recent_json,  # 9
            one_prick,  # 10
            two_prick,  # 11
            multi_prick,  # 12
            single_prick,  # 13
            high_pain,  # 14
            no_pain,  # 15
            hurts_little,  # 16
            hurts_more,  # 17
            hurts_most,  # 18
            total_rows,  # 19
            recent_prick_json,  # 20
            late_n,  # 21
            late_p50,  # 22
            late_p75,  # 23
            late_p95,  # 24
            resched_n,  # 25
            nps_30d_delta,  # 26
            pain_pct_30d_delta,  # 27
        ) = row

        n = int(n) if n is not None else 0
        total_rows = int(total_rows) if total_rows is not None else 0
        n_gte65_val = int(n_gte65) if n_gte65 is not None else 0

        # Small sample: n < 5 → null percentiles, log warning
        small_sample = n < 5
        if small_sample and n > 0:
            _log.warning(
                "specialist_context_small_sample",
                extra={"specialist_id": specialist_id, "n": n, "days": days},
            )

        def _safe_float(v) -> "float | None":
            return float(v) if v is not None else None

        def _safe_int(v) -> "int | None":
            return int(v) if v is not None else None

        def _safe_pct(num, denom: int) -> "float | None":
            if denom == 0 or num is None:
                return None
            return float(int(num)) / denom

        # last_3 — Snowflake returns as string (JSON array) or Python object
        def _parse_sf_json(v):
            if v is None:
                return None
            if isinstance(v, str):
                try:
                    return _json.loads(v)
                except Exception:
                    return None
            return v  # already parsed by the driver

        last_3 = _parse_sf_json(recent_json)
        last_3_low_count = 0
        if last_3:
            for entry in last_3:
                nps_val = entry.get("nps")
                if nps_val is not None and int(nps_val) <= 3:
                    last_3_low_count += 1

        last_3_prick = _parse_sf_json(recent_prick_json)

        # Segment cut: null p50_age_gte_65 when n_gte65 < 5 (thin slice)
        p50_gte65_safe = _safe_float(p50_gte65) if n_gte65_val >= 5 else None
        p50_lt65_safe = _safe_float(p50_lt65) if (n - n_gte65_val) >= 5 else None

        ctx: dict = {
            # NPS
            "nps_n": n,
            "nps_p25": None if small_sample else _safe_float(p25),
            "nps_p50": None if small_sample else _safe_float(p50),
            "nps_p75": None if small_sample else _safe_float(p75),
            "nps_count_5": _safe_int(count_5),
            "nps_pct_5": _safe_pct(count_5, n),
            "nps_count_low": _safe_int(count_low),
            "nps_pct_low": _safe_pct(count_low, n),
            "nps_last_3": last_3,
            "nps_last_3_low_count": last_3_low_count,
            "nps_p50_age_gte_65": p50_gte65_safe,
            "nps_n_age_gte_65": n_gte65_val,
            "nps_p50_age_lt_65": p50_lt65_safe,
            # Pain
            "prick_count_distribution": {
                "One": _safe_int(one_prick),
                "Two": _safe_int(two_prick),
                "MoreThanTwo": _safe_int(multi_prick),
            },
            "prick_pct_more_than_two": _safe_pct(multi_prick, total_rows),
            "prick_pct_single": _safe_pct(single_prick, total_rows),
            "prick_experience_distribution": {
                "NoPain": _safe_int(no_pain),
                "HurtsALittle": _safe_int(hurts_little),
                "HurtsEvenMore": _safe_int(hurts_more),
                "HurtsTheMost": _safe_int(hurts_most),
            },
            "prick_pct_high_pain": _safe_pct(high_pain, total_rows),
            "prick_last_3": last_3_prick,
            # Latency
            "arrival_late_count": _safe_int(late_n),
            "arrival_late_p50_min": None if small_sample else _safe_float(late_p50),
            "arrival_late_p75_min": None if small_sample else _safe_float(late_p75),
            "arrival_late_p95_min": None if small_sample else _safe_float(late_p95),
            "reschedule_count": _safe_int(resched_n),
            "tasks_in_window": total_rows,
            # Trend
            "nps_p50_trend_30d_vs_prior": _safe_float(nps_30d_delta),
            "pain_pct_trend_30d_vs_prior": _safe_float(pain_pct_30d_delta),
            # Provenance
            "source_db": "GOLD",
            "window_days": days,
        }
        ctx["payload"] = {k: v for k, v in ctx.items() if k != "payload"}
        return ctx

    def build_where_clause(
        self,
        watermark_col: str,
        watermark_value: datetime | None,
        extra_filters: list[str] | None = None,
    ) -> str:
        """Build a SQL WHERE clause for watermark-driven incremental sync.

        Per LLD §11 watermark-sync pattern. Combines an optional timestamp column
        filter with zero or more extra filter expressions, joined by AND.

        Args:
            watermark_col: Column name to filter on (e.g. "UPDATED_AT").
            watermark_value: Lower-bound datetime (inclusive). If None, the column
                filter is omitted entirely — useful for full-table loads.
            extra_filters: Additional SQL filter expressions to AND together
                (e.g. ["IS_ACTIVE = TRUE", "IS_DELETED = FALSE"]).

        Returns:
            SQL WHERE clause string (including the "WHERE" keyword) if any filters
            are present, or an empty string if no filters apply.

        Example:
            >>> client.build_where_clause(
            ...     "UPDATED_AT",
            ...     datetime(2026, 5, 1, 0, 0, 0),
            ...     ["IS_ACTIVE = TRUE"],
            ... )
            "WHERE UPDATED_AT >= '2026-05-01 00:00:00' AND IS_ACTIVE = TRUE"

            >>> client.build_where_clause("UPDATED_AT", None)
            ""
        """
        clauses: list[str] = []

        if watermark_value is not None:
            ts = watermark_value.strftime("%Y-%m-%d %H:%M:%S")
            clauses.append(f"{watermark_col} >= '{ts}'")

        if extra_filters:
            clauses.extend(extra_filters)

        if not clauses:
            return ""
        return "WHERE " + " AND ".join(clauses)

    def oms_timeline(self, request_id: str) -> list[OmsEvent]:
        """Fetch the 12-step OMS event timeline for a request_id.

        Sources STAGING.PROD_ORDER_DB.LOGS and STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED
        (same tables used by oms.py extractor). Returns events in chronological order,
        normalised to the 12-step canonical taxonomy expected by the case-page §7
        stepper (see ``OMS_STEPS_CANONICAL``).

        Mapping is truth-verified against production distinct values (probe run
        2026-05-12, tools/probe_oms_step_names.py). Raw OMS ``CHANGE_TYPE`` is
        only CRUD (``update``/``create``/``delete``); real signal lives in
        ``LOG_TEXT`` (free-form) and ``KEY_NAME`` (field labels) for OMS, and
        ``EVENT_TYPE`` for the scheduler. Steps that don't fit any canonical
        slot but are still semantically meaningful pass through unchanged with
        a warning log so future-Mohan-triage can surface them. Pure CRUD-only
        rows are dropped silently.

        Per LLD §11.1 (added 2026-05-12). Cached at request_id grain via the
        standard 5-min cache.

        Args:
            request_id: ORDER_REQUEST_ID / REQUEST_ID identifying the at-home order.

        Returns:
            List of OmsEvent in chronological order. Empty list if request_id not found.
        """
        # PROD_ORDER_DB.LOGS.REQUEST_ID is INTEGER (e.g. 1006919); strip the alpha
        # prefix from the canonical 'BLR1006919' form. SCHEDULER_EVENTS_FLATTENED
        # uses the full alpha string. Mirror oms.py extractor's _req_num().
        safe_rid_alpha = re.sub(r"[^A-Za-z0-9_\-]", "", str(request_id).strip())
        if not safe_rid_alpha:
            return []
        oms_numeric_id: int | None = None
        try:
            oms_numeric_id = int(re.sub(r"^[A-Za-z]+", "", safe_rid_alpha))
        except ValueError:
            oms_numeric_id = None  # Can't query OMS for non-numeric tail.

        # OMS LOGS: pull LOG_TEXT first (free-form business event), fall back to
        # KEY_NAME (field name like "specialist Arrived Time"). CHANGE_TYPE is CRUD —
        # useless on its own. Filter out rows where neither LOG_TEXT nor KEY_NAME
        # is populated (they only emit "update"/"create" and never map).
        sql_oms = (
            f"""
            SELECT
                CREATED_ON                                    AS at,
                COALESCE(LOG_TEXT, KEY_NAME, CHANGE_TYPE, '') AS step_raw,
                NULL                                          AS sla_due,
                NULL                                          AS delayed_flag
            FROM STAGING.PROD_ORDER_DB.LOGS
            WHERE REQUEST_ID = {oms_numeric_id}
              AND (LOG_TEXT IS NOT NULL OR KEY_NAME IS NOT NULL)
            ORDER BY CREATED_ON
            """
            if oms_numeric_id is not None
            else None
        )
        sql_sched = f"""
            SELECT
                EVENT_TIMESTAMP                     AS at,
                EVENT_TYPE                          AS step_raw,
                REQUESTED_SLOT_TIME                 AS sla_due,
                IFF(EVENT_TIMESTAMP > REQUESTED_SLOT_TIME, TRUE, FALSE) AS delayed_flag
            FROM STAGING.ETS_LAB.SCHEDULER_EVENTS_FLATTENED
            WHERE REQUEST_ID = '{safe_rid_alpha}'
            ORDER BY EVENT_TIMESTAMP
        """

        raw_events: list[OmsEvent] = []

        def _parse(result: "QueryResult") -> list[OmsEvent]:
            out: list[OmsEvent] = []
            for row in result.rows:
                try:
                    out.append(
                        OmsEvent(
                            step=str(row[1]).strip() if row[1] else "UNKNOWN",
                            at=_parse_sf_datetime(row[0]),
                            sla_due=_parse_sf_datetime(row[2]) if row[2] is not None else None,
                            delayed=_parse_sf_bool(row[3]) if row[3] is not None else False,
                        )
                    )
                except (ValueError, TypeError):
                    continue
            return out

        if sql_oms is not None:
            try:
                raw_events.extend(_parse(self.query(sql_oms)))
            except (SnowflakeClientError, ValueError):
                pass

        try:
            raw_events.extend(_parse(self.query(sql_sched)))
        except (SnowflakeClientError, ValueError):
            pass

        # Map raw step names → canonical 12-step taxonomy. Drop CRUD-only noise
        # silently; preserve canonical-mapped events (collapsing duplicates,
        # keeping the earliest) and unknown semantic events (with a warning).
        import logging as _logging  # local: matches existing pattern in this file

        _log = _logging.getLogger(__name__)
        canonical_events: list[OmsEvent] = []
        seen_canonical: set[str] = set()
        for ev in raw_events:
            mapped = _map_oms_step_to_canonical(ev.step)
            if mapped is None:
                continue
            is_canonical = mapped in OMS_STEPS_CANONICAL
            if is_canonical:
                if mapped in seen_canonical:
                    continue
                seen_canonical.add(mapped)
            else:
                _log.warning(
                    "oms_timeline unmapped_step request_id=%s step=%r",
                    safe_rid_alpha,
                    ev.step[:120],
                )
            canonical_events.append(
                OmsEvent(
                    step=mapped,
                    at=ev.at,
                    sla_due=ev.sla_due,
                    delayed=ev.delayed,
                )
            )

        # Sort merged events chronologically; events without timestamp sort last.
        canonical_events.sort(key=lambda e: e.at or datetime.max.replace(tzinfo=timezone.utc))
        return canonical_events


def _build_null_context(specialist_id: int, days: int) -> dict:
    """Return an all-None context dict for an FieldSpecialist with zero scorecard rows.

    Used when n == 0 (no data in window). All metric fields are None; provenance
    fields are populated so the row is still upsertable and can be distinguished
    from a missing row.
    """
    ctx: dict = {
        "nps_n": 0,
        "nps_p25": None,
        "nps_p50": None,
        "nps_p75": None,
        "nps_count_5": None,
        "nps_pct_5": None,
        "nps_count_low": None,
        "nps_pct_low": None,
        "nps_last_3": None,
        "nps_last_3_low_count": 0,
        "nps_p50_age_gte_65": None,
        "nps_n_age_gte_65": 0,
        "nps_p50_age_lt_65": None,
        "prick_count_distribution": None,
        "prick_pct_more_than_two": None,
        "prick_pct_single": None,
        "prick_experience_distribution": None,
        "prick_pct_high_pain": None,
        "prick_last_3": None,
        "arrival_late_count": None,
        "arrival_late_p50_min": None,
        "arrival_late_p75_min": None,
        "arrival_late_p95_min": None,
        "reschedule_count": None,
        "tasks_in_window": 0,
        "nps_p50_trend_30d_vs_prior": None,
        "pain_pct_trend_30d_vs_prior": None,
        "source_db": "GOLD",
        "window_days": days,
    }
    ctx["payload"] = {k: v for k, v in ctx.items() if k != "payload"}
    return ctx
