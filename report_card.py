"""The Company Report Card: is it growing, is it a good company, at what price.

Two questions every stock page should answer at a glance, from the SEC
filings the app already reads:

  1. Growth streaks  — revenue, earnings per share and free cash flow per
     share: years up out of the last ten, 3/5/10-year growth rates, and the
     last eight quarters against the same quarter a year earlier.
  2. Quality grade   — A to F from six checks that separate durable
     businesses from ordinary ones: return on invested capital, gross-margin
     stability, cash conversion, debt, dilution and growth consistency.
  3. Company vs price — the grade crossed with the price zone, because a
     great company can still be a bad buy.
  4. Red flags       — receivables outrunning sales, margins shrinking three
     years running, debt outrunning profit, share count rising >3% a year,
     profit that never turns into cash.
  5. Study mode      — every number carries what it means and what good
     looks like (LEARN), for reading the card while learning.
  6. Peers           — the same quality yardsticks for up to five industry
     peers (Finnhub metrics, cached), so "good" has something to compare to.

Every check states what it used. A check without the data says so and is
left out of the grade rather than counted as a pass or a fail.
"""
from __future__ import annotations

import logging
import math
import industry_rubric
import financial_consistency as consistency
from mcff_periods import years_between
from datetime import datetime

logger = logging.getLogger(__name__)

# Share count change per year inside ±0.5% reads as flat everywhere on the card.
_FLAT_SHARES = 0.005

GRADE_BANDS = ((0.85, "A"), (0.70, "B"), (0.55, "C"), (0.40, "D"), (0.0, "F"))
MIN_CHECKS = 4

LEARN = {
    "revenue": ("Sales — the top line. A business that can't grow sales can only grow profit by cutting.",
                "Up most years; 10%+ a year is strong for a large company."),
    "eps": ("Earnings per share — profit divided by shares. What each share actually earned.",
            "Rising with sales, not faster only because of buybacks or one-offs."),
    "fcf_ps": ("Free cash flow per share — cash from operations minus capital spending, per share. The cash owners could take out.",
               "Positive and rising; close to or above earnings per share."),
    "roic": ("Return on invested capital — profit after tax for every $1 of debt and equity the business uses.",
             "Above 15% for years = a business with an edge (Visa ~30%, an average company ~8–10%)."),
    "margins": ("Gross margin — the share of each sales dollar left after making the product. Stable or rising means pricing power.",
                "Steady within a few points for five years; a slide means competition is biting."),
    "cash": ("Cash conversion — free cash flow ÷ net income over five years. Profit is an opinion; cash is a fact.",
             "Near 1× or higher. Persistently under ~0.6× deserves a look at receivables and capital spending."),
    "debt": ("Net debt ÷ free cash flow — years of cash flow to pay off debt after cash on hand.",
             "Net cash, or under 3 years. Over 5 is a heavy load when sales slow."),
    "dilution": ("Share count change per year. New shares split the company into more slices.",
                 "Flat or falling (buybacks). Rising over 2–3% a year quietly cuts your share."),
    "consistency": ("How many of the last ten years sales grew.",
                    "8+ of 10 = a steady grower; under 5 = cyclical or struggling."),
    "shares": ("Shares outstanding — how many slices the company is cut into. Diluted shares also count options and convertibles that could become shares.",
               "Flat or falling over the years (buybacks). Rising 2%+ a year means each share owns less of the company."),
    "roe": ("Return on equity — profit for every $1 of shareholders' money. For banks and insurers this replaces return on capital, because borrowed money (deposits, reserves) is their raw material.",
            "12%+ for years is a strong bank (JPM ~17%); under 8% barely covers its cost of capital."),
    "capital": ("Capital cushion — shareholders' equity ÷ total assets. How much loss a lender can absorb before depositors and lenders are at risk.",
                "About 8–12% for a large bank; under 6% is thin."),
    "book": ("Book value per share — equity divided by shares. A bank compounding it year after year is building real value.",
             "Up most years; buybacks below book value help it grow."),
    "efficiency": ("Efficiency ratio — operating costs ÷ revenue. How many cents a bank spends to earn each dollar.",
                   "Lower is better and should hold or fall over time. Big banks run ~55–60%; card lenders run higher because rewards count as costs."),
    "credit": ("Credit costs — money set aside for bad loans (provisions) ÷ revenue. The first place trouble in a loan book shows up.",
               "Close to the bank's own normal. A jump well above it means losses are rising."),
    "nim": ("Net interest margin — interest earned minus interest paid, as a share of assets. A bank's core spread.",
            "Steady or rising. A squeeze means deposits are getting expensive or loans are repricing lower."),
    "deposits": ("Deposits — customers' money, a bank's cheapest funding. Runs on deposits sank SVB in 2023.",
                 "Stable or growing year to year."),
    "quarters": ("Each dot is a quarter against the same quarter a year earlier — seasonality cancels out.",
                 "Mostly green. A run of red often shows up here before the yearly numbers."),
}


# --- helpers -------------------------------------------------------------------

def _num(x):
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else None


def _cagr(new, old, years):
    if new is None or old is None or old <= 0 or new <= 0 or years <= 0:
        return None
    return (new / old) ** (1 / years) - 1


def _pct(x, signed=True, digits=0):
    if x is None:
        return "—"
    return f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"


def _year(end):
    return str(end)[:4]


# --- 1. growth -------------------------------------------------------------------

def _history_as_long(data: dict) -> list[dict]:
    """The 5-year scorecard rows in the 20-year history's shape.

    When the SEC was busy the fundamentals fall back to other providers and
    carry no 20-year history; the scorecard's own five years still answer
    most of the report card instead of 'not enough history'."""
    shares = ((data.get("capital") or {}).get("diluted_shares") or [])
    out = []
    for i, h in enumerate(data.get("history") or []):
        if not isinstance(h, dict) or not h.get("period_end"):
            continue
        rev = _num(h.get("revenue_num"))
        gm = _num(h.get("gross_margin_num"))
        gm = gm / 100 if h.get("ratio_unit") != "ratio" and gm is not None and abs(gm) > 1.5 else gm
        cfo, capex = _num(h.get("cfo_num")), _num(h.get("capex_num"))
        fcf = _num(h.get("fcf_num"))
        # Preserve a directly supplied FCF total without inventing CFO or capex.
        out.append({"period_end": h["period_end"], "revenue": rev, "net_income": _num(h.get("net_income_num")),
                    "cfo": cfo, "capex": capex, "fcf": fcf,
                    "diluted_shares": _num(shares[i]) if i < len(shares) else None,
                    "gross_profit": rev * gm if rev is not None and gm is not None else None,
                    "receivables": None, "debt": None})
    return out


def yearly_series(data: dict) -> dict:
    """{metric: [(end, value)] oldest→newest} from the 20-year SEC history,
    or the 5-year scorecard when the long history didn't load."""
    data = consistency.masked(data)
    long_rows = [r for r in (data.get("business_history") or []) if isinstance(r, dict) and r.get("period_end")]
    rows = sorted(long_rows or _history_as_long(data), key=lambda r: r["period_end"])
    out = {"revenue": [], "eps": [], "fcf_ps": [], "net_income": [], "fcf": [], "shares": [],
           "gross_margin": [], "receivables": [], "debt": [], "income_tax": []}
    for r in rows:
        end = r["period_end"]
        rev, ni = _num(r.get("revenue")), _num(r.get("net_income"))
        cfo, capex, sh = _num(r.get("cfo")), _num(r.get("capex")), _num(r.get("diluted_shares"))
        fcf = cfo - abs(capex) if cfo is not None and capex is not None else _num(r.get("fcf")) if not long_rows else None
        out["revenue"].append((end, rev))
        out["net_income"].append((end, ni))
        out["fcf"].append((end, fcf))
        out["shares"].append((end, sh))
        out["eps"].append((end, ni / sh if ni is not None and sh else None))
        out["fcf_ps"].append((end, fcf / sh if fcf is not None and sh else None))
        gp = _num(r.get("gross_profit"))
        out["gross_margin"].append((end, gp / rev if gp is not None and rev else None))
        out["receivables"].append((end, _num(r.get("receivables"))))
        out["debt"].append((end, _num(r.get("debt"))))
        out["income_tax"].append((end, _num(r.get("income_tax"))))
    return out


def tax_benefit_years(ys: dict) -> dict:
    """{year: benefit} for years where a tax benefit made up more than a
    fifth of net income — profit and EPS that year aren't from operations."""
    ni = {_year(e): v for e, v in ys["net_income"] if v is not None}
    out = {}
    for e, t in ys.get("income_tax") or []:
        y = _year(e)
        if t is not None and t < 0 and ni.get(y) and ni[y] > 0 and -t > 0.2 * ni[y]:
            out[y] = -t
    return out


