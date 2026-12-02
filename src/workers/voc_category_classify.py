"""voc_category_classify — classify voc_complaints.case rows by summary.

Reads cases with summary IS NOT NULL AND voc_category IS NULL, sends to
Claude in batches (Lever 3), writes voc_category + voc_subcategory +
confidence back. Prompt cached (Lever 1). Tool schema has enum (Lever 2).
< 100 rows → skip Batch API (Lever 4 N/A).

Usage:
  python -m src.workers.voc_category_classify [--dry-run] [--batch-size N]

Cost estimate (38 cases, batch=10): ~$0.02 total (4 calls × ~2K tokens each).
"""

from __future__ import annotations

import json
import os
from typing import Optional

import psycopg
import typer

from src.shared.logging_setup import get_logger

app = typer.Typer(add_completion=False)
log = get_logger("voc-category-classify")

_DEFAULT_BATCH = 8
# Source → voc_category_source mapping (must match case_voc_category_source_check constraint)
_SOURCE_MAP = {
    "nps_flagged": "llm_nps",
    "freshdesk_webhook": "llm_freshdesk",
    "adhoc": "llm_adhoc",
    "social": "konnect_social",
    "TelephonyProvider": "llm_nps",  # post-callback NPS
    "legacy_sheet": "llm_nps",  # fallback (shouldn't usually be here)
}
_DEFAULT_SOURCE = "llm_nps"
_MODEL = "claude-sonnet-4-6"


# ── DB ────────────────────────────────────────────────────────────────────────


def _get_conn() -> psycopg.Connection:
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate move
    2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _fetch_unclassified(conn: psycopg.Connection, limit: int = 500) -> list[dict]:
    """Return unclassified cases.

    Concurrency guard is ON CONFLICT DO NOTHING in the INSERT, not row-level locks.
    FOR UPDATE was removed 2026-05-16 — the per-row commit released the lock
    before any API call, defeating its purpose.
    """
    with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(
            """
            SELECT voc_case_id, source, summary, request_id, voc_subcategory
            FROM voc_complaints.case
            WHERE summary IS NOT NULL
              AND voc_category IS NULL
              AND pipeline_status NOT IN ('closed', 'cancelled')
            ORDER BY received_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        return cur.fetchall()


def _update_case(
    conn: psycopg.Connection,
    voc_case_id: int,
    voc_category: str,
    voc_subcategory: Optional[str],
    confidence: float,
    case_source: str = "nps_flagged",
) -> None:
    cat_source = _SOURCE_MAP.get(case_source, _DEFAULT_SOURCE)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE voc_complaints.case
            SET voc_category            = %s,
                voc_subcategory         = %s,
                voc_category_confidence = %s,
                voc_category_source     = %s
            WHERE voc_case_id = %s
              AND voc_category IS NULL
            """,
            (voc_category, voc_subcategory, round(confidence, 2), cat_source, voc_case_id),
        )


# ── LLM ───────────────────────────────────────────────────────────────────────


def _build_tool(categories: list[str]) -> dict:
    return {
        "name": "classify_voc_batch",
        "description": "Classify each VOC case into the canonical taxonomy.",
        "input_schema": {
            "type": "object",
            "properties": {
                "classifications": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "case_id": {"type": "integer"},
                            "voc_category": {"type": "string", "enum": categories},
                            "voc_subcategory": {
                                "type": "string",
                                "description": "Exact subcategory from taxonomy. Null if unclear.",
                            },
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                        "required": ["case_id", "voc_category", "confidence"],
                    },
                }
            },
            "required": ["classifications"],
        },
    }


def _build_system(taxonomy_block: str) -> list[dict]:
    """System block with cache_control (Lever 1)."""
    return [
        {
            "type": "text",
            "text": (
                "You are a VOC (Voice of Customer) classifier for Northstar Operations, "
                "an at-home blood test service.\n\n"
                "Classify each case using ONLY the taxonomy below. "
                "Pick the most specific subcategory that fits. "
                "If a case is ambiguous, use 'Not A Complaint' as the category.\n\n" + taxonomy_block
            ),
            "cache_control": {"type": "ephemeral"},
        }
    ]


