"""History check: when this stock was this cheap before, what happened next?

Uses the same point-in-time rule as the relative-valuation table: each
month-end close is paired with the newest annual report public by then
(fiscal year end + 90 days), so no month sees results it could not have
known. "This cheap" is measured on free cash flow yield (earnings yield when
free cash flow is negative today), within 10% of today's reading or cheaper.
The outcome is the 5-year price return from each such month, annualised.

Limits, stated wherever this is shown: split-adjusted closes, dividends
excluded; months overlap, so the sample is smaller than its count; the past
is evidence, not a forecast.
"""
from __future__ import annotations

from datetime import date, timedelta
from statistics import median

import historical_multiples as hm

HORIZON_YEARS = 5
TOLERANCE = 0.10        # "as cheap": a yield at least 90% of today's
MIN_MONTHS = 6
MIN_EPISODES = 2
SINGLE_STRETCH_MONTHS = 24   # one long cheap stretch can still be shown, with a warning


def _yield_at(close, fy, key):
    m = hm.multiples_at(close, fy)
    if key == "fcf_yield":
        return m.get("fcf_yield")
    pe = m.get("pe")
    return 1 / pe if pe else None


def _fy_for(years, d):
    fy = None
    for y in years:
        if y["public"] <= d:
            fy = y
    return fy


def check(data: dict, bars: dict | None, price: float | None, hurdle: float, today: date | None = None) -> dict:
    today = today or date.today()
    years = hm.annual_rows(data)
    months = hm.month_ends(bars)
    if not years or len(months) < (HORIZON_YEARS + 2) * 12 or not price:
        return {"available": False, "reason": "Needs at least seven years of monthly prices and annual filings."}
    fy_now = _fy_for(years, today)
    if not fy_now:
        return {"available": False, "reason": "No annual report is public yet."}
    key, label = "fcf_yield", "free cash flow yield"
    now = _yield_at(price, fy_now, key)
    if now is None or now <= 0:
        key, label = "earnings_yield", "earnings yield"
        now = _yield_at(price, fy_now, key)
    if now is None or now <= 0:
        return {"available": False, "reason": "Free cash flow and earnings are both negative, so there's no cheapness "
                                              "reading to compare."}
    by_month = {(d.year, d.month): c for d, c in months}
    horizon = timedelta(days=round(365.25 * HORIZON_YEARS))
    matches, baseline, flags = [], [], []
    for d, close in months:
        if d + horizon > months[-1][0]:
            break
        fy = _fy_for(years, d)
        if not fy:
            continue
        end = d + horizon
        later = by_month.get((end.year, end.month))
        if not later:
            continue
        ret = (later / close) ** (1 / HORIZON_YEARS) - 1
        y = _yield_at(close, fy, key)
        if y is None:
            continue
        baseline.append(ret)
        cheap = y >= now * (1 - TOLERANCE)
        flags.append(cheap)
        if cheap:
            matches.append({"month": d.isoformat()[:7], "yield": y, "ret": ret})
    episodes = sum(1 for i, f in enumerate(flags) if f and (i == 0 or not flags[i - 1]))
    out = {"available": False, "metric": label, "today_yield": now, "horizon": HORIZON_YEARS,
           "months": len(matches), "episodes": episodes, "compared": len(baseline),
           "limits": "Split-adjusted closes, dividends excluded. Months overlap, so the real sample is smaller "
                     "than the count. Past returns are evidence, not a forecast."}
    one_long_stretch = episodes == 1 and len(matches) >= SINGLE_STRETCH_MONTHS
    if len(matches) < MIN_MONTHS or (episodes < MIN_EPISODES and not one_long_stretch):
        if len(matches) >= MIN_MONTHS:
            out["reason"] = (f"It was this cheap on {label} in {len(matches)} months, but all in one short stretch — "
                             f"one period isn't enough to learn from.")
        else:
            out["reason"] = (f"It has been this cheap on {label} in only {len(matches)} month(s) with five years of "
                             f"history after them — too few to learn from.")
        return out
    if one_long_stretch:
        out["limits"] = "All from one stretch of time, so treat it with extra care. " + out["limits"]
    rets = sorted(m["ret"] for m in matches)
    out.update(available=True, median=median(rets), worst=rets[0], best=rets[-1],
               hit_rate=sum(1 for r in rets if r >= hurdle) / len(rets),
               loss_rate=sum(1 for r in rets if r < 0) / len(rets),
               baseline_median=median(baseline) if baseline else None,
               first=matches[0]["month"], last=matches[-1]["month"])
    return out
