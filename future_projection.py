"""Future fair value, entry prices and the annual return they imply.

Everything here is deterministic arithmetic on the saved model's own forecast
(intrinsic_value.project). Nothing is estimated by AI and nothing is invented:
a method that cannot be projected returns ``available: False`` with the reason.

What the expected return counts
-------------------------------
A holder who pays ``price`` today and sells in year ``n`` receives

* the dividends paid in years 1..n,
* the fair value at year n: the value of every later cash flow (terminal value
  included) plus today's net cash plus all cash the company kept along the way.

Retained cash earns ``cash_yield`` (default 0%, the strictest choice) so a
company that hoards cash is never credited with returns it has not shown.
Growth is inside the forecast, dilution is charged through stock compensation
in the cash flows (the model uses the GAAP margin), and the terminal value is
the model's own Gordon value or a terminal multiple the user sets.

Two exit lenses are reported and the lower one decides:

* ``fair``      the market re-rates to the model's fair value at year n.
* ``multiple``  no re-rating: the market keeps paying today's multiple of next
                year's after-tax operating profit (cash-flow models only).
                Never used when that profit is not positive.

Intrinsic value, margin of safety and required return stay separate: the model
sets value; margin of safety is a discount applied to it; required return is a
target the *price* must meet. A higher target never raises value.
"""
from __future__ import annotations

import math

import intrinsic_value as iv

EXTRA_YEARS = 5            # years projected past the forecast so late entry prices have a 5-year window
DEFAULT_MARGIN_OF_SAFETY = 0.20
DEFAULT_TARGET = 0.20
LENSES = ("fair", "multiple")


def _n(x):
    v = iv.number(x)
    return v


