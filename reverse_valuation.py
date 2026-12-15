"""What has to come true for today's price to be a fair deal?

Deterministic, built on the saved model (intrinsic_value.project) and the
projection (future_projection). Three questions are solved separately so one
assumption is never traded silently for another:

* **Growth the price already assumes**: the starting revenue growth that makes
  the saved model's value equal today's price, margins held at the model's.
* **Margin the price already assumes**: the long-run margin that does the same,
  growth held at the model's.
* **What a 20% yearly return needs**: the earnings and market value the
  business must reach in five years for a buyer at today's price to earn the
  target, given the dividends paid on the way.

Each is set beside the company's own history. Analyst expectations are shown
only when the data source supplies them.
"""
from __future__ import annotations

import intrinsic_value as iv
import future_projection as fp

TARGET = 0.20
MARGIN_BOUNDS = (-0.30, 0.75)
LABELS = ("Conservative", "Reasonable", "Aggressive", "Extremely optimistic")


def _cagr(a, b, years):
    return (b / a) ** (1 / years) - 1 if a and b and a > 0 and b > 0 and years > 0 else None


def solve_margin(price, data, s):
    """Long-run margin that makes the model's value equal ``price`` (growth held). None if no solution."""
    if s.get("margin") is None:
        return None
    lo, hi = MARGIN_BOUNDS
    val = lambda m: iv.project(data, {**s, "margin": m})["value"]
    try:
        # A staged FCFF projection requires positive terminal operating income.
        # Starting below zero otherwise invalidates every solvable positive case.
        if data.get("method") == "fcff" and s.get("terminal_roic"):
            lo = .000001
        bracket = [val(lo + (hi - lo) * i / 8) for i in range(9)]
    except Exception:
        return None
    if any(v is None for v in bracket) or any(a > b + 1e-9 for a, b in zip(bracket, bracket[1:])):
        return None
    if not bracket[0] <= price <= bracket[-1]:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if val(mid) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def classify(required, historical):
    """Conservative / reasonable / aggressive / extremely optimistic, against the company's own history."""
    if required is None:
        return None
    if historical is None:
        return {"label": None, "tone": "neutral", "why": "No growth history to compare with."}
    if required <= historical - 0.03:
        i = 0
    elif required <= historical + 0.02:
        i = 1
    elif required <= historical + 0.10 and required <= 0.25:
        i = 2
    else:
        i = 3
    if required > 0.30:
        i = 3
    why = (f"Today's price needs about {required:.0%} a year to start; the company has grown about "
           f"{historical:.0%} a year.")
    return {"label": LABELS[i], "tone": ("pos", "pos", "warn", "neg")[i], "why": why}


def analyse(data, scenario, price, *, target=TARGET, analyst=None, dilution=None):
    """Reverse valuation for one scenario of the saved model. ``available`` False says why not."""
    if not price or price <= 0:
        return {"available": False, "reason": "A current price is needed."}
    if not data or data.get("missing") or data.get("method") not in ("fcff", "ddm", "residual_income"):
        return {"available": False, "reason": "A verified valuation model is needed first."}
    s = dict(scenario)
    base_model = fp.build(data, s, price=price, target=target, dilution=dilution)
    if not base_model.get("available"):
        return {"available": False, "reason": base_model.get("reason") or "The model cannot be projected."}
    out = {"available": True, "price": price, "target": target, "method": data["method"]}
    hist = [x for x in (data.get("revenue_growths") or []) if iv.number(x) is not None]
    hist_growth = sorted(hist)[len(hist) // 2] if hist else None
    hist_margin = data.get("operating_margin") if data.get("operating_margin") is not None else data.get("initial_margin")
    out["history"] = {"growth": hist_growth, "margin": hist_margin, "years": len(hist)}

    # 1. Growth the price already assumes.
    g = iv.reverse(price, data, s)
    out["growth"] = {"required": g, "modeled": s.get("growth"), "history": hist_growth}
    if g is None:
        top = iv.project(data, {**s, "growth": 0.65})["value"] if data["method"] != "residual_income" else None
        out["growth"]["note"] = ("No starting growth up to 65% a year reaches today's price under the model's margins."
                                 if top and price > top else "The price is outside what any growth assumption reaches.")
        out["classification"] = ({"label": LABELS[3], "tone": "neg", "why": out["growth"]["note"]}
                                 if top and price > top else None)
        implied = None
    else:
        implied = fp.build(data, {**s, "growth": g}, price=price, target=target, dilution=dilution)
        out["classification"] = classify(g, hist_growth)
        rows = implied["rows"] if implied.get("available") else []
        if rows:
            r5, r10 = rows[min(5, len(rows) - 1)], rows[-1]
            rev0 = data.get("revenue")
            out["required_future"] = {
                "revenue_5y": r5.get("revenue"), "revenue_10y": r10.get("revenue"),
                "revenue_cagr_5y": _cagr(rev0, r5.get("revenue"), r5["year"]),
                "revenue_cagr_10y": _cagr(rev0, r10.get("revenue"), r10["year"]),
                "earnings_5y": r5.get("earnings"), "eps_5y": r5.get("eps"),
                "eps_cagr_5y": _cagr(rows[0].get("eps"), r5.get("eps"), r5["year"]),
                "margin_10y": r10.get("margin"),
                "market_cap_5y": implied["fair"][5] * r5["shares"] if implied["fair"].get(5) else None,
                "market_cap_10y": implied["fair"][len(rows) - 1] * r10["shares"],
            }

    # 2. Margin the price already assumes.
    m = solve_margin(price, data, s)
    out["margin"] = {"required": m, "modeled": s.get("margin"), "history": hist_margin}

    # 3. What a 20% yearly return needs by year 5.
    need = _required_for_return(base_model, price, target)
    out["target_return"] = need
    if analyst and analyst.get("eps"):
        out["analyst"] = {"eps_forward": analyst["eps"], "as_of": analyst.get("as_of"),
                          "model_eps_year1": base_model["rows"][1].get("eps"),
                          "note": "Provider EPS may be adjusted. Model EPS uses after-tax operating profit per share, "
                                  "so the accounting bases can differ."}
    else:
        out["analyst"] = None
    return out


def _required_for_return(proj, price, target, n=5):
    """The year-``n`` exit price, market value and EPS a buyer at ``price`` needs to earn ``target``."""
    if n > proj["horizon"]:
        return None
    fv_div = sum(proj["div_ps"].get(k, 0.0) * (1 + target) ** (n - k) for k in range(1, n + 1))
    exit_price = price * (1 + target) ** n - fv_div
    row = proj["rows"][n]
    fair_n, eps_n = proj["fair"][n], row.get("eps")
    exit_pe = (fair_n / eps_n) if eps_n and eps_n > 0 and fair_n > 0 else None
    eps_needed = exit_price / exit_pe if exit_pe and exit_price > 0 else None
    return {"years": n, "exit_price": exit_price, "market_cap": exit_price * row["shares"],
            "exit_pe": exit_pe, "eps_needed": eps_needed, "model_eps": eps_n,
            "eps_vs_model": (eps_needed / eps_n) if eps_needed and eps_n else None,
            "model_exit_price": fair_n,
            "note": "The exit multiple is the model's own value-to-earnings at that year, not a market guess."}
