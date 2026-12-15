"""Sourced valuation models. Amounts are in reporting currency, rates are decimals."""
from __future__ import annotations

from datetime import date
from math import isfinite
from statistics import median

VERSION = 7   # fiscal-cycle margin calibration and common business routing
SCENARIOS = ("bear", "base", "bull")
# Six strategic valuation zones (discounts/premiums to base intrinsic value).
# Every boundary is the investor's to customise.
ZONE_DEFAULTS = {"aggressive": .30, "strong": .20, "gradual": .10, "premium": .10, "significant": .30}
_LEGACY_ZONE_KEYS = {"strong": "aggressive", "accumulate": "strong", "fair": "premium", "premium": "significant"}
ZONE_CLASSES = ("Aggressive accumulation", "Strong buy", "Gradual accumulation", "Fair value",
                "Overvalued", "Significantly overvalued")
ACCUMULATION_CLASSES = frozenset(ZONE_CLASSES[:3])
OVERVALUED_CLASSES = frozenset(ZONE_CLASSES[4:])
# Snapshots saved before the six-zone ladder carry the old five labels.
LEGACY_CLASSES = {"Deeply undervalued": "Aggressive accumulation", "Undervalued": "Gradual accumulation",
                  "Fairly valued": "Fair value"}
ZONE_TEXT = {
    "Aggressive accumulation": "A deep discount. If the value estimate holds, this is where a qualified business "
                               "deserves its largest buys.",
    "Strong buy": "A meaningful margin of safety — room to be wrong about the value and still do well.",
    "Gradual accumulation": "A modest discount. Build slowly; leave room to add if it gets cheaper.",
    "Fair value": "Around what the business is worth. Hold; new money earns roughly the business's own return.",
    "Overvalued": "Above the estimated value. New money pays for growth that hasn't happened yet.",
    "Significantly overvalued": "Far above the estimated value. The price assumes a lot goes right; wait.",
}


def zone_class(label):
    """Current six-zone name for any stored class label (old snapshots included)."""
    return LEGACY_CLASSES.get(label, label)


def number(v):
    try:
        n = float(v)
        return n if isfinite(n) and abs(n) <= 1e30 and not isinstance(v, bool) else None
    except (ValueError, TypeError, OverflowError):
        return None


def positive(v):
    n = number(v)
    return n if n is not None and n > 0 else None


def ratio(a, b):
    return a / b if a is not None and positive(b) else None


def growth(a, b):
    r = ratio(a, b)
    return r - 1 if r is not None else None


def day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def recent(value, today, max_days):
    d = day(value)
    return d is not None and 0 <= (today - d).days <= max_days


def clamp(value, low, high):
    return min(high, max(low, value))


def capital_cost(data, price):
    """Market-value equity; book debt proxy; financing assumptions are explicit."""
    tax = data["tax_rate"]
    beta = data["beta"]
    beta = clamp(beta, .25, 3) if beta is not None else 1.0
    treasury = data.get("risk_free") or {}
    rf, erp = treasury.get("rate", .0425), .05
    equity_rate = rf + beta * erp
    common_shares = data.get("reported_current_shares") or data["shares"]
    equity = price * common_shares if positive(price) and positive(common_shares) else None
    debt, interest = data["debt"], data["interest"]
    implied_debt_rate = ratio(interest, debt)
    cost_debt = (implied_debt_rate if implied_debt_rate is not None and .01 <= implied_debt_rate <= .25
                 else .055)
    debt_weight = ratio(debt, equity + debt) if equity is not None and debt is not None and debt >= 0 else None
    wacc = (equity_rate * (1 - debt_weight) + cost_debt * (1 - tax) * debt_weight
            if debt_weight is not None else None)
    # Use a disclosed target capital structure for intrinsic valuation. The
    # market-weighted WACC below is a diagnostic that can move with the quote.
    target_weight = 0.0 if debt == 0 else .10
    model_discount = equity_rate * (1 - target_weight) + cost_debt * (1 - tax) * target_weight
    return {"model_discount": model_discount, "target_debt_weight": target_weight, "risk_free": rf, "risk_free_source": treasury.get("source", "4.25% USD reference assumption"),
            "risk_free_as_of": treasury.get("as_of"),
            "equity_risk_premium": erp, "beta": beta,
            "beta_source": "Finnhub beta (bounded to 0.25–3.00)" if data["beta"] is not None else "Model assumption",
            "cost_of_equity": equity_rate, "cost_of_debt": cost_debt, "debt_weight": debt_weight,
            "debt_rate_source": "Interest divided by reported debt" if cost_debt == implied_debt_rate else "5.5% model assumption",
            "market_equity": equity, "tax_rate": tax, "tax_source": data["tax_source"], "wacc": wacc}