def irr(flows):
    """Annual rate that sets the net present value of ``flows`` to zero.

    ``flows[0]`` is the amount paid (negative). Returns None when there is no
    sign change to solve, and -1.0 when nothing comes back.
    """
    if not flows or flows[0] >= 0:
        return None
    if sum(flows[1:]) <= 0 and all(f <= 0 for f in flows[1:]):
        return -1.0

    def npv(rate):
        return sum(c / (1 + rate) ** k for k, c in enumerate(flows))

    lo, hi = -0.99, 10.0
    if npv(lo) < 0 or npv(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _bridge(data):
    out = (data.get("cash") or 0) - (data.get("debt") or 0)
    if data.get("bridge_investments") is not None:
        out += data["bridge_investments"]
    for claim in ("finance_lease_debt", "minority_claims"):
        if data.get(claim) is not None:
            out -= data[claim]
    return out


def build(data, s, *, price=None, margin_of_safety=DEFAULT_MARGIN_OF_SAFETY, target=DEFAULT_TARGET,
          terminal_multiple=None, cash_yield=0.0, dilution=None, entry_window=5):
    """Year-by-year projection for one scenario ``s`` of the saved model.

    Returns ``{"available": False, "reason": ...}`` when the model cannot be
    projected. Otherwise ``rows`` (year 0..N, per share unless noted) plus the
    arrays the return functions use.
    """
    method = data.get("method")
    model = iv.project(data, s)
    if model.get("value") is None or not model.get("forecast"):
        return {"available": False, "reason": model.get("reason") or "No verified model to project.",
                "method": method}
    shares = _n(data.get("shares"))
    if not shares or shares <= 0:
        return {"available": False, "reason": "Share count is not verified.", "method": method}
    forecast = model["forecast"]
    N = len(forecast)
    T = N + EXTRA_YEARS
    r, gT = s["discount"], s["terminal"]
    rows_in = {row["year"]: row for row in forecast}
    dil = max(_n(dilution if dilution is not None else data.get("dilution")) or 0.0, 0.0)

    flow = {k: rows_in[k]["cash_flow"] for k in range(1, N + 1)}
    growth = {k: rows_in[k]["growth"] for k in range(1, N + 1)}
    for k in range(N + 1, T + 1):
        flow[k] = flow[N] * (1 + gT) ** (k - N)
        growth[k] = gT

    div_total, cash, retained = {}, {0: 0.0}, {}
    pay = abs(_n(data.get("dividends")) or 0.0)
    if method in ("fcff", "ddm"):
        d = pay if method == "fcff" else 0.0
        for k in range(1, T + 1):
            if method == "ddm":
                div_total[k] = flow[k]
                retained[k] = 0.0
            else:
                d *= 1 + growth[k]
                div_total[k] = min(d, max(flow[k], 0.0))
                retained[k] = flow[k] - div_total[k]
            # A positive balance earns the user's cash yield; a shortfall is funded at the
            # model's discount rate, so a cash-hungry forecast is never flattered.
            cash[k] = cash[k - 1] * (1 + (cash_yield if cash[k - 1] >= 0 else r)) + retained[k]
    elif method == "residual_income":
        book_prev = data["equity"]
        for k in range(1, N + 1):
            income = flow[k] + book_prev * r                 # residual income + charge for equity
            book = rows_in[k]["book"]
            div_total[k] = income - (book - book_prev)       # clean surplus: what was not kept
            rows_in[k] = {**rows_in[k], "income": income, "book_prev": book_prev}
            book_prev = book
        for k in range(N + 1, T + 1):
            div_total[k] = div_total[N] * (1 + gT) ** (k - N)
        for k in range(0, T + 1):
            cash[k] = 0.0
            retained[k] = 0.0
    else:
        return {"available": False, "reason": "This valuation method has no per-year projection.", "method": method}

    # Value of the business at each year end (before the cash bridge).
    mult = terminal_multiple if terminal_multiple else (1 + gT) / (r - gT)
    ev = {}
    if method == "residual_income":
        book_end = rows_in[N]["book"]
        tv_at_N = book_end * (data["roe"] - r) / (r - gT)
        equity_at = {}
        for t in range(0, N + 1):
            book_t = data["equity"] if t == 0 else rows_in[t]["book"]
            pv = sum(flow[k] / (1 + r) ** (k - t) for k in range(t + 1, N + 1))
            equity_at[t] = book_t + pv + tv_at_N / (1 + r) ** (N - t)
        for t in range(N + 1, T + 1):
            equity_at[t] = equity_at[N] * (1 + gT) ** (t - N)
        if terminal_multiple:
            pass  # a free-cash-flow multiple does not apply to a residual-income value
        fair = {t: max(0.0, equity_at[t]) / shares for t in range(0, T + 1)}
    else:
        ev[N] = mult * flow[N]
        for t in range(N - 1, -1, -1):
            ev[t] = (flow[t + 1] + ev[t + 1]) / (1 + r)
        for t in range(N + 1, T + 1):
            ev[t] = mult * flow[t]
        bridge = _bridge(data) if method == "fcff" else 0.0
        fair = {t: max(0.0, ev[t] + bridge + cash[t]) / shares for t in range(0, T + 1)}
    div_ps = {k: div_total[k] / shares for k in div_total}

    # Earnings power used by the no-re-rating lens: after-tax operating profit when the
    # model has it (not distorted by when capital is spent), else the cash flow itself.
    power = {k: (rows_in[k].get("nopat") if rows_in[k].get("nopat") is not None else flow[k]) for k in range(1, N + 1)}
    for k in range(N + 1, T + 1):
        power[k] = power[N] * (1 + gT) ** (k - N)

    # Reported-style rows.
    rows, shares_t = [], shares
    for t in range(0, N + 1):
        src = rows_in.get(t, {})
        if t == 0:
            earn = data.get("earnings") if data.get("earnings") is not None else None
            rows.append({"year": 0, "revenue": data.get("revenue"), "earnings": earn,
                         "fcf": data.get("fcff") if method == "fcff" else None, "shares": shares,
                         "eps": (earn / shares) if earn is not None else None,
                         "dividend": None, "fair_value": fair[0], "growth": None, "margin": None})
            continue
        shares_t = shares * (1 + dil) ** t
        if method == "fcff":
            earn = src.get("nopat", src.get("cash_flow"))
        elif method == "residual_income":
            earn = src.get("income")
        else:
            earn = None
        rows.append({"year": t, "revenue": src.get("revenue"), "earnings": earn,
                     "fcf": flow[t] if method == "fcff" else None, "shares": shares_t,
                     "eps": (earn / shares_t) if earn is not None else None,
                     "dividend": div_ps.get(t), "fair_value": fair[t], "growth": growth[t],
                     "margin": src.get("margin")})
    proj = {"available": True, "method": method, "horizon": N, "total": T, "rows": rows, "flow": flow,
            "fair": fair, "power": power, "div_ps": div_ps, "cash": cash, "shares": shares, "bridge": _bridge(data) if method == "fcff" else 0.0,
            "discount": r, "terminal": gT, "terminal_multiple": mult if method != "residual_income" else None,
            "cash_yield": cash_yield, "dilution": dil, "margin_of_safety": margin_of_safety, "target": target,
            "assumptions": {k: s.get(k) for k in ("growth", "margin", "discount", "terminal", "years")}}
    for row in rows:
        t = row["year"]
        row["discounted_buy"] = row["fair_value"] * (1 - margin_of_safety) if row["fair_value"] else None
        w = min(entry_window, T - t)
        ep = price_for_return(proj, target, w, start=t) if w >= 1 else None
        row["entry_target"] = ep if ep and math.isfinite(ep) else None
    if price:
        proj["price"] = price
    return proj


def _stream(proj, n, start=0, lens="fair"):
    # An unchanged operating multiple uses the primary forecast's retained
    # cash, so it must also use that forecast's payouts, not blended payouts.
    d = proj.get("primary_div_ps", proj["div_ps"]) if lens == "multiple" else proj["div_ps"]
    return [d.get(start + k, 0.0) for k in range(1, n + 1)]


def return_at(proj, price, n, *, lens="fair", start=0):
    """Annual return of paying ``price`` at year ``start`` and selling ``n`` years later."""
    if not proj.get("available") or not price or price <= 0 or start + n > proj["total"] or n < 1:
        return None
    divs = _stream(proj, n, start, lens)
    if lens == "fair":
        exit_value = proj["fair"][start + n]
    elif lens == "multiple" and proj["method"] == "fcff" and start == 0:
        f1, fn1 = proj["power"].get(1), proj["power"].get(n + 1)
        if not f1 or f1 <= 0 or fn1 is None:
            return None
        market_ev = price * proj["shares"] - proj["bridge"]
        if market_ev <= 0:
            # The price is at or below the company's net cash: the market gives the operations no value.
            # With no re-rating they stay at none, so the exit is the net cash alone (never a free pass).
            exit_value = max(0.0, proj["bridge"] + proj["cash"][n]) / proj["shares"]
        else:
            exit_value = max(0.0, market_ev / f1 * fn1 + proj["bridge"] + proj["cash"][n]) / proj["shares"]
    else:
        return None
    flows = [-price] + divs
    flows[-1] += exit_value
    return irr(flows)


def price_for_return(proj, target, n, *, lens="fair", start=0):
    """Highest price that still earns ``target`` a year over ``n`` years (closed form).

    Returns a positive price, 0.0 when no positive price can earn the target under
    this lens, ``math.inf`` when the lens supplies no upper bound, or None when
    the lens cannot be computed. An unbounded lens may still have a gap at
    intermediate prices. entry_detail checks the actual candidate price.
    """
    if not proj.get("available") or n < 1 or start + n > proj["total"]:
        return None
    divs = _stream(proj, n, start, lens)
    pv_div = sum(c / (1 + target) ** (k + 1) for k, c in enumerate(divs))
    q = (1 + target) ** n
    if lens == "fair":
        value = pv_div + proj["fair"][start + n] / q
        return value if value > 0 else 0.0
    if lens == "multiple" and proj["method"] == "fcff" and start == 0:
        f1, fn1 = proj["power"].get(1), proj["power"].get(n + 1)
        if not f1 or f1 <= 0 or fn1 is None:
            return None
        a = fn1 / f1
        S, b = proj["shares"], proj["bridge"]
        c = (b * (1 - a) + proj["cash"][n]) / S         # exit value per share = price * a + c
        k = a / q - 1
        if k > 0 or (k == 0 and pv_div + c / q >= 0):
            return math.inf
        # Shareholders still receive payouts and any positive net cash
        # when the operating business has no market value.
        floor_pv = pv_div + max(0.0, b + proj["cash"][n]) / S / q if b > 0 else pv_div
        if k == 0:
            return floor_pv
        value = (pv_div + c / q) / -k
        if b > 0 and value <= b / S:
            return floor_pv
        return max(value, pv_div)
    return None


def entry_detail(proj, target, n=5, *, ceiling=None):
    """Entry price for ``target`` under every lens, and which ones bind.

    ``price`` is the highest price every computable lens still clears, or None when
    no price does (``unattainable``) or nothing can be computed.
    """
    lenses = {lens: price_for_return(proj, target, n, lens=lens) for lens in LENSES}
    if ceiling is not None:
        lenses["owner"] = ceiling
    if lenses.get("multiple") == math.inf and lenses.get("fair"):
        # When operating profit outgrows the target, the unchanged-multiple
        # return can still miss it at the fair or owner cap. Below that cap
        # the remaining feasible interval ends at the net cash/payout PV.
        candidate = min(lenses["fair"], ceiling) if ceiling is not None else lenses["fair"]
        s, b = proj["shares"], proj["bridge"]
        growth = proj["power"][n + 1] / proj["power"][1]
        operations = max(0.0, candidate * s - b) * growth
        payouts = sum(d / (1 + target)**i for i, d in enumerate(_stream(proj, n, lens="multiple"), 1))
        balance = b + proj["cash"][n]
        if payouts + max(0.0, operations + balance) / s / (1 + target)**n < candidate:
            lenses["multiple"] = payouts + (max(0.0, balance) / s / (1 + target)**n if b > 0 else 0)
    finite = [v for v in lenses.values() if v is not None and math.isfinite(v)]
    unattainable = any(v == 0.0 for v in lenses.values() if v is not None)
    price = min(finite) if finite else None
    if price is not None and price <= 0:
        price = None
    binding = next((l for l, v in lenses.items() if v is not None and v == price), None) if price else None
    return {"price": price, "lenses": lenses, "binding": binding, "unattainable": unattainable}


def expected_returns(proj, price):
    """5- and 10-year annual returns at ``price`` under each lens; the lower decides."""
    out = {}
    for n in (5, 10):
        lenses = {lens: return_at(proj, price, n, lens=lens) for lens in LENSES}
        known = [v for v in lenses.values() if v is not None]
        out[n] = {**lenses, "expected": min(known) if known else None}
    return out


def entry_price(proj, target, n=5):
    """Highest price meeting ``target`` under every lens that can be computed (None if none does)."""
    return entry_detail(proj, target, n)["price"]
