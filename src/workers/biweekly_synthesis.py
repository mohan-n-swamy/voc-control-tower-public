"""
biweekly-synthesis — NPS comment classification digest, emailed every 2 weeks.

Reads specialist.event (event_type='nps_comment_extract') for the last N days
(default 14), builds a structured markdown report matching the shape of
docs/PHASE-5-SYNTHESIS-2026-05-09.md, calls Sonnet 4.6 for a single
executive-summary paragraph, emails the report to Mohan + QualityLead,
and persists a copy to docs/synthesis-reports/.

Cost: ~$0.02/run (1 Sonnet 4.6 call, prompt-cached system block).
Schedule: every 2nd Friday 09:00 IST = 03:30 UTC (launchd plist + systemd timer).

Sections generated:
  1. TL;DR — totals, severity distribution, cost proxy
  2. BAD — fatal-tier action queue (severity=5 + severity=4)
  3. IMPROVEMENTS — voc_category='Suggestion' rows
  4. GOOD — random sample of severity=1 quotes
  5. TRENDS — week-over-week subcategory deltas (split window in half)
  6. How this digests into action

Invocation:
  python -m src.workers.biweekly_synthesis
  python -m src.workers.biweekly_synthesis --days 14
  python -m src.workers.biweekly_synthesis --dry-run   # no email, no file write

Exit codes:
  0 = ok | 1 = upstream-error | 2 = data-error | 3 = config-error
"""

from __future__ import annotations

import base64
import json
import os
import random
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import typer

from src.workers._cli import ExitCode, emit_summary, setup_worker_logging
from src.workers._summary import BiweeklySynthesisSummary

_EVENT_TYPE = "nps_comment_extract"

# Report output directory (relative to repo root; created if absent)
_REPORTS_DIR = Path(__file__).parent.parent.parent / "docs" / "synthesis-reports"

# Email recipients (hard-coded per task spec — different concern from routing matrix)
_TO_ADDRESSES = ["operator@ops.example.org", "staff1@ops.example.org"]
_FROM_ADDRESS = "operator@ops.example.org"

# Sonnet 4.6 pricing (same constants as nps_comment_extract)
_PRICE_INPUT_PER_M = 3.00
_PRICE_OUTPUT_PER_M = 15.00
_PRICE_CACHE_READ_PER_M = 0.30
_PRICE_CACHE_WRITE_PER_M = 3.75


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _get_pg_conn():
    """Open psycopg conn as voc_orchestrator via src.lib.sync_db (substrate
    move 2026-05-16). Test monkey-patch target preserved.
    """
    from src.lib.sync_db import get_sync_conn

    return get_sync_conn("voc_orchestrator", autocommit=False)