def defaults(data, costs):
    method = data["method"]
    rates = data["revenue_growths"] if method == "fcff" else data["equity_growths"]
    historical = median(rates) if rates else .03
    guide = data.get("guide_growth") if method == "fcff" else None
    starting_growth = clamp((historical + guide) / 2 if guide is not None else historical, -.20, .40)
    staged = method == "fcff" and data.get("operating_margin") is not None
    margin = data.get("normalized_operating_margin") if staged else data.get("initial_margin")
    if staged:
        margin = data["operating_margin"] if margin is None else margin
        # Blend trailing and normalized operating results; keep peak margins
        # from becoming perpetual assumptions by default.
        margin = min(.45, margin * .75 + data["operating_margin"] * .25)
        capex_ratio = ratio(data.get("capex"), data.get("revenue"))
        capital_efficiency = 1.25 if capex_ratio is not None and capex_ratio >= .15 else 2.0
    cycle = data.get("cycle") if method == "fcff" else None
    mix = data.get("sales_mix") if cycle else None
    discount = costs.get("model_discount", costs["wacc"]) if method == "fcff" else costs["cost_of_equity"]
    # When the market cap is missing, an explicit required return can still value
    # cash flows. The estimated WACC stays unavailable.
    discount = clamp(discount if discount is not None else .10, .045, .30)
    out = {}
    for i, (name, dg, dm, dr, dt) in enumerate((("bear", -.05, -.04, .015, .015),
                                  ("base", 0, 0, 0, .025),
                                  ("bull", .05, .04, -.01, .03))):
        rate = clamp(discount + dr, .035, .35)
        growth = cycle["growth"][i] if cycle else starting_growth + dg
        margin_goal = (cycle["cash_margin"][i] + margin - data["fcf_margin"]
                       if not staged and cycle and margin is not None and data["fcf_margin"] is not None
                       else margin + dm if margin is not None else None)
        if staged and cycle and cycle.get("operating_quartiles"):
            # With a full cycle, observed dispersion replaces fixed +/- 4 points.
            margin_goal = min(.45, .75 * cycle["operating_quartiles"][i] + .25 * data["operating_margin"])
        goal = clamp(margin_goal, -.20 if staged else .005, .65) if method == "fcff" and margin_goal is not None else None
        terminal_ceiling = data["roe"] if method == "residual_income" and data["roe"] else .30
        out[name] = {"growth": round(clamp(growth, -.50, .65), 5),
                     "margin": round(goal, 5) if goal is not None else None,
                     "discount": round(rate, 5), "terminal": round(min(dt, rate - .01, terminal_ceiling * .95), 5),
                     "years": 10}
        if staged:
            out[name].update(reinvestment_rate=round(1 / capital_efficiency * (1.20, 1, .85)[i], 5),
                             terminal_roic=(.12, .15, .18)[i],
                             operating_tax_rate=max(.15, data["tax_rate"]))
        if mix:
            growths = mix["historical_growth"]
            out[name]["service_spread"] = round(clamp(growths["services"] - growths["product"], -.30, .30), 5)
    return out


def parameters(raw, baseline):
    """Validate each independently editable scenario. Invalid inputs fail closed."""
    if raw is None:
        return {k: dict(v) for k, v in baseline.items()}
    if not isinstance(raw, dict) or set(raw) - set(SCENARIOS):
        raise ValueError("Use bear, base or bull scenario settings.")
    limits = {"growth": (-.50, .65), "margin": (-.30, .75), "discount": (.025, .40), "terminal": (-.03, .06),
              "reinvestment_rate": (.05, 3), "terminal_roic": (.07, .50), "operating_tax_rate": (0, .50)}
    out = {}
    for key in SCENARIOS:
        override = raw.get(key, {})
        if not isinstance(override, dict) or set(override) - (set(limits) | {"years"}):
            raise ValueError(f"Unknown {key} scenario setting.")
        s = dict(baseline[key])
        for field, value in override.items():
            v = number(value)
            if field == "years":
                if v not in (5, 10, 20):
                    raise ValueError("Choose a 5-, 10- or 20-year forecast.")
                s[field] = int(v)
                continue
            if field not in s or s[field] is None:
                raise ValueError(f"{field} is unavailable for this model.")
            if field == "margin" and "terminal_roic" not in s and (v is None or v < .001):
                raise ValueError("Cash-flow margin must be positive in the cash-flow proxy.")
            low, high = limits[field]
            if v is None or not low <= v <= high:
                raise ValueError(f"{key.capitalize()} {field} is outside the supported range.")
            s[field] = v
        if s["discount"] - s["terminal"] < .005 - 1e-10:
            raise ValueError(f"{key.capitalize()} discount rate must exceed terminal growth by at least 0.5 percentage points.")
        out[key] = s
    return out


