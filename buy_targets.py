"""Institutional Buy Target Engine — research entry zones for a 10–20 year hold.

Fundamental targets only: where the price sits against a supported base-case
fair value, and whether a deep discount qualifies as "load the boat". Chart
support and timing live in the buy-price card; they are kept apart on purpose.

Zones (relative to base-case fair value, every boundary customizable):

    PRICEY            above 110%
    FAIR VALUE        90% – 110%
    ACCUMULATE        75% – 90%
    STRONG BUY ZONE   60% – 75%
    LOAD THE BOAT     below 60%, and only when all seven conditions pass:
        1. all four M.C.F.F. categories pass
        2. valuation confidence is at least Moderate
        3. at least two independent kinds of valuation evidence show the discount
        4. no unresolved critical data discrepancy
        5. no material deterioration in the investment thesis
        6. position size within the investor's concentration limit
        7. a margin of safety under conservative (bear-case) assumptions

Below 60% without all seven, the stock reads "Strong buy zone — load the boat
not qualified", with the failing conditions named. A fall in price alone never
produces a buy signal: with Low confidence the zones are research levels only,
and with insufficient data no targets are shown at all.

The investor's personal return goal is not a discount rate and is not used here.
"""
from __future__ import annotations

DEFAULTS = {"pricey": 1.10, "fair_low": 0.90, "accumulate_low": 0.80, "strong_low": 0.70, "significant": 1.30}
LIMITS = (0.20, 1.60)
DEFAULT_POSITION_LIMIT = 15.0      # % of the portfolio, when the investor hasn't set one
FAMILY = {"model": "today", "history": "today", "peers": "today", "forward": "forward"}
CONFIDENCE_LABEL = {"high": "High", "medium": "Moderate", "low": "Low", "insufficient": "Insufficient data"}

ZONES = (
    ("significant", "Significantly overvalued", "Far above the estimated value. The price assumes a lot goes right; wait."),
    ("pricey", "Overvalued", "Above the estimated value. New money pays for growth that hasn't happened yet."),
    ("fair", "Fair value", "Around what the business is worth. Hold; new money earns roughly the business's own return."),
    ("accumulate", "Gradual accumulation", "A modest discount. Build slowly; leave room to add if it gets cheaper."),
    ("strong", "Strong buy", "A meaningful margin of safety — room to be wrong about the value and still do well."),
    ("load", "Aggressive accumulation", "A deep discount — the largest buys, and only with all seven qualifications below."),
)


def clean_settings(raw: dict | None) -> tuple[dict, list[str]]:
    """Customized boundaries, validated; anything invalid falls back with a note."""
    out, notes = dict(DEFAULTS), []
    for k, default in DEFAULTS.items():
        v = (raw or {}).get(k)
        if v is None or v == "":
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            notes.append(f"{k} isn't a number; using {default:.0%}.")
            continue
        if v > 3:                      # entered as a percent
            v /= 100
        if not LIMITS[0] <= v <= LIMITS[1]:
            notes.append(f"{k} must be between {LIMITS[0]:.0%} and {LIMITS[1]:.0%}; using {default:.0%}.")
            continue
        out[k] = round(v, 4)
    if not out["strong_low"] < out["accumulate_low"] < out["fair_low"] < 1.0 < out["pricey"] < out["significant"]:
        notes.append("Boundaries must run aggressive < strong < gradual < fair < 100% < overvalued < significant; using the defaults.")
        out = dict(DEFAULTS)
    return out, notes


def _money(v):
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "—"