def _fetch_events(cur, window_start: date, window_end: date) -> list[dict[str, Any]]:
    """Fetch nps_comment_extract events in date window. Returns list of dicts."""
    cur.execute(
        "SELECT specialist_id, event_date, payload "
        "FROM specialist.event "
        "WHERE event_type = %s "
        "  AND event_date >= %s "
        "  AND event_date <= %s "
        "ORDER BY event_date ASC",
        (_EVENT_TYPE, window_start, window_end),
    )
    rows = []
    for specialist_id, event_date, payload in cur.fetchall():
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (ValueError, TypeError):
                payload = {}
        rows.append(
            {
                "specialist_id": specialist_id,
                "event_date": event_date,
                "payload": payload or {},
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Report sections
# ---------------------------------------------------------------------------


def _extract_violations(payload: dict) -> list[dict]:
    """Extract violations array from payload. Falls back to single top-level fields."""
    violations = payload.get("violations")
    if isinstance(violations, list) and violations:
        return violations
    # Fallback: single-violation payload (pre-violations-jsonb shape)
    cat = payload.get("voc_category")
    subcat = payload.get("voc_subcategory")
    sev = payload.get("severity")
    if cat or subcat or sev:
        return [{"voc_category": cat, "voc_subcategory": subcat, "severity": sev}]
    return []


def _top_severity(violations: list[dict]) -> int:
    """Return the highest severity integer from a violations list."""
    sevs = []
    for v in violations:
        try:
            sevs.append(int(v.get("severity") or 0))
        except (TypeError, ValueError):
            pass
    return max(sevs) if sevs else 0


def _build_tldr(events: list[dict], window_start: date, window_end: date) -> str:
    fatal = sum(1 for e in events if _top_severity(_extract_violations(e["payload"])) >= 5)
    serious = sum(1 for e in events if _top_severity(_extract_violations(e["payload"])) == 4)
    suggestions = sum(
        1
        for e in events
        if any(str(v.get("voc_category", "")).lower() == "suggestion" for v in _extract_violations(e["payload"]))
    )
    positive = sum(1 for e in events if _top_severity(_extract_violations(e["payload"])) <= 1)

    lines = [
        "## TL;DR",
        "",
        f"- **{len(events)}** classified NPS comments in window {window_start} → {window_end}",
        f"- **{fatal}** severity-5 fatal violations — action queue",
        f"- **{serious}** severity-4 serious violations",
        f"- **{suggestions}** customer-volunteered suggestions — product/ops backlog",
        f"- **{positive}** positive / satisfied comments (trend baseline)",
        "",
    ]
    return "\n".join(lines)


def _build_bad_section(events: list[dict], limit_offenders: int = 15) -> str:
    fatal_events = [e for e in events if _top_severity(_extract_violations(e["payload"])) >= 5]

    # Top failure modes by subcategory count
    subcat_counter: Counter = Counter()
    for e in fatal_events:
        for v in _extract_violations(e["payload"]):
            if int(v.get("severity") or 0) >= 5:
                sc = v.get("voc_subcategory") or "Unknown"
                subcat_counter[sc] += 1

    # Top offending FieldSpecialist
    offender_subcats: dict[int, list[str]] = defaultdict(list)
    offender_count: Counter = Counter()
    for e in fatal_events:
        eid = e["specialist_id"]
        for v in _extract_violations(e["payload"]):
            if int(v.get("severity") or 0) >= 5:
                sc = v.get("voc_subcategory") or "Unknown"
                if sc not in offender_subcats[eid]:
                    offender_subcats[eid].append(sc)
        offender_count[eid] += 1

    # Sample fatal cases (most recent 25)
    sample_events = sorted(fatal_events, key=lambda e: e["event_date"], reverse=True)[:25]

    lines = [
        "---",
        "",
        "## BAD — fatal-tier action queue (severity=5)",
        "",
        "### Top failure modes",
        "",
        "| Rank | Subcategory | Count |",
        "|---|---|---|",
    ]
    for rank, (sc, cnt) in enumerate(subcat_counter.most_common(), start=1):
        lines.append(f"| {rank} | {sc} | {cnt} |")

    lines += [
        "",
        "### Top-offending FieldSpecialist (severity=5 complaints)",
        "",
        "| FieldSpecialist ID | Fatal complaints | Distinct subcats |",
        "|---|---|---|",
    ]
    for eid, cnt in offender_count.most_common(limit_offenders):
        subcats_str = ", ".join(offender_subcats[eid])
        lines.append(f"| **{eid}** | {cnt} | {subcats_str} |")

    lines += [
        "",
        "### Sample fatal cases (most recent 25)",
        "",
        "Each block: customer's verbatim quote + LLM's classification rationale.",
        "",
    ]
    for e in sample_events:
        p = e["payload"]
        comment = p.get("comment_text") or p.get("raw_comment") or "(no text)"
        rationale = p.get("rationale") or p.get("classification_rationale") or "(no rationale)"
        # Pick highest-severity violation for display header
        violations = _extract_violations(p)
        top_v = max(violations, key=lambda v: int(v.get("severity") or 0), default={})
        subcat = top_v.get("voc_subcategory") or "Unknown"
        lines += [
            f"**FieldSpecialist {e['specialist_id']}** · _{subcat}_  ",
            f"> {comment}",
            "",
            f"_LLM rationale:_ {rationale}",
            "",
            "",
        ]

    return "\n".join(lines)


def _build_suggestions_section(events: list[dict]) -> str:
    suggestion_events = []
    for e in events:
        for v in _extract_violations(e["payload"]):
            if str(v.get("voc_category", "")).lower() == "suggestion":
                suggestion_events.append((e, v))
                break

    lines = [
        "---",
        "",
        "## IMPROVEMENTS — customer-volunteered suggestions",
        "",
        f"**{len(suggestion_events)} total suggestions.** All listed below.",
        "",
    ]
    for e, v in suggestion_events:
        p = e["payload"]
        subcat = v.get("voc_subcategory") or "Others"
        comment = p.get("comment_text") or p.get("raw_comment") or "(no text)"
        lines.append(f'- **FieldSpecialist {e["specialist_id"]}** · _{subcat}_ — "{comment}"')

    lines.append("")
    return "\n".join(lines)


def _build_good_section(events: list[dict], sample_size: int = 25) -> str:
    positive_events = [e for e in events if _top_severity(_extract_violations(e["payload"])) <= 1]
    sample = random.sample(positive_events, min(sample_size, len(positive_events)))

    lines = [
        "---",
        "",
        "## GOOD — what customers praise (sample of up to 25 positive quotes)",
        "",
        "Severity-1 trend baseline. Patterns: punctuality, hygiene, FieldSpecialist personality.",
        "",
    ]
    for e in sorted(sample, key=lambda e: e["specialist_id"]):
        p = e["payload"]
        comment = p.get("comment_text") or p.get("raw_comment") or "(no text)"
        lines.append(f'- **FieldSpecialist {e["specialist_id"]}**: "{comment}"')
    lines.append("")
    return "\n".join(lines)


def _build_trends_section(events: list[dict], window_start: date, window_end: date) -> str:
    """Split window in half; compute week-over-week subcategory delta."""
    mid = window_start + (window_end - window_start) / 2

    h1 = [e for e in events if e["event_date"] <= mid]
    h2 = [e for e in events if e["event_date"] > mid]

    def subcat_counts(evts: list[dict]) -> Counter:
        c: Counter = Counter()
        for e in evts:
            for v in _extract_violations(e["payload"]):
                sc = v.get("voc_subcategory") or "Unknown"
                c[sc] += 1
        return c

    c1 = subcat_counts(h1)
    c2 = subcat_counts(h2)

    all_subcats = set(c1.keys()) | set(c2.keys())
    deltas = []
    for sc in all_subcats:
        n1 = c1.get(sc, 0)
        n2 = c2.get(sc, 0)
        delta = n2 - n1
        pct = (delta / n1 * 100) if n1 > 0 else (100.0 if n2 > 0 else 0.0)
        deltas.append((sc, n1, n2, delta, pct))

    rising = sorted([(sc, n1, n2, d, p) for sc, n1, n2, d, p in deltas if d > 0], key=lambda x: x[3], reverse=True)[:10]
    dropping = sorted([(sc, n1, n2, d, p) for sc, n1, n2, d, p in deltas if d < 0], key=lambda x: x[3])[:10]

    h1_label = f"{window_start} → {mid}"
    h2_label = f"{mid + timedelta(days=1)} → {window_end}"

    lines = [
        "---",
        "",
        "## TRENDS — what's rising / dropping",
        "",
        f"Window split: H1 = {h1_label} ({len(h1)} events) | H2 = {h2_label} ({len(h2)} events)",
        "",
        "### Rising subcategories (H2 vs H1)",
        "",
        "| Subcategory | H1 | H2 | Δ |",
        "|---|---|---|---|",
    ]
    if rising:
        for sc, n1, n2, d, p in rising:
            lines.append(f"| {sc} | {n1} | {n2} | +{d} |")
    else:
        lines.append("| _(no rising subcategories)_ | — | — | — |")

    lines += [
        "",
        "### Dropping subcategories (H2 vs H1)",
        "",
        "| Subcategory | H1 | H2 | Δ |",
        "|---|---|---|---|",
    ]
    if dropping:
        for sc, n1, n2, d, p in dropping:
            lines.append(f"| {sc} | {n1} | {n2} | {d} |")
    else:
        lines.append("| _(no dropping subcategories)_ | — | — | — |")

    lines.append("")
    return "\n".join(lines)


def _build_action_section() -> str:
    return "\n".join(
        [
            "---",
            "",
            "## How this digests into action",
            "",
            "1. **Fatal-tier action queue** — feed top-15 offenders into IAP cycle this week. "
            "Multiple distinct subcategories on the same FieldSpecialist ID = pattern, not one bad day.",
            "2. **Improvement backlog** — verbatim customer asks. Rank + slot into product/ops sprint.",
            "3. **Positive baseline** — sample quotes show what 'good' looks like "
            "(punctual, hygienic, friendly, professional) — codify into FieldSpecialist onboarding/coaching scripts.",
            "",
        ]
    )


# ---------------------------------------------------------------------------
# Executive summary via Sonnet 4.6
# ---------------------------------------------------------------------------


def _build_exec_summary(report_body: str, fatal: int, suggestions: int) -> tuple[str, float]:
    """Call Sonnet 4.6 for a 3-sentence executive summary paragraph.

    Returns (summary_text, cost_usd).

    # DESCRIPTIVE — caching only, no batching
    This is a single descriptive-output call. Per llm-cost-engineering.md:
    descriptive-output calls are EXEMPT from batching but MUST still cache
    the system block. Caching applied below via cache_control on system block.
    """
    import anthropic  # type: ignore[import]

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return "(Anthropic API key not set — executive summary skipped)", 0.0

    client = anthropic.Anthropic(api_key=api_key)

    system_text = (
        "You are a concise, data-driven analyst summarizing a biweekly VoC (Voice of Customer) "
        "report for Northstar Operations. Your audience is the leadership team (VP-level). "
        "Tone: direct, factual, no filler. No markdown formatting in your response — "
        "plain prose only. 3 sentences maximum:\n"
        "  1. State the most important insight from the fatal-tier (severity-5) data.\n"
        "  2. Note the most significant trend (rising or dropping subcategory).\n"
        "  3. One concrete action recommendation.\n"
        "Do not repeat the raw numbers from the report verbatim — synthesize."
    )

    user_text = (
        f"Biweekly VoC report summary for leadership:\n\n"
        f"- Fatal violations (severity=5): {fatal}\n"
        f"- Customer suggestions: {suggestions}\n\n"
        f"Report excerpt (top sections):\n\n{report_body[:4000]}"
    )

    try:
        # DESCRIPTIVE — caching only, no batching
        resp = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=256,
            system=[
                {
                    "type": "text",
                    "text": system_text,
                    "cache_control": {"type": "ephemeral"},  # prompt-cache system block
                }
            ],
            messages=[{"role": "user", "content": user_text}],
        )
        usage = resp.usage
        tokens_in = getattr(usage, "input_tokens", 0)
        tokens_out = getattr(usage, "output_tokens", 0)
        cache_read = getattr(usage, "cache_read_input_tokens", 0)
        cache_write = getattr(usage, "cache_creation_input_tokens", 0)

        cost = (
            (tokens_in - cache_read - cache_write) * _PRICE_INPUT_PER_M / 1_000_000
            + cache_write * _PRICE_CACHE_WRITE_PER_M / 1_000_000
            + cache_read * _PRICE_CACHE_READ_PER_M / 1_000_000
            + tokens_out * _PRICE_OUTPUT_PER_M / 1_000_000
        )

        text = resp.content[0].text if resp.content else ""
        return text.strip(), round(cost, 6)

    except Exception as e:  # noqa: BLE001
        return f"(exec summary failed: {e})", 0.0


# ---------------------------------------------------------------------------
# Email via Gmail API (service-account JWT-bearer with DWD impersonation)
# ---------------------------------------------------------------------------
# Replaces the prior `gws` subprocess approach.  Reuses voc-dashboard's
# service-account pattern (sheets_sync.py:get_sheets_token) — same SA file,
# different scope.  See src/lib/google_oauth.py.
#
# DWD prerequisite (one-time admin setup):
#   Google Workspace admin grants the SA's client_id the
#   `https://www.googleapis.com/auth/gmail.send` scope, scoped to the user
#   _FROM_ADDRESS (operator@ops.example.org).  If missing → 401 unauthorized_client
#   from the token endpoint; the error is surfaced verbatim.
#
# Env:
#   GOOGLE_SA_PATH — absolute path to the service-account JSON keyfile.
#                    Defaults to /opt/app-secrets/service-account.json on VPS.


def _build_rfc2822(
    from_addr: str,
    to_addrs: list[str],
    subject: str,
    html_body: str,
    md_attachment_path: Path | None,
) -> str:
    """Build a base64url-encoded RFC 2822 multipart message for Gmail API."""
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_addrs)
    msg["Subject"] = subject
    # Plain-text fallback derived from HTML (basic strip — readable in CLI mailers)
    import re as _re

    plain = _re.sub(r"<[^>]+>", "", html_body)
    msg.set_content(plain)
    msg.add_alternative(html_body, subtype="html")

    if md_attachment_path is not None and md_attachment_path.exists():
        data = md_attachment_path.read_bytes()
        msg.add_attachment(
            data,
            maintype="text",
            subtype="markdown",
            filename=md_attachment_path.name,
        )

    raw = msg.as_bytes()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _send_email(
    subject: str,
    html_body: str,
    md_attachment_path: Path,
    dry_run: bool,
    log,
) -> bool:
    """Send the biweekly report email via Gmail API + service-account DWD.

    Returns True on success.
    """
    if dry_run:
        log.info("biweekly_synthesis_email_dry_run", extra={"subject": subject})
        print(f"[biweekly_synthesis] DRY-RUN: would send email — Subject: {subject}")
        return True

    sa_path = os.environ.get("GOOGLE_SA_PATH", "/opt/app-secrets/service-account.json")
    if not os.path.isfile(sa_path):
        log.warning(
            "biweekly_synthesis_email_no_sa",
            extra={"sa_path": sa_path, "hint": "set GOOGLE_SA_PATH env var"},
        )
        return False

    try:
        from src.lib.google_oauth import get_access_token, send_gmail_message  # type: ignore[import]

        token = get_access_token(
            sa_path=sa_path,
            scope="https://www.googleapis.com/auth/gmail.send",
            sub=_FROM_ADDRESS,
        )

        raw_b64 = _build_rfc2822(
            from_addr=_FROM_ADDRESS,
            to_addrs=_TO_ADDRESSES,
            subject=subject,
            html_body=html_body,
            md_attachment_path=md_attachment_path,
        )

        resp = send_gmail_message(access_token=token, raw_rfc2822_b64url=raw_b64)
        log.info(
            "biweekly_synthesis_email_sent",
            extra={
                "subject": subject,
                "to": _TO_ADDRESSES,
                "gmail_message_id": resp.get("id"),
            },
        )
        return True
    except Exception as e:  # noqa: BLE001
        log.warning(
            "biweekly_synthesis_email_failed",
            extra={"error": str(e)[:400], "sa_path": sa_path},
        )
        return False


