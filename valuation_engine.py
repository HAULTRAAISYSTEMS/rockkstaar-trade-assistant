"""Valuation Intelligence Engine (Project Apex, phase 3).

Built on top of ``fair_price``: that module prices a company three ways
(PEG, its own multiple history, a discounted cash-flow model) and takes the
median. This module opens the box:

* the DCF with assumptions the user can change (required return, starting
  growth, terminal growth, years),
* a reverse DCF — the growth today's price already assumes,
* bear / base / bull scenarios with a 5-year annualized return range,
* the multiples panel (P/E, forward P/E, PEG, P/FCF, EV/EBIT, FCF yield, ROIC)
  against the company's own history,
* five valuation zones and a plain account of why the zone changed.

Rules this module keeps:

* Quality (M.C.F.F. moat and CEO scores) only sets the margin of safety. It
  never moves fair value: a great company can still be expensive.
* Cost basis is never an input. What you paid says nothing about what the
  business is worth, so a low cost basis can never make a stock look cheap.
* Every number is labelled as an estimate. A missing input shows as missing.
"""
from __future__ import annotations

import statistics
from datetime import date

import fair_price as fp

ZONES = (
    ("deep", "Deep value"),
    ("attractive", "Attractive"),
    ("fair", "Fair value"),
    ("expensive", "Expensive"),
    ("extreme", "Extremely expensive"),
)
ZONE_LABEL = dict(ZONES)
ZONE_RANK = {k: i for i, (k, _) in enumerate(ZONES)}
FAIR_BAND = 0.10          # up to 10% over fair value still reads as fair
EXPENSIVE_BAND = 0.40     # 10–40% over is expensive; beyond is extreme
HORIZON = 5
PRICE_MOVE_ONLY = 0.03    # fair value moving less than this = the price did it

LIMITS = {"discount": (0.06, 0.16), "growth": (-0.10, 0.40), "terminal": (0.0, 0.04), "years": (5, 15)}

BANK_WORDS = ("bank", "insurance", "insurer", "capital markets", "financial services", "credit services",
              "asset management", "brokerage")
REIT_WORDS = ("reit", "real estate investment")


def _f(v):
    return fp._f(v)


def _money(v):
    return fp._money(v)


def _pct(v, digits=0, sign=False):
    if v is None:
        return "—"
    return f"{v * 100:{'+' if sign else ''}.{digits}f}%"


def _x(v):
    return f"{v:.1f}×" if v is not None else "—"


# ── models ─────────────────────────────────────────────────────────────────
def dcf(fcf_ps, growth, *, discount=fp.RF_DISCOUNT, terminal=fp.TERMINAL_G, years=10, cash_ps=0.0):
    """Per-share value: growth fades in a straight line from ``growth`` to
    ``terminal`` over ``years``, then a Gordon terminal value. Same shape as
    ``fair_price.dcf_value`` so the defaults reproduce it exactly."""
    if not fcf_ps or fcf_ps <= 0 or growth is None or discount <= terminal:
        return None
    g0 = fp._clamp(growth, -0.10, 0.40)
    years = max(2, int(years))
    pv, cf = 0.0, fcf_ps
    for y in range(1, years + 1):
        g = g0 + (terminal - g0) * (y - 1) / (years - 1)
        cf *= 1 + g
        pv += cf / (1 + discount) ** y
    tv = cf * (1 + terminal) / (discount - terminal)
    return pv + tv / (1 + discount) ** years + (cash_ps or 0.0)


def reverse_dcf(price, fcf_ps, *, discount=fp.RF_DISCOUNT, terminal=fp.TERMINAL_G, years=10, cash_ps=0.0):
    """The starting growth that makes the DCF equal today's price (bisection)."""
    if not price or not fcf_ps or fcf_ps <= 0 or discount <= terminal:
        return None
    lo, hi = -0.10, 0.40
    f_lo = dcf(fcf_ps, lo, discount=discount, terminal=terminal, years=years, cash_ps=cash_ps)
    f_hi = dcf(fcf_ps, hi, discount=discount, terminal=terminal, years=years, cash_ps=cash_ps)
    if f_lo is None or f_hi is None:
        return None
    if price <= f_lo:
        return lo
    if price >= f_hi:
        return hi
    for _ in range(60):
        mid = (lo + hi) / 2
        if dcf(fcf_ps, mid, discount=discount, terminal=terminal, years=years, cash_ps=cash_ps) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def annualized(price, value, discount, horizon=HORIZON):
    """If the price closes the gap to ``value`` over ``horizon`` years while the
    value itself compounds at the required return, this is the yearly return."""
    if not price or not value or value <= 0 or price <= 0:
        return None
    return (value / price) ** (1 / horizon) * (1 + discount) - 1