def _eps_tax_note(ys: dict, eps: dict, cur: str | None = None) -> str | None:
    """Plain-language caveat when the latest year's EPS jump rides on a tax benefit."""
    if not eps.get("available"):
        return None
    tb = tax_benefit_years(ys)
    last = eps.get("last")
    if last not in tb:
        return None
    ni = dict((_year(e), v) for e, v in ys["net_income"] if v is not None)
    sh = dict((_year(e), v) for e, v in ys["shares"] if v)
    prev = str(int(last) - 1)
    note = f"FY{last} includes a {_money(tb[last], cur)} one-time tax benefit"
    if ni.get(prev) and sh.get(prev) and sh.get(last) and ni[prev] > 0 and prev not in tb:
        adj = (ni[last] - tb[last]) / sh[last]
        note += f"; without it EPS grew about {_pct(adj / (ni[prev] / sh[prev]) - 1)}, not {eps.get('yoy_fmt')}"
    return note + "."


def streak(series: list[tuple]) -> dict:
    """Years up of the last ten comparisons, growth rates, latest change."""
    vals = [(e, v) for e, v in series if v is not None]
    if len(vals) < 2:
        return {"available": False}
    by_year = {int(_year(e)): v for e, v in vals}
    ly = int(_year(vals[-1][0]))
    # Only back-to-back fiscal years count; a gap in the filings is not a step.
    pairs = [(by_year[y - 1], by_year[y]) for y in range(ly - 9, ly + 1) if y in by_year and y - 1 in by_year]
    if not pairs:
        return {"available": False}
    ups = sum(1 for a, b in pairs if b > a)
    last = vals[-1][1]

    def back(n):
        return _cagr(last, by_year.get(ly - n), n)
    prev = by_year.get(ly - 1)
    yoy = (last / prev - 1) if prev and prev > 0 and last is not None else None
    c3, c5, c10 = back(3), back(5), back(10)
    if len(pairs) >= 5 and ups >= 0.8 * len(pairs) and (c5 if c5 is not None else c3 or 0) > 0.05 and (c3 is None or c3 > 0):
        label, tone = "Consistent grower", "good"
    elif (c5 if c5 is not None else c3 if c3 is not None else -1) > 0 and ups >= len(pairs) / 2:
        label, tone = "Growing", "good"
    elif (c3 if c3 is not None else 0) < 0 and ups < len(pairs) / 2:
        label, tone = "Shrinking", "bad"
    elif c3 is None and c5 is None and last is not None and last > 0 and ups >= 0.75 * len(pairs):
        # Growth rates need a positive starting year. A company that went from
        # a loss to a profit and rose every year since has no CAGR, but it is
        # plainly not "up and down" (GEV FY2022–FY2025: 3 of 3 years up).
        label, tone = "Improving", "good"
    else:
        label, tone = "Up and down", "mid"
    return {"available": True, "ups": ups, "of": len(pairs), "cagr3": c3, "cagr5": c5, "cagr10": c10, "yoy": yoy,
            "cagr3_fmt": _pct(c3, digits=1), "cagr5_fmt": _pct(c5, digits=1), "cagr10_fmt": _pct(c10, digits=1),
            "yoy_fmt": _pct(yoy, digits=1), "label": label, "tone": tone,
            "first": _year(vals[0][0]), "last": _year(vals[-1][0]),
            "spark": [{"year": _year(e), "v": v} for e, v in vals[-10:]],
            "negative_now": last is not None and last <= 0}