def zones(raw=None):
    """Validated six-zone boundaries. Settings saved under the old five-zone
    keys (strong/accumulate/fair/premium) are translated, not discarded."""
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("Unknown valuation boundary.")
    raw = dict(raw or {})
    if raw and ("accumulate" in raw or "fair" in raw) and not ({"aggressive", "gradual", "significant"} & set(raw)):
        raw = {_LEGACY_ZONE_KEYS[k]: v for k, v in raw.items() if k in _LEGACY_ZONE_KEYS}
    if set(raw) - set(ZONE_DEFAULTS):
        raise ValueError("Unknown valuation boundary.")
    z = {**ZONE_DEFAULTS, **{k: number(v) for k, v in raw.items()}}
    if any(v is None for v in z.values()) or not 0 < z["gradual"] < z["strong"] < z["aggressive"] <= .90 \
            or not 0 < z["premium"] < z["significant"] <= 2:
        raise ValueError("Set aggressive > strong > gradual discounts, and significant > fair-value premium.")
    return z


def zone_ranges(value, z):
    """The six zones as dollar ranges, cheapest first, with margin of safety."""
    if not positive(value):
        return []
    cuts = [0, value * (1 - z["aggressive"]), value * (1 - z["strong"]), value * (1 - z["gradual"]),
            value * (1 + z["premium"]), value * (1 + z["significant"]), None]
    mos = [(None, z["aggressive"]), (z["aggressive"], z["strong"]), (z["strong"], z["gradual"]),
           (z["gradual"], -z["premium"]), (-z["premium"], -z["significant"]), (-z["significant"], None)]
    keys = ("aggressive", "strong", "gradual", "fair", "over", "significant")
    out = []
    for i, label in enumerate(ZONE_CLASSES):
        out.append({"key": keys[i], "label": label, "from": cuts[i], "to": cuts[i + 1],
                    "mos_from": mos[i][0], "mos_to": mos[i][1], "text": ZONE_TEXT[label]})
    return out


def classify(price, value, z):
    if not positive(value):
        exhausted = value == 0 and positive(price) is not None
        return {"class": "Significantly overvalued" if exhausted else None,
                "upside": -1.0 if exhausted else None, "margin_of_safety": None, "ranges": []}
    ranges = zone_ranges(value, z)
    label = None
    if positive(price):
        label = next(r["label"] for r in ranges if r["to"] is None or price <= r["to"])
    return {"class": label, "margin_of_safety": 1 - price / value if label else None,
            "upside": value / price - 1 if label else None, "ranges": ranges}


def discount_zone_changes(data, assumptions, price, bands, base_value):
    """Keep all assumptions fixed except for a one-point discount-rate move."""
    baseline = classify(price, base_value, bands)["class"]
    if baseline is None:
        return []
    changes = []
    for offset in (-.01, .01):
        rate = assumptions["discount"] + offset
        if not .025 <= rate <= .40 or rate - assumptions["terminal"] < .005 - 1e-10:
            continue
        value = project(data, {**assumptions, "discount": rate})["value"]
        zone = classify(price, value, bands)["class"]
        if zone and zone != baseline:
            changes.append({"discount": rate, "value": value, "zone": zone})
    return changes


