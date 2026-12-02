"""H1 root-cause heatmap payload — WBR weekly VOC → tickets / DPMO grid.

Months roll: 2026-03 through the current IST month. Status is scored against
the last complete calendar month (the one before today). New WBR week tabs
show up on the next pull. Not a Complaint is dropped; RNR stays.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from zoneinfo import ZoneInfo

log = logging.getLogger("rc_heatmap")

IST = ZoneInfo("Asia/Kolkata")
WBR_ID = "YOUR_GOOGLE_SHEET_ID"
START_MONTH = "2026-03"
DPMO_FACTOR = 86
MIN_HEAT_TOTAL = 2
_WEEK_SKIP = re.compile(
    r"pivot|dpmo|detail|sheet\d|medical tests|sub category|cat dpmo|sc dpmo",
    re.I,
)
_WEEK_KEEP = re.compile(r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|week", re.I)
# Whole-month dump tabs sit next to weekly ones (1-31st March, 1-31st May).
_MONTH_ROLLUP = re.compile(r"^1-(?:28|29|30|31)(?:st|nd|rd|th)\b", re.I)
_H1N1 = re.compile(r"h1n1|influenza|swine flu", re.I)
_NOT_COMPLAINT = {"not a complaint", "negative rating", "not a complain"}
_STATUS_ORDER = ["RISING", "REOPENED", "NEW", "FLAT", "BETTER", "FIXED"]
_MONTH_ABBR = {
    1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun",
    7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec",
}

# Fallback if voc_metrics.daily_rollup is empty. Sep is partial as of 6 Sep.
_ORDERS_FALLBACK = {
    "2026-03": 101288,
    "2026-04": 94425,
    "2026-05": 94111,
    "2026-06": 101805,
    "2026-07": 114710,
    "2026-08": 118103,
    "2026-09": 24933,
}


def ist_today(now: datetime | None = None) -> date:
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST).date()


def month_keys(today: date) -> list[str]:
    y, m = 2026, 3
    out: list[str] = []
    while (y, m) <= (today.year, today.month):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def last_complete_month(today: date) -> str:
    first = today.replace(day=1)
    prev = first - timedelta(days=1)
    key = f"{prev.year:04d}-{prev.month:02d}"
    return key if key >= START_MONTH else START_MONTH


def month_label(key: str, max_day: int | None, today: date) -> str:
    y, m = int(key[:4]), int(key[5:7])
    abbr = _MONTH_ABBR[m]
    is_current = (y, m) == (today.year, today.month)
    if is_current:
        shown = max_day or today.day
        if shown < 28:
            return f"{abbr} 1–{shown} prov"
        return f"{abbr} prov"
    return abbr


def parse_date(value: str) -> date | None:
    s = str(value or "").strip()
    if not s:
        return None
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d)
        except ValueError:
            return None
    return None


def is_week_tab(name: str) -> bool:
    if _WEEK_SKIP.search(name):
        return False
    if _MONTH_ROLLUP.search(str(name).strip()):
        return False
    return bool(_WEEK_KEEP.search(name))


def _norm_cat(cat: str) -> str:
    if cat == "Lab Excellence":
        return "Lab"
    if cat == "Customer Support":
        return "CRM"
    return cat


def _norm_issue(s: str) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    if not s or re.match(r"^(no issue identified|issue fixed)$", s, re.I):
        return "(no RC tagged)"
    if re.search(r"high variaence", s, re.I):
        return "High variance in report"
    if re.search(r"iso audit", s, re.I):
        return "ISO audit delay"
    if re.search(r"power issue", s, re.I):
        return "Power issue (lab internal)"
    return s


def _header_map(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows[:5]):
        joined = " ".join(row).lower()
        if "voc category" in joined and "issue identified" in joined:
            mp: dict[str, int] = {}
            for c, raw in enumerate(row):
                k = re.sub(r"_", " ", str(raw or "")).strip().lower()
                if k.startswith("voc category"):
                    mp["cat"] = c
                elif k.startswith("voc sub"):
                    mp["sub"] = c
                elif k.startswith("issue identified"):
                    mp["issue"] = c
                elif k == "date":
                    mp["date"] = c
                elif k.startswith("complaint summary"):
                    mp["summary"] = c
                elif k.startswith("complaint details"):
                    mp["details"] = c
            if "cat" in mp:
                return i, mp
    return None


def tickets_from_tab(rows: list[list[str]]) -> list[dict[str, str]]:
    found = _header_map(rows)
    if not found:
        return []
    hdr, mp = found
    out: list[dict[str, str]] = []
    for row in rows[hdr + 1 :]:
        def cell(key: str) -> str:
            i = mp.get(key)
            if i is None or i >= len(row):
                return ""
            return str(row[i] or "").strip()

        cat = cell("cat")
        sub = cell("sub")
        issue = cell("issue")
        if not cat and not sub and not issue:
            continue
        if cat.lower() in _NOT_COMPLAINT:
            continue
        dt = parse_date(cell("date"))
        if not dt or dt < date(2026, 3, 1):
            continue
        summary = cell("summary")
        details = cell("details")
        blob = f"{issue} {summary} {details}"
        cat = _norm_cat(cat)
        sub = sub or "(blank sub)"
        issue = _norm_issue(issue)
        if re.search(r"delay in reporting", sub, re.I) and _H1N1.search(blob):
            issue = "H1N1 / Influenza spike"
        if re.search(r"error in values", sub, re.I) and re.search(r"blood group", blob, re.I) and re.search(
            r"wrong|incorrect|error|mismatch|discrep|positive|negative", blob, re.I
        ):
            issue = "Blood group report error"
        if re.match(r"^sample mismatch$", sub, re.I):
            issue = "Sample interchange / barcode mismatch"
        if re.search(r"incorrect payment link|payment link was not generated", sub, re.I):
            sub = "Payment link"
            cat = "Technical"
        out.append(
            {
                "cat": cat,
                "sub": sub,
                "rc": issue,
                "month": f"{dt.year:04d}-{dt.month:02d}",
                "day": str(dt.day),
            }
        )
    return out


def classify_status(
    counts: dict[str, int],
    keys: list[str],
    last_complete: str,
    current_month: str | None = None,
) -> tuple[str, str, str]:
    """Operator trajectory vs last closed month. Open month is provisional."""
    mar = counts.get("2026-03", 0)
    apr = counts.get("2026-04", 0)
    last = counts.get(last_complete, 0)
    started = next((k for k in keys if counts.get(k, 0) > 0), keys[0])
    started_label = _MONTH_ABBR[int(started[5:7])]
    last_label = _MONTH_ABBR[int(last_complete[5:7])]
    origin = "NEW" if mar == 0 and apr == 0 else "OLD"
    prev_complete = None
    for k in keys:
        if k < last_complete:
            prev_complete = k
    prev_n = counts.get(prev_complete, 0) if prev_complete else 0
    prev_label = _MONTH_ABBR[int(prev_complete[5:7])] if prev_complete else last_label
    current_n = 0
    if current_month and current_month != last_complete:
        current_n = counts.get(current_month, 0)

    if last == 0 and current_n == 0:
        return origin, "FIXED", f"FIXED — gone in {last_label}"
    if last == 0 and current_n > 0:
        return origin, "REOPENED", "REOPENED — back in the open month"

    trough_keys = [k for k in keys if k < last_complete]
    trough = min((counts.get(k, 0) for k in trough_keys), default=0) if trough_keys else 0
    had_life = any(counts.get(k, 0) > 0 for k in keys if k < last_complete)
    if (
        had_life
        and trough <= max(1, mar // 4)
        and last >= max(3, int(max(mar, 1) * 0.7))
        and last >= max(trough * 2, 3)
    ):
        return origin, "REOPENED", "REOPENED — went quiet, came back"

    if prev_n > 0 and last > prev_n * 1.15 and (last - prev_n) >= 2:
        return origin, "RISING", f"RISING — up vs {prev_label}"

    if mar == 0 and apr == 0 and last > 0:
        return "NEW", "NEW", f"NEW from {started_label}"

    if mar > 0 and last <= mar * 0.61:
        return origin, "BETTER", "BETTER — down ≥39% vs March"
    if prev_n >= 3 and last < prev_n * 0.85:
        return origin, "BETTER", f"BETTER — down vs {prev_label}"
    return origin, "FLAT", "FLAT — not moving"


def aggregate(
    tickets: Iterable[dict[str, str]],
    today: date,
    orders_by_month: dict[str, int] | None = None,
) -> dict[str, Any]:
    keys = month_keys(today)
    last_complete = last_complete_month(today)
    current_key = f"{today.year:04d}-{today.month:02d}"
    groups: dict[tuple[str, str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    max_day: dict[str, int] = {}
    for t in tickets:
        mo = t["month"]
        if mo not in keys:
            continue
        groups[(t["cat"], t["sub"], t["rc"])][mo] += 1
        d = int(t.get("day") or 0)
        if d:
            max_day[mo] = max(max_day.get(mo, 0), d)

    heat: list[dict[str, Any]] = []
    overall_months = [0] * len(keys)
    for (cat, sub, rc), counts in groups.items():
        months = [int(counts.get(k, 0)) for k in keys]
        total = sum(months)
        if total == 0:
            continue
        for i, n in enumerate(months):
            overall_months[i] += n
        origin, status, label = classify_status(
            counts, keys, last_complete, current_month=current_key
        )
        last_i = keys.index(last_complete) if last_complete in keys else -1
        heat.append(
            {
                "cat": cat,
                "sub": sub,
                "rc": rc,
                "origin": origin,
                "status": status,
                "label": label,
                "months": months,
                "aug": months[last_i] if last_i >= 0 else 0,
                "total": total,
            }
        )
    heat.sort(key=lambda r: (-r["total"], r["cat"], r["sub"], r["rc"]))
    listed = [r for r in heat if r["total"] >= MIN_HEAT_TOTAL]
    labels = [month_label(k, max_day.get(k), today) for k in keys]
    orders_map = orders_by_month or {}
    orders = [int(orders_map.get(k) or _ORDERS_FALLBACK.get(k) or 0) for k in keys]
    cats = _chart_cats(listed, keys)
    return {
        "months": labels,
        "month_keys": keys,
        "statusOrder": _STATUS_ORDER,
        "heat": listed,
        "cats": cats,
        "colors": [
            "#5B9BD5", "#ED7D31", "#A5A5A5", "#70AD47", "#C00000",
            "#7030A0", "#FFC000", "#17A578", "#1565C0",
        ],
        "orders": orders,
        "dpmoFactor": DPMO_FACTOR,
        "overall": {"months": overall_months, "total": sum(overall_months)},
        "last_complete": last_complete,
    }


def _chart_cats(heat: list[dict[str, Any]], keys: list[str]) -> list[dict[str, Any]]:
    by_cat: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in heat:
        by_cat[r["cat"]][r["sub"]].append(r)
    out = []
    for cat, subs in by_cat.items():
        sub_list = []
        for sub, rows in subs.items():
            rows = sorted(rows, key=lambda r: -r["total"])
            series = []
            other = [0] * len(keys)
            for i, r in enumerate(rows):
                if i < 6:
                    series.append({"rc": r["rc"], "status": r["status"], "data": r["months"]})
                else:
                    for j, n in enumerate(r["months"]):
                        other[j] += n
            if any(other):
                series.append({"rc": "Other", "status": "OTHER", "data": other})
            sub_list.append({"sub": sub, "total": sum(r["total"] for r in rows), "series": series})
        sub_list.sort(key=lambda s: -s["total"])
        out.append({"cat": cat, "subs": sub_list})
    out.sort(key=lambda c: -sum(s["total"] for s in c["subs"]))
    return out


def _permission_denied(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "403" in msg or "does not have permission" in msg


def _quote_tab(title: str) -> str:
    return "'" + str(title).replace("'", "''") + "'"


def _tab_from_range(rng: str) -> str:
    left = str(rng or "").split("!", 1)[0]
    if left.startswith("'") and left.endswith("'") and len(left) >= 2:
        return left[1:-1].replace("''", "'")
    return left


def _gws_json(args: list[str], timeout: int = 120) -> Any:
    from src.workers._training_shared import gws_work_env

    result = subprocess.run(
        ["gws", *args],
        capture_output=True,
        text=True,
        env=gws_work_env(),
        timeout=timeout,
    )
    if result.returncode != 0:
        err = ((result.stderr or "") + (result.stdout or "")).strip()[:400]
        raise RuntimeError(f"gws {' '.join(args[:4])} failed rc={result.returncode}: {err}")
    raw = (result.stdout or "").strip()
    brace = raw.find("{")
    if brace < 0:
        raise RuntimeError("gws returned no JSON")
    return json.loads(raw[brace:])


def _gws_week_titles(spreadsheet_id: str) -> list[str]:
    meta = _gws_json(
        [
            "sheets",
            "spreadsheets",
            "get",
            "--params",
            json.dumps({"spreadsheetId": spreadsheet_id, "fields": "sheets.properties.title"}),
            "--format",
            "json",
        ]
    )
    titles: list[str] = []
    for sheet in meta.get("sheets", []):
        title = sheet.get("properties", {}).get("title", "")
        if is_week_tab(title):
            titles.append(title)
    return titles


def _gws_batch_tabs(spreadsheet_id: str, titles: list[str]) -> dict[str, list[list[str]]]:
    out: dict[str, list[list[str]]] = {}
    chunk = 15
    for i in range(0, len(titles), chunk):
        part = titles[i : i + chunk]
        ranges = [f"{_quote_tab(title)}!A1:X2000" for title in part]
        payload = _gws_json(
            [
                "sheets",
                "spreadsheets",
                "values",
                "batchGet",
                "--params",
                json.dumps({"spreadsheetId": spreadsheet_id, "ranges": ranges}),
                "--format",
                "json",
            ],
            timeout=180,
        )
        for value_range in payload.get("valueRanges") or []:
            title = _tab_from_range(value_range.get("range", ""))
            values = value_range.get("values") or []
            out[title] = [
                [str(cell) if cell is not None else "" for cell in (row or [])]
                for row in values
            ]
    return out


def _titles_from_meta(meta: dict[str, Any]) -> list[str]:
    return [
        sheet["properties"]["title"]
        for sheet in meta.get("sheets", [])
        if is_week_tab(sheet.get("properties", {}).get("title", ""))
    ]


def _pull_via_sa(token: str, spreadsheet_id: str) -> list[dict[str, str]]:
    from src.lib.sheets_sa_client import fetch_range, fetch_spreadsheet_meta

    titles = _titles_from_meta(fetch_spreadsheet_meta(token, spreadsheet_id))
    tickets: list[dict[str, str]] = []
    for title in titles:
        tickets.extend(tickets_from_tab(fetch_range(token, spreadsheet_id, title, "A1:X2000", timeout=90)))
    return tickets


def _pull_via_gws(spreadsheet_id: str) -> list[dict[str, str]]:
    titles = _gws_week_titles(spreadsheet_id)
    if not titles:
        raise RuntimeError("gws: no WBR week tabs visible")
    by_tab = _gws_batch_tabs(spreadsheet_id, titles)
    tickets: list[dict[str, str]] = []
    for title in titles:
        tickets.extend(tickets_from_tab(by_tab.get(title, [])))
    return tickets


def pull_wbr_tickets(token: str | None = None, spreadsheet_id: str = WBR_ID) -> list[dict[str, str]]:
    """SA REST first; Mohan's gws OAuth if the SA is missing or 403'd.

    WBR is owned by QualityLead; the dashboard SA is not a viewer. gws uses
    GWS_WORK_HOME (/opt/app-secrets/gws-work on the VPS).
    """
    if token is None:
        try:
            from src.lib.sheets_sa_client import get_sheets_token, resolve_sa_path

            if resolve_sa_path():
                token = get_sheets_token()
        except Exception as exc:
            if not _permission_denied(exc):
                raise
            log.warning("WBR SA token denied — gws fallback: %s", exc)
            token = None
    if token:
        try:
            return _pull_via_sa(token, spreadsheet_id)
        except Exception as exc:
            if not _permission_denied(exc):
                raise
            log.warning("WBR SA 403 — gws fallback: %s", exc)
    return _pull_via_gws(spreadsheet_id)


def orders_from_db(conn) -> dict[str, int]:
    sql = """
        SELECT to_char(date_trunc('month', rollup_date), 'YYYY-MM') AS mo,
               SUM(metric_value)::bigint
          FROM voc_metrics.daily_rollup
         WHERE metric_key = 'orders_count'
           AND dimension = 'overall'
           AND rollup_date >= DATE '2026-03-01'
         GROUP BY 1
         ORDER BY 1
    """
    with conn.cursor() as cur:
        cur.execute(sql)
        return {str(mo): int(n or 0) for mo, n in cur.fetchall()}
