"""nps_response_sync — M8 hourly NPS response sync.

Pulls GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES → nps.response (UPSERT).
Full 28-column passthrough.

Window predicate (fixed 2026-07-21): completed surveys window on COMPLETED_AT;
autosaved surveys (COMPLETED_AT NULL) window on LAST_AUTOSAVE_AT and are pulled
ONLY when they carry signal (SPECIALIST_NEEDLE_PRICK_EXPERIENCE / SPECIALIST_PRICK_COUNT /
SPECIALIST_NPS answered). Autosaves hold real pain data (28/117 painful events in
30d, verified live 2026-07-21); a blanket NULL-COMPLETED_AT pull would ingest
~499,680 empty husk rows/180d vs ~4k signal rows. Canonical per-metric gating
lives in src/lib/wbr_queries.py — this worker must not drop signal rows upstream.

Cadence: hourly *:15 UTC.
Cold start: --days 180 once.

Invocation:
    python -m src.workers.nps_response_sync [--dry-run] [--days N]
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

# Canonical worst-3 painful tiers — single source of truth in src/shared/vpp_tiers.
# (Was a 5-tier set incl. mild HurtsALittle/HurtsALittleMore → 90% false positives;
#  fixed 2026-05-29.)
from src.shared.vpp_tiers import VPP_PAINFUL_TIERS as PAINFUL_TIERS


def get_pg_conn():
    """Open psycopg conn as voc_nps via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_nps")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ["SNOWFLAKE_WAREHOUSE"],
        role=os.environ["SNOWFLAKE_ROLE"],
    )


# 28-column verbatim pull from SPECIALIST_FEEDBACK_RESPONSES.
# Note: source SPECIALIST_NPS is on a 0-10 scale at the form level but already
# normalized to 0-5 at the GOLD layer per specialist_360 docs (verified via NPS
# distribution earlier). CHECK constraint enforces 0-5 at PG side.
RESPONSE_SQL = """
SELECT
    FEEDBACK_UUID,
    ID                                AS RESPONSE_ID,
    SURVEY_ID,
    FEEDBACK_TOKEN,
    STATUS                            AS SOURCE_STATUS,
    REQUEST_ID,
    SPECIALIST_ID,
    EMP_ID,
    SPECIALIST_NAME,
    SPECIALIST_PHOTO,
    HUB_NAME,
    CITY_CODE,
    SCHEDULED_AT,
    SPECIALIST_NPS                        AS NPS,
    SPECIALIST_NAVIGATION                 AS NAVIGATION,
    SPECIALIST_EXPERIENCE                 AS EXPERIENCE,
    SPECIALIST_PRICK                      AS PRICK,
    SPECIALIST_APPEARANCE                 AS APPEARANCE,
    SPECIALIST_PRICK_COUNT                AS PRICK_COUNT,
    SPECIALIST_SINGLE_NEEDLE_PRICK        AS SINGLE_NEEDLE_PRICK,
    SPECIALIST_NEEDLE_PRICK_EXPERIENCE    AS NEEDLE_PRICK_EXPERIENCE,
    SPECIALIST_FEEDBACK_COMMENTS          AS FEEDBACK_COMMENTS,
    CREATED_BY,
    CREATED_AT                        AS SOURCE_CREATED_AT,
    OPENED_AT,
    LAST_AUTOSAVE_AT,
    COMPLETED_AT,
    DELETED_AT                        AS SOURCE_DELETED_AT
FROM GOLD.LOGISTICS.SPECIALIST_FEEDBACK_RESPONSES
-- Signal-bearing autosaves only: autosaved surveys (STATUS='autosaved',
-- COMPLETED_AT NULL) carry real prick answers — 28 of 117 painful events in the
-- last 30d (verified live 2026-07-21). But a blanket COMPLETED_AT-NULL pull would
-- drag in 499,680 empty husk rows/180d vs ~4k signal rows, so the autosave branch
-- requires at least one of the three signal questions to be answered.
WHERE (
    COMPLETED_AT >= DATEADD(day, -{days}, CURRENT_TIMESTAMP())
    OR (COMPLETED_AT IS NULL
        AND LAST_AUTOSAVE_AT >= DATEADD(day, -{days}, CURRENT_TIMESTAMP())
        AND (SPECIALIST_NEEDLE_PRICK_EXPERIENCE IS NOT NULL
             OR SPECIALIST_PRICK_COUNT IS NOT NULL
             OR SPECIALIST_NPS IS NOT NULL))
)
"""


def _normalize(row: dict[str, Any]) -> dict[str, Any]:
    from src.lib.snowflake_client import _parse_sf_datetime

    out = dict(row)
    # Timestamps
    for k in (
        "scheduled_at",
        "source_created_at",
        "opened_at",
        "last_autosave_at",
        "completed_at",
        "source_deleted_at",
    ):
        v = out.get(k)
        if v not in (None, "", "<nil>"):
            out[k] = _parse_sf_datetime(v)
        else:
            out[k] = None
    # Numerics
    for k in ("response_id", "survey_id", "specialist_id", "nps"):
        v = out.get(k)
        if v not in (None, ""):
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                out[k] = None
    # is_painful — derive from Wong-Baker tier
    tier = out.get("needle_prick_experience")
    out["is_painful"] = (tier in PAINFUL_TIERS) if tier else None
    return out


