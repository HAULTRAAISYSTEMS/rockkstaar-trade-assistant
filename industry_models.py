"""The valuation model that fits the kind of business.

One DCF does not fit every company. Deposits are a bank's raw material, a REIT's
depreciation is mostly an accounting charge, a chipmaker's earnings swing with
the cycle, and a young company has no profit to value yet. This picks the
industry model and runs it on the filed figures already in the app.

  bank / insurer  justified price-to-book: book value × (ROE − g) ÷ (r − g)
  reit            funds from operations (net income + depreciation) × its own
                  median price / FFO
  utility         earnings × its own median P/E (regulated, steady earners)
  semis/cyclical  normalised earnings (median net margin over the cycle ×
                  latest sales) × its own median P/E
  saas            Rule of 40 and EV / sales against its own history
  early stage     no fair value: cash runway, dilution and growth instead
  standard        the cash-flow DCF and the buy-targets card already fit

Kept honest:
* every multiple is the company's *own* history, point in time (a month is
  priced only on the annual report public by then, fiscal year end + 90 days);
* the two stated assumptions (cost of equity 10%, long-run growth 3%) are shown
  with the result and are the only numbers not from a filing or a price;
* when an input is missing the model says what is missing and shows no value.
"""
from __future__ import annotations

from datetime import date
from statistics import median

import business_type
import industry_rubric
import historical_multiples as hm

COST_OF_EQUITY = 0.10
LONG_RUN_GROWTH = 0.03
CYCLE_YEARS = 5

KINDS = {
    "bank": ("Bank", "Justified price-to-book"),
    "insurer": ("Insurer", "Justified price-to-book"),
    "reit": ("REIT", "Price / funds from operations"),
    "utility": ("Utility", "Earnings × own median P/E"),
    "semis": ("Semiconductors", "Normalised (through-the-cycle) earnings"),
    "cyclical": ("Cyclical", "Normalised (through-the-cycle) earnings"),
    "saas": ("Software / SaaS", "Rule of 40 and EV / sales"),
    "early_stage": ("Early stage", "Cash runway — no fair value yet"),
    "standard": ("Standard operating company", "Cash-flow DCF and buy targets"),
}
CYCLICAL_WORDS = ("auto manufacturer", "steel", "chemical", "oil & gas", "oil and gas", "mining", "metals",
                  "airline", "homebuilder", "residential construction", "paper", "building materials",
                  "trucking", "marine shipping", "farm & heavy", "aluminum", "copper", "coal")
SOFTWARE_WORDS = ("software", "saas", "application software", "infrastructure software")


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _money(v, d=2):
    if v is None:
        return "—"
    a = abs(v)
    if a >= 1e9:
        return f"{'-' if v < 0 else ''}${a / 1e9:,.1f}B"
    if a >= 1e6:
        return f"{'-' if v < 0 else ''}${a / 1e6:,.0f}M"
    return f"{'-' if v < 0 else ''}${a:,.{d}f}"


def _pct(v, d=1):
    return "—" if v is None else f"{v * 100:.{d}f}%"


def _x(v):
    return "—" if v is None else f"{v:.1f}x"


def _years(data) -> list[dict]:
    """Annual rows newest first."""
    rows = [r for r in (data or {}).get("business_history") or [] if r.get("period_end")]
    return sorted(rows, key=lambda r: str(r["period_end"]), reverse=True)


def _gross_margin(y):
    rev, gp = _num(y.get("revenue")), _num(y.get("gross_profit"))
    return gp / rev if rev and gp is not None and rev > 0 else None