def project(data, s):
    """Enterprise FCFF, clean-surplus residual income, or common dividend DDM."""
    method = data["method"]
    unavailable = {"value": None, "enterprise_value": None, "equity_value": None,
                   "terminal_share": None, "forecast": [], "assumptions": s}
    if data["missing"] or method not in {"fcff", "residual_income", "ddm"}:
        return unavailable
    years, discount, terminal = s["years"], s["discount"], s["terminal"]
    rev, book, earnings, dividends = (data.get(k) for k in ("revenue", "equity", "earnings", "dividends"))
    staged = method == "fcff" and "terminal_roic" in s
    sales_mix = data.get("sales_mix") if method == "fcff" and "service_spread" in s else None
    if sales_mix:
        service_share = sales_mix["service_share"]
        services, product = rev * service_share, rev * (1 - service_share)
    # In residual income, project book under clean surplus and converge the
    # retention rate to terminal growth / terminal ROE. Terminal residual income
    # then grows at exactly the Gordon rate, even when ROE is below the hurdle.
    flows = []
    for year in range(1, years + 1):
        maturity = year / years
        fade = (year - 1) / (years - 1)
        # Years 1–3 retain more of the current growth rate, the middle
        # years decelerate, and the final years converge to the terminal rate.
        growth_fade = fade * fade * (3 - 2 * fade) if staged else fade
        g = s["growth"] + (terminal - s["growth"]) * growth_fade
        if method == "fcff":
            last_revenue = rev
            if sales_mix:
                spread = s["service_spread"] * (1 - growth_fade)
                services *= 1 + g + spread * (1 - service_share)
                product *= 1 + g - spread * service_share
                g = (services + product) / rev - 1
                rev = services + product
            else:
                rev *= 1 + g
            start_margin = data["operating_margin"] if staged else data["initial_margin"]
            margin = start_margin + (s["margin"] - start_margin) * maturity
            row = {"revenue": rev, "margin": margin}
            if staged:
                ebit = rev * margin  # GAAP operating margin already charges SBC.
                nopat = ebit - max(0, ebit) * s["operating_tax_rate"]
                growth_reinvestment = max(0, rev - last_revenue) * s["reinvestment_rate"]
                steady_reinvestment = max(0, nopat) * max(0, terminal) / s["terminal_roic"]
                reinvestment = growth_reinvestment * (1 - fade**2) + steady_reinvestment * fade**2
                reported_fcf = data.get("fcff")
                if reported_fcf is not None and data["operating_income"] > 0:
                    trailing_nopat = data["operating_income"] * (1 - data["tax_rate"])
                    raw_rate = (trailing_nopat - reported_fcf) / data["revenue"]
                    if raw_rate < 0:
                        # Owner cash flow above after-tax operating profit: deferred revenue
                        # collected ahead of the work, non-cash amortization of acquired
                        # intangibles. Credit it, capped at 15% of revenue, fading to zero by
                        # the final forecast year so the terminal value assumes none of it.
                        trailing_rate = max(raw_rate, -.15)
                        weight = max(0, 1 - year / years)
                    else:
                        trailing_rate = clamp(raw_rate, 0, .60)
                        weight = max(0, 1 - year / 4)
                    reinvestment = reinvestment * (1 - weight) + rev * trailing_rate * weight
                flow = nopat - reinvestment
                row.update(operating_income=ebit, nopat=nopat, reinvestment=reinvestment)
            else:
                flow = rev * margin
            if sales_mix:
                row.update(product_revenue=product, service_revenue=services)
        elif method == "residual_income":
            roe = data["roe"] * (1 + (g - terminal) * (1 - maturity))
            income = book * roe
            flow = income - book * discount
            start_retention = clamp(1 - dividends / earnings, 0, 1)
            end_retention = terminal / roe
            book += income * (start_retention + (end_retention - start_retention) * maturity)
            row = {"book": book, "roe": roe}
        else:
            dividends *= 1 + g
            flow = dividends
            row = {}
        flows.append({"year": year, "growth": g, "cash_flow": flow, "present_value": flow / (1 + discount)**year, **row})
    if method == "residual_income":
        next_flow = book * (data["roe"] - discount)
    else:
        next_flow = flow * (1 + terminal)
        if staged and next_flow <= 0:
            return {**unavailable, "forecast": flows, "reason": "Terminal owner cash flow must be positive."}
    pv_terminal = next_flow / (discount - terminal) / (1 + discount)**years
    forecast_pv = sum(row["present_value"] for row in flows)
    pv = forecast_pv + pv_terminal
    enterprise = pv if method == "fcff" else None
    if method == "fcff":
        equity = pv + data["cash"] - data["debt"]
        if data.get("bridge_investments") is not None:
            equity += data["bridge_investments"]
        for claim in ("finance_lease_debt", "minority_claims"):
            if data.get(claim) is not None:
                equity -= data[claim]
    else:
        equity = pv + data["equity"] if method == "residual_income" else pv
    revenue_cagr = (rev / data["revenue"])**(1 / years) - 1 if method == "fcff" else None
    return {"value": max(0, equity) / data["shares"], "enterprise_value": enterprise, "equity_value": equity,
            "revenue_cagr": revenue_cagr, "forecast_pv": forecast_pv,
            "terminal_share": ratio(pv_terminal, pv), "terminal_pv": pv_terminal, "forecast": flows, "assumptions": s}


