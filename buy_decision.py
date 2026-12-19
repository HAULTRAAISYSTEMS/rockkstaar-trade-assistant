"""Long-term buy decision: is this a good price for a 5+ year owner?

Answers four questions from data the app already holds:

1. Is the business worth owning?  The saved M.C.F.F. quality verdict.
2. What is it worth?  A weighted estimate from the filing model and
   a compatible cash flow, profit, book or dividend comparison.
3. Am I getting a discount?  Cents paid per $1 of value, against the central
   value and against the conservative (lowest) value.
4. Is now a good time?  Expected 5-year annual return through two lenses —
   the value gap closing over five years, and cash yield plus growth — and
   the lower of the two compared with the hurdle rate the user sets.

Nothing here is invented: every number traces to the saved model, the filed
inputs or the method table, and missing inputs are named. Confidence is
"high" only when the data is verified AND the independent methods agree.
"""
from __future__ import annotations

import logging
from statistics import median

import valuation_blend as blend
import valuation_policy as vp

logger = logging.getLogger(__name__)

HURDLE_DEFAULT = 0.10
HURDLE_MIN, HURDLE_MAX = 0.04, 0.25
HURDLE_SETTING = "buy_hurdle_rate"
YEARS = 5
GROWTH_CAP = 0.25          # owner-earnings: years 1-5 growth is capped here
LONG_RUN = 0.03            # owner-earnings: growth after year 10
HIGH_SPREAD = 0.15         # independent methods within 15% of each other -> can be high
MEDIUM_SPREAD = 0.35       # beyond 35% the methods disagree -> low
TERMINAL_MAX_HIGH = 0.75
SPREAD_REASON = "Scenario spread is wide"
DIRECTION_MARGIN = 0.05
YOUNG_YEARS = 5           # under this many fiscal years of filings: young-company outlook
YOUNG_PREMIUM = 0.05      # extra return asked of a young company before buying    # price this far outside every method's value: direction is clear
ENTRY_TARGET = 0.20        # the owner's long-run return goal; a separate entry price, never a discount rate
TEN_YEARS = 10
BUY_MARGIN = 0.03          # Buy zone needs the hurdle plus three points

VERDICTS = {
    "load": ("Load the boat", "Exceptional: the conservative 5-year return clears 20% a year, the price is at or below "
                              "the bear-case value, and the business passes M.C.F.F."),
    "strong": ("Strong buy", "Significant discount: the conservative 5-year return clears 20% a year and the price "
                             "sits well below fair value."),
    "accumulate": ("Accumulation", "Attractive: the expected return clears your hurdle with room to spare and the price "
                                   "is below fair value. Spreading purchases over time limits the cost of being early."),
    "starter": ("Starter position", "The expected return clears your hurdle, but without much margin. "
                                    "A small first position is reasonable."),
    "watch": ("Watchlist", "Monitor closely: the business may be worth owning, but at this price the expected return "
                           "is just below your hurdle."),
    "overvalued": ("Overvalued: avoid chasing", "The price is well above what the cash flows support for a 5-year owner."),
    "quality": ("Thesis compromised", "The M.C.F.F. check did not pass. A cheap price does not fix a weak business."),
    "withheld": ("Not enough agreement to act", "The data or the methods do not agree well enough to give a buy signal. "
                                                "The numbers below are research only."),
    "nodata": ("Not enough data yet", "A verified model and a current price are needed first."),
}


ZONES = ("load", "strong", "accumulate", "starter", "watch", "overvalued")   # price zones, best first
MOS_DEFAULT = 0.20         # margin of safety asked for a Strong buy, as a discount to fair value
WATCH_BAND = 0.04          # Watchlist: expected return within four points below the hurdle