def zone_for(price, fair, start, load):
    if not price or not fair:
        return None
    if price <= load:
        return "deep"
    if price <= start:
        return "attractive"
    if price <= fair * (1 + FAIR_BAND):
        return "fair"
    if price <= fair * (1 + EXPENSIVE_BAND):
        return "expensive"
    return "extreme"


# ── assumptions ────────────────────────────────────────────────────────────
def default_assumptions(inputs: dict) -> dict:
    g = _f(inputs.get("growth"))
    return {"discount": fp.RF_DISCOUNT, "growth": round(g, 4) if g is not None else None,
            "terminal": fp.TERMINAL_G, "years": 10}


def clean_assumptions(raw: dict | None, defaults: dict) -> tuple[dict, list[str]]:
    """Merge user overrides into the defaults, clamped to sane ranges."""
    out, edited = dict(defaults), []
    for key, (lo, hi) in LIMITS.items():
        v = _f((raw or {}).get(key))
        if v is None:
            continue
        v = int(round(v)) if key == "years" else round(v, 4)
        v = min(max(v, lo), hi)
        if defaults.get(key) is None or abs(v - defaults[key]) > 1e-9:
            edited.append(key)
        out[key] = v
    if out["discount"] <= out["terminal"] + 0.02:           # keep the terminal value finite and sane
        out["terminal"] = round(out["discount"] - 0.02, 4)
        if "terminal" not in edited:
            edited.append("terminal")
    return out, edited


# ── industry method ────────────────────────────────────────────────────────
def method_profile(sector, industry, net_income, fcf_ps) -> dict:
    text = f"{sector or ''} {industry or ''}".lower()
    if any(w in text for w in REIT_WORDS):
        return {"kind": "reit", "use_dcf": True, "confidence_cap": "low",
                "note": "REITs are usually valued on funds from operations (FFO) and net asset value. "
                        "Those figures are not in this data, so treat these estimates as rough."}
    if any(w in text for w in BANK_WORDS):
        return {"kind": "financial", "use_dcf": False, "confidence_cap": "low",
                "note": "Banks and insurers are valued on book value and return on equity, not free cash flow "
                        "(deposits and float make FCF meaningless). The cash-flow model is left out."}
    if not net_income or net_income <= 0:
        return {"kind": "unprofitable", "use_dcf": bool(fcf_ps and fcf_ps > 0), "confidence_cap": "low",
                "note": "No profits yet, so earnings multiples do not apply. Price / sales is the usual yardstick "
                        "here, and any fair value depends heavily on future margins."}
    return {"kind": "standard", "use_dcf": True, "confidence_cap": None, "note": None}