def fetch_responses(days: int) -> list[dict[str, Any]]:
    sql = RESPONSE_SQL.format(days=int(days))
    qr = _make_snowflake_client().query(sql)
    cols = [c.lower() for c in qr.columns]
    return [_normalize(dict(zip(cols, row, strict=False))) for row in qr.rows]


UPSERT_SQL = """
INSERT INTO nps.response (
    feedback_uuid, response_id, survey_id, feedback_token, source_status,
    request_id, specialist_id, emp_id, specialist_name, specialist_photo, hub_name,
    city_code, scheduled_at,
    nps, navigation, experience, prick, appearance, prick_count,
    single_needle_prick, needle_prick_experience, feedback_comments,
    is_painful,
    created_by, source_created_at, opened_at, last_autosave_at,
    completed_at, source_deleted_at,
    synced_at, inserted_at
) VALUES (
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s,
    %s,
    %s, %s, %s, %s,
    %s, %s,
    NOW(), NOW()
)
ON CONFLICT (feedback_uuid) DO UPDATE SET
    response_id            = EXCLUDED.response_id,
    source_status          = EXCLUDED.source_status,
    request_id             = EXCLUDED.request_id,
    specialist_id              = EXCLUDED.specialist_id,
    emp_id                 = EXCLUDED.emp_id,
    specialist_name            = EXCLUDED.specialist_name,
    specialist_photo           = EXCLUDED.specialist_photo,
    hub_name               = EXCLUDED.hub_name,
    city_code              = EXCLUDED.city_code,
    scheduled_at           = EXCLUDED.scheduled_at,
    nps                    = EXCLUDED.nps,
    navigation             = EXCLUDED.navigation,
    experience             = EXCLUDED.experience,
    prick                  = EXCLUDED.prick,
    appearance             = EXCLUDED.appearance,
    prick_count            = EXCLUDED.prick_count,
    single_needle_prick    = EXCLUDED.single_needle_prick,
    needle_prick_experience = EXCLUDED.needle_prick_experience,
    feedback_comments      = EXCLUDED.feedback_comments,
    is_painful             = EXCLUDED.is_painful,
    opened_at              = EXCLUDED.opened_at,
    last_autosave_at       = EXCLUDED.last_autosave_at,
    completed_at           = EXCLUDED.completed_at,
    source_deleted_at      = EXCLUDED.source_deleted_at,
    synced_at              = NOW()
"""


def upsert(conn, rows: list[dict[str, Any]], batch_size: int = 5000) -> int:
    inserted = 0
    chunk: list[tuple] = []
    with conn.cursor() as cur:
        for r in rows:
            uuid = r.get("feedback_uuid")
            if not uuid:
                continue
            # Clamp NPS to valid range or NULL
            nps = r.get("nps")
            if nps is not None and (nps < 0 or nps > 5):
                nps = None
            chunk.append(
                (
                    uuid,
                    r.get("response_id"),
                    r.get("survey_id"),
                    r.get("feedback_token"),
                    r.get("source_status"),
                    r.get("request_id"),
                    r.get("specialist_id"),
                    r.get("emp_id"),
                    r.get("specialist_name"),
                    r.get("specialist_photo"),
                    r.get("hub_name"),
                    r.get("city_code"),
                    r.get("scheduled_at"),
                    nps,
                    r.get("navigation"),
                    r.get("experience"),
                    r.get("prick"),
                    r.get("appearance"),
                    r.get("prick_count"),
                    r.get("single_needle_prick"),
                    r.get("needle_prick_experience"),
                    r.get("feedback_comments"),
                    r.get("is_painful"),
                    r.get("created_by"),
                    r.get("source_created_at"),
                    r.get("opened_at"),
                    r.get("last_autosave_at"),
                    r.get("completed_at"),
                    r.get("source_deleted_at"),
                )
            )
            if len(chunk) >= batch_size:
                cur.executemany(UPSERT_SQL, chunk)
                inserted += len(chunk)
                chunk = []
        if chunk:
            cur.executemany(UPSERT_SQL, chunk)
            inserted += len(chunk)
    return inserted


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=7, help="lookback (default 7 incremental; 180 cold start)")
    args = ap.parse_args()

    print(f"[nps_response_sync] fetching SPECIALIST_FEEDBACK_RESPONSES days={args.days}...")
    try:
        rows = fetch_responses(args.days)
    except Exception as e:
        print(f"ERROR snowflake: {e}", file=sys.stderr)
        return 1
    print(f"[nps_response_sync] fetched: rows={len(rows)}")

    if args.dry_run:
        return 0

    try:
        with get_pg_conn() as conn:
            n = upsert(conn, rows)
            conn.commit()
    except Exception as e:
        print(f"ERROR pg: {e}", file=sys.stderr)
        return 2

    print(f"[nps_response_sync] DONE upserted={n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