def bands(fair: float, s: dict) -> list[dict]:
    """The six zones as price ranges, highest first."""
    cuts = {"significant": (fair * s["significant"], None), "pricey": (fair * s["pricey"], fair * s["significant"]),
            "fair": (fair * s["fair_low"], fair * s["pricey"]),
            "accumulate": (fair * s["accumulate_low"], fair * s["fair_low"]),
            "strong": (fair * s["strong_low"], fair * s["accumulate_low"]), "load": (None, fair * s["strong_low"])}
    pct = {"significant": f"above {s['significant']:.0%}", "pricey": f"{s['pricey']:.0%}–{s['significant']:.0%}",
           "fair": f"{s['fair_low']:.0%}–{s['pricey']:.0%}",
           "accumulate": f"{s['accumulate_low']:.0%}–{s['fair_low']:.0%}",
           "strong": f"{s['strong_low']:.0%}–{s['accumulate_low']:.0%}", "load": f"below {s['strong_low']:.0%}"}
    out = []
    for key, label, text in ZONES:
        lo, hi = cuts[key]
        rng = (f"Above {_money(lo)}" if hi is None else f"Under {_money(hi)}" if lo is None
               else f"{_money(lo)} – {_money(hi)}")
        out.append({"key": key, "label": label, "text": text, "lo": lo, "hi": hi, "range_fmt": rng,
                    "pct_of_fair": pct[key] + " of fair value"})
    return out


def zone_for(price: float, fair: float, s: dict) -> str:
    r = price / fair
    if r > s["significant"]:
        return "significant"
    if r > s["pricey"]:
        return "pricey"
    if r >= s["fair_low"]:
        return "fair"
    if r >= s["accumulate_low"]:
        return "accumulate"
    if r >= s["strong_low"]:
        return "strong"
    return "load"


LEGACY_KEY = {"aggressive": "load", "strong": "strong", "gradual": "accumulate", "fair": "fair",
              "over": "pricey", "significant": "significant"}
NEUTRAL_LABEL = {"aggressive": "30%+ below the estimate", "strong": "20–30% below", "gradual": "10–20% below",
                 "fair": "Near the estimate", "over": "10–30% above", "significant": "30%+ above"}


def _mos_text(lo, hi):
    def p(x):
        return f"{abs(x):.0%}"
    if lo is None:
        return f"{p(hi)}+ margin of safety"
    if hi is None:
        return f"{p(lo)}+ premium"
    if lo > 0 and hi > 0:
        return f"{p(hi)}–{p(lo)} margin of safety"
    if lo < 0 and hi < 0:
        return f"{p(lo)}–{p(hi)} premium"
    return f"within {p(hi)} below to {p(lo)} above"


def strategic(price, fair, z, research_only=False):
    """The six strategic zones as dollar ranges, with margin of safety, where
    today's price sits, and what each zone means. With Low confidence the zones
    keep their prices but lose their buy words and colours: research levels."""
    import intrinsic_value as iv
    rows = []
    for r in iv.zone_ranges(fair, z):
        lo, hi = r["from"], r["to"]
        rng = (f"Above {_money(lo)}" if hi is None else f"Under {_money(hi)}" if not lo else f"{_money(lo)} – {_money(hi)}")
        rows.append({"key": LEGACY_KEY[r["key"]], "zone": r["key"],
                     "label": NEUTRAL_LABEL[r["key"]] if research_only else r["label"],
                     "text": "Research level — valuation confidence is too low to call this a buy or a sell."
                     if research_only else r["text"],
                     "lo": lo or None, "hi": hi, "range_fmt": rng, "pct_of_fair": _mos_text(r["mos_from"], r["mos_to"]),
                     "current": False})
    for r in rows:
        r["current"] = (r["lo"] is None or price > r["lo"]) and (r["hi"] is None or price <= r["hi"])
    return rows


def _z6_pct(settings):
    import intrinsic_value as iv
    try:
        z = iv.zones((settings or {}).get("zones6"))
    except ValueError:
        z = iv.zones()
    return {k: round(v * 100, 2) for k, v in z.items()}


def position_text(price, fair):
    gap = price / fair - 1
    if abs(gap) < 0.005:
        return f"Today's price {_money(price)} is at the estimated value {_money(fair)}."
    return (f"Today's price {_money(price)} is {abs(gap):.0%} {'below' if gap < 0 else 'above'} "
            f"the estimated value of {_money(fair)}.")


