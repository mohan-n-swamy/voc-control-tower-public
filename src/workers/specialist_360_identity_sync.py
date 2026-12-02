"""specialist_360_identity_sync — M4 hourly identity sync.

Pulls from Snowflake STAGING.PROD_DISPATCH_API.specialist (identity columns
only) and UPSERTs into specialist_360.identity. Captures change rows to
specialist_360.identity_history (SCD2, append-only) when tracked fields change.

Independent from specialist_master_sync — different schema, different writer role.
M4 (identity) sync runs hourly at *:45 UTC; specialist.master sync continues
unchanged as legacy mirror until M9.

Tracked-for-history fields: name_canonical · emp_id · status · leaver_date ·
mobile_number · doj.

Invocation:
    python -m src.workers.specialist_360_identity_sync [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime
from typing import Any

TRACKED_HISTORY_FIELDS = ("name_canonical", "emp_id", "status", "leaver_date", "mobile_number", "doj")


def get_pg_conn():
    """Open psycopg conn as voc_specialist_360 via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_specialist_360")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    return SnowflakeClient(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        pat=os.environ["SNOWFLAKE_PAT"],
        warehouse=os.environ["SNOWFLAKE_WAREHOUSE"],
        role=os.environ["SNOWFLAKE_ROLE"],
    )


def _parse_date(v) -> date | None:
    from src.lib.snowflake_client import _parse_sf_datetime

    if v in (None, "", "<nil>"):
        return None
    parsed = _parse_sf_datetime(v)
    return parsed.date() if isinstance(parsed, datetime) else None


# ----------------------------------------------------------------------------
# Snowflake fetch — identity columns only
# ----------------------------------------------------------------------------

SPECIALISTS_SQL = """
SELECT
    ID                                              AS SPECIALIST_ID,
    EMP_ID                                          AS EMP_ID,
    NAME                                            AS NAME_CANONICAL,
    MOBILE_NUMBER                                   AS MOBILE_NUMBER,
    PROFILE_URL                                     AS PHOTO_URL,
    NULL                                            AS DOB,           -- DOB redacted at STAGING; future HR feed will fill
    CREATED_AT                                      AS DOJ,           -- best Snowflake proxy for joining date
    LAST_WORKING_DAY                                AS LEAVER_DATE,
    IS_PTE                                          AS IS_PART_TIME,
    PERSONA                                         AS PERSONA_RAW,
    CASE
        WHEN IS_ACTIVE = TRUE AND IS_DELETED = FALSE THEN 'active'
        ELSE 'inactive'
    END                                             AS STATUS,
    IS_DELETED                                      AS IS_DELETED,
    UPDATED_AT                                      AS SNOWFLAKE_SYNCED_AT
FROM STAGING.PROD_DISPATCH_API.specialist
"""


def fetch_specialists() -> list[dict[str, Any]]:
    qr = _make_snowflake_client().query(SPECIALISTS_SQL)
    cols = [c.lower() for c in qr.columns]
    out: list[dict[str, Any]] = []
    for row in qr.rows:
        d = dict(zip(cols, row, strict=False))
        from src.lib.snowflake_client import _parse_sf_datetime

        d["dob"] = _parse_date(d.get("dob"))
        d["doj"] = _parse_date(d.get("doj"))
        d["leaver_date"] = _parse_date(d.get("leaver_date"))
        sf = d.get("snowflake_synced_at")
        d["snowflake_synced_at"] = _parse_sf_datetime(sf) if sf not in (None, "", "<nil>") else None
        # Normalize id types
        try:
            d["specialist_id"] = int(d["specialist_id"]) if d.get("specialist_id") is not None else None
        except (TypeError, ValueError):
            d["specialist_id"] = None
        if d.get("emp_id") is not None:
            d["emp_id"] = str(d["emp_id"]).strip() or None
        # Snowflake_synced_at is a TIMESTAMP; pass-through as ISO string is fine for INSERT
        if d.get("is_deleted") in ("true", True):
            d["is_deleted"] = True
        elif d.get("is_deleted") in ("false", False, None):
            d["is_deleted"] = False
        # Normalize is_part_time tri-state (Snowflake REST returns 'true'/'false' strings)
        pte = d.get("is_part_time")
        if pte in ("true", True):
            d["is_part_time"] = True
        elif pte in ("false", False):
            d["is_part_time"] = False
        else:
            d["is_part_time"] = None
        out.append(d)
    return out


# ----------------------------------------------------------------------------
# Upsert + SCD2 history
# ----------------------------------------------------------------------------


def _norm(v) -> str | None:
    """Stable string form for SCD2 comparisons."""
    if v is None:
        return None
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return str(v)