# ---------------------------------------------------------------------------
# Markdown → HTML (minimal — inline code blocks for email clients)
# ---------------------------------------------------------------------------


def _md_to_html(md: str) -> str:
    """Minimal markdown-to-HTML for email body.

    Converts:
      - ## headings
      - **bold**
      - > blockquotes
      - - bullet lists
      - | table rows |
      - _italic_
      - Blank lines → <br>

    Not a full markdown parser — sufficient for the report format.
    """
    import re

    lines = md.split("\n")
    html_lines = []
    in_table = False
    in_list = False

    for line in lines:
        # Tables
        if line.startswith("|"):
            if not in_table:
                html_lines.append(
                    "<table border='1' cellpadding='4' cellspacing='0' style='border-collapse:collapse;font-family:monospace;font-size:13px;'>"
                )
                in_table = True
            # Skip separator rows
            if re.match(r"^\|[-| :]+\|$", line.strip()):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            html_lines.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
            continue
        else:
            if in_table:
                html_lines.append("</table>")
                in_table = False

        # Lists
        if line.startswith("- "):
            if not in_list:
                html_lines.append("<ul>")
                in_list = True
            item = line[2:]
            item = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", item)
            item = re.sub(r"_(.+?)_", r"<em>\1</em>", item)
            html_lines.append(f"<li>{item}</li>")
            continue
        else:
            if in_list:
                html_lines.append("</ul>")
                in_list = False

        # Headings
        if line.startswith("## "):
            html_lines.append(f"<h2 style='color:#F7941D;font-family:Montserrat,sans-serif;'>{line[3:]}</h2>")
            continue
        if line.startswith("# "):
            html_lines.append(f"<h1 style='color:#F7941D;font-family:Montserrat,sans-serif;'>{line[2:]}</h1>")
            continue
        if line.startswith("### "):
            html_lines.append(f"<h3 style='color:#17A578;font-family:Montserrat,sans-serif;'>{line[4:]}</h3>")
            continue

        # Blockquotes
        if line.startswith("> "):
            content = line[2:]
            content = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", content)
            html_lines.append(
                f"<blockquote style='border-left:3px solid #F7941D;margin-left:0;padding-left:12px;color:#616262;font-style:italic;'>{content}</blockquote>"
            )
            continue

        # HR
        if line.strip() == "---":
            html_lines.append("<hr style='border:none;border-top:1px solid #ddd;margin:16px 0;'>")
            continue

        # Empty line
        if not line.strip():
            if html_lines and html_lines[-1] not in ("<br>", "</ul>", "</table>"):
                html_lines.append("<br>")
            continue

        # Inline formatting
        line = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
        line = re.sub(r"_(.+?)_", r"<em>\1</em>", line)
        # LLM rationale lines
        if line.startswith("_LLM rationale:_"):
            html_lines.append(f"<p style='color:#616262;font-size:13px;'>{line}</p>")
            continue

        html_lines.append(f"<p>{line}</p>")

    if in_table:
        html_lines.append("</table>")
    if in_list:
        html_lines.append("</ul>")

    body = "\n".join(html_lines)
    return f"""
<html>
<body style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 900px; margin: 0 auto; padding: 24px; color: #333;">
{body}
<hr style="border:none;border-top:1px solid #ddd;margin-top:32px;">
<p style="color:#888;font-size:11px;">
  Generated by voc-control-tower biweekly_synthesis worker · Northstar Operations<br>
  Source: specialist.event (event_type='nps_comment_extract') · Model: claude-sonnet-4-6
</p>
</body>
</html>
""".strip()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