def _check(key, label, ok, detail):
    return {"key": key, "label": label, "ok": ok, "detail": detail}


def qualifications(*, price, fair, bear, methods, confidence, mcff, data_issues, thesis, position, s) -> list[dict]:
    """The seven load-the-boat conditions, each pass / fail / unknown (None) with why."""
    out = []
    gates = (mcff or {}).get("gates") or {}
    passed = [g for g in ("moat", "ceo", "financials", "future") if (gates.get(g) or {}).get("passed") is True]
    failed = [g for g in ("moat", "ceo", "financials", "future") if (gates.get(g) or {}).get("passed") is False]
    if not gates:
        out.append(_check("mcff", "All four M.C.F.F. categories pass", None, "Not researched yet — score Moat, CEO and Future."))
    else:
        out.append(_check("mcff", "All four M.C.F.F. categories pass", len(passed) == 4 and not failed,
                          f"{len(passed)} of 4 pass" + (f"; fails {', '.join(g.upper() for g in failed)}" if failed else "")))
    level = (confidence or {}).get("level")
    out.append(_check("confidence", "Valuation confidence at least Moderate", level in ("high", "medium"),
                      CONFIDENCE_LABEL.get(level, "Unknown") + (f" — {confidence['reasons'][0]}" if (confidence or {}).get("reasons") else "")))
    deep = [m for m in methods or [] if m.get("usable") and (m.get("fair") or 0) > 0 and price <= m["fair"] * s["accumulate_low"]]
    fams = sorted({FAMILY.get(m["key"], m["key"]) for m in deep})
    out.append(_check("independent", "Two independent kinds of evidence show the discount", len(fams) >= 2,
                      (f"{len(deep)} method{'s' if len(deep) != 1 else ''} ({', '.join(m.get('label') or m['key'] for m in deep)}) "
                       f"put the price {1 - s['accumulate_low']:.0%}+ under value; {len(fams)} independent kind{'s' if len(fams) != 1 else ''}")
                      if deep else "No method puts the price 25%+ under its value"))
    issues = [i for i in data_issues or [] if i]
    out.append(_check("data", "No unresolved critical data discrepancy", not issues,
                      "; ".join(issues) if issues else "None found in the inputs checked"))
    t = (thesis or {}).get("status")
    out.append(_check("thesis", "No material deterioration in the thesis",
                      True if t == "ok" else False if t == "deteriorated" else None,
                      (thesis or {}).get("detail") or "Add thesis checks in M.C.F.F. so this can be verified."))
    w, limit = (position or {}).get("weight_pct"), (position or {}).get("limit_pct") or DEFAULT_POSITION_LIMIT
    if w is None:
        out.append(_check("position", "Position within your concentration limit", None,
                          "No portfolio weight available for this stock."))
    else:
        out.append(_check("position", "Position within your concentration limit", w < limit,
                          f"{w:.1f}% of the portfolio vs a {limit:g}% limit"))
    if isinstance(bear, (int, float)) and bear > 0:
        out.append(_check("bear", "Margin of safety under conservative assumptions", price <= bear,
                          f"Bear-case value {_money(bear)} vs price {_money(price)}"
                          + (f" — {1 - price / bear:.0%} under even the bear case" if price <= bear else " — above the bear case")))
    else:
        out.append(_check("bear", "Margin of safety under conservative assumptions", None, "No bear-case value available."))
    return out


def _inspect(title, formula, inputs, source="", limits=""):
    """What a tap on a number shows: formula, inputs, source, limitations."""
    return {"title": title, "formula": formula, "inputs": [i for i in inputs if i], "source": source, "limits": limits}