def upsert_with_history(conn, rows: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Returns (upserted, history_appended, soft_deleted_missing)."""
    upserted = 0
    history_count = 0
    soft_deleted = 0

    # Load current identity rows for SCD comparison
    with conn.cursor() as cur:
        cur.execute(f"SELECT specialist_id, {', '.join(TRACKED_HISTORY_FIELDS)} FROM specialist_360.identity")
        existing: dict[int, dict[str, Any]] = {}
        for r in cur.fetchall():
            existing[r[0]] = dict(zip(TRACKED_HISTORY_FIELDS, r[1:], strict=False))

    incoming_ids: set[int] = set()
    with conn.cursor() as cur:
        for r in rows:
            eid = r.get("specialist_id")
            if eid is None or not r.get("name_canonical"):
                continue
            incoming_ids.add(eid)

            # History rows for changed fields
            prev = existing.get(eid)
            if prev is not None:
                for f in TRACKED_HISTORY_FIELDS:
                    old = _norm(prev.get(f))
                    new = _norm(r.get(f))
                    if old != new:
                        cur.execute(
                            "INSERT INTO specialist_360.identity_history "
                            "(specialist_id, field_changed, old_value, new_value) "
                            "VALUES (%s, %s, %s, %s)",
                            (eid, f, old, new),
                        )
                        history_count += 1

            # UPSERT identity
            cur.execute(
                """
                INSERT INTO specialist_360.identity (
                    specialist_id, emp_id, name_canonical, name_variants,
                    mobile_number, mobile_raw, photo_url, dob, doj, leaver_date,
                    is_part_time, persona_raw, status, is_deleted, snowflake_synced_at,
                    created_at, updated_at
                ) VALUES (
                    %s, %s, %s, '{}',
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, NOW(), NOW()
                )
                ON CONFLICT (specialist_id) DO UPDATE SET
                    emp_id              = EXCLUDED.emp_id,
                    name_canonical      = EXCLUDED.name_canonical,
                    mobile_number       = EXCLUDED.mobile_number,
                    mobile_raw          = EXCLUDED.mobile_raw,
                    photo_url           = EXCLUDED.photo_url,
                    dob                 = EXCLUDED.dob,
                    doj                 = EXCLUDED.doj,
                    leaver_date         = EXCLUDED.leaver_date,
                    is_part_time        = EXCLUDED.is_part_time,
                    persona_raw         = EXCLUDED.persona_raw,
                    status              = EXCLUDED.status,
                    is_deleted          = EXCLUDED.is_deleted,
                    snowflake_synced_at = EXCLUDED.snowflake_synced_at,
                    updated_at          = NOW()
                """,
                (
                    eid,
                    r.get("emp_id"),
                    r["name_canonical"],
                    r.get("mobile_number"),
                    r.get("mobile_number"),
                    r.get("photo_url"),
                    r.get("dob"),
                    r.get("doj"),
                    r.get("leaver_date"),
                    r.get("is_part_time"),
                    r.get("persona_raw"),
                    r["status"],
                    r.get("is_deleted", False),
                    r.get("snowflake_synced_at"),
                ),
            )
            upserted += 1

        # Soft-delete rows in identity but not in incoming source
        missing_ids = [eid for eid in existing.keys() if eid not in incoming_ids]
        for eid in missing_ids:
            prev = existing[eid]
            if prev.get("status") != "inactive":
                cur.execute(
                    "INSERT INTO specialist_360.identity_history "
                    "(specialist_id, field_changed, old_value, new_value, source) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (eid, "status", _norm(prev.get("status")), "inactive", "snowflake_sync_missing"),
                )
                history_count += 1
            cur.execute(
                "UPDATE specialist_360.identity SET status='inactive', is_deleted=TRUE, updated_at=NOW() "
                "WHERE specialist_id = %s",
                (eid,),
            )
            soft_deleted += 1

    return upserted, history_count, soft_deleted


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        rows = fetch_specialists()
    except Exception as e:
        print(f"ERROR snowflake: {e}", file=sys.stderr)
        return 1

    print(f"[specialist_360_identity_sync] snowflake fetched: rows={len(rows)}")

    if args.dry_run:
        active = sum(1 for r in rows if r.get("status") == "active")
        print(f"[specialist_360_identity_sync] DRY-RUN — active={active} inactive={len(rows)-active}")
        return 0

    try:
        with get_pg_conn() as conn:
            up, hist, soft = upsert_with_history(conn, rows)
            conn.commit()
    except Exception as e:
        print(f"ERROR pg: {e}", file=sys.stderr)
        return 2

    print(f"[specialist_360_identity_sync] DONE upserted={up} history_rows={hist} soft_deleted={soft}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