def _n(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def hurdle(raw=None):
    """Validated hurdle rate as a fraction. Accepts 10 or 0.10."""
    v = _n(raw)
    if v is None:
        return HURDLE_DEFAULT
    if v > 1:
        v /= 100
    if not HURDLE_MIN <= v <= HURDLE_MAX:
        raise ValueError(f"Set a hurdle between {HURDLE_MIN:.0%} and {HURDLE_MAX:.0%}.")
    return round(v, 4)


def owner_earnings_value(inputs, discount, growth):
    """Per-share value of today's free cash flow after stock pay.

    Five years of capped growth fade to 3% by year ten. For filed models
    stock pay is already expensed, so it is not also charged as dilution.
    Financing is adjusted before applying the enterprise-to-equity bridge.
    """
    d = inputs or {}
    fcf, sbc, shares = _n(d.get("fcf")), _n(d.get("sbc")) or 0.0, _n(d.get("shares"))
    r, g = _n(discount), _n(growth)
    missing = [name for name, v in (("free cash flow", fcf), ("share count", shares),
                                    ("discount rate", r), ("growth assumption", g)) if v is None]
    if d.get("filed_basis"):
        if _n(d.get("sbc")) is None or sbc < 0:
            missing.append("filed stock pay")
        if _n(d.get("after_tax_interest")) is None and d.get("debt") != 0:
            missing.append("interest on operating financing")
    if missing or shares <= 0:
        return {"value": None, "missing": missing or ["positive shares"]}
    # Normalize free cash flow over the business cycle: the median free cash flow
    # margin of the trailing year and up to four filed years, applied to trailing
    # revenue. One peak year (or one heavy-investment year) no longer sets the value.
    rev = _n(d.get("revenue"))
    margins = [m for m in ([_n(d.get("fcf_margin"))] + [_n(h.get("fcf_margin")) for h in (d.get("historical") or [])[:4]])
               if m is not None and -1 < m < 1]
    normalized = None
    if rev and rev > 0 and len(margins) >= 3:
        normalized = median(margins)
        fcf = rev * normalized
    owner = fcf - sbc
    if d.get("filed_basis"):
        # Convert levered cash flow to firm cash before subtracting debt.
        owner += (_n(d.get("after_tax_interest")) or 0) - (_n(d.get("after_tax_investment_interest")) or 0)
    if owner <= 0:
        return {"value": None, "missing": ["positive free cash flow after stock pay"]}
    if r <= LONG_RUN + 0.01:
        return {"value": None, "missing": ["a discount rate above long-run growth"]}
    dilution = 0.0 if d.get("filed_basis") else max(_n(d.get("dilution")) or 0.0, 0.0)
    g1 = max(min(g - dilution, GROWTH_CAP), 0.0)
    per = owner / shares
    pv, f = 0.0, per
    path = []
    for t in range(1, 11):
        gt = g1 if t <= 5 else g1 + (LONG_RUN - g1) * (t - 5) / 5
        f *= 1 + gt
        pv += f / (1 + r) ** t
        path.append(f)
    terminal = f * (1 + LONG_RUN) / (r - LONG_RUN) / (1 + r) ** 10
    net_cash = ((_n(d.get("cash")) or 0) + (_n(d.get("short_term_investments")) or 0) - (_n(d.get("debt")) or 0)) / shares
    if d.get("filed_basis"):
        import future_projection as fp
        net_cash = fp._bridge(d) / shares
        if d.get("after_tax_investment_interest") is None:
            # Exclude investments whose income is still in owner cash.
            net_cash -= (_n(d.get("bridge_investments")) or 0) / shares
    value = pv + terminal + net_cash
    if value <= 0:
        return {"value": None, "missing": ["positive value after net debt"]}
    return {"value": value, "owner_per_share": per, "growth_1_5": g1, "discount": r,
            "cash_path": path, "terminal_growth": LONG_RUN,
            "normalized_margin": normalized, "margins_used": len(margins) if normalized is not None else 1,
            "terminal_share": terminal / (pv + terminal), "net_cash_per_share": net_cash,
            "formula": "Free cash flow after stock pay per share, grown 5 years, faded to 3% by year 10, "
                       "discounted at the model rate, plus net cash per share"}


def expected_returns(price, central, discount, owner_per_share, growth_1_5, dividend_yield=0.0):
    """Two 5-year annual return lenses. Returns (value_gap, yield_growth)."""
    p, v, r = _n(price), _n(central), _n(discount)
    gap = (1 + r) * (v / p) ** (1 / YEARS) - 1 if p and v and r is not None and p > 0 and v > 0 else None
    yg = None
    if p and owner_per_share is not None and growth_1_5 is not None:
        yg = owner_per_share / p + growth_1_5
    return gap, yg


def ten_year_return(price, central, discount):
    """Annual return over 10 years if value closes the gap to the central value.

    Value-gap lens only: the cash-yield lens depends on a five-year growth
    path, so it is not extended here. Returns None when inputs are missing.
    """
    p, v, r = _n(price), _n(central), _n(discount)
    if not (p and v and r is not None and p > 0 and v > 0):
        return None
    return (1 + r) * (v / p) ** (1 / TEN_YEARS) - 1


def hurdle_price(central, conservative, discount, h, owner_per_share, growth_1_5):
    """Highest price at which both lenses still return the hurdle."""
    prices = []
    r = _n(discount)
    v = _n(conservative) or _n(central)
    if v and r is not None:
        prices.append(v * ((1 + r) / (1 + h)) ** YEARS)
    if owner_per_share and growth_1_5 is not None and h > growth_1_5:
        prices.append(owner_per_share / (h - growth_1_5))
    return min(prices) if prices else None


def shareholder_yield(price, inputs):
    """Cash actually reaching owners each year, as a % of the price paid.

    Dividend yield (trailing dividends paid / market value) minus the yearly
    growth in share count (dilution; negative when buybacks shrink it). Both
    from filings. The return lenses already count dilution through per-share
    growth; this shows it as its own line so it is never hidden.
    """
    d = inputs or {}
    p, shares = _n(price), _n(d.get("shares"))
    if not p or not shares:
        return None
    div = _n(d.get("dividends"))
    div_yield = abs(div) / (shares * p) if div else 0.0
    dil = _n(d.get("dilution"))
    out = {"dividend_yield": div_yield, "dilution": dil,
           "net_buyback_yield": -dil if dil is not None else None,
           "total": div_yield - dil if dil is not None else None,
           "dividends_reported": div is not None}
    owner = (_n(d.get("fcf")) or 0) - (_n(d.get("sbc")) or 0)
    out["owner_yield"] = owner / shares / p if owner > 0 else None
    notes = []
    if dil is not None and dil > 0.01:
        notes.append(f"The share count grew {dil:.1%} last year: new stock is taking that much of the company from "
                     f"existing owners every year.")
    elif dil is not None and dil < -0.01:
        notes.append(f"Buybacks shrank the share count {abs(dil):.1%} last year, so each share owns more of the business.")
    if dil is None:
        notes.append("Share-count change isn't available yet, so buybacks and dilution are not shown.")
    if out["total"] is not None and out["owner_yield"] is not None and out["total"] < 0 < out["owner_yield"]:
        notes.append("The business makes cash, but more value leaves through new shares than returns as dividends "
                     "and buybacks.")
    out["notes"] = notes
    return out


def gap_reason(inputs, base, dcf, oe):
    """One plain sentence on why the DCF and owner earnings disagree."""
    oev = (oe or {}).get("value")
    rev, opi, tax = _n(inputs.get("revenue")), _n(inputs.get("operating_income")), _n(inputs.get("tax_rate"))
    if not (dcf and oev and rev and opi is not None and tax is not None):
        return None
    nopat_m = opi * (1 - tax) / rev
    owner_m = (oe["owner_per_share"] * _n(inputs.get("shares"))) / rev if _n(inputs.get("shares")) else None
    if owner_m is None:
        return None
    basis = "Normalized owner cash" if oe.get("normalized_margin") is not None else "Trailing owner cash"
    cash_label = "Owner earnings start from cash" if oe.get("normalized_margin") is None else basis
    cash_pct = f"{owner_m:.0%}" if abs(owner_m) >= .01 else f"{owner_m:.2%}"
    if oev > dcf:
        return (f"{cash_label}: {cash_pct} of revenue left after capital spending and stock pay. "
                f"The DCF starts from accounting profit: a {nopat_m:.0%} after-tax operating margin moving to "
                f"{_n(base.get('margin')) or 0:.0%}. When cash keeps running above profit (prepaid subscriptions, "
                f"non-cash amortization), owner earnings is the better guide; when it's a one-off, the DCF is.")
    return (f"The DCF expects margins to reach {_n(base.get('margin')) or 0:.0%}, while {basis.lower()} is "
            f"{owner_m:.2%} of revenue after capital spending and stock pay — heavy investment now, or margins "
            f"the business has not yet shown.")


def plain_reasons(reasons):
    """Each reason in plain words, tagged as a fixable data gap or a business limit."""
    import confidence_audit as ca
    out = []
    for r in reasons or []:
        kind, text = ca.classify(r)
        if kind == ca.REVIEW:
            low = r.lower()
            business = ("disagree", "one valuation method", "must be positive", "negative", "loss")
            kind = ca.BUSINESS if any(w in low for w in business) else ca.DATA
        out.append({"kind": kind, "text": text})
    return out


def ladder(d):
    """Positions (0-100) for the price ladder, with label rows so nothing overlaps."""
    act = d.get("live") and (d.get("confidence") or {}).get("level") in ("medium", "high")
    price = _n(d.get("price"))
    methods = [m for m in d.get("methods") or [] if _n(m.get("value"))]
    if not price or not methods:
        return None
    pts = [price] + [m["value"] for m in methods]
    if act and _n(d.get("buy_below")):
        pts.append(d["buy_below"])
    lo, hi = min(pts) * 0.85, max(pts) * 1.08
    pos = lambda v: round((v - lo) / (hi - lo) * 100, 1)
    vals = sorted(m["value"] for m in methods)
    short = {"dcf": "DCF", "owner": "Owner earnings", "residual_income": "Residual income", "ptbv": "P/TBV"}
    below, last = [], {}
    for m in sorted(methods, key=lambda m: m["value"]):
        p = pos(m["value"])
        row = 0 if p - last.get(0, -99) >= 22 else (1 if p - last.get(1, -99) >= 22 else 0)
        last[row] = p
        below.append({"label": short.get(m["key"], m["label"]), "value": m["value"], "pos": p, "row": row})
    above = [{"kind": "now", "value": price, "pos": pos(price), "row": 0}]
    if act and _n(d.get("buy_below")):
        bp = pos(d["buy_below"])
        above.append({"kind": "hurdle", "value": d["buy_below"], "pos": bp,
                      "row": 1 if abs(bp - above[0]["pos"]) < 20 else 0})
    return {"band_from": pos(vals[0]), "band_to": pos(vals[-1]), "central": pos(d.get("fair_value") or median(vals)),
            "above": above, "below": below, "rows_below": 1 + max(b["row"] for b in below),
            "rows_above": 1 + max(a["row"] for a in above)}


def young_outlook(point, full, hurdle_rate, price):
    """For a company with under five years of filings: a 5-year outlook from
    what it has filed — revenue today and in year 5 under bear, base and bull,
    plus what the base case is worth — built by rerunning the saved model."""
    inputs = (full or {}).get("inputs") or {}
    years = inputs.get("history_years")
    if years is None or years >= YOUNG_YEARS or inputs.get("method") != "fcff" or inputs.get("missing"):
        return None
    if years == 0 and (inputs.get("filed_quarters") or 0) >= 8:
        return None    # annual history failed to load for an established filer: not a young company
    try:
        import intrinsic_research as research
        quote = {"price": price, "as_of": (point or {}).get("price_as_of"), "current": bool(price)}
        model = research.result(inputs, quote, baseline=full.get("assumptions"), costs=full.get("capital_cost"))
    except Exception as exc:
        logger.debug("young outlook: %s", exc)
        return None
    rev = _n(inputs.get("revenue"))
    paths = {}
    for case in ("bear", "base", "bull"):
        sc = (model.get("scenarios") or {}).get(case) or {}
        fc = sc.get("forecast") or []
        y5 = next((f for f in fc if f.get("year") == 5), None)
        paths[case] = {"value": _n(sc.get("value")), "growth": _n((sc.get("assumptions") or {}).get("growth")),
                       "revenue_y5": _n((y5 or {}).get("revenue")),
                       "margin_y5": _n((y5 or {}).get("margin"))}
    return {"years": years, "quarters": inputs.get("filed_quarters"), "revenue": rev, "paths": paths,
            "premium": YOUNG_PREMIUM, "hurdle": hurdle_rate + YOUNG_PREMIUM,
            "note": (f"Only {years} fiscal year{'s' if years != 1 else ''} of filings. This outlook uses what it has "
                     f"filed; the buy price asks {YOUNG_PREMIUM:.0%} a year more than your hurdle for the extra risk.")}


def believe(price, inputs, base, model_growth):
    """'What you have to believe': the starting growth today's price implies
    (reverse DCF on the saved model), next to what the company has delivered."""
    try:
        import intrinsic_value as iv
        if not (price and inputs and base) or "missing" not in inputs:
            return None
        implied = iv.reverse(price, inputs, base)
        hist = [x for x in (inputs.get("revenue_growths") or []) if _n(x) is not None]
        b = iv.reverse_plausibility(implied, hist, 10)
    except Exception:
        return None
    if not b:
        return None
    parts = [f"At ${price:,.2f}, the price assumes revenue growth of about {b['implied']:.0%} a year to start, "
             f"fading over 10 years."]
    if b.get("historical") is not None:
        parts.append(f"The company has grown about {b['historical']:.0%} a year recently")
        parts[-1] += f"; the model's base case uses {model_growth:.0%}." if model_growth is not None else "."
    b["sentence"] = " ".join(parts)
    b["model_growth"] = model_growth
    return b


def _projection(point, full, price, mos, owner, scenario="base", **options):
    """Year-by-year projection of the saved model for one scenario, plus the returns it implies at ``price``.

    Returns None when the saved inputs are not a verified cash-flow, residual-income or dividend model."""
    inputs = (full or {}).get("inputs") or {}
    base = (((point or {}).get("assumptions") or (full or {}).get("assumptions") or {}).get(scenario))
    if not base or inputs.get("method") not in ("fcff", "residual_income", "ddm") or "missing" not in inputs \
            or inputs.get("missing"):
        return None
    try:
        import future_projection as fp
        model = fp.build(inputs, base, price=price, margin_of_safety=mos, **options)
        if not model.get("available"):
            return {"available": False, "reason": model.get("reason")}
        model = blend.combine(model, inputs, owner)
        return {"available": True, "model": model, "returns": fp.expected_returns(model, price), "scenario": scenario}
    except Exception as exc:       # a malformed saved model must never break the decision
        logger.debug("projection: %s", exc)
        return None


def decide(*, point, full, methods=None, hurdle_rate=HURDLE_DEFAULT, margin_of_safety=MOS_DEFAULT):
    """point: portfolio_view row; full: saved model point; methods: valuation_router.build output."""
    h = hurdle_rate
    mos = margin_of_safety
    point = point or {}
    full = full or {}
    inputs = full.get("inputs") or {}
    base = (point.get("assumptions") or full.get("assumptions") or {}).get("base") or {}
    r, g = _n(base.get("discount")), _n(base.get("growth"))
    price = _n(point.get("price"))
    quality = point.get("quality") or "Insufficient evidence"
    saved = point.get("model_confidence") or point.get("confidence") or {}
    reasons = list(saved.get("reasons") or [])
    out = {"auto_mcff": point.get("auto_mcff"),
           "hurdle": h, "price": price, "price_as_of": point.get("price_as_of"), "quality": quality,
           "methods": [], "notes": [], "discount": r}

    estimates = []
    dcf = _n(point["model_value"] if "model_value" in point else point.get("value"))
    if dcf and dcf > 0 and point.get("method") in ("fcff", "ddm", "residual_income"):
        label = {"fcff": "Multi-stage DCF", "ddm": "Dividend discount model",
                 "residual_income": "Residual income"}[point["method"]]
        estimates.append({"key": "dcf" if point["method"] != "residual_income" else "residual_income",
                          "label": label, "value": dcf, "source": "Saved institutional model"})
    saved_estimates = estimates.copy()
    oe = owner_earnings_value(inputs, r, g) if point.get("method") == "fcff" else {"value": None, "missing": []}
    if oe.get("value"):
        estimates.append({"key": "owner", "label": "Owner earnings", "value": oe["value"],
                          "source": "Filed free cash flow after stock pay"})
    for row in (methods or {}).get("rows") or []:
        if row.get("role") in ("primary", "cross") and row.get("key") in ("ptbv", "residual_income") \
                and _n(row.get("value")) and not any(e["key"] == row["key"] for e in estimates):
            estimates.append({"key": row["key"], "label": row["label"], "value": _n(row["value"]),
                              "source": "Method table"})
    proj = _projection(point, full, price, mos, oe) if dcf and dcf > 0 else None
    model = proj["model"] if proj and proj.get("available") else {}
    if model.get("components"):
        estimates = model["components"]
        out["target_math"] = blend.target_math(model, ENTRY_TARGET)
        out["blended"] = len(estimates) > 1
        out["fair_basis"] = " + ".join(f"{m['weight']:.0%} {m['label']}" for m in estimates)
    incomplete = inputs.get("filed_basis") and not model.get("components")
    if incomplete:
        # A saved USD value can still illustrate the gap, but never fill in
        # missing filing data or turn a currency mismatch into an entry price.
        estimates = saved_estimates if inputs.get("currency") == "USD" else []
        oe = {"value": None, "missing": inputs.get("missing") or []}
    out.update(methods=estimates, owner=oe)
    if not estimates or not price or price <= 0:
        missing = []
        if not estimates:
            missing.append("a verified intrinsic value")
        if not price or price <= 0:
            missing.append("a current price")
        if model.get("components"):
            out.update(fair_value=model["fair"][0], margin_of_safety_target=mos)
        out.update(verdict="nodata", missing=missing if estimates else missing + (oe.get("missing") or []))
        return _finish(out, point=point, full=full)

    vals = sorted(e["value"] for e in estimates)
    central, conservative, optimistic = median(vals), vals[0], vals[-1]
    if model.get("components"):
        central = model["fair"][0]
    spread = vals[-1] / vals[0] - 1 if len(vals) > 1 else None
    out.update(central=central, conservative=conservative, optimistic=optimistic, spread=spread,
               bear=_n(point.get("bear")), bull=_n(point.get("bull")),
               cents_central=price / central * 100, cents_conservative=price / conservative * 100)

    # Confidence: verified data AND agreement between independent methods.
    # The saved model's "bear below a third of bull" test measures how sensitive
    # one model is to its own assumptions, and it fires for nearly every growth
    # company. Agreement between independent methods is the better test, so when
    # the cases are in order and the methods agree, that reason no longer blocks.
    bear, bull = _n(point.get("bear")), _n(point.get("bull"))
    in_order = bool(bear and bull and dcf and bear <= dcf <= bull)
    # A stress case sharing the main model's inputs cannot establish independent agreement.
    agree = spread is not None and spread <= MEDIUM_SPREAD and any(
        m["key"] in ("owner", "ptbv") for m in estimates)
    if in_order and agree and any(SPREAD_REASON in r for r in reasons):
        reasons = [r for r in reasons if SPREAD_REASON not in r]
        out["notes"].append(f"The DCF's bear and bull cases are far apart (${bear:,.2f} to ${bull:,.2f}). "
                            f"Independent methods agree within {spread:.0%}, so that no longer blocks the signal.")
    if saved.get("level") in ("low", "insufficient") and not saved.get("reasons"):
        reasons.append("Saved valuation has no verified confidence basis")
    if saved.get("level") in ("medium", "high"):
        level = saved["level"]
    else:
        level = "low" if reasons or not saved.get("level") else "medium"
    if spread is not None and spread > MEDIUM_SPREAD:
        # The methods disagree on how much the business is worth. When the
        # price sits clearly outside every method's value, they still agree on
        # the direction, and that answer is worth giving.
        if price >= optimistic * (1 + DIRECTION_MARGIN):
            out["direction"] = "above"
            out["notes"].append(f"The methods are {spread:.0%} apart on value, but the price is above every one of "
                                f"them (highest ${optimistic:,.2f}), so they agree it is expensive.")
        elif price <= conservative * (1 - DIRECTION_MARGIN):
            out["direction"] = "below"
            out["notes"].append(f"The methods are {spread:.0%} apart on value, but the price is below every one of "
                                f"them (lowest ${conservative:,.2f}), so they agree it is cheap.")
        else:
            level = "low"
            reasons.append(f"Independent methods disagree by {spread:.0%}")
    if spread is None and not (dcf and dcf > 0):
        level = "low"
        reasons.append("Only one valuation method fits this company right now")
    if incomplete:
        level = "low"
        reasons.append("The saved value cannot be rebuilt from the current filing inputs")
        out["notes"].append("Check filing inputs · " + ", ".join(inputs.get("missing") or ["projection unavailable"]))
    if (inputs.get("financial_consistency") or {}).get("blocking"):
        import financial_consistency as consistency
        level = "low"
        reasons.append(consistency.note(inputs["financial_consistency"]))
    if not point.get("decision_current"):
        level = "low"
        reasons.append("The model or the quote is not current enough to act on")
    terminal = _n(full.get("terminal_share"))
    can_high = (level == "medium" and spread is not None and spread <= HIGH_SPREAD
                and oe.get("value") is not None and (terminal is None or terminal < TERMINAL_MAX_HIGH))
    if can_high:
        level = "high"
    elif level == "medium":
        why = []
        if spread is None:
            why.append("only one independent method has a value")
        elif spread > HIGH_SPREAD:
            why.append(f"methods are {spread:.0%} apart (high needs 15% or less)")
        if oe.get("value") is None and point.get("method") == "fcff":
            why.append("free cash flow after stock pay is not positive")
        if terminal is not None and terminal >= TERMINAL_MAX_HIGH:
            why.append(f"{terminal:.0%} of the DCF value sits beyond year 10")
        out["notes"].append("Not high because " + "; ".join(why) + "." if why else "")
    out["confidence"] = {"level": level, "reasons": reasons, "plain": plain_reasons(reasons)}

    gap, yg = expected_returns(price, central, r, oe.get("owner_per_share"), oe.get("growth_1_5"))
    out["projection"] = proj
    if proj and proj.get("available"):
        # Projection-based: growth, dividends paid, dilution, retained cash and the terminal value all
        # count. It replaces the plain value-gap lens; the owner-earnings yield lens stays as a cross-check.
        er = proj["returns"]
        lenses = [x for x in (er[5]["expected"], yg) if x is not None]
        out["return_basis"] = "projection"
        out["expected_10y"] = er[10]["expected"]
    else:
        lenses = [x for x in (gap, yg) if x is not None]
        out["return_basis"] = "value_gap"
        out["expected_10y"] = ten_year_return(price, central, r)
    expected = min(lenses) if lenses else None
    fair = central
    out.setdefault("fair_basis", "Median of the valuation methods")
    if incomplete:
        out["fair_basis"] = "Last saved value · incomplete filing inputs"
    elif not model.get("components") and model.get("fair") and model["fair"].get(0):
        fair, out["fair_basis"] = model["fair"][0], "Saved intrinsic model"
    out["cents_fair"] = price / fair * 100
    out.update(return_gap=gap, return_yield_growth=yg, expected=expected, ten_year_gap=ten_year_return(price, central, r),
               fair_value=fair, mos=1 - price / fair, discounted_buy=fair * (1 - mos), margin_of_safety_target=mos)

    def price_at(level):
        """Highest price whose conservative 5-year return is still at least ``level`` a year."""
        if incomplete:
            return None
        o, g1 = oe.get("owner_per_share"), oe.get("growth_1_5")
        if model:
            return blend.strict_entry(model, level, oe)
        return hurdle_price(central, conservative, r, level, o, g1)

    out["buy_below"] = price_at(h)
    out["entry_20"] = price_at(ENTRY_TARGET)
    bear_v = _n(point.get("bear"))
    out["load_boat_price"] = min(out["entry_20"], bear_v) if out["entry_20"] and bear_v else None

    out["gap_reason"] = gap_reason(inputs, base, dcf, oe) if oe.get("value") and spread is not None and spread > HIGH_SPREAD else None
    out["young"] = young_outlook(point, full, h, price)
    if out["young"] and out.get("buy_below"):
        # Young companies: the buy price carries an extra risk premium on top of the hurdle.
        yb = price_at(h + YOUNG_PREMIUM)
        out["young"]["buy_below_plain"] = out["buy_below"]
        out["buy_below"] = yb
        if out["confidence"]["level"] == "high":
            out["confidence"]["level"] = "medium"
            out["notes"].append("Confidence is capped at Moderate: under five years of filings.")
    h_eff = h + (YOUNG_PREMIUM if out["young"] else 0)
    out["effective_hurdle"] = h_eff
    # Stress scenarios use their own primary filed cash-flow projections. The
    # base incorporates the same blend and lower return lens used for entry.
    out["scenario_returns"] = {"base": expected}
    if proj and proj.get("available"):
        import future_projection as fp
        assumptions = point.get("assumptions") or full.get("assumptions") or {}
        for case in ("bear", "bull"):
            try:
                sc = fp.build(inputs, assumptions[case], price=price, margin_of_safety=mos)
                out["scenario_returns"][case] = fp.expected_returns(sc, price)[5]["expected"] if sc.get("available") else None
            except (KeyError, ValueError, TypeError, ArithmeticError):
                out["scenario_returns"][case] = None
    mos_now = out["mos"]
    out["belief"] = believe(price, inputs, base, g) if point.get("method") == "fcff" else None
    out["shareholder"] = shareholder_yield(price, inputs)
    if point.get("method") == "fcff" and full.get("capital_cost") and g is not None and r is not None:
        # Only build editable controls when both required slider values exist.
        out["case_base"] = {"growth": g, "margin": _n(base.get("margin")), "discount": r}

    qualifies = quality == "Qualifies"
    # The automatic, rule-based screen passed but the investor has not confirmed M.C.F.F.: the price
    # direction can show, never Strong buy or Load, and never a buy permission (see _finish).
    provisional = quality == "Auto-screened"
    covered = bool(bear_v and price <= bear_v)               # price at or below the bear-case value
    out["thesis_compromised"] = quality == "Does not qualify"
    if out["thesis_compromised"]:
        verdict = "quality"
    elif not qualifies and not provisional:
        verdict = "withheld"
        out["notes"].append("Complete all four M.C.F.F. checks before using entry prices.")
    elif expected is None:
        verdict = "withheld"
    elif not point.get("decision_current"):
        verdict = "withheld"    # stale model or quote: no direction either
    elif level == "low":
        # Every stock gets a direction. Low confidence can only say Watchlist or Overvalued, tagged
        # Low, with the reasons. It never earns a buy zone.
        verdict = "watch" if expected >= h_eff - WATCH_BAND else "overvalued"
        out["notes"].append("Confidence is Low, so this is a direction, not a buy signal. "
                            "Buy zones need Moderate or High confidence.")
    elif expected >= ENTRY_TARGET and qualifies and mos_now >= 0 and covered:
        verdict = "load"
    elif expected >= ENTRY_TARGET and qualifies and mos_now >= mos:
        verdict = "strong"
    elif expected >= h_eff + BUY_MARGIN and mos_now >= 0:
        verdict = "accumulate"
    elif expected >= h_eff and mos_now >= 0:
        verdict = "starter"
    elif expected >= h_eff - WATCH_BAND:
        verdict = "watch"
    else:
        verdict = "overvalued"
    out["verdict"] = verdict
    return _finish(out, point=point, full=full)


def _finish(out, *, point=None, full=None):
    p = point or {}
    zone = p.get("investor_zone") or {}
    contract = vp.model_contract(p, full, out)
    auth = vp.authorize(contract, out.get("quality"), low=zone.get("low"), high=zone.get("high"))
    out["entry_policy"] = auth
    # A raw historical calculation is still useful as research, but actual
    # app points must not advertise a purchase when the common contract fails.
    if out["verdict"] in ("load", "strong", "accumulate", "starter") and not auth["buy_allowed"] and (
            p.get("model_id") is not None or p.get("model_version") is not None or "investor_zone" in p):
        out["research_verdict"] = out["verdict"]
        out["verdict"] = "withheld"
        out["notes"].append("Entry withheld: " + ", ".join(auth["reason_codes"]))
    label, text = VERDICTS[out["verdict"]]
    shown = out.get("research_verdict") or out["verdict"]
    if out.get("quality") == "Auto-screened" and shown in VERDICTS and shown not in ("withheld", "nodata", "quality"):
        label = "Provisional · " + VERDICTS[shown][0]
        text = ("The automatic screen of reported numbers passed, so this is the price direction only. Confirm your own "
                "M.C.F.F. to unlock entry prices and alerts.")
    if out["verdict"] == "withheld" and out.get("quality") == "Insufficient evidence":
        label, text = "Research incomplete", "All four M.C.F.F. checks need supporting evidence before entry prices are available."
    if out["verdict"] == "nodata" and out.get("target_math"):
        label, text = "Waiting for a market price", "The filing model is available. A current quote is needed to assess the stock."
    out["verdict_label"], out["verdict_text"] = label, text
    out["actionable"] = auth["buy_allowed"]
    ceiling, floor = auth.get("entry_ceiling"), auth.get("investor_low")
    out["live"] = bool(auth["model_ready"] and auth["quote_ready"] and out.get("quality") == "Qualifies"
                       and ceiling and (floor is None or floor <= ceiling))
    out["buy_allowed"] = auth["buy_allowed"]
    if p.get("model_id") is not None or "investor_zone" in p:
        # The app's alert and Buy below fields must use the binding price cap.
        # Keep the uncapped research hurdle in the policy for audit.
        out["research_hurdle_price"] = out.get("buy_below")
        out["buy_below"] = vp.alert_target(auth) if out["live"] else None
    out["ladder"] = ladder(out)
    out["notes"] = [n for n in out.get("notes") or [] if n]
    return out


ORDER = {"load": 0, "strong": 1, "accumulate": 2, "starter": 3, "watch": 4, "overvalued": 5,
         "quality": 6, "withheld": 7, "nodata": 8}


def rank(points, fulls, *, hurdle_rate=HURDLE_DEFAULT):
    """Watchlist ranking from saved models only: best expected 5-year return first.

    Actionable verdicts (medium or high confidence) come first, ordered by
    expected return; withheld and missing ones follow so nothing is hidden.
    """
    rows = []
    for ticker in sorted(set(points) | set(fulls)):
        d = decide(point=points.get(ticker), full=fulls.get(ticker), hurdle_rate=hurdle_rate)
        d["ticker"] = ticker
        rows.append(d)
    rows.sort(key=lambda d: (0 if d.get("buy_allowed") else 1 if d.get("live") else 2, ORDER[d["verdict"]],
                             -(d.get("expected") if d.get("expected") is not None and d["actionable"] else -9),
                             d["ticker"]))
    counts = {k: sum(1 for d in rows if d["verdict"] == k) for k in ORDER}
    return {"rows": rows, "counts": counts, "hurdle": hurdle_rate, "total": len(rows)}


CASE_LIMITS = {"growth": (-0.10, 0.50), "margin": (0.0, 0.60), "discount": (0.06, 0.15)}


def own_case(*, point, full, hurdle_rate, overrides):
    """'Make your own case': rerun the saved model with the user's starting
    growth, long-run margin and discount rate, then the same buy decision.

    Uses intrinsic_research.result (the model's own math) on the saved filed
    inputs; nothing is saved. Returns the decision for the user's case and the
    model's, so the card can show both side by side.
    """
    import intrinsic_research as research
    point, full = point or {}, full or {}
    data, baseline, costs = full.get("inputs"), full.get("assumptions"), full.get("capital_cost")
    if not (data and baseline and costs and point.get("price")) or data.get("method") != "fcff":
        raise ValueError("Your own case needs a saved cash-flow model and a current price.")
    base = dict(baseline["base"])
    for key, (lo, hi) in CASE_LIMITS.items():
        v = _n((overrides or {}).get(key))
        if v is None:
            continue
        if abs(v) > 1:
            v /= 100
        if not lo <= v <= hi:
            raise ValueError(f"Keep {key} between {lo:.0%} and {hi:.0%}.")
        if key == "margin" and "margin" not in base:
            continue
        base[key] = v
    if base["discount"] - base.get("terminal", 0.025) < 0.01:
        raise ValueError("Keep the discount rate at least 1 point above long-run growth.")
    quote = {"price": point["price"], "as_of": point.get("price_as_of"), "current": True}
    model = research.result(data, quote, assumptions={"base": base}, baseline=baseline, costs=costs)
    value = model["scenarios"]["base"]["value"]
    if not value or value <= 0:
        raise ValueError("These settings give no positive value.")
    mine_point = {**point, "hypothetical": True, "value": value, "model_value": value, "assumptions": {**baseline, "base": base}}
    mine_full = {**full, "assumptions": {**baseline, "base": base},
                 "terminal_share": model["scenarios"]["base"].get("terminal_share")}
    mine = decide(point=mine_point, full=mine_full, hurdle_rate=hurdle_rate)
    keep = ("verdict", "verdict_label", "central", "fair_value", "fair_basis", "conservative", "optimistic", "cents_central",
            "cents_conservative", "expected", "buy_below", "spread", "live")
    return {"settings": {k: base.get(k) for k in CASE_LIMITS}, "dcf": value,
            "mine": {k: mine.get(k) for k in keep},
            "note": "Your case reruns the saved model with your settings. It is not saved and does not change alerts."}


MIX_GROUPS = (
    ("load", "Load the boat"), ("strong", "Strong buy"), ("accumulate", "Accumulation"), ("starter", "Starter position"),
    ("watch", "Watchlist"), ("overvalued", "Overvalued"), ("quality", "Thesis compromised"), ("unrated", "Not rated yet"),
)


def portfolio_mix(values, points, fulls, *, hurdle_rate=HURDLE_DEFAULT):
    """How much of the portfolio sits in each 5-year verdict.

    values: {ticker: market value}. Low-confidence and model-less holdings are
    'Not rated yet' — never forced into a verdict. The value-weighted expected
    return covers rated holdings only and says how much of the money it covers.
    """
    groups = {k: {"key": k, "label": lbl, "value": 0.0, "tickers": []} for k, lbl in MIX_GROUPS}
    total = rated_value = weighted = 0.0
    for ticker, mv in (values or {}).items():
        mv = _n(mv)
        if not mv or mv <= 0:
            continue
        total += mv
        d = decide(point=(points or {}).get(ticker), full=(fulls or {}).get(ticker), hurdle_rate=hurdle_rate)
        if d["verdict"] == "quality":
            key = "quality"
        elif d.get("live"):
            key = d["verdict"]
        else:
            key = "unrated"
        groups[key]["value"] += mv
        groups[key]["tickers"].append({"ticker": ticker, "value": mv, "expected": d.get("expected") if d.get("live") else None})
        if d.get("live") and d.get("expected") is not None:
            rated_value += mv
            weighted += mv * d["expected"]
    out = []
    for k, _ in MIX_GROUPS:
        g = groups[k]
        g["share"] = g["value"] / total if total else 0.0
        g["tickers"].sort(key=lambda t: -t["value"])
        out.append(g)
    return {"groups": out, "total": total, "hurdle": hurdle_rate,
            "expected": weighted / rated_value if rated_value else None,
            "rated_share": rated_value / total if total else 0.0}


def peer_table(subject, subject_decision, peers, points, fulls, *, hurdle_rate=HURDLE_DEFAULT):
    """The subject next to its industry peers on cents per $1 and expected
    5-year return. Saved models only: peers without one are listed, not
    valued, so opening this view never spends data calls on eight companies."""
    rows = []
    sd = subject_decision or {}
    rows.append({"ticker": subject, "subject": True, "verdict_label": sd.get("verdict_label"),
                 "cents": sd.get("cents_central"), "expected": sd.get("expected"),
                 "level": (sd.get("confidence") or {}).get("level"), "live": sd.get("live")})
    unvalued = []
    for t in peers or []:
        if t == subject:
            continue
        p, f = (points or {}).get(t), (fulls or {}).get(t)
        if not p or not f or not p.get("value"):
            unvalued.append(t)
            continue
        d = decide(point=p, full=f, hurdle_rate=hurdle_rate)
        if d["verdict"] == "nodata":
            unvalued.append(t)
            continue
        rows.append({"ticker": t, "subject": False, "verdict_label": d["verdict_label"],
                     "cents": d.get("cents_central"), "expected": d.get("expected"),
                     "level": (d.get("confidence") or {}).get("level"), "live": d.get("live")})
    ranked = sorted(rows, key=lambda r: (r["cents"] is None, r["cents"] if r["cents"] is not None else 0))
    for i, r in enumerate(ranked, 1):
        r["rank"] = i if r["cents"] is not None else None
    valued = [r for r in ranked if r["cents"] is not None]
    cheaper = [r["ticker"] for r in valued if not r["subject"] and sd.get("cents_central") is not None
               and r["cents"] < sd["cents_central"] and r["live"]]
    return {"rows": ranked, "unvalued": unvalued, "cheaper_live": cheaper, "count": len(valued)}
