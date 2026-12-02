"""hub_org_sync — M2 daily Snowflake → hub_org.city + hub_org.hub UPSERT.

Source-of-truth: Snowflake STAGING.PROD_DISPATCH_API.{CITIES,HUBS}.
Live specialist membership is a view (hub_org.hub_specialists) — not synced here.

Behavior:
  - CITIES: load all live rows (IS_DELETED=false AND LIVE=true). UPSERT.
  - HUBS:   load all non-deleted rows. Derive channel from OCC_ID NULL/non-NULL.
           UPSERT. is_active = IS_ACTIVE='true' AND IS_DELETED='false'.
  - synced_at stamped on every touched row.
  - Idempotent — safe to re-run any number of times.

Cadence: daily 03:00 IST (paired with voc-ct-hub-org-sync.timer).

Invocation:
    python -m src.workers.hub_org_sync [--dry-run]

Exit codes:
    0 = ok | 1 = snowflake error | 2 = db error | 3 = config error
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any


def get_pg_conn():
    """Open psycopg conn as voc_hub_org via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_hub_org")


def _make_snowflake_client():
    from src.lib.snowflake_client import SnowflakeClient

    account = os.environ.get("SNOWFLAKE_ACCOUNT", "")
    pat = os.environ.get("SNOWFLAKE_PAT", "")
    warehouse = os.environ.get("SNOWFLAKE_WAREHOUSE", "")
    role = os.environ.get("SNOWFLAKE_ROLE", "")
    missing = [
        k
        for k, v in [
            ("SNOWFLAKE_ACCOUNT", account),
            ("SNOWFLAKE_PAT", pat),
            ("SNOWFLAKE_WAREHOUSE", warehouse),
            ("SNOWFLAKE_ROLE", role),
        ]
        if not v
    ]
    if missing:
        raise RuntimeError(f"missing snowflake env vars: {missing}")
    return SnowflakeClient(account=account, pat=pat, warehouse=warehouse, role=role)


def _qr_to_dicts(qr) -> list[dict[str, Any]]:
    """Convert SnowflakeClient.QueryResult → list of dicts (lowercased keys)."""
    cols = [c.lower() for c in qr.columns]
    return [dict(zip(cols, row, strict=False)) for row in qr.rows]


def fetch_cities_from_snowflake() -> list[dict[str, Any]]:
    """Pull ALL non-deleted cities (live + non-live). is_active maps to LIVE flag.
    Necessary because some hubs reference cities (e.g. NDM=Delhi) where LIVE='false'."""
    sql = """
        SELECT
            ID                AS CITY_ID,
            SHORTENED_NAME    AS CITY_CODE,
            NAME              AS CITY_NAME,
            PARENT_CITY       AS PARENT_CITY,
            (LIVE = 'true')   AS IS_ACTIVE
        FROM STAGING.PROD_DISPATCH_API.CITIES
        WHERE IS_DELETED = 'false'
        ORDER BY ID
    """
    return _qr_to_dicts(_make_snowflake_client().query(sql))


def fetch_hubs_from_snowflake() -> list[dict[str, Any]]:
    sql = """
        SELECT
            h.ID                                                            AS HUB_ID,
            h.NAME                                                          AS HUB_NAME,
            c.SHORTENED_NAME                                                AS CITY_CODE,
            CASE WHEN h.OCC_ID IS NOT NULL THEN 'occ' ELSE 'at_home' END    AS CHANNEL,
            h.OCC_ID                                                        AS OCC_ID,
            h.ADDRESS                                                       AS ADDRESS,
            h.LATITUDE                                                      AS LAT,
            h.LONGITUDE                                                     AS LNG,
            h.HMO_SPECIALIST_ID                                                 AS HMO_SPECIALIST_ID,
            (h.IS_ACTIVE = 'true' AND h.IS_DELETED = 'false')               AS IS_ACTIVE
        FROM STAGING.PROD_DISPATCH_API.HUBS h
        LEFT JOIN STAGING.PROD_DISPATCH_API.CITIES c
            ON c.ID = h.CITY_ID AND c.IS_DELETED = 'false'
        WHERE h.IS_DELETED = 'false'
        ORDER BY h.ID
    """
    return _qr_to_dicts(_make_snowflake_client().query(sql))


def upsert_cities(conn, rows: list[dict[str, Any]]) -> int:
    n = 0
    with conn.cursor() as cur:
        for r in rows:
            cur.execute(
                """
                INSERT INTO hub_org.city
                  (city_code, city_id_snowflake, city_name, parent_city, timezone, is_active, synced_at)
                VALUES (%s, %s, %s, %s, 'Asia/Kolkata', %s, NOW())
                ON CONFLICT (city_code) DO UPDATE
                  SET city_id_snowflake = EXCLUDED.city_id_snowflake,
                      city_name         = EXCLUDED.city_name,
                      parent_city       = EXCLUDED.parent_city,
                      is_active         = EXCLUDED.is_active,
                      updated_at        = NOW(),
                      synced_at         = NOW()
                """,
                (r["city_code"], r["city_id"], r["city_name"], r.get("parent_city"), bool(r["is_active"])),
            )
            n += 1
    return n


def upsert_hubs(conn, rows: list[dict[str, Any]]) -> int:
    n = 0
    skipped_no_city = 0
    with conn.cursor() as cur:
        for r in rows:
            if not r.get("city_code"):
                skipped_no_city += 1
                continue  # hub without a resolvable city; skip
            # OCC_ID required when channel='occ' — enforced by table CHECK
            cur.execute(
                """
                INSERT INTO hub_org.hub
                  (hub_id, hub_name, city_code, channel, occ_id, address, lat, lng,
                   hmo_specialist_id, is_active, synced_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (hub_id) DO UPDATE
                  SET hub_name      = EXCLUDED.hub_name,
                      city_code     = EXCLUDED.city_code,
                      channel       = EXCLUDED.channel,
                      occ_id        = EXCLUDED.occ_id,
                      address       = EXCLUDED.address,
                      lat           = EXCLUDED.lat,
                      lng           = EXCLUDED.lng,
                      hmo_specialist_id = EXCLUDED.hmo_specialist_id,
                      is_active     = EXCLUDED.is_active,
                      updated_at    = NOW(),
                      synced_at     = NOW()
                """,
                (
                    r["hub_id"],
                    r["hub_name"],
                    r["city_code"],
                    r["channel"],
                    r.get("occ_id"),
                    r.get("address"),
                    r.get("lat"),
                    r.get("lng"),
                    r.get("hmo_specialist_id"),
                    bool(r["is_active"]),
                ),
            )
            n += 1
    if skipped_no_city:
        print(f"[hub_org_sync] WARN: skipped {skipped_no_city} hubs with no resolvable city_code", file=sys.stderr)
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        cities = fetch_cities_from_snowflake()
        hubs = fetch_hubs_from_snowflake()
    except Exception as e:
        print(f"ERROR snowflake: {e}", file=sys.stderr)
        return 1

    print(f"[hub_org_sync] snowflake fetched: cities={len(cities)} hubs={len(hubs)}")

    if args.dry_run:
        print("[hub_org_sync] DRY-RUN — no DB writes")
        return 0

    try:
        with get_pg_conn() as conn:
            n_cities = upsert_cities(conn, cities)
            n_hubs = upsert_hubs(conn, hubs)
            conn.commit()
    except Exception as e:
        print(f"ERROR pg: {e}", file=sys.stderr)
        return 2

    print(f"[hub_org_sync] APPLIED upserted cities={n_cities} hubs={n_hubs}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