# ── multiples ──────────────────────────────────────────────────────────────
def multiples(fund: dict, price, inputs: dict, anchors: dict | None) -> list[dict]:
    val = (fund or {}).get("valuation") or {}
    hist = (fund or {}).get("history") or []
    vh = (fund or {}).get("valuation_history") or {}
    rows = [r for r in (vh.get("rows") or []) if not r.get("is_today")]
    pes = [r["pe"] for r in rows if r.get("pe")]
    pfcfs = [r["pfcf"] for r in rows if r.get("pfcf")]
    ph = (anchors or {}).get("pe_hist") or {}
    eps_fwd, fcf_ps, g = _f(inputs.get("eps_fwd")), _f(inputs.get("fcf_ps")), _f(inputs.get("growth"))
    pe = _f(val.get("pe"))
    fpe = (price / eps_fwd) if price and eps_fwd and eps_fwd > 0 else None
    peg = (pe / (g * 100)) if pe and g and g > 0 else None
    pfcf = _f(val.get("pfcf")) or ((price / fcf_ps) if price and fcf_ps else None)
    cap = (fund or {}).get("capital") or {}
    shares = _f(inputs.get("shares"))
    ev_ebit = None
    if price and shares:
        latest = hist[0] if hist else {}
        rev, om = _f(latest.get("revenue_num")), _f(latest.get("operating_margin_num"))
        if rev and om is not None:
            om = om / 100 if abs(om) > 1.5 else om
            ebit = rev * om
            if ebit > 0:
                ev = price * shares + (_f(cap.get("debt")) or 0) - (_f(cap.get("cash")) or 0)
                ev_ebit = ev / ebit
    roic = _f((fund or {}).get("roic"))
    roic = roic / 100 if roic is not None and abs(roic) > 1.5 else roic

    def rng(vals, lo=None, med=None, hi=None):
        if lo is not None and hi is not None:
            return {"low": lo, "median": med, "high": hi}
        if len(vals) >= 2:
            return {"low": min(vals), "median": statistics.median(vals), "high": max(vals)}
        return None

    def tone_vs(v, r):
        if v is None or not r:
            return "neutral"
        return "neg" if v > r["high"] else "pos" if v < r["median"] else "warn" if v > r["median"] * 1.15 else "neutral"

    pe_rng = rng(pes, ph.get("low"), ph.get("median"), ph.get("high")) if ph else rng(pes)
    pf_rng = rng(pfcfs)
    out = [
        {"key": "pe", "label": "P/E (trailing)", "value": pe, "fmt": _x(pe), "range": pe_rng,
         "tone": tone_vs(pe, pe_rng), "note": "Price per $1 of the last year's profit."},
        {"key": "fpe", "label": "P/E (forward, est.)", "value": fpe, "fmt": _x(fpe), "range": None,
         "tone": "neutral", "note": "Uses next year's earnings estimated from the growth assumption."},
        {"key": "peg", "label": "PEG", "value": peg, "fmt": f"{peg:.2f}" if peg is not None else "—", "range": None,
         "tone": "neg" if peg and peg > 2.5 else "warn" if peg and peg > 1.5 else "pos" if peg else "neutral",
         "note": "P/E divided by the growth rate. Around 1–1.5 is usually reasonable."},
        {"key": "pfcf", "label": "P/FCF", "value": pfcf, "fmt": _x(pfcf), "range": pf_rng,
         "tone": tone_vs(pfcf, pf_rng), "note": "Price per $1 of free cash flow."},
        {"key": "ev_ebit", "label": "EV/EBIT", "value": ev_ebit, "fmt": _x(ev_ebit), "range": None,
         "tone": "neg" if ev_ebit and ev_ebit > 30 else "warn" if ev_ebit and ev_ebit > 20 else "neutral",
         "note": "Enterprise value over operating profit. EBITDA is not in this data, so EBIT stands in."},
        {"key": "fcf_yield", "label": "FCF yield", "value": (1 / pfcf) if pfcf else None,
         "fmt": _pct(1 / pfcf, 1) if pfcf else "—", "range": None,
         "tone": ("pos" if 1 / pfcf >= 0.05 else "warn" if 1 / pfcf >= 0.025 else "neg") if pfcf else "neutral",
         "note": "Free cash flow as a share of the price. Higher is cheaper."},
        {"key": "roic", "label": "ROIC", "value": roic, "fmt": _pct(roic, 1), "range": None,
         "tone": ("pos" if roic >= 0.15 else "warn" if roic >= 0.08 else "neg") if roic is not None else "neutral",
         "note": "Return on invested capital — a quality measure, shown here for context. It does not move fair value."},
    ]
    for r in out:
        rg = r["range"]
        if rg:
            r["range_fmt"] = f"{_x(rg['low'])} – {_x(rg['high'])} (median {_x(rg['median'])})"
            if r["value"] is not None and rg["high"] > rg["low"]:
                r["position"] = max(0.0, min(1.0, (r["value"] - rg["low"]) / (rg["high"] - rg["low"])))
    return out


