"""VOC-verified painful-prick bucketing — VPP numerator for the trainer-incentive tab.

Pure logic, no I/O — so it's unit-testable. The sheet READ + the SnowflakeClient
live in `scripts/build_wbr_trainer_incentives.py` (which runs at import); this module
holds only the classification/derivation/bucketing that must be correct.

Definition (locked, probed live 2026-07-06 against VoC sheet 1hTC "Customer VOC"):
- painful = `Issue Identified` (col 20) IN ('Painful prick','Hematoma')
- exclude `VOC Category` (col 17) == 'Not A Complaint' (defensive; 0 live rows hit it)
- city = prefix of `Request ID` (col 4), NOT the City col (50% empty for these rows);
  DEL folds to GGN
- date = `Date` (col 0), dd/mm/yyyy

See docs/voc-sheet-schema.md + chunk:25897 (VOC-vs-NPS painful split).
"""

from __future__ import annotations

from datetime import date

# Matched case-insensitively (see is_painful_complaint) — VoC sheet is
# human-entered; adversarial-verify 2026-07-06 flagged casing variants
# ('painful prick', 'not a complaint') silently mis-counting.
PAINFUL_ISSUES = {"painful prick", "hematoma"}
NOT_A_COMPLAINT = "not a complaint"
CITY_PREFIXES = ("BLR", "HYD", "MUM", "NOA", "GGN", "PNQ", "DEL")  # DEL last; folded to GGN. PNQ live since ~Jul 2026.

# Column indexes in the Customer VOC tab (A2:AB read → 0-based within row).
COL_DATE = 0
COL_REQUEST_ID = 4
COL_VOC_CATEGORY = 17
COL_ISSUE_IDENTIFIED = 20


def city_from_request_id(rid: str | None) -> str | None:
    """BLR1000655 → 'BLR'; DEL1006952 → 'GGN' (fold). None if no known prefix."""
    rid = (rid or "").strip().upper()
    for p in CITY_PREFIXES:
        if rid.startswith(p):
            return "GGN" if p == "DEL" else p
    return None


def parse_voc_date(s: str | None) -> date | None:
    """'01/09/2025, 01:05 pm' → date(2025, 9, 1). None if unparseable."""
    s = (s or "").split(",")[0].strip()
    try:
        d, m, y = s.split("/")
        return date(int(y), int(m), int(d))
    except (ValueError, TypeError):
        return None


def is_painful_complaint(issue: str | None, voc_category: str | None) -> bool:
    """True iff this row is a VOC-verified painful/hematoma complaint.

    Case-insensitive: the VoC sheet is human-entered, so 'painful prick' /
    'PAINFUL PRICK' must count and 'not a complaint' must still be excluded.
    """
    return (issue or "").strip().lower() in PAINFUL_ISSUES and (voc_category or "").strip().lower() != NOT_A_COMPLAINT


def is_hematoma_complaint(issue: str | None, voc_category: str | None) -> bool:
    """True iff this row is a VOC-verified HEMATOMA complaint (subset of
    is_painful_complaint). Same casing + 'Not A Complaint' rules. Used by the
    WBR 'Hematoma/1000' rows — hematoma has NO structured warehouse column
    (confirmed 2026-07-06), so the VoC sheet is the only system source."""
    return (issue or "").strip().lower() == "hematoma" and (voc_category or "").strip().lower() != NOT_A_COMPLAINT


def bucket_painful(
    rows: list[list[str]], periods: list[tuple[date, date]]
) -> tuple[dict[tuple[str, str], int], dict[str, int]]:
    return bucket_complaints(rows, periods, is_painful_complaint)


def bucket_complaints(
    rows: list[list[str]],
    periods: list[tuple[date, date]],
    predicate=is_painful_complaint,
) -> tuple[dict[tuple[str, str], int], dict[str, int]]:
    """Returns (counts, dropped) where
      counts  = {(city, period_start_iso): painful_count}
      dropped = {'no_city': n, 'no_date': n, 'out_of_range': n}

    A painful row that can't be bucketed is COUNTED into `dropped` (not silently
    swallowed) so the caller can log it — adversarial-verify 2026-07-06 flagged
    that an empty Request ID or bad date drops a real complaint with zero audit
    trail, silently understating a city's VPP. `out_of_range` is expected
    (pre-Dec-2025 complaints); no_city / no_date are the ones to watch.
    """

    def g(r: list[str], i: int) -> str:
        return r[i].strip() if len(r) > i and r[i] else ""

    counts: dict[tuple[str, str], int] = {}
    dropped = {"no_city": 0, "no_date": 0, "out_of_range": 0}
    for r in rows:
        if not predicate(g(r, COL_ISSUE_IDENTIFIED), g(r, COL_VOC_CATEGORY)):
            continue
        city = city_from_request_id(g(r, COL_REQUEST_ID))
        d = parse_voc_date(g(r, COL_DATE))
        if not city:
            dropped["no_city"] += 1
            continue
        if not d:
            dropped["no_date"] += 1
            continue
        placed = False
        for ps, pe in periods:
            if ps <= d <= pe:
                key = (city, ps.isoformat())
                counts[key] = counts.get(key, 0) + 1
                placed = True
                break
        if not placed:
            dropped["out_of_range"] += 1
    return counts, dropped
