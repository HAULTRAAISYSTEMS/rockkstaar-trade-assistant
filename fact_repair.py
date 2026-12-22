"""Full-year totals that a filer tagged with a quarter-length period.

L3Harris's FY2025 10-K states revenue of $21.865B for 2025-10-04 to 2026-01-02:
the right number for the whole year under a context that covers one quarter.
Taken at face value it is rejected as "not a full year" (the latest year then
has no revenue, gross profit or margin) and, in the quarterly chart, shows up as
a $21.9B fourth quarter.

A quarter-length fact in an annual report is treated as the year only when
other filed numbers prove it, so a real fourth-quarter figure is never promoted:

  duplicate   the same period end also has a full-year fact with the same value
              (L3Harris FY2024 states $21.325B both ways): it is a copy.
  year total  the three 10-Qs' nine-month figure is smaller than it, and what is
              left over (the value less the nine months) is a plausible quarter,
              between 0.4 and 2.5 times the average of the first three.

Anything else stays rejected. Nothing here loosens a rule for a number that
cannot be shown to be the year.
"""
from __future__ import annotations

from datetime import date

ANNUAL_FORMS = ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A")
QUARTER_FORMS = ("10-Q", "10-Q/A", "6-K")


def _d(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _days(fact) -> int:
    a, b = _d(fact.get("start")), _d(fact.get("end"))
    return (b - a).days if a and b else 0


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def year_totals(facts) -> tuple[set, set]:
    """(ids of facts that are really the year, ids of facts that only copy a year).

    ``facts`` are one concept's facts in one unit. The ids are ``id(fact)``."""
    facts = [f for f in facts or [] if isinstance(f, dict) and f.get("end")]
    full = [f for f in facts if f.get("start") and 300 <= _days(f) <= 400 and _num(f.get("val")) is not None]
    ytd = [f for f in facts if f.get("form") in QUARTER_FORMS and f.get("start")
           and 240 <= _days(f) <= 290 and (_num(f.get("val")) or 0) > 0]
    repaired, copies = set(), set()
    for f in facts:
        if f.get("form") not in ANNUAL_FORMS or not f.get("start") or not 80 <= _days(f) <= 100:
            continue
        val, end = _num(f.get("val")), _d(f["end"])
        if val is None or val <= 0 or end is None:
            continue
        if any(g["end"] == f["end"] and abs(_num(g["val"]) - val) <= 0.005 * abs(val) for g in full):
            copies.add(id(f))
            continue
        nine = [y for y in ytd
                if 50 <= (end - _d(y["end"])).days <= 140 and (end - _d(y["start"])).days >= 330]
        if not nine:
            continue
        y = max(nine, key=lambda x: (x["end"], str(x.get("filed", ""))))
        avg = _num(y["val"]) / 3
        rest = val - _num(y["val"])
        if 0.4 * avg <= rest <= 2.5 * avg:
            repaired.add(id(f))
    return repaired, copies