def classify(ticker: str, data: dict) -> tuple[str, str]:
    """(kind, why). Filing evidence and the existing business-type grading first."""
    d = data or {}
    bt = d.get("business_type") or business_type.classify(ticker, d.get("sector"), d.get("industry"))
    shared = industry_rubric.classify(d, ticker)
    if shared in ("bank", "insurer", "capital_markets"):
        bt = "bank" if shared == "capital_markets" else shared
        return bt, f"Graded as {industry_rubric.LABELS[shared]}: {business_type.WHY[bt]}."
    text = f"{d.get('sector') or ''} {d.get('industry') or ''}".lower()
    years = _years(d)
    latest = years[0] if years else {}
    rev = _num(latest.get("revenue"))
    ni, cfo = _num(latest.get("net_income")), _num(latest.get("cfo"))
    if shared == "reit":
        return "reit", "Listed as a real estate investment trust."
    if shared == "utility":
        return "utility", "Listed as a utility."
    if shared == "semis":
        return "semis", "Listed as a semiconductor company — earnings follow the chip cycle."
    if rev is not None and rev < 100e6 and (ni is None or ni <= 0) and (cfo is None or cfo <= 0):
        return "early_stage", "Under $100M in sales with no profit or operating cash flow yet."
    if shared == "software":
        gm = _gross_margin(latest)
        if gm is None or gm >= 0.6:
            return "saas", "Listed as software" + (f" with a {_pct(gm, 0)} gross margin." if gm else ".")
    if ticker.upper() == "TSLA":
        return "cyclical", "Automotive demand is cyclical. Compare through-cycle earnings with automotive and energy segment assumptions."
    if shared == "cyclical" or any(w in text for w in CYCLICAL_WORDS):
        return "cyclical", "Its industry's earnings rise and fall with the economic cycle."
    if not years:
        return "standard", "No filed history to choose a specialised model."
    if (ni is None or ni <= 0) and (cfo is None or cfo <= 0) and rev is not None and rev < 500e6:
        return "early_stage", "No profit or operating cash flow yet."
    return "standard", "A standard operating company — the cash-flow DCF fits."


def _monthly(data, bars, fn) -> list[float]:
    """fn(price, fiscal_row) at every month end, point in time."""
    years = hm.annual_rows(data)
    out = []
    for d, close in hm.month_ends(bars):
        fy = None
        for y in years:
            if y["public"] <= d:
                fy = y
        if fy:
            v = fn(close, fy)
            if v is not None:
                out.append(v)
    return out


def _metric(label, value_fmt, formula, inputs, limits="", source="SEC annual filings"):
    return {"label": label, "value_fmt": value_fmt,
            "inspect": {"title": label, "formula": formula, "inputs": [i for i in inputs if i],
                        "source": source, "limits": limits}}


def _result(kind, why, **kw):
    label, model = KINDS[kind]
    out = {"available": False, "kind": kind, "kind_label": label, "model": model, "why": why,
           "fair": None, "fair_fmt": "—", "metrics": [], "assumptions": [], "limitations": [], "missing": []}
    out.update(kw)
    if out["fair"] is not None and out.get("price"):
        out["vs_price"] = out["fair"] / out["price"] - 1
        out["vs_price_fmt"] = f"{out['vs_price']:+.0%}"
    return out


def _median_pe(data, bars):
    vals = _monthly(data, bars, lambda p, fy: hm.multiples_at(p, fy)["pe"])
    return (median(vals), len(vals)) if len(vals) >= 12 else (None, len(vals))


def _book(kind, why, d, price, shares):
    years = _years(d)
    ni = _num(years[0].get("net_income")) if years else None
    equity = _num((d.get("capital") or {}).get("equity"))
    r, g = COST_OF_EQUITY, LONG_RUN_GROWTH
    missing = [m for m, v in (("net income", ni), ("shareholders' equity", equity), ("shares", shares)) if not v]
    if missing:
        return _result(kind, why, price=price, missing=missing)
    roe = ni / equity
    bvps = equity / shares
    assumptions = [f"cost of equity {_pct(r, 0)} (stated assumption)", f"long-run growth {_pct(g, 0)} (stated assumption)"]
    metrics = [_metric("Return on equity", _pct(roe), "net income ÷ shareholders' equity",
                       [f"net income {_money(ni)}", f"equity {_money(equity)}"], "One year; a single bad year moves it a lot."),
               _metric("Book value per share", _money(bvps), "equity ÷ shares", [f"{_money(equity)} ÷ {shares:,.0f}"]),
               _metric("Price / book", _x(price / bvps) if price else "—", "price ÷ book value per share",
                       [f"price {_money(price)}", f"book {_money(bvps)}"], source="Live quote and filing")]
    if roe <= g:
        return _result(kind, why, price=price, metrics=metrics, assumptions=assumptions,
                       limitations=["Return on equity is at or below long-run growth, so the justified multiple "
                                    "is not meaningful — the business is not earning its cost of capital."])
    pb = (roe - g) / (r - g)
    fair = bvps * pb
    metrics.append(_metric("Justified price / book", _x(pb), "(ROE − g) ÷ (r − g)",
                           [f"ROE {_pct(roe)}", f"g {_pct(g, 0)}", f"r {_pct(r, 0)}"],
                           "Very sensitive to the cost of equity; a bank earning more than it can sustain looks too cheap."))
    lim = ["Book value is accounting value; loan losses or reserve changes not yet booked are not in it."]
    if kind == "insurer":
        lim.append("Underwriting quality (the combined ratio) is not in the filings the app reads yet.")
    return _result(kind, why, available=True, price=price, fair=fair, fair_fmt=_money(fair), metrics=metrics,
                   assumptions=assumptions, limitations=lim,
                   formula=f"book value per share {_money(bvps)} × justified P/B {_x(pb)}")


