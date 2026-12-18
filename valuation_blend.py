"""Combine per-share valuations and their future payouts on one filing basis.

Weights are explicit research defaults. The model selection, components and
weights do not depend on a quote, return goal or the user's M.C.F.F. verdict.
"""
from __future__ import annotations

import future_projection as fp
import intrinsic_value as iv


VERSION = 1  # Bump when method selection or weights change.


def snapshot(data, base):
    """Freeze the default Overview estimate once, without a quote or user overrides."""
    if not data.get("filed_basis") or data.get("missing") or data.get("currency") != "USD":
        return None
    from buy_decision import owner_earnings_value
    owner = owner_earnings_value(data, base["discount"], base["growth"]) if data["method"] == "fcff" else {}
    projection = combine(fp.build(data, base), data, owner)
    if not projection.get("components"):
        return None
    return {"version": VERSION, "value": projection["fair"][0],
            "components": [{k: m[k] for k in ("key", "label", "weight", "value")}
                           for m in projection["components"]]}


def _cash_path(proj, initial, flows, bridge):
    """Roll operating value forward ex cash flow. Retain each undistributed dollar once."""
    operating = initial - bridge
    retained = 0.0
    values, paid = {0: initial}, {}
    for t in range(1, proj["total"] + 1):
        cash = flows[t]
        distribution = min(max(0.0, cash), max(0.0, proj["div_ps"][t]))
        operating = operating * (1 + proj["discount"]) - cash
        retained = retained * (1 + proj["cash_yield"]) + cash - distribution
        values[t] = max(0.0, operating + bridge + retained)
        paid[t] = distribution
    return values, paid


def _alternative(proj, inputs, owner):
    method = proj["method"]
    r, g = proj["discount"], proj["terminal"]
    shares = proj["shares"]
    years = range(1, proj["total"] + 1)
    if method == "fcff":
        if iv.positive(owner.get("value")) and owner.get("cash_path"):
            flows = dict(enumerate(owner["cash_path"], 1))
            for t in years:
                if t not in flows:
                    flows[t] = flows[t-1] * (1 + owner["terminal_growth"])
            path = _cash_path(proj, owner["value"], flows, owner["net_cash_per_share"])
            normalized = owner.get("normalized_margin") is not None
            return ("owner", "Normalized owner cash" if normalized else "Owner earnings",
                    .35 if normalized else .30, path,
                    "Cash after investment and stock pay, adjusted for financing and grown independently of the DCF margin forecast.")
        # Heavy reinvestment can leave no positive cash to capitalize. This
        # stress case gives no value to growth or margin expansion.
        income = iv.positive(inputs.get("operating_income"))
        tax = iv.number(inputs.get("tax_rate"))
        if income and tax is not None and 0 <= tax < 1 and r > 0:
            cash = income * (1 - tax) / shares
            bridge = proj["bridge"] / shares
            if cash / r + bridge > 0:
                path = _cash_path(proj, cash / r + bridge, {t: cash for t in years}, bridge)
                return ("power", "No-growth earnings power", .20, path,
                        "Capitalizes current after-tax operating profit at the discount rate. Assumes maintenance investment equals depreciation.")
    elif method == "residual_income":
        book, roe = iv.positive(inputs.get("equity")), iv.positive(inputs.get("roe"))
        if book and roe and 0 <= g < min(roe, r):
            # Stable clean-surplus book growth, with residual returns paid out.
            bvps = book / shares
            multiple = (roe - g) / (r - g)
            values = {t: bvps * multiple * (1 + g)**t for t in range(proj["total"] + 1)}
            paid = {t: bvps * (roe - g) * (1 + g)**(t-1) for t in years}
            return ("book", "Justified price to book", .30, (values, paid),
                    f"Book value per share × {multiple:.2f}. Assumes {roe:.1%} return on equity and {g:.1%} steady book growth. Funding debt stays in operations.")
    elif method == "ddm":
        dividend = iv.positive(inputs.get("dividends"))
        if dividend and r > 0:
            annual = dividend / shares
            values = {t: annual / r for t in range(proj["total"] + 1)}
            return ("income", "Flat dividend value", .20, (values, {t: annual for t in years}),
                    "Capitalizes the current annual dividend without assuming dividend growth.")
    return None


def combine(proj, data, owner):
    """Return a new projection with the same weights in every year, including year zero."""
    if not proj.get("available") or not data.get("filed_basis") or data.get("missing") or data.get("currency") != "USD":
        return proj
    primary = proj["fair"][0]
    if not iv.positive(primary):
        return proj
    key, label = {"fcff": ("dcf", "Multi-stage DCF"), "residual_income": ("residual_income", "Residual income"),
                  "ddm": ("ddm", "Dividend discount")}[proj["method"]]
    methods = [dict(key=key, label=label, source="Saved filing model", value=primary, weight=1.0)]
    alt = _alternative(proj, data, owner)
    if not alt:
        return dict(proj, components=methods)
    key, label, weight, (values, paid), why = alt
    if not iv.positive(values[0]) or any(iv.number(x) is None for x in (*values.values(), *paid.values())):
        return dict(proj, components=methods)
    methods[0]["weight"] -= weight
    methods.append(dict(key=key, label=label, value=values[0], weight=weight, source=why))
    fair = {t: v * (1 - weight) + values[t] * weight for t, v in proj["fair"].items()}
    dividends = {t: v * (1 - weight) + paid[t] * weight for t, v in proj["div_ps"].items()}
    result = dict(proj, components=methods, fair=fair, primary_div_ps=proj["div_ps"], div_ps=dividends, rows=[])
    for row in proj["rows"]:
        t = row["year"]
        entry = fp.price_for_return(result, proj["target"], 5, start=t)
        result["rows"].append(dict(row, fair_value=fair[t], dividend=dividends.get(t),
                                   discounted_buy=fair[t] * (1 - proj["margin_of_safety"]),
                                   entry_target=iv.positive(entry)))
    return result


def strict_entry(model, target, owner):
    """Require all computable five-year tests to clear the goal."""
    cash, growth = owner.get("owner_per_share"), owner.get("growth_1_5")
    ceiling = cash / (target - growth) if cash and growth is not None and target > growth else None
    return fp.entry_detail(model, target, 5, ceiling=ceiling)["price"]


def target_math(model, target=.20):
    """Price assuming convergence in five years, before stricter entry checks."""
    exit_price = model["fair"][5]
    pv_div = sum(model["div_ps"][i] / (1 + target)**i for i in range(1, 6))
    pv_exit = exit_price / (1 + target)**5
    return dict(years=5, target=target, exit=exit_price, pv_exit=pv_exit, pv_div=pv_div,
                entry=iv.positive(pv_exit + pv_div), discount=model["fair"][0] * (1 - model["margin_of_safety"]))


def adr_examples(adr):
    """Illustrative P/E scenarios only. No extrapolation of TWD financials."""
    cases = adr["cases"]
    weights = (.25, .50, .25)
    fair = sum(c["value"] * w for c, w in zip(cases, weights, strict=True))
    return dict(fair=fair, discount=fair * .80, entry=fair / 1.20**5, weights=weights)
