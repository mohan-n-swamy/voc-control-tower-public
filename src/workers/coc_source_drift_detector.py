"""coc_source_drift_detector worker — M1 Stage 7.

Watches the upstream Google Sheet (at-home CoC) + Google Doc (ServiceHub CoC) for
edits AFTER the v1 publish lock. Per Q1 hybrid-bootstrap discipline: source
is authoritative ONLY for the initial v1 ingest; future changes must go
through DB admin workflow, NOT direct source edits.

If lastModifiedTime > published_at for the active version → alert.

Implementation note: the worker uses Google Workspace CLI (`gws`) so it
inherits the project's existing auth (work account). If `gws` is not
available in the runtime, the worker emits a WARNING and exits 0 (do not
fail the nightly timer for missing tooling).

Cadence: nightly. Paired with voc-ct-coc-source-drift.timer.

Invocation:
    python -m src.workers.coc_source_drift_detector [--dry-run] [--alert-stdout]

Exit codes:
    0 = ok (no drift OR gws unavailable — non-fatal) | 1 = db-error | 2 = drift detected (--alert-stdout)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Optional


def get_conn():
    """Open psycopg conn as voc_coc_catalog via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_coc_catalog")


def get_active_version_published_at(conn, context: str) -> Optional[datetime]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT published_at FROM coc_catalog.version_ledger
             WHERE context=%s AND draft_state='published' AND effective_to IS NULL
             ORDER BY effective_from DESC LIMIT 1
            """,
            (context,),
        )
        r = cur.fetchone()
        return r[0] if r else None


def gws_file_modified_time(file_id: str) -> Optional[datetime]:
    """Returns modifiedTime as tz-aware datetime, or None if gws unavailable."""
    if not shutil.which("gws"):
        return None
    env = dict(os.environ)
    # Force work account; matches rules/skill-routing.md discipline.
    env["HOME"] = f"{os.path.expanduser('~')}/.gws/work"
    env["GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND"] = "file"
    try:
        out = subprocess.check_output(
            [
                "gws",
                "drive",
                "files",
                "get",
                "--params",
                json.dumps({"fileId": file_id, "fields": "modifiedTime,id,name"}),
            ],
            env=env,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        data = json.loads(out.decode())
        mod = data.get("modifiedTime")
        if not mod:
            return None
        return datetime.fromisoformat(mod.replace("Z", "+00:00"))
    except Exception as e:
        print(f"WARN: gws drive lookup failed for {file_id}: {e}", file=sys.stderr)
        return None


SOURCES = [
    ("at_home_specialist", "YOUR_GOOGLE_SHEET_ID", "google_sheet"),
    ("occ_specialist", "YOUR_GOOGLE_SHEET_ID", "google_doc"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--alert-stdout", action="store_true", help="exit 2 if drift detected (default: exit 0 with stdout)"
    )
    args = ap.parse_args()

    drift_found = False
    try:
        with get_conn() as conn:
            for context, file_id, source_kind in SOURCES:
                published_at = get_active_version_published_at(conn, context)
                if not published_at:
                    print(f"[drift] {context}: no published version yet — skipping")
                    continue
                modified = gws_file_modified_time(file_id)
                if modified is None:
                    print(f"[drift] {context}: gws/drive unavailable — skipping (non-fatal)")
                    continue
                published_at_utc = (
                    published_at.astimezone(timezone.utc)
                    if published_at.tzinfo
                    else published_at.replace(tzinfo=timezone.utc)
                )
                modified_utc = modified.astimezone(timezone.utc)
                if modified_utc > published_at_utc:
                    drift_found = True
                    print(
                        f"[drift] ALERT {context} ({source_kind}, file_id={file_id}): "
                        f"source modifiedTime {modified_utc.isoformat()} > "
                        f"version published_at {published_at_utc.isoformat()}"
                    )
                else:
                    print(
                        f"[drift] {context}: clean (source mod {modified_utc.isoformat()} <= published {published_at_utc.isoformat()})"
                    )
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    if drift_found and args.alert_stdout:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
