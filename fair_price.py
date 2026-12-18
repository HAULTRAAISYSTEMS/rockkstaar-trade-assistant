"""Fair Price: is this stock too expensive, and what price do I buy at?

The old value zone priced every company with one formula (next year's
earnings x a growth-scaled P/E). One formula with one bad input moves every
zone, and a record year in a cyclical business (semiconductors, energy)
looks like a permanent level. This module prices a company four ways and
takes the middle answer:

  1. PEG        Forward EPS x a fair P/E of PEG-target x growth, where growth
                fades toward 6% over five years instead of staying at its peak.
  2. Own history  Today's earnings x the P/E the market has paid for THIS
                company over the last five years (its median).
  3. Cash flow  A ten-year discounted free-cash-flow model: growth fades to
                3%, 10% required return, 3% after year ten.
  4. Cycle      For cyclical or peak-margin businesses, methods 1 and 3 run
                on cycle-average margins applied to today's revenue, not on
                the record year.

Fair price = the median of the methods that have data (two or more needed
for a confident answer). Then:

  Buy price  = fair x (1 - margin of safety). The margin shrinks for
               businesses you have confirmed as strong on M.C.F.F. (Moat
               and CEO average 8+: 15%), is 25% by default, and 35% when
               they score under 6.
  Ladder     start at the buy price, add 10% lower, load 20% lower.
  Verdict    TOO EXPENSIVE   price more than 15% above fair
             STRETCHED       above fair, within 15%
             FAIR            between the buy price and fair
             BUY ZONE        at or under the buy price
             DEEP VALUE      at or under the load price

Pure: the caller gathers the inputs (see build()).
"""
from __future__ import annotations

import statistics

RF_DISCOUNT = 0.10          # required return for the cash-flow model
TERMINAL_G = 0.03
FADE_TO = 0.06              # growth the PEG model fades to over five years
GROWTH_CAP = 0.40
PE_MIN, PE_MAX = 8.0, 40.0
EXPENSIVE_OVER = 0.15
CYCLICAL_WORDS = ("semiconductor", "energy", "oil", "gas", "material", "metal", "mining", "steel",
                  "chemical", "auto", "airline", "homebuild", "shipping", "memory", "commodit")


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _money(v):
    return "—" if v is None else f"${v:,.2f}"


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def margin_of_safety(quality: float | None) -> tuple[float, str]:
    if quality is None:
        return 0.25, "25% — standard (confirm Moat and CEO to tune it)"
    if quality >= 8:
        return 0.15, f"15% — strong business (Moat/CEO {quality:.1f})"
    if quality < 6:
        return 0.35, f"35% — weaker business (Moat/CEO {quality:.1f})"
    return 0.25, f"25% — average business (Moat/CEO {quality:.1f})"


def is_cyclical(sector: str | None, industry: str | None, margins: list[float]) -> tuple[bool, str | None]:
    text = f"{sector or ''} {industry or ''}".lower()
    if any(w in text for w in CYCLICAL_WORDS):
        return True, f"{industry or sector} is a cyclical industry"
    m = [x for x in margins if x is not None]
    if len(m) >= 3:
        med = statistics.median(m)
        if med > 0 and m[-1] > med * 1.4 and m[-1] - med > 0.08:
            return True, f"Net margin {m[-1] * 100:.0f}% is far above its {med * 100:.0f}% median — likely a peak"
    return False, None


def peg_value(eps_fwd, growth, peg_target, cash_ps):
    if not eps_fwd or eps_fwd <= 0 or growth is None:
        return None, None
    g = _clamp(growth, -0.05, GROWTH_CAP)
    g_eff = (g + FADE_TO) / 2 if g > FADE_TO else g          # five-year fade, averaged
    pe = _clamp(peg_target * max(g_eff, 0.0) * 100, PE_MIN, PE_MAX)
    return eps_fwd * pe + (cash_ps or 0.0), pe


def dcf_value(fcf_ps, growth, cash_ps, years=10):
    if not fcf_ps or fcf_ps <= 0 or growth is None:
        return None
    g0 = _clamp(growth, -0.05, 0.30)
    pv, cf = 0.0, fcf_ps
    for y in range(1, years + 1):
        g = g0 + (TERMINAL_G - g0) * (y - 1) / (years - 1)
        cf *= 1 + g
        pv += cf / (1 + RF_DISCOUNT) ** y
    terminal = cf * (1 + TERMINAL_G) / (RF_DISCOUNT - TERMINAL_G)
    pv += terminal / (1 + RF_DISCOUNT) ** years
    return pv + (cash_ps or 0.0)