# ── the engine ─────────────────────────────────────────────────────────────
def analyze(fair: dict | None, fund: dict | None, price, *, assumptions: dict | None = None,
            quality: float | None = None, previous: dict | None = None, today: date | None = None) -> dict:
    """Everything the Valuation page shows. ``fair`` is ``fair_price.from_fundamentals`` output.
    ``previous`` is the last stored zone snapshot, for the "why it changed" line. Never raises."""
    try:
        return _analyze(fair, fund, _f(price), assumptions, _f(quality), previous, today or date.today())
    except Exception as exc:                                   # never break the page
        return {"available": False, "note": f"Valuation unavailable ({type(exc).__name__})."}


def _analyze(fair, fund, price, raw, quality, previous, today):
    import financial_consistency as consistency
    assessment = consistency.audit(fund)
    if assessment["blocking"]:
        return {"available": False, "note": consistency.note(assessment), "financial_consistency": assessment}
    if not fair or not fair.get("available"):
        return {"available": False, "note": (fair or {}).get("note") or "Not enough data to value this company."}
    inputs = fair.get("inputs") or {}
    anchors = fair.get("anchors") or {}
    defaults = default_assumptions(inputs)
    a, edited = clean_assumptions(raw, defaults)
    eps_fwd, fcf_ps, cash_ps = _f(inputs.get("eps_fwd")), _f(inputs.get("fcf_ps")), _f(inputs.get("cash_ps")) or 0.0
    ni = _f(inputs.get("net_income"))
    profile = method_profile(inputs.get("sector"), inputs.get("industry"), ni, fcf_ps)
    peg_target = _f(inputs.get("peg_target")) or 1.25
    by_key = {m["key"]: m for m in fair.get("methods") or []}

    # Base case: same three methods, with the user's growth and DCF assumptions.
    g = a["growth"]
    eps_g = (ni * (1 + fp._clamp(g or 0, -0.05, fp.GROWTH_CAP)) / inputs["shares"]) if ni and ni > 0 and inputs.get("shares") else eps_fwd
    methods = []
    pv, pe_used = fp.peg_value(eps_g, g, peg_target, cash_ps)
    if pv:
        methods.append({"key": "peg", "label": "PEG", "value": pv,
                        "how": f"Forward EPS {_money(eps_g)} × {pe_used:.1f}× (PEG {peg_target} on {g * 100:.0f}% growth, fading)"})
    if "history" in by_key:
        methods.append({"key": "history", "label": "Own history", "value": by_key["history"]["value"],
                        "how": by_key["history"]["how"]})
    dv = dcf(fcf_ps, g, discount=a["discount"], terminal=a["terminal"], years=a["years"], cash_ps=cash_ps) \
        if profile["use_dcf"] else None
    if dv:
        methods.append({"key": "dcf", "label": "Discounted cash flow", "value": dv,
                        "how": f"FCF {_money(fcf_ps)}/share growing {g * 100:.0f}%, fading to {a['terminal'] * 100:.1f}% "
                               f"over {a['years']} years, discounted at {a['discount'] * 100:.1f}%"})
    if not methods:
        return {"available": False, "note": profile["note"] or "No method could value this company."}
    vals = sorted(m["value"] for m in methods)
    base = statistics.median(vals)
    spread = (vals[-1] / vals[0] - 1) if vals[0] > 0 else None
    confidence = ("low" if len(methods) == 1 or (spread is not None and spread > 1.0)
                  else "medium" if len(methods) == 2 or (spread is not None and spread > 0.5) else "high")
    if profile["confidence_cap"] == "low":
        confidence = "low"
    for m in methods:
        m["value_fmt"] = _money(m["value"])
        m["vs_price"] = (m["value"] / price - 1) if price else None

    mos, mos_why = fp.margin_of_safety(quality)
    start, load = base * (1 - mos), base * (1 - mos) * 0.80
    zone = zone_for(price, base, start, load)
    bands = [
        {"key": "deep", "label": ZONE_LABEL["deep"], "lo": None, "hi": load},
        {"key": "attractive", "label": ZONE_LABEL["attractive"], "lo": load, "hi": start},
        {"key": "fair", "label": ZONE_LABEL["fair"], "lo": start, "hi": base * (1 + FAIR_BAND)},
        {"key": "expensive", "label": ZONE_LABEL["expensive"], "lo": base * (1 + FAIR_BAND), "hi": base * (1 + EXPENSIVE_BAND)},
        {"key": "extreme", "label": ZONE_LABEL["extreme"], "lo": base * (1 + EXPENSIVE_BAND), "hi": None},
    ]
    for b in bands:
        b["lo_fmt"], b["hi_fmt"] = _money(b["lo"]) if b["lo"] else None, _money(b["hi"]) if b["hi"] else None
        b["current"] = b["key"] == zone

    # Scenarios: growth, discount rate and the exit multiple all move together.
    ph = anchors.get("pe_hist") or {}
    sc_defs = (
        ("bear", "Bear", min(g * 0.6, g - 0.05) if g is not None else None, a["discount"] + 0.01, ph.get("low")),
        ("base", "Base", g, a["discount"], ph.get("median")),
        ("bull", "Bull", min(g * 1.3, g + 0.05) if g is not None and g > 0 else (g + 0.03 if g is not None else None),
         max(a["discount"] - 0.01, a["terminal"] + 0.02), ph.get("high")),
    )
    scenarios = []
    for key, label, sg, sr, spe in sc_defs:
        if sg is None:
            continue
        parts = []
        if key == "base":
            v = base
        else:
            d = dcf(fcf_ps, sg, discount=sr, terminal=a["terminal"], years=a["years"], cash_ps=cash_ps) \
                if profile["use_dcf"] else None
            if d:
                parts.append(d)
            e = (ni * (1 + fp._clamp(sg, -0.05, fp.GROWTH_CAP)) / inputs["shares"]) if ni and ni > 0 and inputs.get("shares") else None
            if e and spe and spe > 0:
                parts.append(e * spe + cash_ps)
            elif e:
                pv2, _ = fp.peg_value(e, sg, peg_target, cash_ps)
                if pv2:
                    parts.append(pv2)
            v = statistics.median(parts) if parts else None
        if not v:
            continue
        ret = annualized(price, v, sr)
        scenarios.append({"key": key, "label": label, "value": v, "value_fmt": _money(v),
                          "growth": sg, "discount": sr, "exit_pe": spe,
                          "vs_price": (v / price - 1) if price else None,
                          "annual_return": ret,
                          "how": (f"{sg * 100:.0f}% starting growth, {sr * 100:.1f}% required return"
                                  + (f", exit P/E {spe:.1f}× (its own 5-yr "
                                     f"{'low' if key == 'bear' else 'high' if key == 'bull' else 'median'})" if spe and key != "base" else ""))})
    rets = [s["annual_return"] for s in scenarios if s["annual_return"] is not None]

    # Reverse DCF: what today's price already assumes.
    implied = reverse_dcf(price, fcf_ps, discount=a["discount"], terminal=a["terminal"], years=a["years"],
                          cash_ps=cash_ps) if profile["use_dcf"] else None
    delivered = _f(anchors.get("delivered_growth"))
    if implied is not None:
        if implied >= LIMITS["growth"][1] - 1e-6:
            rline = "The price needs more than 40% a year of cash-flow growth — beyond what the model can justify."
        elif delivered is not None:
            gap = implied - delivered
            rline = (f"Today's price assumes about {implied * 100:.0f}% a year of cash-flow growth. "
                     f"The company delivered {delivered * 100:.0f}% a year. "
                     + ("The price asks for more than the record shows." if gap > 0.03
                        else "The price asks for less than the record shows." if gap < -0.03
                        else "The price and the record roughly agree."))
        else:
            rline = f"Today's price assumes about {implied * 100:.0f}% a year of cash-flow growth."
    else:
        rline = None

    snapshot = {"zone": zone, "price": price, "fair": base, "date": today.isoformat()}
    # The zone record follows the default assumptions; a what-if run is not a zone change.
    change = None if edited else explain_change(previous, snapshot)
    gap = (price / base - 1) if price else None
    headline = None
    if zone:
        headline = (f"{ZONE_LABEL[zone]} at {_money(price)} — "
                    + (f"{gap * 100:.0f}% above" if gap > 0 else f"{-gap * 100:.0f}% below")
                    + f" the base-case fair value of {_money(base)}.")
    return {
        "available": True, "price": price, "fair": base, "fair_fmt": _money(base), "gap": gap,
        "headline": headline, "zone": zone, "zone_label": ZONE_LABEL.get(zone), "bands": bands,
        "confidence": confidence, "spread": spread, "methods": methods,
        "margin_of_safety": mos, "margin_why": mos_why, "quality": quality,
        "ladder": {"start": start, "load": load, "start_fmt": _money(start), "load_fmt": _money(load)},
        "assumptions": a, "defaults": defaults, "edited": edited, "limits": LIMITS,
        "scenarios": scenarios,
        "return_range": {"low": min(rets), "high": max(rets),
                         "fmt": f"{_pct(min(rets), 0, True)} to {_pct(max(rets), 0, True)} a year"} if rets else None,
        "reverse": {"implied": implied, "delivered": delivered, "line": rline},
        "multiples": multiples(fund, price, inputs, anchors),
        "profile": profile, "cyclical": fair.get("cyclical"), "basis_note": fair.get("basis_note"),
        # Shown beside the fair value; neither moves the zone or the fair value.
        "range": ({**fair["range"], "base": base, "base_fmt": _money(base)} if fair.get("range") else None),
        "stock_pay": fair.get("stock_pay"),
        "change": change, "snapshot": snapshot,
        "peers": {"available": False,
                  "note": "Competitor comparison needs a peer list and peer fundamentals — not wired yet. "
                          "The company is compared with its own history instead."},
        "principles": [
            "Quality sets the margin of safety, never the fair value.",
            "Your cost basis is not an input — what you paid does not change what the business is worth.",
            "Estimates, not facts. Change the assumptions and the numbers follow.",
        ],
    }