def scenarios(price, bear, fair, bull):
    out = []
    for key, label, v, what in (("bear", "Bear", bear, "slower growth, a lower multiple"),
                                ("base", "Base", fair, "the supported base case the zones use"),
                                ("bull", "Bull", bull, "strong execution, a higher multiple")):
        if isinstance(v, (int, float)) and v > 0:
            out.append({"key": key, "label": label, "value": v, "value_fmt": _money(v),
                        "move": v / price - 1, "move_fmt": f"{v / price - 1:+.0%}", "what": what})
    return out


def study(methods, fair_source, s):
    """Study mode: how each method arrives at its number for this company."""
    lines = [{"title": "Where the base-case fair value comes from",
              "text": f"The zones use {fair_source or 'the app’s value ladder'}. Each zone is a percentage of it: "
                      f"accumulate starts at {s['fair_low']:.0%}, the strong buy zone at {s['accumulate_low']:.0%}, "
                      f"load the boat under {s['strong_low']:.0%} — and only with all seven qualifications."}]
    names = {"model": "Cash-flow model", "history": "Its own history", "forward": "Forward earnings", "peers": "Peers"}
    teach = {"model": "Takes today's earnings (or cash flow) and applies a fair multiple for the growth the "
                      "company has shown — a quick earnings-power valuation, not a full DCF.",
             "history": "Asks what the stock usually trades at: its median P/E (or P/FCF) over the last years, "
                        "applied to today's earnings. Cheap or dear by its own standards, not by the business's worth.",
             "forward": "Uses analysts' consensus EPS two fiscal years out, a fair multiple for the growth they "
                        "expect, and brings it back a year at 10%. Depends on the estimates being right.",
             "peers": "Applies the median multiple of comparable companies, adjusted for growth differences. "
                      "Only as good as the peer group."}
    for m in methods or []:
        k = m.get("key")
        if k not in names:
            continue
        val = f" Here: {_money(m.get('fair'))}." if m.get("fair") else ""
        lines.append({"title": names[k] + ("" if m.get("usable") else " (shown, not counted)"),
                      "text": teach[k] + val + (f" {m['note']}" if m.get("note") else "")})
    lines.append({"title": "Why some methods count once",
                  "text": "The cash-flow model, its own history and peers all multiply today's earnings, so when "
                          "earnings are unusually low or high they move together. They count as one kind of "
                          "evidence; analysts' forward estimates are a second, independent kind."})
    return lines


def ladder(price, rows, scen):
    """Geometry for the price ladder bar: zone segments and markers, 0–100%."""
    pts = [price] + [r["lo"] for r in rows if r["lo"]] + [r["hi"] for r in rows if r["hi"]] + [x["value"] for x in scen]
    lo, hi = min(pts) * 0.9, max(pts) * 1.06
    span = hi - lo or 1.0
    pos = lambda v: round(max(0.0, min(100.0, (v - lo) / span * 100)), 2)
    segs = []
    for r in rows:
        a = pos(r["lo"]) if r["lo"] else 0.0
        b = pos(r["hi"]) if r["hi"] else 100.0
        segs.append({"key": r["key"], "left": a, "width": round(b - a, 2), "label": r["label"]})
    marks = [{"key": x["key"], "label": f"{x['label']} {x['value_fmt']}", "at": pos(x["value"])} for x in scen]
    marks.append({"key": "price", "label": f"Today {_money(price)}", "at": pos(price)})
    return {"segments": segs, "marks": sorted(marks, key=lambda m: m["at"]), "lo_fmt": _money(lo), "hi_fmt": _money(hi)}