def build(*, price, shares, growth, net_income, fcf, revenue=None, net_margins=None,
          fcf_margins=None, cash_ps=0.0, own_history_price=None, own_history_label=None,
          sector=None, industry=None, quality=None, delivered_growth=None,
          implied_growth=None, trailing_pe=None) -> dict:
    price, shares = _f(price), _f(shares)
    if not shares or shares <= 0:
        return {"available": False, "note": "Share count unavailable — no per-share value."}
    nm = [m for m in (net_margins or []) if m is not None]
    fm = [m for m in (fcf_margins or []) if m is not None]
    cyc, cyc_why = is_cyclical(sector, industry, nm)
    ni, fc, rev = _f(net_income), _f(fcf), _f(revenue)
    basis_note = None
    if cyc and rev and len(nm) >= 3:
        ni = rev * statistics.median(nm)
        if len(fm) >= 3:
            fc = rev * statistics.median(fm)
        basis_note = f"Cycle-average margins applied to today's revenue ({cyc_why})."
    q = _f(quality)
    peg_target = 1.5 if (q is not None and q >= 8) else (1.0 if (q is not None and q < 6) else 1.25)
    g = _f(growth)
    eps_fwd = (ni * (1 + _clamp(g or 0, -0.05, GROWTH_CAP)) / shares) if ni and ni > 0 else None
    methods = []
    v, pe = peg_value(eps_fwd, g, peg_target, cash_ps)
    if v:
        methods.append({"key": "peg", "label": "PEG", "value": v,
                        "how": f"Forward EPS {_money(eps_fwd)} × {pe:.1f}× (PEG {peg_target} on growth fading "
                               f"from {g * 100:.0f}% toward {FADE_TO * 100:.0f}%)"})
    oh = _f(own_history_price)
    if oh and oh > 0:
        methods.append({"key": "history", "label": "Own history", "value": oh,
                        "how": own_history_label or "Today's earnings × its own 5-year median multiple"})
    fcf_ps = (fc / shares) if fc and fc > 0 else None
    d = dcf_value(fcf_ps, g, cash_ps)
    if d:
        methods.append({"key": "dcf", "label": "Cash flow", "value": d,
                        "how": f"FCF {_money(fcf_ps)}/share, growth fading to 3% over 10 years, 10% required return"})
    if not methods:
        return {"available": False, "note": "Not enough earnings or cash-flow data to value this company."}
    vals = sorted(m["value"] for m in methods)
    fair = statistics.median(vals)
    spread = (vals[-1] / vals[0] - 1) if vals[0] > 0 else None
    confidence = ("low" if len(methods) == 1 or (spread is not None and spread > 1.0)
                  else "medium" if len(methods) == 2 or (spread is not None and spread > 0.5) else "high")
    mos, mos_why = margin_of_safety(q)
    start = fair * (1 - mos)
    add, load = start * 0.90, start * 0.80
    verdict = None
    if price:
        if price > fair * (1 + EXPENSIVE_OVER):
            verdict = "TOO EXPENSIVE"
        elif price > fair:
            verdict = "STRETCHED"
        elif price > start:
            verdict = "FAIR"
        elif price > load:
            verdict = "BUY ZONE"
        else:
            verdict = "DEEP VALUE"
    peg_today = None
    tpe = _f(trailing_pe)
    if tpe and tpe > 0 and g and g > 0:
        peg_today = tpe / (g * 100)
    fcf_yield = (fcf_ps / price) if fcf_ps and price else None
    for m in methods:
        m["value_fmt"] = _money(m["value"])
        m["vs_price"] = (m["value"] / price - 1) if price else None
    line = None
    if verdict:
        gap = price / fair - 1
        if verdict in ("TOO EXPENSIVE", "STRETCHED"):
            line = (f"{verdict.title()} at {_money(price)} — {gap * 100:.0f}% above fair {_money(fair)}. "
                    f"Start buying at {_money(start)} ({(start / price - 1) * 100:.0f}%).")
        elif verdict == "FAIR":
            line = f"Fair at {_money(price)} (fair {_money(fair)}). Better entry: {_money(start)} or lower."
        else:
            line = f"{verdict.title()} at {_money(price)} — {(-gap) * 100:.0f}% under fair {_money(fair)}."
    checks = []
    if peg_today is not None:
        checks.append({"label": "PEG today", "value": f"{peg_today:.2f}",
                       "tone": "neg" if peg_today > 2.5 else "warn" if peg_today > 1.5 else "pos"})
    if fcf_yield is not None:
        checks.append({"label": "FCF yield", "value": f"{fcf_yield * 100:.1f}%",
                       "tone": "pos" if fcf_yield >= 0.05 else "warn" if fcf_yield >= 0.025 else "neg"})
    ig, dg = _f(implied_growth), _f(delivered_growth)
    if ig is not None and dg is not None:
        # Over +100% in a year means today's earnings are too small for the
        # model (TSLA: "+1450%"); the number itself says nothing more.
        need = f"{ig * 100:+.0f}%" if ig <= 1.0 else "over +100% (earnings too low for this model)"
        checks.append({"label": "Price needs vs delivered", "value": f"{need} vs {dg * 100:+.0f}%/yr",
                       "tone": "neg" if ig > dg + 0.10 else "warn" if ig > dg else "pos"})
    if cyc:
        checks.append({"label": "Cycle", "value": "cyclical — valued on average margins" if basis_note else "cyclical",
                       "tone": "warn"})
    return {"available": True, "price": price, "fair": fair, "fair_fmt": _money(fair),
            "verdict": verdict, "line": line, "confidence": confidence,
            "methods": methods, "spread": spread,
            "margin_of_safety": mos, "margin_why": mos_why,
            "ladder": {"start": start, "add": add, "load": load,
                       "start_fmt": _money(start), "add_fmt": _money(add), "load_fmt": _money(load)},
            "peg_today": peg_today, "fcf_yield": fcf_yield, "cyclical": cyc, "basis_note": basis_note,
            "checks": checks,
            # The inputs behind the methods, for the Valuation engine's scenarios and editable assumptions.
            "inputs": {"shares": shares, "growth": g, "eps_fwd": eps_fwd, "fcf_ps": fcf_ps, "cash_ps": cash_ps or 0.0,
                       "net_income": ni, "fcf": fc, "revenue": rev, "peg_target": peg_target,
                       "sector": sector, "industry": industry, "trailing_pe": tpe}}


