"""A company against its own valuation history — relative valuation.

P/E, price / free cash flow, EV/EBITDA, EV/EBIT, EV/sales and free cash flow
yield at every month-end over up to ten years, each computed only from the
annual figures that were public on that date (fiscal year end + 90 days, the
10-K deadline for the largest filers is 60 days and 90 for the smallest), so a
month in 2019 is never priced on numbers filed in 2020.

This is *relative* valuation: it says whether a stock is cheap or dear by its
own standards, not what the business is worth. A company that was always
overpriced stays overpriced at its median.

Months where a multiple is economically meaningless (a loss for P/E, negative
EBITDA for EV/EBITDA …) are left out and counted, never forced into a number.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from math import isfinite
from statistics import median

FILING_LAG_DAYS = 90
WINDOWS = (3, 5, 10)

METRICS = (
    # key, label, kind ("mult" lower = cheaper / "yield" higher = cheaper)
    ("pe", "P/E", "mult"),
    ("pfcf", "Price / free cash flow", "mult"),
    ("ev_ebitda", "EV / EBITDA", "mult"),
    ("ev_ebit", "EV / EBIT", "mult"),
    ("ev_sales", "EV / sales", "mult"),
    ("fcf_yield", "Free cash flow yield", "yield"),
)
LABELS = {k: lbl for k, lbl, _ in METRICS}
KIND = {k: kind for k, _, kind in METRICS}
WHY_EXCLUDED = {
    "pe": "a loss year (P/E has no meaning below zero)",
    "pfcf": "negative free cash flow",
    "ev_ebitda": "negative EBITDA or no depreciation figure",
    "ev_ebit": "an operating loss",
    "ev_sales": "no sales figure",
    "fcf_yield": "missing cash-flow figures",
}


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x) else None


def _d(s) -> date | None:
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _quantile(vals: list[float], q: float) -> float:
    v = sorted(vals)
    if len(v) == 1:
        return v[0]
    pos = (len(v) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def annual_rows(data: dict) -> list[dict]:
    """Fiscal years with the inputs every multiple needs, oldest first, each
    stamped with the date its figures became public."""
    out = []
    for r in (data or {}).get("business_history") or []:
        end = _d(r.get("period_end"))
        if not end:
            continue
        cfo, capex = _num(r.get("cfo")), _num(r.get("capex"))
        oi, da = _num(r.get("operating_income")), _num(r.get("da"))
        out.append({
            "end": end, "public": end + timedelta(days=FILING_LAG_DAYS),
            "revenue": _num(r.get("revenue")), "net_income": _num(r.get("net_income")),
            "fcf": (cfo - abs(capex)) if cfo is not None and capex is not None else None,
            "ebit": oi, "ebitda": (oi + abs(da)) if oi is not None and da is not None else None,
            "shares": _num(r.get("diluted_shares")), "debt": _num(r.get("debt")), "cash": _num(r.get("cash")),
        })
    out.sort(key=lambda r: r["end"])
    return out


def month_ends(bars: dict | None) -> list[tuple[date, float]]:
    """(month, close) for the last close in each calendar month."""
    b = bars or {}
    last: dict[tuple[int, int], tuple[date, float]] = {}
    for t, c in zip(b.get("timestamps") or [], b.get("closes") or []):
        c = _num(c)
        if not c or c <= 0:
            continue
        # Price history is optional. Skip only the bad pair, keeping the
        # remaining closes aligned with their own trading dates.
        try:
            if isinstance(t, bool):
                continue
            d = datetime.fromtimestamp(int(t), timezone.utc).date()
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        last[(d.year, d.month)] = (d, c)
    return [last[k] for k in sorted(last)]


def multiples_at(price: float, fy: dict) -> dict:
    """Every multiple at one price on one fiscal year's figures. None where
    the inputs are missing or the multiple is economically meaningless."""
    out = {k: None for k in LABELS}
    shares = fy.get("shares")
    if not shares or shares <= 0 or not price:
        return out
    cap = price * shares
    ni, fcf, rev = fy.get("net_income"), fy.get("fcf"), fy.get("revenue")
    ebit, ebitda = fy.get("ebit"), fy.get("ebitda")
    out["pe"] = cap / ni if ni and ni > 0 else None
    out["pfcf"] = cap / fcf if fcf and fcf > 0 else None
    out["fcf_yield"] = fcf / cap if fcf is not None else None
    if fy.get("debt") is not None and fy.get("cash") is not None:
        ev = cap + fy["debt"] - fy["cash"]
        out["ev_sales"] = ev / rev if rev and rev > 0 and ev > 0 else None
        out["ev_ebit"] = ev / ebit if ebit and ebit > 0 and ev > 0 else None
        out["ev_ebitda"] = ev / ebitda if ebitda and ebitda > 0 and ev > 0 else None
    return out


def build(data: dict, bars: dict | None, price: float | None = None, today: date | None = None) -> dict:
    """The company's multiples today against its own 3-, 5- and 10-year history."""
    today = today or date.today()
    years = annual_rows(data)
    months = month_ends(bars)
    if not years or len(months) < 24:
        return {"available": False,
                "reason": "Needs annual filings and at least two years of month-end prices."}
    series: dict[str, list[tuple[date, float]]] = {k: [] for k in LABELS}
    skipped: dict[str, int] = {k: 0 for k in LABELS}
    covered = 0
    for d, close in months:
        fy = None
        for y in years:
            if y["public"] <= d:
                fy = y                 # the newest year public on that date
        if not fy:
            continue
        covered += 1
        for k, v in multiples_at(close, fy).items():
            if v is None:
                skipped[k] += 1
            else:
                series[k].append((d, v))
    # Today: today's price on the newest annual report already public — the
    # same rule as every month above, so the comparison is like for like.
    live = _num(price) or (months[-1][1] if months else None)
    fy_now = None
    for y in years:
        if y["public"] <= today:
            fy_now = y
    today_vals = multiples_at(live, fy_now) if fy_now and live else {k: None for k in LABELS}
    rows = []
    for k, label, kind in METRICS:
        row = {"key": k, "label": label, "kind": kind, "today": today_vals.get(k),
               "today_fmt": _fmt(k, today_vals.get(k)), "windows": [], "excluded": skipped[k],
               "why_excluded": WHY_EXCLUDED[k] if skipped[k] else ""}
        for w in WINDOWS:
            start = today - timedelta(days=round(365.25 * w))
            vals = [v for d, v in series[k] if d >= start]
            span = [d for d, _ in months if d >= start]
            # A window needs most of its months; a 10-year window built from
            # six years of data would be mislabeled.
            if len(vals) < 12 or not span or (span[0] - start).days > 200:
                row["windows"].append({"years": w, "available": False})
                continue
            med = median(vals)
            t = row["today"]
            rank = (sum(1 for v in vals if v < t) / len(vals)) if t is not None else None
            if rank is not None and kind == "yield":
                rank = 1 - rank            # a high yield is cheap: show it as a low rank
            row["windows"].append({
                "years": w, "available": True, "n": len(vals), "median": med, "median_fmt": _fmt(k, med),
                "low": _quantile(vals, .15), "high": _quantile(vals, .85),
                "low_fmt": _fmt(k, _quantile(vals, .15)), "high_fmt": _fmt(k, _quantile(vals, .85)),
                "rank": rank, "rank_fmt": _ordinal(round(rank * 100)) if rank is not None else "—",
                "word": _word(rank),
            })
        rows.append(row)
    return {"available": any(w["available"] for r in rows for w in r["windows"]),
            "rows": rows, "months": covered,
            "basis": (f"month-end closes; each month uses the newest annual report public by then "
                      f"(fiscal year end + {FILING_LAG_DAYS} days)"),
            "today_basis": (f"today's price on the FY{fy_now['end'].year} annual report" if fy_now else ""),
            "label": "Relative valuation — cheap or dear by its own history, not what the business is worth"}


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _word(rank: float | None) -> str:
    if rank is None:
        return ""
    if rank <= .15:
        return "cheap by its own standards"
    if rank <= .40:
        return "below its usual"
    if rank <= .60:
        return "about usual"
    if rank <= .85:
        return "above its usual"
    return "dear by its own standards"


def _fmt(key: str, v: float | None) -> str:
    if v is None:
        return "—"
    if key == "fcf_yield":
        return f"{v * 100:.1f}%"
    return f"{v:.1f}x"