def quarter_dots(q: list[dict] | None, n: int = 8) -> list[dict]:
    """Each of the last n quarters against the same quarter a year earlier."""
    by_end = {x["end"]: x for x in q or [] if x.get("end")}
    out = []
    for x in sorted(by_end.values(), key=lambda v: v["end"], reverse=True):
        try:
            d = datetime.strptime(x["end"][:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        prior = next((p for e, p in by_end.items()
                      if abs((d - datetime.strptime(e[:10], "%Y-%m-%d").date()).days - 365) <= 20), None)
        if not prior:
            continue
        a, b = x["val"], prior["val"]
        chg = (a / b - 1) if b and b > 0 else None
        up = a > b
        out.append({"end": x["end"], "label": _qlabel(d), "up": up, "change": chg,
                    "change_fmt": _pct(chg, digits=0) if chg is not None else ("turned positive" if up else "lower"),
                    "derived": bool(x.get("derived") or prior.get("derived"))})
        if len(out) >= n:
            break
    return list(reversed(out))


def _qlabel(d):
    return f"{d.strftime('%b')} '{d.strftime('%y')}"


# --- shares -------------------------------------------------------------------------

def _with_market_cap(shares: dict, data: dict | None, zone: dict | None) -> dict:
    """Market value: today's price × shares outstanding from the newest filing's
    cover page (every share class). Left out when either is missing."""
    data = data or {}
    price = (zone or {}).get("price")
    if not isinstance(price, (int, float)) or price <= 0:
        price = (data.get("valuation") or {}).get("price")
    now = (shares or {}).get("now")
    if not shares.get("available") or not isinstance(price, (int, float)) or price <= 0 or not now:
        return shares
    cur = data.get("currency") or "USD"
    if cur != "USD":
        # A US-listed ADS price over home-market shares (SKHY) isn't one company's value.
        return shares
    cap = price * now
    band = next(label for floor, label in [(200e9, "Mega cap"), (10e9, "Large cap"), (2e9, "Mid cap"),
                                           (300e6, "Small cap"), (50e6, "Micro cap"), (0, "Nano cap")] if cap >= floor)
    return dict(shares, market_cap=cap, market_cap_fmt=_money(cap, cur), market_cap_band=band,
                market_cap_note=f"${price:,.2f} × {shares.get('now_fmt')} shares" + (f" · {band}" if band else ""))


def shares_block(data: dict, ys: dict) -> dict:
    """How many shares exist and whether the count is shrinking (buybacks) or
    growing (dilution). Cover-page shares outstanding for "now"; diluted
    weighted-average shares by year (split-adjusted) for the trend."""
    cover = (data or {}).get("shares_outstanding") or {}
    series = [(e, v) for e, v in ys["shares"] if v]
    out = {"available": bool(cover.get("value") or series)}
    if not out["available"]:
        return {"available": False, "text": "Share counts aren't in the filings the app can read."}
    if cover.get("value"):
        out.update(now=cover["value"], now_fmt=_count(cover["value"]), as_of=cover.get("as_of"),
                   classes=cover.get("classes") or 1)
    if series:
        last = series[-1]
        by_year = {int(_year(e)): v for e, v in series}
        ly = int(_year(last[0]))

        def chg(n):
            old = by_year.get(ly - n)
            return _cagr(last[1], old, n) if old else None
        c1, c5, c10 = chg(1), chg(5), chg(10)
        # Judge the trend over the same window the "Not diluting owners" check
        # uses (up to five years). Reading one year here while the check read
        # three put "Buying back shares" over "Share count rising" on GEV.
        span = min(5, max((ly - y for y in by_year), default=0))
        ref = c5 if c5 is not None else (chg(span) if span >= 2 else c1)
        if ref is None:
            verdict, tone = "Not enough years to tell", "mid"
        elif ref < -_FLAT_SHARES:
            verdict, tone = "Buying back shares", "good"
        elif ref <= _FLAT_SHARES:
            verdict, tone = "Share count flat", "good"
        elif ref <= 0.02:
            verdict, tone = "Slow dilution", "mid"
        else:
            verdict, tone = "Diluting owners", "bad"
        total = (last[1] / by_year[ly - 10] - 1) if by_year.get(ly - 10) else None
        jump = new_shares_since_annual(data, ys)
        if jump:
            verdict, tone = f"New shares since FY{jump['year']} ({_pct(jump['change'], digits=1)})", "bad" if jump["change"] > 0.06 else "mid"
        out.update(diluted=last[1], diluted_fmt=_count(last[1]), diluted_year=_year(last[0]),
                   chg1_fmt=_pct(c1, digits=1), chg5_fmt=_pct(c5, digits=1) + ("/yr" if c5 is not None else ""),
                   chg10_fmt=_pct(c10, digits=1) + ("/yr" if c10 is not None else ""),
                   total10_fmt=_pct(total, digits=0) if total is not None else "—",
                   verdict=verdict, tone=tone,
                   spark=[{"year": _year(e), "v": v} for e, v in series[-12:]])
    return out


_CUR = {"USD": "$"}


def _money(n, cur: str | None = None):
    """$1.2B for dollars; 'KRW 20.0T' for anything else, so won never read as dollars."""
    if n is None:
        return "—"
    cur = (cur or "USD").upper()
    pre, suf = (_CUR[cur], "") if cur in _CUR else ("", f" {cur}")
    a = abs(n)
    body = (f"{n / 1e12:.1f}T" if a >= 1e12 else f"{n / 1e9:.1f}B" if a >= 1e9
            else f"{n / 1e6:.0f}M" if a >= 1e6 else f"{n:,.0f}")
    return pre + body + suf


NEW_SHARES_FLAG = 0.03   # outstanding today vs last year's diluted count


def new_shares_since_annual(data: dict, ys: dict) -> dict | None:
    """Shares outstanding on the newest filing's cover vs the annual report's
    own cover page — like for like.

    It used to compare today's cover count with the year's weighted-average
    *diluted* shares (Tesla: 3.95B outstanding vs 3.53B diluted, "+12%"). Those
    are different measures: a weighted average lags issuance through the year,
    and unvested award shares can be outstanding before they count as diluted.
    Without the annual cover page there is no flag rather than a wrong one."""
    cover = (data or {}).get("shares_outstanding") or {}
    annual = cover.get("annual") or {}
    now, as_of = _num(cover.get("value")), str(cover.get("as_of") or "")
    base, base_as_of = _num(annual.get("value")), str(annual.get("as_of") or "")
    if not now or not base or base <= 0 or not as_of[:4].isdigit() or as_of[:10] <= base_as_of[:10]:
        return None
    g = now / base - 1
    if g <= NEW_SHARES_FLAG:
        return None
    series = [(e, v) for e, v in (ys or {}).get("shares") or [] if v]
    year = _year(series[-1][0]) if series else base_as_of[:4]
    return {"change": g, "now": now, "base": base, "as_of": as_of[:10], "base_as_of": base_as_of[:10], "year": year,
            "text": f"{_count(now)} shares outstanding as of {as_of[:10]} vs {_count(base)} on the annual report's "
                    f"cover ({base_as_of[:10]}), {_pct(g, digits=1)}. New shares were issued since — stock awards, "
                    "option exercises or a share sale — so each share owns less of the company."}


def _count(n):
    if n is None:
        return "—"
    a = abs(n)
    return (f"{n / 1e9:.2f}B" if a >= 1e9 else f"{n / 1e6:.1f}M" if a >= 1e6 else f"{n:,.0f}")


# --- 2. quality ------------------------------------------------------------------

def _check(key, label, points, value_fmt, text, used):
    return {"key": key, "label": label, "points": points, "available": points is not None,
            "value": value_fmt, "text": text, "used": used,
            "tone": None if points is None else ("good" if points == 2 else "mid" if points == 1 else "bad"),
            "learn": LEARN.get(key, ("", ""))[0], "good_looks_like": LEARN.get(key, ("", ""))[1]}


FINANCIAL = ("bank", "insurer")
_WHY_NOT = {
    "bank": "a bank's cash flow swings with loans and deposits, and deposits aren't debt in the usual sense",
    "insurer": "an insurer's cash flow swings with premiums and claims, and reserves aren't debt",
}


def _fh_pct(m: dict, *keys) -> float | None:
    """First Finnhub percent field present, as a ratio."""
    for k in keys:
        v = _num((m or {}).get(k))
        if v is not None:
            return v / 100.0
    return None


def _ratio_series(hist, num_key, den_key):
    out = []
    for h in hist:
        n, d = _num(h.get(num_key)), _num(h.get(den_key))
        if n is not None and d and d > 0:
            out.append(abs(n) / d)
    return out


def _bank_extra_checks(hist: list[dict]) -> list[dict]:
    """Efficiency, credit costs, net interest margin and deposits — each
    judged against the bank's own recent history, since a card lender's
    normal levels differ from a money-center bank's. A line the bank doesn't
    tag is left out, not failed."""
    out = []
    eff = _ratio_series(hist, "noninterest_expense_num", "revenue_num")
    if len(eff) >= 3:
        drift = eff[-1] - min(eff[:-1])
        pts = 2 if eff[-1] <= sum(eff[:-1]) / len(eff[:-1]) + 0.02 else 1 if drift <= 0.05 else 0
        out.append(_check("efficiency", "Efficiency ratio holding", pts, _pct(eff[-1], signed=False, digits=1),
                          f"Costs are {_pct(eff[-1], signed=False, digits=1)} of revenue; range "
                          f"{_pct(min(eff), signed=False, digits=1)}–{_pct(max(eff), signed=False, digits=1)} over {len(eff)} years.",
                          f"{len(eff)} fiscal years, noninterest expense ÷ revenue"))
    cc = _ratio_series(hist, "credit_provision_num", "revenue_num")
    if len(cc) >= 3:
        med = sorted(cc[:-1])[len(cc[:-1]) // 2]
        pts = 2 if cc[-1] <= max(med * 1.25, med + 0.01) else 1 if cc[-1] <= med * 1.6 else 0
        nco = _num(hist[-1].get("net_charge_offs_num")) if hist else None
        out.append(_check("credit", "Credit costs near normal", pts, _pct(cc[-1], signed=False, digits=1),
                          f"Provisions for bad loans took {_pct(cc[-1], signed=False, digits=1)} of revenue vs "
                          f"{_pct(med, signed=False, digits=1)} typical."
                          + (f" Net charge-offs last year: {_money(abs(nco))}." if nco else ""),
                          f"{len(cc)} fiscal years, provision for credit losses ÷ revenue"))
    nim = _ratio_series(hist, "net_interest_income_num", "assets_num")
    if len(nim) >= 3:
        med = sorted(nim[:-1])[len(nim[:-1]) // 2]
        pts = 2 if nim[-1] >= med - 0.002 else 1 if nim[-1] >= med - 0.005 else 0
        out.append(_check("nim", "Net interest margin steady", pts, _pct(nim[-1], signed=False, digits=2),
                          f"Net interest income is {_pct(nim[-1], signed=False, digits=2)} of assets vs "
                          f"{_pct(med, signed=False, digits=2)} typical (a simple proxy for the margin the bank reports).",
                          f"{len(nim)} fiscal years, net interest income ÷ total assets"))
    dep = [(_num(h.get("deposits_num"))) for h in hist]
    dep = [d for d in dep if d]
    if len(dep) >= 2:
        g = dep[-1] / dep[-2] - 1
        pts = 2 if g >= -0.03 else 1 if g >= -0.10 else 0
        out.append(_check("deposits", "Deposits stable", pts, _pct(g, digits=1),
                          f"Deposits {_money(dep[-1])}, {_pct(g, digits=1)} vs a year earlier.",
                          "latest two balance sheets"))
    return out


def _financial_checks(data: dict, ys: dict, hist: list[dict], btype: str, metric: dict | None = None) -> list[dict]:
    """Banks and insurers: return on equity, net margin, capital cushion,
    book value per share — the yardsticks used for lenders. Cash conversion
    and net-debt checks are left out (not failed): they don't describe them."""
    checks = []
    roe = [(_num(h.get("net_income_num")), _num(h.get("equity_num"))) for h in hist]
    roe = [ni / eq for ni, eq in roe if ni is not None and eq and eq > 0]
    if len(roe) >= 3:
        hi = sum(1 for r in roe if r >= 0.12)
        avg = sum(roe) / len(roe)
        pts = 2 if hi >= len(roe) - 1 else 1 if avg >= 0.09 else 0
        checks.append(_check("roe", "Return on equity", pts, _pct(roe[-1], signed=False),
                             f"Above 12% in {hi} of {len(roe)} years; average {_pct(avg, signed=False)}.",
                             f"{len(roe)} fiscal years, net income ÷ shareholders' equity"))
    elif _fh_pct(metric, "roeTTM") is not None:
        # Yearly equity didn't load from the filings: Finnhub's trailing and
        # five-year ROE answer the same question.
        now, avg5 = _fh_pct(metric, "roeTTM"), _fh_pct(metric, "roe5Y")
        pts = (2 if now >= 0.12 and (avg5 is None or avg5 >= 0.12) else
               1 if (avg5 if avg5 is not None else now) >= 0.09 else 0)
        checks.append(_check("roe", "Return on equity", pts, _pct(now, signed=False),
                             f"Last 12 months {_pct(now, signed=False)}"
                             + (f"; five-year average {_pct(avg5, signed=False)}." if avg5 is not None else "."),
                             "Finnhub trailing and 5-year ROE"))
    else:
        checks.append(_check("roe", "Return on equity", None, "—", "Fewer than three years of profit and equity.", ""))

    nm = [_num(h.get("net_margin_num")) for h in hist]
    nm = [x / 100 if x is not None and abs(x) > 1.5 else x for x in nm]
    nm = [x for x in nm if x is not None]
    if len(nm) >= 3:
        # Two-year averages at each end: one unusual year (JPM 2021, inflated by
        # pandemic reserve releases) shouldn't decide the trend on its own.
        spread = max(nm) - min(nm)
        drift = (sum(nm[-2:]) / 2) - (sum(nm[:2]) / 2) if len(nm) >= 4 else nm[-1] - nm[0]
        pts = 2 if (spread <= 0.06 and drift >= -0.02) or drift >= 0.03 else 0 if drift <= -0.06 else 1
        checks.append(_check("margins", "Net margin steady or rising", pts, _pct(nm[-1], signed=False, digits=1),
                             f"Range {_pct(min(nm), signed=False, digits=1)}–{_pct(max(nm), signed=False, digits=1)} over "
                             f"{len(nm)} years. Lenders have no gross margin, so net margin is used.", f"{len(nm)} fiscal years"))
    else:
        checks.append(_check("margins", "Net margin steady or rising", None, "—", "Fewer than three years of margins.", ""))

    checks.append(dict(_check("cash", "Profit turns into cash", None, "not used",
                              f"Not used for {'a bank' if btype == 'bank' else 'an insurer'}: its cash flow swings with "
                              f"{'loans and deposits' if btype == 'bank' else 'premiums and claims'}, not with how well it earns.", ""),
                       not_used=True))

    last = next((h for h in reversed(hist) if _num(h.get("equity_num")) and _num(h.get("assets_num"))), None)
    cushion, cushion_src = None, "latest balance sheet"
    if last:
        cushion = _num(last["equity_num"]) / _num(last["assets_num"])
    else:
        roa, roe_now = _fh_pct(metric, "roaTTM", "roaRfy"), _fh_pct(metric, "roeTTM", "roeRfy")
        if roa and roe_now and roe_now > 0 and 0 < roa / roe_now < 0.5:
            # ROA ÷ ROE = equity ÷ assets (same profit on top of both).
            cushion, cushion_src = roa / roe_now, "Finnhub ROA ÷ ROE (= equity ÷ assets)"
    if btype == "bank" and cushion is not None:
        pts = 2 if cushion >= 0.08 else 1 if cushion >= 0.06 else 0
        checks.append(_check("capital", "Capital cushion", pts, _pct(cushion, signed=False, digits=1),
                             f"Equity is {_pct(cushion, signed=False, digits=1)} of total assets.", cushion_src))
    else:
        checks.append(dict(_check("debt", "Manageable debt", None, "not used",
                                  f"Not used for {'a bank' if btype == 'bank' else 'an insurer'}: {_WHY_NOT[btype]}.", ""),
                           not_used=True))

    if btype == "bank":
        checks.extend(_bank_extra_checks(hist))

    bv = [(_num(h.get("equity_num")), _num(h.get("diluted_shares_num"))) for h in hist]
    bv = [eq / sh for eq, sh in bv if eq and sh]
    if len(bv) >= 3:
        ups = sum(1 for a, b in zip(bv, bv[1:]) if b > a)
        n = len(bv) - 1
        g = _cagr(bv[-1], bv[0], n)
        pts = 2 if ups == n else 1 if ups >= n / 2 else 0
        checks.append(_check("book", "Book value per share growing", pts, _pct(g, digits=1) + "/yr" if g is not None else "—",
                             f"Up in {ups} of the last {n} years.", f"{len(bv)} fiscal years, equity ÷ diluted shares"))
    elif _fh_pct(metric, "bookValueShareGrowth5Y") is not None:
        g = _fh_pct(metric, "bookValueShareGrowth5Y")
        pts = 2 if g >= 0.05 else 1 if g > 0 else 0
        checks.append(_check("book", "Book value per share growing", pts, _pct(g, digits=1) + "/yr",
                             f"Book value per share grew {_pct(g, digits=1)} a year over five years.",
                             "Finnhub 5-year book value per share growth"))
    else:
        checks.append(_check("book", "Book value per share growing", None, "—", "Fewer than three years of equity and shares.", ""))
    return checks


def quality(data: dict, ys: dict, debt_hint: dict | None = None, metric: dict | None = None) -> list[dict]:
    hist = sorted([h for h in (data.get("history") or []) if isinstance(h, dict) and h.get("period_end")],
                  key=lambda h: h["period_end"])
    rubric = data.get("industry_rubric")
    if rubric:
        checks = []
        for sec in data.get("sections") or []:
            for row in sec.get("rows") or []:
                earned, avail = row.get("earned"), row.get("avail")
                scored = earned is not None and bool(avail) and not row.get("not_used")
                c = _check(row["key"], row["label"], (2 if row.get("passed") is True else 1 if row.get("passed") == "partial" else 0) if scored else None,
                           row["value"], row.get("working") or row.get("not_used") or "",
                           (row.get("metadata") or {}).get("period_label") or "")
                c.update(not_used=row.get("not_used"), earned=earned, max_points=row["points"],
                         available_points=avail, metadata=row.get("metadata"), shared_rubric=True)
                checks.append(c)
        return checks
    btype = data.get("business_type")
    if btype in FINANCIAL:
        return _financial_checks(data, ys, hist, btype, metric) + [c for c in _quality_standard(data, ys, hist, debt_hint)
                                                         if c["key"] in ("dilution", "consistency")]
    return _quality_standard(data, ys, hist, debt_hint)


def _quality_standard(data: dict, ys: dict, hist: list[dict], debt_hint: dict | None = None) -> list[dict]:
    checks = []

    # ROIC: five years from the scorecard.
    roic = [_num(h.get("roic_num")) for h in hist]
    roic = [r / 100 if r is not None and abs(r) > 1.5 else r for r in roic]   # stored as % on some caches
    roic = [r for r in roic if r is not None]
    roic_src = "SEC filings; cash on hand counted as capital"
    if len(roic) < 3:
        # The engine's per-year ROIC needs one operating-income concept on
        # every year end; when that misses (AVGO), rebuild it from the same
        # rows: operating margin × revenue, taxed, over equity + debt.
        debt_by_year = {_year(e): v for e, v in ys["debt"] if v is not None}
        eq_by_year = {_year(e): v for e, v in (ys.get("equity") or []) if v is not None}
        alt, used_ni = [], False
        for h in hist:
            om, rev, ni, eq = (_num(h.get("operating_margin_num")), _num(h.get("revenue_num")),
                               _num(h.get("net_income_num")), _num(h.get("equity_num")))
            yr = _year(h.get("period_end"))
            if eq is None:
                eq = eq_by_year.get(yr)
            if om is not None and abs(om) > 1.5:
                om /= 100
            if eq is None:
                continue
            if om is not None and rev:
                oi = om * rev
                if oi <= 0:
                    alt.append(0.0)
                    continue
                tax = 1 - ni / oi if ni is not None else 0.21
                tax = 0.21 if tax <= 0 else min(0.40, tax)
                nopat = oi * (1 - tax)
            elif ni is not None:
                # No operating-income line at all (AVGO's filings): after-tax
                # profit over the same capital. Slightly understates the
                # return (interest is already deducted), so it errs low.
                nopat, used_ni = max(ni, 0.0), True
            else:
                continue
            capital = eq + (debt_by_year.get(yr) or _num((data.get("capital") or {}).get("debt")) or 0)
            if capital > 0:
                alt.append(nopat / capital)
        if len(alt) >= 3:
            roic = alt
            roic_src = ("rebuilt from net income, equity and debt" if used_ni
                        else "rebuilt from operating margin, equity and debt")
    if len(roic) >= 3:
        hi = sum(1 for r in roic if r >= 0.15)
        avg = sum(roic) / len(roic)
        # A business climbing out of a restructuring (GEV: loss years before
        # its 2024 spin-off) drags the average down for years. Rising every
        # year to a respectable level earns partial credit instead of a zero.
        rising = all(b > a for a, b in zip(roic[-3:], roic[-2:])) and roic[-1] >= 0.10
        pts = 2 if hi >= len(roic) - 1 else 1 if (avg >= 0.10 or rising) else 0
        checks.append(_check("roic", "Return on capital", pts, _pct(roic[-1], signed=False),
                             f"Above 15% in {hi} of {len(roic)} years; average {_pct(avg, signed=False)}"
                             + ("; rising each of the last three years." if rising else "."),
                             f"{len(roic)} fiscal years, {roic_src}"))
    else:
        checks.append(_check("roic", "Return on capital", None, "—", "Fewer than three years of ROIC.", ""))

    # Gross-margin stability.
    gm = [_num(h.get("gross_margin_num")) for h in hist]
    gm = [g / 100 if g is not None and abs(g) > 1.5 else g for g in gm]
    gm = [g for g in gm if g is not None]
    if len(gm) < 3:
        gm = [v for _, v in ys["gross_margin"][-5:] if v is not None]
    margin_name, margin_note = "Gross margin", ""
    if len(gm) < 3:
        # No cost-of-sales line (Visa, banks, insurers, many software firms):
        # operating margin answers the same question — is pricing power holding?
        om = [_num(h.get("operating_margin_num")) for h in hist]
        om = [o / 100 if o is not None and abs(o) > 1.5 else o for o in om]
        om = [o for o in om if o is not None]
        if len(om) >= 3:
            gm, margin_name = om, "Operating margin"
            margin_note = " No cost-of-sales line in the filings, so operating margin is used."
    if len(gm) >= 3:
        spread = max(gm) - min(gm)
        drift = gm[-1] - gm[0]
        # Steady OR rising. A margin that widened 8 points and sits at its high
        # is pricing power, not instability — it used to score like a wobble.
        # Rising only counts as strength when the line isn't whipsawing: a
        # margin that went from a loss to a record (memory chips) is a cycle.
        swinging = spread > 0.20 or min(gm) < 0
        expanding = drift >= 0.02 and gm[-1] >= max(gm) - 0.01 and not swinging
        pts = (0 if swinging else
               2 if (spread <= 0.04 and drift >= -0.01) or expanding else 0 if drift <= -0.05 else 1)
        if swinging:
            margin_note = " Swings with the business cycle, so it isn't scored as steady." + margin_note
        checks.append(_check("margins", f"{margin_name} steady or rising", pts, _pct(gm[-1], signed=False, digits=1),
                             f"Range {_pct(min(gm), signed=False, digits=1)}–{_pct(max(gm), signed=False, digits=1)} over "
                             f"{len(gm)} years; {'+' if drift >= 0 else '−'}{abs(drift) * 100:.1f} pts since the first"
                             + (" — expanding." if expanding else ".") + margin_note,
                             f"{len(gm)} fiscal years"))
    else:
        checks.append(_check("margins", "Gross margin steady", None, "—", "Gross profit isn't tagged in enough years.", ""))

    # Cash conversion: five years of FCF ÷ net income.
    pairs = [(f, n) for (_, f), (_, n) in zip(ys["fcf"][-5:], ys["net_income"][-5:]) if f is not None and n is not None]
    if len(pairs) >= 3:
        sf, sn = sum(f for f, _ in pairs), sum(n for _, n in pairs)
        if sn > 0:
            conv = sf / sn
            pts = 2 if conv >= 0.9 else 1 if conv >= 0.6 else 0
            checks.append(_check("cash", "Profit turns into cash", pts, f"{conv:.2f}×",
                                 f"Free cash flow was {conv:.2f}× net income over {len(pairs)} years.", f"{len(pairs)} fiscal years"))
        else:
            pts = 1 if sf > 0 else 0
            checks.append(_check("cash", "Profit turns into cash", pts, "n/m",
                                 "Net losses over the period; " + ("free cash flow still positive." if sf > 0 else "free cash flow negative too."),
                                 f"{len(pairs)} fiscal years"))
    else:
        checks.append(_check("cash", "Profit turns into cash", None, "—", "Fewer than three years of cash flow and profit.", ""))

    # Debt: net debt over free cash flow.
    cap = data.get("capital") or {}
    debt, cash = _num(cap.get("debt")), _num(cap.get("cash"))
    debt_src = "latest balance sheet"
    if cash is None and debt is None and debt_hint and _num(debt_hint.get("cash")) is not None:
        cash = _num(debt_hint["cash"])
    if debt is None and cash is not None and debt_hint and _num(debt_hint.get("debt")) is not None:
        # Companies with little or no borrowing (GEV) often file no debt
        # concept at all, which left this check blank. Use the market-data
        # debt ÷ equity applied to book equity instead.
        debt, debt_src = _num(debt_hint["debt"]), debt_hint.get("source") or "market data"
    fcf_last = next((v for _, v in reversed(ys["fcf"]) if v is not None), None)
    if debt is not None and cash is not None:
        net = debt - cash
        if net <= 0:
            checks.append(_check("debt", "Manageable debt", 2, "net cash",
                                 f"More cash than debt ({_money(cash, data.get('currency'))} cash vs {_money(debt, data.get('currency'))} debt).", debt_src))
        elif fcf_last and fcf_last > 0:
            yrs = net / fcf_last
            pts = 2 if yrs <= 3 else 1 if yrs <= 5 else 0
            checks.append(_check("debt", "Manageable debt", pts, f"{yrs:.1f} yrs",
                                 f"Net debt equals {yrs:.1f} years of free cash flow.", debt_src + " + last FCF"))
        else:
            checks.append(_check("debt", "Manageable debt", 0, "no FCF",
                                 "Net debt with no free cash flow to pay it down.", "latest balance sheet"))
    else:
        checks.append(_check("debt", "Manageable debt", None, "—", "Debt or cash isn't reported.", ""))

    # Dilution: share count change per year, five years (split-adjusted).
    sh = [(e, v) for e, v in ys["shares"] if v]
    if len(sh) >= 4:
        n = min(5, len(sh) - 1)
        g = _cagr(sh[-1][1], sh[-1 - n][1], n)
        pts = 2 if g <= _FLAT_SHARES else 1 if g <= 0.02 else 0
        jump = new_shares_since_annual(data, ys)
        if jump:
            pts = min(pts, 1 if jump["change"] <= 0.06 else 0)
        checks.append(_check("dilution", "Not diluting owners", pts, _pct(g, digits=1) + "/yr",
                             ("Share count falling — buybacks." if g < -_FLAT_SHARES else
                              f"Share count flat ({g * 100:+.1f}% a year)." if g <= _FLAT_SHARES
                              else f"Share count rising {g * 100:.1f}% a year.")
                             + (f" But since the annual report: {_pct(jump['change'], digits=1)} more shares outstanding."
                                if jump else ""),
                             f"diluted shares, {n} years, split-adjusted"))
    else:
        checks.append(_check("dilution", "Not diluting owners", None, "—", "Fewer than four years of share counts.", ""))

    # Consistency: years of sales growth.
    st = streak(ys["revenue"])
    if st.get("available") and st["of"] >= 5:
        r = st["ups"] / st["of"]
        pts = 2 if r >= 0.75 else 1 if r >= 0.5 else 0
        checks.append(_check("consistency", "Steady sales growth", pts, f"{st['ups']} of {st['of']}",
                             f"Sales grew in {st['ups']} of the last {st['of']} years.", f"{st['of'] + 1} fiscal years"))
    else:
        checks.append(_check("consistency", "Steady sales growth", None, "—", "Fewer than six years of sales.", ""))
    return checks


def grade(checks: list[dict], rubric=None) -> dict:
    if rubric:
        used = sum(1 for c in checks if c.get("available"))
        of = sum(1 for c in checks if not c.get("not_used"))
        score = rubric.get("score_percent")
        if not rubric.get("eligible") or score is None:
            labels = {c["key"]: c["label"] for c in checks if "key" in c and "label" in c}
            reasons = []
            for key, prefix in (("missing_required", "Missing"),
                                ("unverified_required", "Unverified"),
                                ("blocked_rows", "Conflicting or stale")):
                if rubric.get(key):
                    why = rubric.get("blocked_reasons") or {}
                    names = ", ".join(labels.get(k, k) + (f" ({why[k]})" if key == "blocked_rows" and why.get(k) else "")
                                      for k in rubric[key])
                    reasons.append(prefix + ": " + names)
            if rubric.get("kind") == "unsupported":
                reasons.append("Not an operating company")
            coverage = _num(rubric.get("coverage"))
            if coverage is not None and coverage < .6:
                reasons.append(f"Only {coverage:.0%} point coverage (60% required)")
            note = "Industry evidence incomplete; no verified grade."
            if reasons:
                note += " " + "; ".join(reasons) + "."
            # A descriptive score is useful for study, but it must not be
            # used for the quality/price quadrant or any investment gate.
            # Never show a provisional letter for a conflict/stale blocker.
            provisional = None
            if (rubric.get("kind") != "unsupported" and not rubric.get("blocked_rows")
                    and coverage is not None and coverage >= .6 and score is not None
                    and 0 <= score <= 100):
                provisional = next(l for cut,l in GRADE_BANDS if score / 100 >= cut - 1e-9)
                note += f" Research-only score: {score:.0f}/100 ({provisional}, provisional; not a verified grade)."
            return {"available":False,"letter":"—","text":note, "reasons":reasons,
                    "provisional_letter":provisional,
                    "used":used,"of":of,"rubric_version":rubric["version"]}
        fraction = score / 100
        letter = next(l for cut,l in GRADE_BANDS if fraction >= cut - 1e-9)
        return {"available":True,"letter":letter,"score":fraction,"score_fmt":f"{score:.0f}",
                "used":used,"of":of,"tier":"great" if letter in "AB" else "okay" if letter == "C" else "weak",
                "text":"Financial quality from the shared industry rubric","rubric_version":rubric["version"]}
    used = [c for c in checks if c["available"]]
    checks = [c for c in checks if not c.get("not_used")]       # "not used" checks aren't missing data
    if len(used) < MIN_CHECKS:
        return {"available": False, "letter": "—", "text": f"Only {len(used)} of {len(checks)} checks have data; no grade.",
                "used": len(used), "of": len(checks)}
    score = sum(c["points"] for c in used) / (2 * len(used))
    letter = next(l for cut, l in GRADE_BANDS if score >= cut - 1e-9)
    words = {"A": "High-quality business", "B": "Good business", "C": "Average business",
             "D": "Below-average business", "F": "Weak business"}[letter]
    return {"available": True, "letter": letter, "score": score, "score_fmt": f"{score * 100:.0f}",
            "text": words, "used": len(used), "of": len(checks),
            "tier": "great" if letter in "AB" else "okay" if letter == "C" else "weak"}


# --- 4. red flags -------------------------------------------------------------------

def red_flags(ys: dict, btype: str | None = None, capital: dict | None = None, cur: str | None = None) -> list[dict]:
    flags = []

    def last_n(key, n):
        return [(e, v) for e, v in ys[key] if v is not None][-n:]

    rev, ar = dict(last_n("revenue", 4)), dict(last_n("receivables", 4))
    common = sorted(set(rev) & set(ar))
    if len(common) >= 2:
        a, b = common[-2], common[-1]
        if rev[a] > 0 and ar[a] > 0:
            g_ar, g_rev = ar[b] / ar[a] - 1, rev[b] / rev[a] - 1
            if g_ar - g_rev > 0.10 and g_ar > 0.10:
                flags.append({"key": "receivables", "title": "Unpaid bills piling up",
                              "text": f"Receivables grew {_pct(g_ar)} vs sales {_pct(g_rev)} in FY{_year(b)}. "
                                      "Customers may be paying slower, or sales were pulled forward.",
                              "learn": "Receivables are sales booked but not yet collected. When they grow much faster than sales, reported revenue is running ahead of cash."})
    gm = last_n("gross_margin", 4)
    if len(gm) == 4 and all(b[1] < a[1] - 0.002 for a, b in zip(gm, gm[1:])):
        flags.append({"key": "margins", "title": "Margins shrinking three years running",
                      "text": f"Gross margin {_pct(gm[0][1], signed=False, digits=1)} → {_pct(gm[-1][1], signed=False, digits=1)} "
                              f"(FY{_year(gm[0][0])}–FY{_year(gm[-1][0])}).",
                      "learn": "Falling margins year after year usually mean competition or rising costs the company can't pass on."})
    debt, ni = dict(last_n("debt", 4)), dict(last_n("net_income", 4))
    common = sorted(set(debt) & set(ni))
    if len(common) >= 4:
        a, b = common[0], common[-1]
        if debt[a] > 0 and debt[b] > debt[a] * 1.25:
            dg = debt[b] / debt[a] - 1
            ng = (ni[b] / ni[a] - 1) if ni[a] > 0 and ni[b] > 0 else None
            if ng is None or dg > ng + 0.20:
                cash_now, debt_now = _num((capital or {}).get("cash")), _num((capital or {}).get("debt"))
                net_cash = cash_now is not None and debt_now is not None and cash_now > debt_now
                flags.append({"key": "debt", "title": "Debt growing faster than profit",
                              "severity": "watch" if net_cash else "warn",
                              "text": f"Debt {_pct(dg)} vs net income {_pct(ng) if ng is not None else 'down or negative'} over three years."
                                      + (f" Still net cash ({_money(cash_now, cur)} cash vs {_money(debt_now, cur)} debt) — worth watching, not alarming."
                                         if net_cash else ""),
                              "learn": "Borrowing to grow is fine when profit keeps up. When debt outruns profit, the cushion for a bad year gets thinner."})
    sh = last_n("shares", 4)
    if len(sh) >= 2:
        n = len(sh) - 1
        g = _cagr(sh[-1][1], sh[0][1], n)
        if g is not None and g > 0.03:
            flags.append({"key": "dilution", "title": "Share count rising fast",
                          "text": f"Diluted shares up {g * 100:.1f}% a year over {n} years.",
                          "learn": "New shares (stock pay, acquisitions, raising money) divide the company into more slices; your slice shrinks."})
    pairs = [(f, n_) for (_, f), (_, n_) in zip(ys["fcf"][-3:], ys["net_income"][-3:]) if f is not None and n_ is not None]
    bad = sum(1 for f, n_ in pairs if n_ > 0 and f < 0)
    if bad >= 2:
        flags.append({"key": "cash", "title": "Profit that doesn't become cash",
                      "text": f"Net income positive but free cash flow negative in {bad} of the last {len(pairs)} years.",
                      "learn": "Accounting profit without cash can mean heavy spending, slow collections, or aggressive accounting. Worth reading the cash-flow statement."})
    if btype in FINANCIAL:
        # Lenders' debt grows with their loan book and their cash flow swings
        # with deposits: neither is a warning sign for them.
        flags = [f for f in flags if f["key"] not in ("debt", "cash", "receivables")]
    return flags


# --- 3. company vs price -------------------------------------------------------------

EXTREME_DISCOUNT = 0.40     # cheaper than this on one model is more often a data or model problem
EXTREME_PREMIUM = 0.80


# Methods that multiply the same input aren't independent confirmation: the
# fair-multiple model, the company's own P/E history and peers' P/E all start
# from today's earnings; analysts' forward estimates are a separate input.
METHOD_FAMILY = {"model": "today", "history": "today", "peers": "today", "forward": "forward"}
FAMILY_TEXT = {"today": "today's earnings", "forward": "analysts' forward estimates"}


def price_confidence(zone: dict, data: dict | None = None, g: dict | None = None,
                     methods: list[dict] | None = None) -> dict:
    """How far to trust the price verdict. A long-term buy rests on it, so
    every reason for doubt is listed rather than hidden behind one number.

    `methods` are the buy-price card's methods ({key, label, fair, usable});
    without them the zone's own two (model, own history) are used.

    High   — two independent kinds of evidence agree and nothing below applies.
    Medium — one kind of evidence only, or one caution.
    Low    — the methods disagree, the gap is extreme, or two+ cautions."""
    data = data or {}
    price = _num(zone.get("price"))
    if methods:
        votes = [(m.get("label") or m["key"], _num(m.get("fair")), m["key"]) for m in methods
                 if m.get("usable") and (_num(m.get("fair")) or 0) > 0]
    else:
        bases = [("cash-flow model", _num(zone.get("model_base")), "model"),
                 ("own valuation history", _num(zone.get("history_base")), "history")]
        used = zone.get("methods_used") or []
        votes = [(n, b, k) for n, b, k in bases if b and b > 0 and (not used or k in used)]
    families = sorted({METHOD_FAMILY.get(k, k) for _, _, k in votes})
    reasons = []
    disagree = False
    if price and len(votes) >= 2:
        # Within 3% of a method's value is "about fair", not a vote either way:
        # AVGO at $345 vs its own-history $350 isn't "cheap".
        sides = {(b > price * 1.03) - (b < price * 0.97) for _, b, _ in votes} - {0}
        spread = max(b for _, b, _ in votes) / min(b for _, b, _ in votes) - 1
        if len(sides) > 1:
            disagree = True
            reasons.append("the valuation methods disagree — some say cheap, others expensive")
        elif spread > 0.6:
            reasons.append(f"the methods are {spread:.0%} apart")
    if not votes:
        reasons.append("no valuation method could be used")
    elif len(votes) == 1:
        reasons.append("only one valuation method could be used")
    elif len(families) == 1:
        reasons.append(f"all {len(votes)} methods start from {FAMILY_TEXT.get(families[0], families[0])}, "
                       "so they are one kind of evidence, not independent checks")
    trough = zone.get("earnings_trough")
    if trough:
        reasons.append(f"{trough['label']} are at {trough['ratio']:.0%} of their usual level — a low point "
                       "makes every earnings-based value unreliable")
    fair = _num(zone.get("accum_top"))
    extreme = False
    if price and fair:
        gap = 1 - price / fair
        if gap > EXTREME_DISCOUNT:
            extreme = True
            reasons.append(f"a {gap:.0%} discount is unusually large — check the inputs before trusting it")
        elif -gap > EXTREME_PREMIUM:
            extreme = True
            reasons.append(f"a {-gap:.0%} premium is unusually large")
    if zone.get("fcf_surge"):
        reasons.append("recent cash flow was swollen by customer deposits and set aside")
    if zone.get("tax_adjusted"):
        reasons.append("one-time items (tax benefit or investment gains) were removed from profit")
    if zone.get("cyclical"):
        reasons.append("earnings look like a cyclical peak and were valued on typical margins")
    if (data.get("currency") or "USD") != "USD":
        reasons.append(f"figures are in {data['currency']}, not dollars")
    if data.get("data_source_note"):
        reasons.append("no SEC annual filings yet — yearly figures come from Yahoo Finance")
    if g and g.get("available") and g.get("used") is not None and g["used"] < 5:
        reasons.append(f"the quality grade rests on only {g['used']} checks")
    thin = len(votes) < 2 or len(families) < 2
    cautions = len(reasons) - (1 if thin else 0)
    level = ("low" if disagree or extreme or trough or cautions >= 2 else
             "medium" if reasons else "high")
    return {"level": level, "label": {"high": "High confidence", "medium": "Medium confidence",
                                      "low": "Low confidence"}[level],
            "reasons": reasons, "independent": len(families),
            "methods": [{"name": n, "fair": b, "fair_fmt": f"${b:,.2f}"} for n, b, _ in votes]}


def _price_ruler(zone: dict, methods: list | None, verified: bool) -> dict | None:
    """Today's price against a good price and a fair value, for the price ruler.

    Fair value: the zone's own value, else the middle of the methods that ran.
    Good price: the verified entry ceiling when there is one, else fair value
    less the standard margin of safety, shown as a research level, never a buy
    price. None when there is no price or no fair value to measure against."""
    price = _num(zone.get("price"))
    fair = _num(zone.get("value"))
    if not fair:
        votes = sorted(v for v in (_num((m or {}).get("fair")) for m in (methods or [])) if v)
        fair = votes[len(votes) // 2] if votes else None
    if not price or not fair or price <= 0 or fair <= 0:
        return None
    try:
        import thesis
        margin = thesis.MARGIN_OF_SAFETY
    except Exception:
        margin = 0.25
    ceiling = _num((zone.get("entry_policy") or {}).get("entry_ceiling"))
    good = ceiling if verified and ceiling else fair * (1 - margin)
    good = min(good, fair)
    where = "good" if price <= good else "fair" if price <= fair * 1.10 else "high"
    return {"price": price, "fair": fair, "good": good, "where": where, "verified": bool(verified and ceiling),
            "price_fmt": f"${price:,.2f}", "fair_fmt": f"${fair:,.2f}", "good_fmt": f"${good:,.2f}",
            "margin_fmt": f"{margin * 100:.0f}%",
            "gap_fmt": (f"{abs(price / fair - 1) * 100:.0f}% {'above' if price > fair else 'below'} fair value")}


def quadrant(g: dict, zone: dict | None, data: dict | None = None, methods: list[dict] | None = None) -> dict:
    if not g.get("available"):
        return {"available": False, "text": "Needs a quality grade first."}
    if not zone or not zone.get("available"):
        return {"available": False, "text": "Price zone unavailable right now."}
    if "actionable" in zone and not zone["actionable"]:
        ruler = _price_ruler(zone, methods, verified=False)
        return {"available": True, "title": "Valuation research only", "tone": "wait",
                "quality": g["tier"], "price": "unclear", "price_hint": (ruler or {}).get("where"), "ruler": ruler,
                "zone_label": zone.get("zone_label"),
                "confidence": zone.get("confidence") or {"level": "insufficient", "reasons": []},
                "text": "An actionable entry requires verified intrinsic valuation and all four M.C.F.F. gates."}
    z = zone.get("zone")
    price_tier = "good" if z in ("load", "accumulate") else "fair" if z == "fair" else "high"
    p_, f_ = _num(zone.get("price")), _num(zone.get("value", zone.get("accum_top")))
    if price_tier == "good" and p_ and f_ and p_ / f_ > 0.95:
        price_tier = "fair"          # a 1-5% discount is fair value, not a bargain
    tier = g["tier"]
    table = {
        ("great", "good"): ("Great company at a good price", "The combination long-term investors wait for. Check the buy price card for levels.", "best"),
        ("great", "fair"): ("Great company at a fair price", "Quality you'd want to own; not a bargain. See the intrinsic model and configured margin of safety.", "good"),
        ("great", "high"): ("Great company, expensive price", "Worth owning, not at any price. Wait for the buy zone.", "wait"),
        ("okay", "good"): ("Average company at a good price", "Cheap for a reason? Check the red flags before buying.", "mid"),
        ("okay", "fair"): ("Average company at a fair price", "Nothing special either way.", "mid"),
        ("okay", "high"): ("Average company, expensive price", "Paying up for an average business rarely ends well.", "avoid"),
        ("weak", "good"): ("Weak company at a low price", "Possibly a value trap. Needs a clear reason it will improve.", "avoid"),
        ("weak", "fair"): ("Weak company at a fair price", "Little margin for error.", "avoid"),
        ("weak", "high"): ("Weak company, expensive price", "The market expects a turnaround that the filings don't show yet.", "avoid"),
    }
    title, text, tone = table[(tier, price_tier)]
    conf = zone.get("confidence") or price_confidence(zone, data, g, methods)
    if conf["level"] == "low" and price_tier == "good":
        # A shaky "cheap" is the costly mistake for a 10-20 year hold: never
        # call it a good price on low confidence.
        title = {"great": "Great company — price signal unclear", "okay": "Average company — price signal unclear",
                 "weak": "Weak company — price signal unclear"}[tier]
        text = "The model says cheap, but confidence is low (see why below). Check the buy price card's methods before buying."
        tone = "wait"
        price_tier = "unclear"
    import dollar_value
    pd = dollar_value.from_zone(zone)
    return {"available": True, "title": title, "text": text, "tone": tone, "quality": tier, "price": price_tier,
            "ruler": _price_ruler(zone, methods, verified=True),
            "cents_fmt": pd["cents_fmt"] if pd else None, "discount_fmt": pd["discount_fmt"] if pd else None,
            "zone_label": zone.get("zone_label"), "basis": zone.get("basis"), "confidence": conf,
            "caveat": " ".join(x for x in (
                (f"Recent free cash flow is {zone['fcf_surge']:.1f}× a normal year (likely customer deposits); "
                 "the price zone ignores it." if zone.get("fcf_surge") else ""),
                ("One-time items (a tax benefit or investment gains) were removed from recent profit before valuing."
                 if zone.get("tax_adjusted") else ""),
            ) if x) or None}


# --- 6. peers ------------------------------------------------------------------------

PEER_FIELDS = (
    ("roic", "Return on capital", ("roicTTM", "roiTTM"), "pct"),
    ("gross", "Gross margin", ("grossMarginTTM",), "pct"),
    ("net", "Net margin", ("netProfitMarginTTM",), "pct"),
    ("growth5", "Sales growth 5 yr/yr", ("revenueGrowth5Y",), "pct"),
    ("debt", "Debt ÷ equity", ("totalDebt/totalEquityQuarterly", "totalDebt/totalEquityAnnual"), "x"),
)


def peer_row(ticker: str, metric: dict) -> dict:
    row = {"ticker": ticker}
    for key, _, names, kind in PEER_FIELDS:
        v = next((metric.get(n) for n in names if isinstance(metric.get(n), (int, float))), None)
        if v is not None and kind == "pct":
            v = v / 100.0
        row[key] = v
        row[key + "_fmt"] = ("—" if v is None else _pct(v, signed=False, digits=0) if kind == "pct" else f"{v:.2f}")
    # Net margin far from operating margin means a one-time item below the
    # operating line (LITE 2026: a $7.8B convertible-note charge turned a 28%
    # operating margin into −176% net). Mark it so the row isn't read as the business.
    op = metric.get("operatingMarginTTM")
    if isinstance(op, (int, float)) and row.get("net") is not None and abs(row["net"] - op / 100.0) > 0.25:
        row["net_fmt"] += " ⚠"
        row["oneoff"] = f"Net margin {row['net_fmt'][:-2]} vs operating margin {op:.0f}% — a one-time item, not the business."
    return row


def peers_table(ticker: str, peers: list[str], fetch_metric) -> dict:
    """The company and up to five peers on the same five yardsticks.
    fetch_metric(t) → Finnhub metric dict (cached by finnhub_ttm)."""
    rows = []
    for t in [ticker] + [p for p in peers if p and p != ticker][:5]:
        try:
            m = fetch_metric(t) or {}
        except Exception:
            m = {}
        if m:
            row = peer_row(t, m)
            # A peer with none of the five numbers is a row of dashes: leave it out.
            if t == ticker or any(row[k] is not None for k, *_ in PEER_FIELDS):
                rows.append(row)
    if len(rows) < 2:
        return {"available": False, "text": "No industry peers with comparable data."}
    ranks = {}
    for key, *_ in PEER_FIELDS:
        vals = [r[key] for r in rows if r[key] is not None]
        if len(vals) >= 3 and rows[0][key] is not None:
            better = sum(1 for v in vals if (v < rows[0][key] if key != "debt" else v > rows[0][key]))
            ranks[key] = f"{len(vals) - better} of {len(vals)}"
    return {"available": True, "rows": rows, "fields": [{"key": k, "label": l} for k, l, *_ in PEER_FIELDS],
            "ranks": ranks, "source": "Finnhub trailing-twelve-month metrics",
            "note": ("Trailing figures include one-time items (e.g. a tax benefit can inflate net margin), and "
                     "Finnhub's return on capital uses a different capital base than the check above — "
                     "compare companies within this table, not against the card's checks.")}


# --- the card ------------------------------------------------------------------------

def _with_market_shares(data: dict, metric: dict | None) -> dict:
    """Cover-page shares missing (stale or per-class only): use the market-data
    count so the card still says how many shares exist, labelled as such."""
    if (data.get("shares_outstanding") or {}).get("value"):
        return data
    so = _num((metric or {}).get("shareOutstanding"))
    if not so:
        return data
    return dict(data, shares_outstanding={"value": so * 1e6, "as_of": "latest (Finnhub)", "classes": 1})


def _debt_hint(data: dict, peers: dict | None, metric: dict | None = None) -> dict | None:
    """Debt from the company's own market data (debt ÷ equity × book equity)
    when the filings carry no debt figure. Uses the company's own Finnhub
    metrics first, so it no longer depends on the peer table loading."""
    m = metric or {}
    eq = _num((data.get("capital") or {}).get("equity"))
    if eq is None:
        # Cached fundamentals from before equity was stored, or a filer whose
        # equity tag didn't load: book value per share × shares outstanding.
        bvps = _num(m.get("bookValuePerShareQuarterly")) or _num(m.get("bookValuePerShareAnnual"))
        sh = _num(((data.get("shares_outstanding") or {}).get("value")))
        eq = bvps * sh if bvps and sh else None
    de = next((_num(m.get(k)) for k in ("totalDebt/totalEquityQuarterly", "totalDebt/totalEquityAnnual")
               if _num(m.get(k)) is not None), None)
    if de is None:
        rows = (peers or {}).get("rows") or []
        de = _num(rows[0].get("debt")) if rows else None      # row 0 is always the company itself
    if de is not None and de == 0:
        # Zero debt is zero debt, whatever the equity (ANET, UI).
        return {"debt": 0.0, "source": "debt ÷ equity 0.00 (Finnhub)", "cash": _cash_hint(data, m)}
    if eq is None or eq <= 0 or de is None or de < 0:
        return None
    return {"debt": de * eq, "source": "debt ÷ equity (Finnhub) × book equity", "cash": _cash_hint(data, m)}


def _cash_hint(data: dict, m: dict) -> float | None:
    cps = _num(m.get("cashPerSharePerShareQuarterly")) or _num(m.get("cashPerSharePerShareAnnual"))
    sh = _num(((data.get("shares_outstanding") or {}).get("value")))
    return cps * sh if cps and sh else None


def _stale_note(data):
    c = (data or {}).get("_cache") or {}
    if not c.get("stale"):
        return None
    return (f"Shown from saved filing data {c.get('age_hours', 0):.0f} hours old"
            + ("; a fresh copy is loading, refresh in a minute." if c.get("refreshing") else "."))


def build(data: dict, zone: dict | None = None, peers: dict | None = None, metric: dict | None = None,
          methods: list[dict] | None = None) -> dict:
    try:
        data = data or {}
        reconciliation = consistency.audit(data)
        ys = yearly_series(data)
        growth = {"revenue": streak(ys["revenue"]), "eps": streak(ys["eps"]), "fcf_ps": streak(ys["fcf_ps"])}
        labels = {"revenue": "Revenue", "eps": "Earnings / share", "fcf_ps": "Free cash flow / share"}
        # Per-share needs a share count per year. Companies with several share
        # classes (Visa) or filers whose share tags didn't load show company
        # totals instead of "not enough years", and say so.
        for key, total, name in (("eps", "net_income", "Net income"), ("fcf_ps", "fcf", "Free cash flow")):
            if not growth[key].get("available"):
                alt = streak(ys[total])
                if alt.get("available"):
                    alt["note"] = "Per-share counts aren't in the filings for every year, so this tracks the company total."
                    growth[key], labels[key] = alt, f"{name} (company total)"
        btype = (data or {}).get("business_type")
        if btype in FINANCIAL:
            growth["fcf_ps"] = {"available": False, "reason": "Not used for " + ("banks" if btype == "bank" else "insurers")
                                + ": their cash flow swings with loans, deposits and claims, not with how well they earn."}
        elif (data.get("industry_rubric") or {}).get("kind") == "reit":
            growth["fcf_ps"] = {"available": False, "reason": "Use reported FFO for REIT earnings quality."}
        q = (consistency.masked(data, reconciliation) or {}).get("quarterly") or {}
        dots = {"revenue": quarter_dots(q.get("revenue")), "net_income": quarter_dots(q.get("net_income"))}
        if growth["eps"].get("available"):
            tn = _eps_tax_note(ys, growth["eps"], (data or {}).get("currency"))
            if tn and labels["eps"] != "Earnings / share":
                tn = tn.replace("EPS grew", "net income grew")
            growth["eps"]["note"] = " ".join(x for x in (growth["eps"].get("note"), tn) if x) or None
        checks = quality(data or {}, ys, _debt_hint(data or {}, peers, metric), metric)
        shared = (data or {}).get("industry_rubric")
        g = grade(checks, shared)
        if reconciliation["blocking"]:
            g = {**g, "available": False, "letter": "—", "provisional_letter": None,
                 "text": consistency.note(reconciliation), "reasons": reconciliation["blocking"]}

        flags = red_flags(ys, (data or {}).get("business_type"), (data or {}).get("capital"), (data or {}).get("currency"))
        if shared:
            flags = [{"key": f["key"], "title": f.get("label") or f["key"], "text": f.get("label") or "",
                      "learn": "Shared Fundamentals Engine warning."} for f in (data.get("red_flags") or [])]
        jump = new_shares_since_annual(data or {}, ys)
        if jump:
            flags.append({"key": "new_shares", "title": "New shares since the annual report", "text": jump["text"],
                          "learn": "Annual figures only update once a year. The cover page of every 10-Q shows today's share count, "
                                   "so a jump there is dilution you'd otherwise not see for months."})
        avail = [k for k, v in growth.items() if v.get("available")]
        if not avail and not g.get("available") and not any(c["available"] for c in checks):
            return {"available": False, "reason": "No annual filings loaded for this company yet — press Refresh data."}
        headline = _headline(growth, g, flags)
        short = not any(isinstance(r, dict) and r.get("period_end") for r in ((data or {}).get("business_history") or []))
        cur = (data or {}).get("currency") or "USD"
        return {"available": True, "ticker": (data or {}).get("ticker"), "headline": headline,
                "financial_consistency": reconciliation,
                "source_note": " ".join(x for x in (consistency.note(reconciliation), consistency.chart_note(reconciliation), _stale_note(data),
                    (data or {}).get("data_source_note"),
                    f"Figures are in {cur}, the company's reporting currency." if cur != "USD" else None) if x) or None,
                "business_note": ({"bank": "Graded as a bank: return on equity, net margin, capital cushion, book value, efficiency, "
                                           "credit costs, net interest margin and deposits replace return on capital, gross margin, "
                                           "cash conversion and debt.",
                                   "insurer": "Graded as an insurer: return on equity, net margin and book value replace "
                                              "return on capital, gross margin, cash conversion and debt."}
                                  .get(btype)),
                "industry_rubric": shared,
                "partial": ("Showing the last five years only — the 20-year SEC history didn't load this time. "
                            "Press Refresh data to try again.") if short and not (data or {}).get("data_source_note") else None,
                "shares": _with_market_cap(shares_block(_with_market_shares(data or {}, metric), ys), data, zone), "growth": growth, "dots": dots, "checks": checks, "grade": g, "flags": flags,
                "quadrant": quadrant(g, zone, data, methods), "peers": peers, "learn": LEARN,
                "labels": labels}
    except Exception as exc:
        logger.exception("report card failed")
        return {"available": False, "reason": f"Report card unavailable ({type(exc).__name__})."}


def _headline(growth, g, flags):
    rev = growth.get("revenue") or {}
    parts = []
    if rev.get("available"):
        parts.append(f"Sales up {rev['ups']} of the last {rev['of']} years"
                     + (f", {rev['cagr5_fmt']}/yr over 5" if rev.get("cagr5") is not None else ""))
    if g.get("available"):
        parts.append(f"quality {g['letter']} ({g['text'].lower()})")
    parts.append(f"{len(flags)} red flag{'s' if len(flags) != 1 else ''}" if flags else "no red flags")
    return " · ".join(parts)


# --- portfolio audit -------------------------------------------------------------------

def audit_row(ticker: str, card: dict) -> dict:
    """One line per stock: grade, its basis, the price verdict and every reason to doubt either."""
    if not card.get("available"):
        return {"ticker": ticker, "error": card.get("reason") or card.get("error") or "no card"}
    g, q = card.get("grade") or {}, card.get("quadrant") or {}
    conf = q.get("confidence") or {}
    missing = [c["label"] for c in card.get("checks") or [] if not c["available"] and not c.get("not_used")]
    doubts = list(conf.get("reasons") or [])
    if g.get("available") and missing:
        doubts.append("grade missing: " + ", ".join(missing))
    if not g.get("available"):
        doubts.append(g.get("text") or "no grade")
    return {"ticker": ticker, "grade": g.get("letter") if g.get("available") else None,
            "score": g.get("score_fmt"), "checks": f"{g.get('used', 0)} of {g.get('of', 0)}",
            "verdict": q.get("title") if q.get("available") else q.get("text"),
            "price_per_dollar": q.get("cents_fmt"), "discount": q.get("discount_fmt"),
            "confidence": conf.get("label"), "level": conf.get("level"),
            "methods": "; ".join(f"{m['name']} {m['fair_fmt']}" for m in conf.get("methods") or []),
            "flags": [f["title"] for f in card.get("flags") or []],
            "source": card.get("source_note") or "SEC filings", "doubts": doubts}


def audit_html(rows: list[dict]) -> str:
    from html import escape as e
    order = {"low": 0, "medium": 1, "high": 2, None: 0}
    rows = sorted(rows, key=lambda r: (order.get(r.get("level")), r.get("ticker")))
    body = "".join(
        f"<tr class='c-{e(str(r.get('level')))}'><td><b>{e(r['ticker'])}</b></td><td>{e(str(r.get('grade') or '—'))}</td>"
        f"<td>{e(str(r.get('checks') or ''))}</td><td>{e(str(r.get('verdict') or r.get('error') or ''))}</td>"
        f"<td>{e(str(r.get('price_per_dollar') or '—'))} {e(str(r.get('discount') or ''))}</td>"
        f"<td>{e(str(r.get('confidence') or '—'))}</td><td>{e(str(r.get('methods') or ''))}</td>"
        f"<td><ul>{''.join(f'<li>{e(d)}</li>' for d in r.get('doubts') or [])}</ul></td></tr>"
        for r in rows)
    return ("<!doctype html><meta charset=utf-8><title>Report card audit</title>"
            "<style>body{font:14px system-ui;background:#0b0f14;color:#e6edf3;padding:20px}"
            "table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #223;padding:6px;vertical-align:top;text-align:left}"
            "tr.c-low td:first-child{border-left:4px solid #ff6b6b}tr.c-medium td:first-child{border-left:4px solid #e3b341}"
            "tr.c-high td:first-child{border-left:4px solid #2ee6a6}ul{margin:0;padding-left:1rem}</style>"
            "<h1>Report card audit</h1><p>Lowest confidence first. A low-confidence price is never shown as a good price.</p>"
            "<table><tr><th>Ticker</th><th>Grade</th><th>Checks</th><th>Verdict</th><th>Price</th><th>Confidence</th>"
            f"<th>Fair value by method</th><th>Reasons to doubt</th></tr>{body}</table>")