def _call_llm(
    client,
    system: list[dict],
    tool: dict,
    batch: list[dict],
) -> list[dict]:
    """One LLM call → list of {case_id, voc_category, voc_subcategory, confidence}."""
    user_lines = []
    for row in batch:
        user_lines.append(f"<case id={row['voc_case_id']} source={row['source']}>\n{row['summary'][:600]}\n</case>")
    user_text = "\n\n".join(user_lines)

    msg = client.messages.create(
        model=_MODEL,
        max_tokens=1024,
        system=system,
        tools=[tool],
        tool_choice={"type": "tool", "name": "classify_voc_batch"},
        messages=[{"role": "user", "content": user_text}],
    )

    for block in msg.content:
        if block.type == "tool_use" and block.name == "classify_voc_batch":
            return block.input.get("classifications", [])
    return []


# ── Main ─────────────────────────────────────────────────────────────────────


@app.command()
def main(
    dry_run: bool = typer.Option(False, "--dry-run"),
    batch_size: int = typer.Option(_DEFAULT_BATCH, "--batch-size", min=1, max=20),
) -> None:
    """Classify unclassified voc_complaints.case rows by summary."""
    import anthropic

    from src.shared.voc_taxonomy import (
        VocCategory,
        normalize_to_canonical,
    )
    from src.shared.voc_taxonomy import (
        format_for_llm_prompt as taxonomy_prompt,
    )

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    system = _build_system(taxonomy_prompt())
    categories = [c.value for c in VocCategory]
    tool = _build_tool(categories)

    conn = _get_conn()
    rows = _fetch_unclassified(conn)
    log.info("classify_start", extra={"total": len(rows), "dry_run": dry_run, "batch_size": batch_size})

    if not rows:
        log.info("classify_done", extra={"classified": 0, "note": "nothing to do"})
        conn.close()
        return

    classified = skipped = errors = 0

    for i in range(0, len(rows), batch_size):
        batch = rows[i : i + batch_size]
        try:
            results = _call_llm(client, system, tool, batch)
        except Exception as exc:
            log.error("llm_call_failed", extra={"batch_start": i, "err": str(exc)[:200]})
            errors += len(batch)
            continue

        result_map = {r["case_id"]: r for r in results}

        for row in batch:
            cid = row["voc_case_id"]
            res = result_map.get(cid)
            if not res:
                log.warning("no_result", extra={"case_id": cid})
                skipped += 1
                continue

            raw_cat = res.get("voc_category", "")
            raw_sub = res.get("voc_subcategory")
            canonical_cat, canonical_sub = normalize_to_canonical(raw_cat, raw_sub)
            if not canonical_cat:
                log.warning("unknown_category", extra={"case_id": cid, "raw": raw_cat})
                skipped += 1
                continue

            sub = canonical_sub
            conf = float(res.get("confidence", 0.8))

            log.info(
                "classified",
                extra={"case_id": cid, "category": canonical_cat, "sub": sub, "conf": conf, "dry_run": dry_run},
            )

            if not dry_run:
                _update_case(conn, cid, canonical_cat, sub, conf, case_source=row.get("source", "nps_flagged"))
                classified += 1
            else:
                classified += 1

        if not dry_run:
            conn.commit()

    conn.close()
    log.info(
        "classify_done",
        extra={"classified": classified, "skipped": skipped, "errors": errors, "dry_run": dry_run},
    )
    print(
        json.dumps(
            {
                "status": "ok" if not errors else "partial",
                "classified": classified,
                "skipped": skipped,
                "errors": errors,
            }
        )
    )


if __name__ == "__main__":
    app()
