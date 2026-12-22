"""Long fiscal-year history helpers: split-adjusted share counts and TTM.

The Research page's 20-year track record needs two things a single 10-K
can't give it:

1. Share counts for every year on ONE basis. A 10-K restates its own three
   years after a split, but older reports keep their pre-split counts, so a
   20-year series spliced from many reports mixes bases (Tesla split 5-for-1
   in 2020 and 3-for-1 in 2022). The old code avoided that by using only the
   newest report — three years — which is why free cash flow per share was
   blank before 2023. ``split_normalize`` chains the reports instead: each
   older report is scaled by the ratio between its figures and the newer
   report's figures for the years they both cover.

2. The year in progress. A fiscal year has no 10-K until it ends (Tesla's
   2026 10-K arrives about February 2027), so the table shows the trailing
   twelve months from the latest 10-Q: last fiscal year + this year to date
   − the same stretch last year.
"""
from __future__ import annotations

from datetime import date, datetime

import fact_repair

_ANNUAL_FORMS = ("10-K", "20-F", "40-F")
_QUARTER_FORMS = ("10-Q",)


def _d(s) -> date | None:
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _days(f: dict) -> int:
    a, b = _d(f.get("start")), _d(f.get("end"))
    return (b - a).days if a and b else 0


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _snap(factor: float) -> float:
    """Treat near-1 as no change; snap near-whole split ratios (5.02 → 5)."""
    if abs(factor - 1) < 0.04:
        return 1.0
    for nice in (1.5, 2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 40, 50, 100):
        for r in (nice, 1 / nice):
            if abs(factor / r - 1) < 0.04:
                return r
    return factor


def split_normalize(facts: list[dict]) -> dict[str, float]:
    """Full-year share counts from every annual report, on today's basis.

    facts: raw XBRL facts (end, val, accn, filed, form, start). Newest report
    wins for each year; each older report is scaled by the median ratio over
    the years it shares with the reports already used. A report sharing no
    year with newer ones can't be put on the same basis and is left out
    rather than guessed.
    """
    reports: dict[str, dict] = {}
    for f in facts or []:
        if f.get("form") not in _ANNUAL_FORMS or not f.get("end") or not isinstance(f.get("val"), (int, float)):
            continue
        if "start" in f and not 300 <= _days(f) <= 400:
            continue
        if f["val"] <= 0:
            continue
        r = reports.setdefault(str(f.get("accn") or f.get("filed")), {"filed": str(f.get("filed", "")), "vals": {}})
        r["vals"][f["end"]] = float(f["val"])
    out: dict[str, float] = {}
    for r in sorted(reports.values(), key=lambda r: r["filed"], reverse=True):
        shared = [e for e in r["vals"] if e in out]
        if not out:
            factor = 1.0
        elif shared:
            factor = _snap(_median([out[e] / r["vals"][e] for e in shared]))
        else:
            continue
        for end, val in r["vals"].items():
            out.setdefault(end, val * factor)
    return out


def ttm(facts: list[dict], fy_end: str | None, fy_val: float | None) -> dict | None:
    """Trailing twelve months from the newest 10-Q after the last fiscal year.

    TTM = last fiscal year + year-to-date − the same year-to-date a year
    earlier, both year-to-date figures taken from that one 10-Q. Returns
    {"end", "val", "months"} or None when there's no newer quarter.
    """
    fy = _d(fy_end)
    if not fy or not isinstance(fy_val, (int, float)):
        return None
    qs = [f for f in facts or [] if f.get("form") in _QUARTER_FORMS and isinstance(f.get("val"), (int, float))
          and _d(f.get("start")) and _d(f.get("end"))]
    cur = [f for f in qs if _d(f["end"]) > fy and 0 < (_d(f["start"]) - fy).days <= 10 and 80 <= _days(f) <= 290]
    if not cur:
        return None
    c = max(cur, key=lambda f: (f["end"], str(f.get("filed", ""))))
    ce, cs = _d(c["end"]), _d(c["start"])
    prior = [f for f in qs if abs((ce - _d(f["end"])).days - 365) <= 10 and abs((cs - _d(f["start"])).days - 365) <= 10]
    if not prior:
        return None
    same = [f for f in prior if f.get("accn") == c.get("accn")]
    p = max(same or prior, key=lambda f: str(f.get("filed", "")))
    return {"end": c["end"], "val": fy_val + c["val"] - p["val"], "months": round(_days(c) / 30.4)}


def latest_quarter_shares(facts: list[dict], fy_end: str | None) -> float | None:
    """Diluted weighted shares for the newest year-to-date 10-Q period."""
    fy = _d(fy_end)
    qs = [f for f in facts or [] if f.get("form") in _QUARTER_FORMS and isinstance(f.get("val"), (int, float))
          and f["val"] > 0 and _d(f.get("end")) and (not fy or _d(f["end"]) > fy)]
    if not qs:
        return None
    return float(max(qs, key=lambda f: (f["end"], _days(f), str(f.get("filed", ""))))["val"])


def quarterly(facts: list[dict], annual: dict | None = None, n: int = 12) -> list[dict]:
    """Single-quarter values, newest first, for year-over-year dots.

    Three-month facts from 10-Qs and 10-Ks (newest filing wins). A fourth
    quarter is rarely tagged on its own, so when a fiscal year's three other
    quarters are known it is derived as the year less those three, and marked.
    """
    q: dict[str, dict] = {}
    # A 10-K can carry the whole year under a three-month period; that is not a quarter.
    _year, _copy = fact_repair.year_totals(facts)
    for f in facts or []:
        if f.get("form") not in _QUARTER_FORMS + _ANNUAL_FORMS or not isinstance(f.get("val"), (int, float)):
            continue
        if not 80 <= _days(f) <= 100:
            continue
        if id(f) in _year or id(f) in _copy:
            continue
        cur = q.get(f["end"])
        if cur is None or str(f.get("filed", "")) > str(cur.get("filed", "")):
            q[f["end"]] = {"end": f["end"], "val": float(f["val"]), "filed": str(f.get("filed", "")), "derived": False}
    for fy_end, total in (annual or {}).items():
        fy = _d(fy_end)
        if not fy or not isinstance(total, (int, float)) or fy_end in q:
            continue
        inside = [v for e, v in q.items() if _d(e) and 0 < (fy - _d(e)).days < 300]
        if len(inside) == 3:
            q[fy_end] = {"end": fy_end, "val": float(total) - sum(v["val"] for v in inside), "filed": "", "derived": True}
    out = sorted(q.values(), key=lambda v: v["end"], reverse=True)[:n]
    return [{"end": v["end"], "val": v["val"], "derived": v["derived"]} for v in out]
