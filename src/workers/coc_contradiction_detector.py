"""coc_contradiction_detector worker — M1 Stage 7.

Re-detects cross-context label divergences in coc_catalog.violation_rule and
INSERTs new rows into coc_catalog.contradiction_log. Idempotent — existing
unresolved entries are not duplicated; resolved entries are not reopened.

Cadence: nightly (paired with voc-ct-coc-contradiction-detector.timer).

Invocation:
    python -m src.workers.coc_contradiction_detector [--dry-run]

Exit codes:
    0 = ok | 1 = db-error | 3 = config-error
"""

from __future__ import annotations

import argparse
import sys


def get_conn():
    """Open psycopg conn as voc_coc_catalog via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_coc_catalog")


def detect(conn, dry_run: bool = False) -> dict[str, int]:
    detected = 0
    inserted = 0
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH active AS (
              SELECT rule_id, context, version, domain, label_normalized,
                     type_of_issue, penalty_rs, penalty_points
                FROM coc_catalog.violation_rule
               WHERE version_effective_to IS NULL
            ),
            ah AS (SELECT * FROM active WHERE context='at_home_specialist'),
            oc AS (SELECT * FROM active WHERE context='occ_specialist')
            SELECT ah.label_normalized,
                   ah.rule_id AS rid_a, oc.rule_id AS rid_b,
                   ah.type_of_issue, oc.type_of_issue,
                   ah.penalty_rs,    oc.penalty_rs,
                   ah.penalty_points, oc.penalty_points
              FROM ah JOIN oc USING (label_normalized)
             WHERE ah.type_of_issue <> oc.type_of_issue
                OR ah.penalty_rs IS DISTINCT FROM oc.penalty_rs
                OR ah.penalty_points IS DISTINCT FROM oc.penalty_points
            """
        )
        rows = cur.fetchall()
        for lbl, rid_a, rid_b, toi_a, toi_b, rs_a, rs_b, pt_a, pt_b in rows:
            diffs: list[tuple[str, str, str]] = []
            if toi_a != toi_b:
                diffs.append(("type_of_issue", str(toi_a), str(toi_b)))
            if rs_a != rs_b:
                diffs.append(("penalty_rs", str(rs_a), str(rs_b)))
            if pt_a != pt_b:
                diffs.append(("penalty_points", str(pt_a), str(pt_b)))
            for field, va, vb in diffs:
                detected += 1
                if dry_run:
                    continue
                # Skip if an unresolved or accepted row already exists for this (rid_a, rid_b, field)
                cur.execute(
                    """
                    SELECT 1 FROM coc_catalog.contradiction_log
                     WHERE rule_id_a=%s AND rule_id_b=%s AND diff_field=%s
                       AND (resolution IS NULL OR resolution IN ('pending','expected','reconciled_a','reconciled_b','reconciled_new'))
                     LIMIT 1
                    """,
                    (rid_a, rid_b, field),
                )
                if cur.fetchone():
                    continue
                cur.execute(
                    """
                    INSERT INTO coc_catalog.contradiction_log
                      (label_normalized, rule_id_a, rule_id_b, diff_field,
                       diff_a, diff_b, resolution, resolution_notes)
                    VALUES (%s, %s, %s, %s, %s, %s, 'pending',
                            'auto-detected by coc_contradiction_detector nightly')
                    """,
                    (lbl, rid_a, rid_b, field, va, vb),
                )
                inserted += 1
    if not dry_run:
        conn.commit()
    return {"detected": detected, "inserted": inserted}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        with get_conn() as conn:
            stats = detect(conn, dry_run=args.dry_run)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    print(f"[coc_contradiction_detector] {mode} detected={stats['detected']} inserted={stats['inserted']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
