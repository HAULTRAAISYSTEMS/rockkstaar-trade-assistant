"""Sourced valuation models. Amounts are in reporting currency, rates are decimals."""
from __future__ import annotations

from datetime import date
from math import isfinite
from statistics import median

VERSION = 3
SCENARIOS = ("bear", "base", "bull")
ZONE_DEFAULTS = {"strong": .35, "accumulate": .20, "fair": .10, "premium": .35}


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
    equity = price * data["shares"] if positive(price) and positive(data["shares"]) else None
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
    margin = data.get("initial_margin")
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
                       if cycle and margin is not None and data["fcf_margin"] is not None
                       else margin + dm if margin is not None else None)
        goal = clamp(margin_goal, .005, .65) if method == "fcff" and margin_goal is not None else None
        terminal_ceiling = data["roe"] if method == "residual_income" and data["roe"] else .30
        out[name] = {"growth": round(clamp(growth, -.50, .65), 5),
                     "margin": round(goal, 5) if goal is not None else None,
                     "discount": round(rate, 5), "terminal": round(min(dt, rate - .01, terminal_ceiling * .95), 5),
                     "years": 10}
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
    limits = {"growth": (-.50, .65), "margin": (.001, .75), "discount": (.025, .40), "terminal": (-.03, .06)}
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
            if field == "margin" and s["margin"] is None:
                raise ValueError("FCFF margin only applies to the enterprise DCF.")
            low, high = limits[field]
            if v is None or not low <= v <= high:
                raise ValueError(f"{key.capitalize()} {field} is outside the supported range.")
            s[field] = v
        if s["discount"] - s["terminal"] < .005 - 1e-10:
            raise ValueError(f"{key.capitalize()} discount rate must exceed terminal growth by at least 0.5 percentage points.")
        out[key] = s
    return out


def zones(raw=None):
    if raw is not None and (not isinstance(raw, dict) or set(raw) - set(ZONE_DEFAULTS)):
        raise ValueError("Unknown valuation boundary.")
    z = {**ZONE_DEFAULTS, **{k: number(v) for k, v in (raw or {}).items()}}
    if any(v is None for v in z.values()) or not 0 <= z["fair"] < z["accumulate"] < z["strong"] <= .90 or not z["fair"] < z["premium"] <= 2:
        raise ValueError("Set strong > accumulation > fair tolerance, and premium > fair tolerance.")
    return z


def classify(price, value, z):
    if not positive(value):
        exhausted = value == 0 and positive(price) is not None
        return {"class": "Significantly overvalued" if exhausted else None,
                "upside": -1.0 if exhausted else None, "margin_of_safety": None, "ranges": []}
    deep = value * (1 - z["strong"])
    entry = value * (1 - z["accumulate"])
    fair = value * (1 + z["fair"])
    premium = value * (1 + z["premium"])
    label = None
    if positive(price):
        label = ("Deeply undervalued" if price <= deep else "Undervalued" if price <= entry else
                 "Fairly valued" if price <= fair else "Overvalued" if price <= premium else
                 "Significantly overvalued")
    return {"class": label, "margin_of_safety": 1 - price / value if label else None,
            "upside": value / price - 1 if label else None,
            "ranges": [
                {"label": "Strong accumulation zone", "from": 0, "to": deep},
                {"label": "Accumulation zone", "from": deep, "to": entry},
                {"label": "Fair value zone", "from": entry, "to": fair},
                {"label": "Premium valuation zone", "from": fair, "to": None},
            ]}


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
        g = s["growth"] + (terminal - s["growth"]) * fade
        if method == "fcff":
            if sales_mix:
                spread = s["service_spread"] * (1 - fade)
                services *= 1 + g + spread * (1 - service_share)
                product *= 1 + g - spread * service_share
                g = (services + product) / rev - 1
                rev = services + product
            else:
                rev *= 1 + g
            margin = data["initial_margin"] + (s["margin"] - data["initial_margin"]) * maturity
            flow = rev * margin
            row = {"revenue": rev, "margin": margin}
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
    if not val(lo) <= price <= val(hi):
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
    implied = project(data, {**s, "growth": implied_growth}) if implied_growth is not None else None
    return {"available": base["value"] is not None, "method": data["method"],
            "scenarios": estimates, "defaults": baseline, "capital_cost": costs,
            "zones": bands, "sensitivity": {"terminal": terminal_rates, "rows": sensitivity},
            "discount_zone_changes": discount_zone_changes(data, s, price, bands, base["value"]),
            "reverse_growth": implied_growth, "reverse_revenue_cagr": implied.get("revenue_cagr") if implied else None,
            "reverse_check": reverse_plausibility(
                (implied.get("revenue_cagr") if implied and data["method"] == "fcff" else implied_growth),
                data.get("revenue_growths") if data["method"] == "fcff" else data.get("equity_growths"),
                s["years"])}