def _reit(kind, why, d, bars, price, shares):
    years = _years(d)
    y = years[0] if years else {}
    ni, da = _num(y.get("net_income")), _num(y.get("da"))
    if ni is None or da is None or not shares:
        return _result(kind, why, price=price, missing=[m for m, v in (("net income", ni), ("depreciation", da),
                                                                      ("shares", shares)) if v is None or not v])
    ffo = ni + abs(da)
    ffo_ps = ffo / shares

    def p_ffo(p, fy):
        a = next((r for r in years if str(r["period_end"])[:10] == fy["end"].isoformat()), None)
        if not a or not fy.get("shares"):
            return None
        f = (_num(a.get("net_income")) or 0) + abs(_num(a.get("da")) or 0)
        return p * fy["shares"] / f if f > 0 else None
    vals = _monthly(d, bars, p_ffo)
    metrics = [_metric("FFO per share", _money(ffo_ps), "(net income + depreciation & amortisation) ÷ shares",
                       [f"net income {_money(ni)}", f"D&A {_money(abs(da))}", f"shares {shares:,.0f}"],
                       "Simplified FFO: gains on property sales are not subtracted and maintenance capex "
                       "(for AFFO) is not separated in the filings the app reads."),
               _metric("Price / FFO today", _x(price / ffo_ps) if price and ffo_ps > 0 else "—",
                       "price ÷ FFO per share", [f"{_money(price)} ÷ {_money(ffo_ps)}"], source="Live quote and filing")]
    if len(vals) < 12 or ffo_ps <= 0:
        return _result(kind, why, price=price, metrics=metrics, missing=["at least a year of month-end P/FFO history"])
    med = median(vals)
    fair = ffo_ps * med
    metrics.append(_metric("Own median P/FFO", _x(med), "median of month-end price ÷ FFO, point in time",
                           [f"{len(vals)} months"], "Relative to its own history, not to other REITs."))
    return _result(kind, why, available=True, price=price, fair=fair, fair_fmt=_money(fair), metrics=metrics,
                   limitations=["A REIT that always traded rich stays rich at its median.",
                                "Simplified FFO, not the company's reported (adjusted) FFO."],
                   formula=f"FFO per share {_money(ffo_ps)} × own median P/FFO {_x(med)}")