app = typer.Typer(
    name="biweekly-synthesis",
    help="Build + email the biweekly NPS-comment synthesis report.",
    add_completion=False,
)


@app.command()
def main(
    days: int = typer.Option(
        14,
        "--days",
        help="Lookback window in days (default 14 = 2 weeks).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Build the report; do NOT write to disk or send email.",
    ),
    no_llm: bool = typer.Option(
        False,
        "--no-llm",
        help="Skip the Sonnet exec-summary call (cost $0, no ANTHROPIC_API_KEY needed).",
    ),
    biweekly_gate: bool = typer.Option(
        True,
        "--biweekly-gate/--no-biweekly-gate",
        help=(
            "Enforce biweekly cadence via ISO-week parity (even weeks fire, odd weeks exit 0). "
            "Anchor: ISO week 20 of 2026 (2026-05-15 Friday) = even = first fire. "
            "Disable for manual/test runs."
        ),
    ),
) -> None:
    """Biweekly VoC synthesis report: DB → markdown → Sonnet exec summary → email."""
    log = setup_worker_logging("biweekly-synthesis")
    start = time.monotonic()

    # Biweekly gate — exit 0 silently on odd ISO weeks unless --no-biweekly-gate.
    # Cron fires every Friday; this gate enforces every-other-Friday cadence.
    if biweekly_gate:
        iso_week = date.today().isocalendar()[1]
        if iso_week % 2 != 0:
            log.info(
                "biweekly_synthesis_skip_odd_week",
                extra={"iso_week": iso_week, "today": str(date.today())},
            )
            print(
                f"[biweekly_synthesis] Skipping — ISO week {iso_week} is odd (biweekly gate). Use --no-biweekly-gate to override."
            )
            raise typer.Exit(code=0)

    summary = BiweeklySynthesisSummary()

    window_end = date.today()
    window_start = window_end - timedelta(days=days)
    summary.window_start = window_start.isoformat()
    summary.window_end = window_end.isoformat()

    log.info(
        "biweekly_synthesis_start",
        extra={"window_start": str(window_start), "window_end": str(window_end), "days": days, "dry_run": dry_run},
    )

    # 1. Fetch events from Postgres
    try:
        conn = _get_pg_conn()
    except Exception as e:
        summary.errors.append(f"DB connect failed: {e}")
        log.error("config_error", extra={"reason": str(e)})
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.CONFIG)

    with conn:
        with conn.cursor() as cur:
            events = _fetch_events(cur, window_start, window_end)

    summary.rows_total = len(events)
    log.info("biweekly_synthesis_fetched", extra={"events": len(events)})

    if not events:
        summary.errors.append(f"No events in window {window_start}→{window_end}")
        log.warning(
            "biweekly_synthesis_no_events", extra={"window_start": str(window_start), "window_end": str(window_end)}
        )
        emit_summary(summary)
        raise typer.Exit(code=ExitCode.OK)

    # Compute summary counts
    summary.fatal_count = sum(1 for e in events if _top_severity(_extract_violations(e["payload"])) >= 5)
    summary.serious_count = sum(1 for e in events if _top_severity(_extract_violations(e["payload"])) == 4)
    summary.suggestion_count = sum(
        1
        for e in events
        if any(str(v.get("voc_category", "")).lower() == "suggestion" for v in _extract_violations(e["payload"]))
    )
    summary.positive_count = sum(1 for e in events if _top_severity(_extract_violations(e["payload"])) <= 1)

    # 2. Build report sections
    report_title = (
        f"# VoC biweekly synthesis — {window_start} to {window_end}\n\n"
        f"**Generated:** {datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} "
        f"| **Source:** `specialist.event WHERE event_type='nps_comment_extract'` "
        f"| **Window:** {days} days\n\n"
    )

    tldr = _build_tldr(events, window_start, window_end)
    bad = _build_bad_section(events)
    improvements = _build_suggestions_section(events)
    good = _build_good_section(events)
    trends = _build_trends_section(events, window_start, window_end)
    action = _build_action_section()

    report_title + tldr + bad + improvements + good + trends + action

    # 3. Sonnet exec summary
    exec_summary_text = ""
    if not no_llm:
        log.info("biweekly_synthesis_exec_summary_start")
        exec_summary_text, cost = _build_exec_summary(
            report_body=tldr + bad[:2000],
            fatal=summary.fatal_count,
            suggestions=summary.suggestion_count,
        )
        summary.exec_summary_cost_usd = cost
        log.info("biweekly_synthesis_exec_summary_done", extra={"cost_usd": cost})

    exec_block = ""
    if exec_summary_text:
        exec_block = "## Executive Summary\n\n" f"{exec_summary_text}\n\n"

    full_report = report_title + exec_block + tldr + bad + improvements + good + trends + action

    # 4. Persist report to disk
    report_filename = f"PHASE-5-SYNTHESIS-{window_end.strftime('%Y-%m-%d')}.md"
    report_path = _REPORTS_DIR / report_filename
    summary.report_path = str(report_path)

    if not dry_run:
        _REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        report_path.write_text(full_report, encoding="utf-8")
        log.info("biweekly_synthesis_report_written", extra={"path": str(report_path)})
    else:
        log.info("biweekly_synthesis_dry_run_report_not_written", extra={"path": str(report_path)})

    # 5. Email
    subject = (
        f"VoC biweekly synthesis — {window_start} to {window_end} "
        f"— {summary.fatal_count} fatal · {summary.suggestion_count} suggestions"
    )
    html_body = _md_to_html(full_report)

    email_sent = _send_email(
        subject=subject,
        html_body=html_body,
        md_attachment_path=report_path,
        dry_run=dry_run,
        log=log,
    )
    summary.email_sent = email_sent

    if not email_sent and not dry_run:
        summary.errors.append("email send failed — report written to disk but not delivered")

    summary.duration_seconds = round(time.monotonic() - start, 2)

    log.info(
        "biweekly_synthesis_done",
        extra={
            **summary.model_dump(),
            "subject": subject,
        },
    )
    emit_summary(summary)

    if summary.errors and not email_sent and not dry_run:
        raise typer.Exit(code=ExitCode.UPSTREAM)
    raise typer.Exit(code=ExitCode.OK)


if __name__ == "__main__":
    app()