def reverse(price, data, assumptions):
    """Solve the starting growth holding margins, financing and terminal fixed."""
    if not positive(price) or data["missing"] or data["method"] == "residual_income":
        return None
    lo, hi = -.50, .65
    val = lambda g: project(data, {**assumptions, "growth": g})["value"]
    # No single implied-growth answer if a different growth assumption
    # reverses the valuation direction or the target is outside the bracket.
    bracket = [val(lo + (hi - lo) * i / 8) for i in range(9)]
    if any(v is None for v in bracket) or any(a > b for a, b in zip(bracket, bracket[1:])):
        return None
    if not bracket[0] <= price <= bracket[-1]:
        return None
    for _ in range(54):
        mid = (lo + hi) / 2
        if val(mid) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def reverse_plausibility(implied, historical, years):
    """Is the growth today's price implies believable next to what the company
    has delivered? A judgement aid, stated with its inputs — not a forecast."""
    if implied is None:
        return None
    hist = median(historical) if historical else None
    if hist is None:
        verdict, tone = "No growth history to compare with", "neutral"
    elif implied <= hist + .02:
        verdict, tone = "Plausible — about what it has delivered or less", "pos"
    elif implied <= hist + .10 and implied <= .25:
        verdict, tone = "A stretch — faster than it has grown", "warn"
    else:
        verdict, tone = "Hard to believe — far faster than it has grown", "neg"
    if implied > .30 and years >= 10:
        verdict, tone = "Hard to believe — few companies grow 30%+ a year for a decade", "neg"
    return {"implied": implied, "historical": hist, "years": years, "verdict": verdict, "tone": tone}


def calculate(data, price, *, assumptions=None, zone_settings=None, baseline=None, costs=None):
    costs = capital_cost(data, price) if costs is None else costs
    baseline = defaults(data, costs) if baseline is None else baseline
    chosen = parameters(assumptions, baseline)
    if data["method"] == "residual_income" and not data["missing"] and any(s["terminal"] > data["roe"] for s in chosen.values()):
        raise ValueError("Residual income terminal growth cannot exceed terminal return on equity.")
    bands = zones(zone_settings)
    estimates = {case: project(data, s) for case, s in chosen.items()}
    for case, model in estimates.items():
        model["market_comparison"] = classify(price, model["value"], bands)
    base = estimates["base"]
    s = chosen["base"]
    terminal_rates = [s["terminal"] + n * .005 for n in (-2, -1, 0, 1, 2)]
    sensitivity = []
    if base["value"] is not None:
        for offset in (-.02, -.01, 0, .01, .02):
            rate = s["discount"] + offset
            values = [project(data, {**s, "discount": rate, "terminal": t})["value"]
                      if .025 <= rate <= .40 and -.03 <= t <= .06 and rate - t >= .005 - 1e-10
                      and (data["method"] != "residual_income" or t <= data["roe"]) else None for t in terminal_rates]
            sensitivity.append({"discount": rate, "values": values})
    implied_growth = reverse(price, data, s)
    reverse_bound = None
    if implied_growth is None and positive(price) and not data["missing"] and data["method"] in ("fcff", "ddm"):
        high_growth = project(data, {**s, "growth": .65})["value"]
        if positive(high_growth) and price > high_growth:
            reverse_bound = {"starting_growth": .65, "modeled_value": high_growth}
    implied = project(data, {**s, "growth": implied_growth}) if implied_growth is not None else None
    return {"available": base["value"] is not None, "method": data["method"],
            "scenarios": estimates, "defaults": baseline, "capital_cost": costs,
            "zones": bands, "sensitivity": {"terminal": terminal_rates, "rows": sensitivity},
            "discount_zone_changes": discount_zone_changes(data, s, price, bands, base["value"]),
            "reverse_growth": implied_growth, "reverse_bound": reverse_bound, "reverse_revenue_cagr": implied.get("revenue_cagr") if implied else None,
            "reverse_check": reverse_plausibility(
                (implied.get("revenue_cagr") if implied and data["method"] == "fcff" else implied_growth),
                data.get("revenue_growths") if data["method"] == "fcff" else data.get("equity_growths"),
                s["years"])}