def from_fundamentals(fund: dict | None, ticker: str, price: float | None, *, bars: dict | None = None,
                      quality: float | None = None) -> dict:
    """Gather the inputs from a Fundamentals Engine scorecard (plus daily bars
    for the own-history multiple) and price the company. Never raises."""
    try:
        import thesis
        if not fund or fund.get("error"):
            return {"available": False, "note": "No fundamentals for this company."}
        import financial_consistency as consistency
        assessment = consistency.audit(fund)
        if assessment["blocking"]:
            return {"available": False, "note": consistency.note(assessment), "financial_consistency": assessment}
        data = dict(consistency.masked(fund, assessment))
        val = dict(data.get("valuation") or {})
        if price:
            val["price"] = float(price)
        data["valuation"] = val
        t = thesis.build_targets(data, ticker)
        if not t.get("available"):
            return {"available": False, "note": t.get("note") or "Not enough data."}
        hist = data.get("history") or []                       # newest first
        nm = [h.get("net_margin_num") for h in reversed(hist)]
        fm = []
        for h in reversed(hist):
            r, f = _f(h.get("revenue_num")), _f(h.get("fcf_num"))
            fm.append(f / r if r and f is not None else None)
        latest_rev = _f((hist[0] if hist else {}).get("revenue_num"))
        ni = t["power"] if t.get("basis_key") == "earnings" else None
        ni = ni or next((_f(h.get("net_income_num")) for h in hist if (_f(h.get("net_income_num")) or 0) > 0), None)
        fcf = thesis._fcf_power(thesis._history_series(data), t["growth"])
        mh = thesis.multiple_history(data, bars, "earnings") if bars else {"available": False}
        oh = mh.get("price_at_median") if mh.get("available") else None
        oh_label = (f"Today's earnings × its own median {mh['label']} {mh['median_fmt']} "
                    f"(5-yr range {mh['low_fmt']}–{mh['high_fmt']}; today {mh['today_fmt']})") if oh else None
        ig = thesis.implied_growth(price, t["power"], t.get("shares"), t["sales_based"],
                                   t.get("share_drift"), t.get("net_cash_ps") or 0.0) if price else None
        out = build(price=price, shares=t.get("shares"), growth=t["growth"], net_income=ni, fcf=fcf,
                    revenue=latest_rev, net_margins=nm, fcf_margins=fm, cash_ps=t.get("net_cash_ps") or 0.0,
                    own_history_price=oh, own_history_label=oh_label, sector=data.get("sector"),
                    industry=data.get("industry"), quality=quality,
                    delivered_growth=t.get("growth_history"), implied_growth=ig,
                    trailing_pe=val.get("pe"))
        if out.get("available"):
            # Anchors for the Scenarios helper: what the price needs, what the
            # company delivered, and where its own P/E has traded.
            out["anchors"] = {"implied_growth": ig, "delivered_growth": t.get("growth_history"),
                              "pe_hist": ({"low": mh.get("low"), "median": mh.get("median"), "high": mh.get("high"),
                                           "today": mh.get("today"), "years": mh.get("years"), "label": mh.get("label")}
                                          if mh.get("available") else None)}
            out["old_zone"] = {"accum_top": t["base"], "load_top": t["base"] * (1 - thesis.MARGIN_OF_SAFETY),
                               "zone": thesis.zone_for(price, t["base"], t["bull"]) if price else None}
        return out
    except Exception as exc:                                    # never break the page
        return {"available": False, "note": f"Fair price unavailable ({type(exc).__name__})."}