def build(*, price, fair, fair_source="", bear=None, methods=None, confidence=None, mcff=None,
          data_issues=None, thesis=None, position=None, settings=None, bull=None, facts=None, intrinsic=False,
          scenario_base=None) -> dict:
    """Everything the Buy targets card shows. Never raises on missing inputs."""
    s, notes = (settings, []) if intrinsic else clean_settings(settings)
    conf = dict(confidence or {})
    level = conf.get("level") or "insufficient"
    if not isinstance(fair, (int, float)) or fair <= 0 or not isinstance(price, (int, float)) or price <= 0:
        level = "insufficient"
    if level not in CONFIDENCE_LABEL:
        level = "insufficient"
    if level == "insufficient":
        missing = [r for r in conf.get("reasons") or []] or ["no supported base-case fair value"]
        return {"available": False, "status": "Insufficient data", "tone": "none",
                "confidence": {"level": "insufficient", "label": CONFIDENCE_LABEL["insufficient"], "reasons": missing},
                "text": "No buy targets: " + "; ".join(missing) + ".", "settings": s, "notes": notes,
                "zones6": _z6_pct(settings) if intrinsic else None, "zones_withheld": bool(intrinsic)}
    zone = zone_for(price, fair, s)
    rows = bands(fair, s)
    if intrinsic:
        import intrinsic_value as iv
        z6 = iv.zones((settings or {}).get("zones6"))
        rows = strategic(price, fair, z6)
        zone = next(r["key"] for r in rows if r["current"])
    for r in rows:
        r["current"] = r["key"] == zone
    checks = qualifications(price=price, fair=fair, bear=bear, methods=methods, confidence=conf, mcff=mcff,
                            data_issues=data_issues, thesis=thesis, position=position, s=s)
    withheld_comparison = intrinsic and level == "low"
    if withheld_comparison:
        for check in checks:
            if check["key"] in ("independent", "bear"):
                check.update(ok=None, detail="Price comparison withheld because valuation confidence is Low.")
    met = sum(1 for c in checks if c["ok"] is True)
    qualified = met == len(checks)
    research_only = level == "low"
    label = dict((k, lbl) for k, lbl, _ in ZONES)[zone]
    if research_only:
        status, tone = "Watchlist — confidence too low for an entry signal", "wait"
        text = (f"The price sits in the {label.lower()} band, but valuation confidence is Low, so these levels "
                "are for research only. " + ("; ".join(conf.get("reasons") or [])[:400]))
    elif zone == "load" and qualified:
        status, tone, text = "Load the boat — all seven qualifications pass", "load", (
            "Deep discount to a well-supported fair value, a qualified business, and every safeguard passes.")
    elif zone == "load":
        status, tone = "Strong buy zone — load the boat not qualified", "strong"
        fails = [c["label"] for c in checks if c["ok"] is not True]
        text = f"Over {1 - s['strong_low']:.0%} under fair value, but {len(fails)} of 7 conditions don't pass yet: " + "; ".join(fails) + "."
    elif zone in ("strong", "accumulate"):
        gate_ok = next(c for c in checks if c["key"] == "mcff")["ok"] is True
        status, tone = (label if gate_ok else f"{label} — research the business first"), ("strong" if zone == "strong" else "accum")
        text = (("A research entry for a qualified business. " if gate_ok else
                 "The price is in range, but the M.C.F.F. gates haven't all passed — a low price isn't a reason on its own. ")
                + f"Margin of safety {1 - price / fair:.0%} to the base-case fair value.")
    else:
        status, tone = label, ("fair" if zone == "fair" else "pricey")
        nxt = fair * s["fair_low"]
        text = f"First research entry under {_money(nxt)} ({nxt / price - 1:+.0%} from here)."
    if intrinsic and (not all(c["ok"] is True for c in checks if c["key"] in ("mcff", "confidence", "data"))
                      or any(c["ok"] is False for c in checks if c["key"] in ("thesis", "position"))):
        research_only = True
        status, tone = "Research only", "wait"
        text = "An entry requires reliable valuation data and all four M.C.F.F. gates."
    if intrinsic:
        label = next(r["label"] for r in rows if r["key"] == zone)
    if intrinsic and research_only:
        status, tone = "Research only · entry withheld", "wait"
        why = []
        if level == "low":
            why.append("valuation confidence is Low: " + "; ".join((conf.get("reasons") or [])[:3]))
        why += [c["label"] + " — " + c["detail"] for c in checks
                if c["key"] in ("mcff", "data", "thesis", "position") and c["ok"] is not True]
        text = ("Accumulation zones are withheld because " + "; ".join(why[:4]) + "." if why else
                "Entry requires reliable financial inputs, a current quote and all four M.C.F.F. gates.")
    f = facts or {}
    # Bear/base/bull are one model's cases; when the headline value combines
    # several methods, the scenario row keeps that model's own base case.
    scen = scenarios(price, bear, scenario_base or fair, bull)
    if withheld_comparison:
        for scenario in scen:
            scenario.update(move=None, move_fmt=None)
    entry = fair * s["fair_low"]
    gates = (mcff or {}).get("gates") or {}
    mcff_pass = sum(1 for g in ("moat", "ceo", "financials", "future") if (gates.get(g) or {}).get("passed") is True)
    inspect = {
        "price": _inspect("Price", "Latest quote", [f"{_money(price)}"], f.get("price_source") or "Live quote",
                          "Delayed or after-hours quotes can differ from the last trade."),
        "fair": _inspect("Base-case research estimate" if research_only else "Base-case fair value", fair_source or "Value ladder base",
                         [f"{_money(fair)}"] + [f"{m.get('label')}: {_money(m.get('fair'))}" + ("" if m.get("usable") else " (not counted)")
                                                for m in methods or []],
                         f.get("source") or "", "An estimate from a model, not a price the stock must reach."),
        "mos": _inspect("Margin of safety", "1 − price ÷ fair value",
                        [f"price {_money(price)}", f"fair value {_money(fair)}", f"= {1 - price / fair:.1%}"], "",
                        "Negative means the price is above the estimated value."),
        "entry": _inspect("Recommended research entry", f"fair value × {s['fair_low']:.0%} (top of Accumulate)",
                          [f"{_money(fair)} × {s['fair_low']:.0%} = {_money(entry)}"], "Your zone settings",
                          "A research level, not a buy signal on its own — the business must qualify too."),
    }
    for x in scen:
        inspect[x["key"]] = _inspect(f"{x['label']} case", ("Discounted scenario cash flows" if intrinsic else x["what"]), [x["value_fmt"], f"{x['move_fmt']} from {_money(price)}" if x["move_fmt"] else None],
                                     fair_source or "", "Scenario values depend on the growth and multiple assumed.")
    z6_out = _z6_pct(settings) if intrinsic else None
    return {"available": True, "price": price, "price_fmt": _money(price), "fair": fair, "fair_fmt": _money(fair),
            "position_text": position_text(price, fair), "zones6": z6_out,
            "zones_withheld": bool(intrinsic and level == "low"),
            "scenarios": scen, "entry": entry, "entry_fmt": _money(entry), "entry_move_fmt": f"{entry / price - 1:+.0%}",
            "mcff_pass": mcff_pass, "mcff_known": any((gates.get(g) or {}).get("passed") is not None for g in ("moat", "ceo", "financials", "future")), "facts": f, "inspect": inspect,
            "ladder": ladder(price, rows, scen), "study": study(methods, fair_source, s),
            "fair_source": fair_source, "bear": bear, "bear_fmt": _money(bear),
            "zone": zone, "zone_label": label, "rows": rows, "status": status, "tone": tone, "text": text,
            "research_only": research_only, "actionable": intrinsic and not research_only,
            "entry_target": entry if intrinsic and not research_only else None, "intrinsic": intrinsic,
            "margin_of_safety": None if withheld_comparison else 1 - price / fair,
            "mos_fmt": None if withheld_comparison else f"{1 - price / fair:+.0%}".replace("+", ""),
            "upside_fmt": None if withheld_comparison else f"{fair / price - 1:+.0%}",
            "confidence": {"level": level, "label": CONFIDENCE_LABEL[level], "reasons": conf.get("reasons") or []},
            "checks": checks, "met": met, "qualified": qualified and zone == "load" and not research_only,
            "settings": s, "notes": notes}