def _normalised(kind, why, d, bars, price, shares):
    years = _years(d)
    margins = [(_num(r.get("net_income")) / _num(r.get("revenue")))
               for r in years[:10] if _num(r.get("revenue")) and _num(r.get("net_income")) is not None]
    rev = _num(years[0].get("revenue")) if years else None
    ni = _num(years[0].get("net_income")) if years else None
    if len(margins) < CYCLE_YEARS or not rev or not shares:
        return _result(kind, why, price=price,
                       missing=[f"{CYCLE_YEARS}+ years of sales and profit (have {len(margins)})"] if len(margins) < CYCLE_YEARS
                       else ["sales or shares"])
    m = median(margins)
    eps_norm = rev * m / shares
    eps_now = ni / shares if ni is not None else None
    med_pe, n = _median_pe(d, bars)
    where = ("above" if margins[0] > m * 1.15 else "below" if margins[0] < m * 0.85 else "near")
    metrics = [_metric("Net margin now", _pct(margins[0]), "net income ÷ sales, latest year",
                       [f"{_money(ni)} ÷ {_money(rev)}"]),
               _metric(f"Median margin ({len(margins)} yrs)", _pct(m), "median net margin across the years filed",
                       [_pct(x) for x in margins], "Assumes the past cycle is a fair guide to the next one."),
               _metric("Normalised EPS", _money(eps_norm), "latest sales × median margin ÷ shares",
                       [f"{_money(rev)} × {_pct(m)} ÷ {shares:,.0f}"]),
               _metric("EPS as reported", _money(eps_now), "net income ÷ shares", [f"{_money(ni)} ÷ {shares:,.0f}"])]
    if med_pe is None or eps_norm <= 0:
        return _result(kind, why, price=price, metrics=metrics, cycle=where,
                       missing=["a year of month-end P/E history" if med_pe is None else "positive normalised earnings"])
    fair = eps_norm * med_pe
    metrics.append(_metric("Own median P/E", _x(med_pe), "median month-end P/E, point in time", [f"{n} months"]))
    note = {"above": "Margins are above their cycle median — reported earnings likely overstate earning power.",
            "below": "Margins are below their cycle median — reported earnings likely understate earning power.",
            "near": "Margins are near their cycle median."}[where]
    losses = sum(1 for x in margins if x < 0)
    lim = [note]
    if losses:
        lim.append(f"The window includes {losses} loss year{'s' if losses > 1 else ''}. If those were start-up "
                   "losses rather than a downturn, normalised earnings are understated.")
    return _result(kind, why, available=True, price=price, fair=fair, fair_fmt=_money(fair), metrics=metrics,
                   cycle=where, limitations=lim + ["Buying cyclicals at a low P/E on peak earnings is the classic trap; "
                                             "this model prices the middle of the cycle instead."],
                   formula=f"normalised EPS {_money(eps_norm)} × own median P/E {_x(med_pe)}")


def _utility(kind, why, d, bars, price, shares):
    years = _years(d)
    ni = _num(years[0].get("net_income")) if years else None
    med_pe, n = _median_pe(d, bars)
    if not ni or ni <= 0 or not shares or med_pe is None:
        return _result(kind, why, price=price, missing=[m for m, v in (("positive net income", ni and ni > 0),
                                                                      ("shares", shares), ("P/E history", med_pe)) if not v])
    eps = ni / shares
    fair = eps * med_pe
    return _result(kind, why, available=True, price=price, fair=fair, fair_fmt=_money(fair),
                   metrics=[_metric("EPS", _money(eps), "net income ÷ shares", [f"{_money(ni)} ÷ {shares:,.0f}"]),
                            _metric("Own median P/E", _x(med_pe), "median month-end P/E, point in time", [f"{n} months"])],
                   limitations=["Rate base and allowed return (the drivers regulators set) are not in the data the app reads.",
                                "Utilities trade with interest rates; a median from low-rate years can overstate value."],
                   formula=f"EPS {_money(eps)} × own median P/E {_x(med_pe)}")


def _saas(kind, why, d, bars, price, shares):
    years = _years(d)
    if len(years) < 2:
        return _result(kind, why, price=price, missing=["two years of sales"])
    y, p = years[0], years[1]
    rev, prev = _num(y.get("revenue")), _num(p.get("revenue"))
    cfo, capex, sbc = _num(y.get("cfo")), _num(y.get("capex")), _num(y.get("sbc"))
    growth = rev / prev - 1 if rev and prev else None
    fcf = cfo - abs(capex) if cfo is not None and capex is not None else None
    fcf_adj = fcf - sbc if fcf is not None and sbc is not None else None
    margin = (fcf_adj if fcf_adj is not None else fcf) / rev if rev and fcf is not None else None
    r40 = growth + margin if growth is not None and margin is not None else None
    metrics = [_metric("Revenue growth", _pct(growth), "latest year ÷ prior year − 1", [f"{_money(rev)} vs {_money(prev)}"]),
               _metric("FCF margin" + (" after stock pay" if fcf_adj is not None else ""), _pct(margin),
                       "(operating cash flow − capex" + (" − stock-based pay" if fcf_adj is not None else "") + ") ÷ sales",
                       [f"OCF {_money(cfo)}", f"capex {_money(abs(capex) if capex is not None else None)}",
                        f"stock pay {_money(sbc)}" if sbc is not None else ""],
                       "Stock-based pay is a real cost; adding it back flatters software companies."),
               _metric("Rule of 40", _pct(r40, 0), "revenue growth + FCF margin",
                       [f"{_pct(growth)} + {_pct(margin)}"], "40%+ is the usual bar for a healthy software business.")]
    vals = _monthly(d, bars, lambda pr, fy: hm.multiples_at(pr, fy)["ev_sales"])
    cash, debt = _num(y.get("cash")), _num(y.get("debt"))
    if len(vals) < 12 or not rev or not shares or cash is None or debt is None:
        return _result(kind, why, price=price, metrics=metrics, rule_of_40=r40,
                       missing=["a year of EV / sales history, cash and debt"])
    med = median(vals)
    fair = (rev * med + cash - debt) / shares
    metrics.append(_metric("Own median EV / sales", _x(med), "median month-end EV ÷ sales, point in time", [f"{len(vals)} months"]))
    lim = ["A sales multiple says nothing about whether the company will ever earn its keep — read it with the Rule of 40."]
    if r40 is not None and r40 < 0.4:
        lim.insert(0, f"Rule of 40 is {_pct(r40, 0)}: below the bar, so its historical multiple may not hold.")
    return _result(kind, why, available=True, price=price, fair=fair, fair_fmt=_money(fair), metrics=metrics,
                   rule_of_40=r40, limitations=lim,
                   formula=f"(sales {_money(rev)} × own median EV/sales {_x(med)} + cash − debt) ÷ shares")