def explain_change(prev: dict | None, now: dict) -> dict | None:
    """Why the zone moved since the last snapshot: the price, the fair value, or both."""
    if not prev or not prev.get("zone") or not now.get("zone"):
        return None
    if prev["zone"] == now["zone"]:
        return {"changed": False, "from": prev["zone"], "to": now["zone"], "since": prev.get("date"),
                "line": f"Still {ZONE_LABEL[now['zone']].lower()} since {prev.get('date')}."}
    pp, pn, fp_, fn = _f(prev.get("price")), _f(now.get("price")), _f(prev.get("fair")), _f(now.get("fair"))
    dp = (pn / pp - 1) if pp and pn else None
    df = (fn / fp_ - 1) if fp_ and fn else None
    direction = "cheaper" if ZONE_RANK[now["zone"]] < ZONE_RANK[prev["zone"]] else "more expensive"
    bits = []
    if dp is not None and abs(dp) >= 0.005:
        bits.append(f"the price {'rose' if dp > 0 else 'fell'} {abs(dp) * 100:.0f}% ({_money(pp)} → {_money(pn)})")
    if df is not None and abs(df) >= PRICE_MOVE_ONLY:
        bits.append(f"the fair value {'rose' if df > 0 else 'fell'} {abs(df) * 100:.0f}% ({_money(fp_)} → {_money(fn)})")
    if df is not None and abs(df) < PRICE_MOVE_ONLY:
        driver = "price"
    elif dp is not None and abs(dp) < 0.005:
        driver = "fair value"
    else:
        driver = "both"
    line = (f"Moved from {ZONE_LABEL[prev['zone']]} to {ZONE_LABEL[now['zone']]} ({direction}) since {prev.get('date')}: "
            + (" and ".join(bits) if bits else "small moves in price and fair value") + ".")
    if driver == "fair value":
        line += " The business estimate moved, not the stock — new filings or changed assumptions."
    elif driver == "price":
        line += " The business estimate barely moved; this is the market."
    return {"changed": True, "from": prev["zone"], "to": now["zone"], "since": prev.get("date"),
            "driver": driver, "line": line}