def _early(kind, why, d, price, shares):
    years = _years(d)
    y = years[0] if years else {}
    cash, cfo, capex = _num(y.get("cash")), _num(y.get("cfo")), _num(y.get("capex"))
    burn = -(cfo - abs(capex)) if cfo is not None and capex is not None else None
    runway = cash / burn if cash is not None and burn and burn > 0 else None
    sh_now = _num(y.get("diluted_shares"))
    sh_prev = _num(years[1].get("diluted_shares")) if len(years) > 1 else None
    dil = sh_now / sh_prev - 1 if sh_now and sh_prev else None
    rev = _num(y.get("revenue"))
    prev = _num(years[1].get("revenue")) if len(years) > 1 else None
    growth = rev / prev - 1 if rev and prev else None
    metrics = [_metric("Cash", _money(cash), "cash and equivalents, latest annual report", [_money(cash)]),
               _metric("Yearly cash burn", _money(burn) if burn and burn > 0 else "None — cash positive",
                       "−(operating cash flow − capex)", [f"OCF {_money(cfo)}", f"capex {_money(capex)}"]),
               _metric("Runway", f"{runway:.1f} years" if runway else "—", "cash ÷ yearly burn",
                       [f"{_money(cash)} ÷ {_money(burn)}"] if runway else [], "Ignores new funding and changes in burn."),
               _metric("Share dilution (1 yr)", _pct(dil), "diluted shares ÷ prior year − 1",
                       [f"{sh_now:,.0f} vs {sh_prev:,.0f}" if sh_now and sh_prev else ""]),
               _metric("Revenue growth", _pct(growth), "latest year ÷ prior year − 1", [f"{_money(rev)} vs {_money(prev)}"])]
    return _result(kind, why, price=price, metrics=metrics, insufficient=True,
                   limitations=["No profit or cash flow to value: any fair value would be a guess. "
                                "Valuation confidence is Insufficient — size any position as a speculation."])


def build(data: dict, ticker: str, price: float | None, bars: dict | None = None, shares: float | None = None) -> dict:
    """The industry model for this company. Never raises."""
    try:
        kind, why = classify(ticker, data)
        d = data or {}
        if shares is None:
            years = _years(d)
            shares = (_num((d.get("business_ttm") or {}).get("diluted_shares"))
                      or (_num(years[0].get("diluted_shares")) if years else None))
        price = _num(price)
        if kind in ("bank", "insurer"):
            out = _book(kind, why, d, price, shares)
        elif kind == "reit":
            out = _reit(kind, why, d, bars, price, shares)
        elif kind in ("semis", "cyclical"):
            out = _normalised(kind, why, d, bars, price, shares)
        elif kind == "utility":
            out = _utility(kind, why, d, bars, price, shares)
        elif kind == "saas":
            out = _saas(kind, why, d, bars, price, shares)
        elif kind == "early_stage":
            out = _early(kind, why, d, price, shares)
        else:
            out = _result(kind, why, price=price, standard=True)
        out["as_of"] = date.today().isoformat()
        return out
    except Exception as exc:  # never break the page
        return {"available": False, "kind": "standard", "kind_label": "Unknown", "model": "", "why": "",
                "error": str(exc)[:200], "metrics": [], "limitations": [], "missing": [], "assumptions": []}
