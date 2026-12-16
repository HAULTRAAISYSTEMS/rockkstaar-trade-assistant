"""Assembles the Thesis & Valuation extras from the saved model, price history and filings.

Pure functions: the routes fetch, this module computes. Every number traces to
future_projection, reachability, reverse_valuation or historical_multiples.
"""
from __future__ import annotations

import logging

import future_projection as fp
import buy_decision as bd
import valuation_blend as blend
import intrinsic_value as iv
import reachability
import reverse_valuation

logger = logging.getLogger(__name__)

LIMITS = {"required_return": (0.05, 0.40), "margin_of_safety": (0.0, 0.60), "terminal_multiple": (3.0, 60.0),
          "dilution": (-0.05, 0.10), "cash_yield": (0.0, 0.10)}
SCENARIOS = ("bear", "base", "bull")


def targets(d):
    """The user's buy targets from one decision, labelled."""
    h = d.get("hurdle")
    rows = (("discounted", "Discounted buy price", d.get("discounted_buy")),
            ("hurdle", f"{h:.0%} return price" if h else "Hurdle price", d.get("buy_below")),
            ("t20", "20% return entry price", d.get("entry_20")),
            ("load", "Load the boat price", d.get("load_boat_price")))
    return {k: {"label": label, "price": p} for k, label, p in rows}


def multiples(data, bars, price):
    """Compact valuation history: today against the company's own range, for the multiples that apply."""
    try:
        import historical_multiples as hm
        built = hm.build(data or {}, bars, price)
    except Exception as exc:
        logger.debug("multiples: %s", exc)
        return None
    if not built.get("available"):
        return {"available": False, "reason": built.get("reason") or "Not enough history."}
    rows = []
    for r in built["rows"]:
        if r["key"] not in ("pe", "pfcf", "ev_ebit", "ev_sales"):
            continue
        win = next((w for w in r["windows"] if w["years"] == 5 and w.get("available")),
                   next((w for w in r["windows"] if w.get("available")), None))
        if r["today"] is None or not win:
            continue
        rows.append({"label": r["label"], "today": r["today_fmt"], "years": win["years"], "median": win["median_fmt"],
                     "low": win["low_fmt"], "high": win["high_fmt"], "word": win["word"]})
    return {"available": bool(rows), "rows": rows, "basis": built.get("basis"), "label": built.get("label")}


def extras(d, *, full, bars, data, price):
    """Reachability, reverse valuation and valuation history for one decision. Never raises."""
    out = {"reach": None, "reverse": None, "multiples": None}
    try:
        out["reach"] = reachability.analyse(bars, price, targets(d))
    except Exception as exc:
        logger.debug("reach: %s", exc)
    try:
        inputs = (full or {}).get("inputs") or {}
        base = (((full or {}).get("assumptions") or {}).get("base"))
        if inputs and base:
            analyst = (data or {}).get("eps_forward_basis")
            out["reverse"] = reverse_valuation.analyse(inputs, base, price, analyst=analyst)
    except Exception as exc:
        logger.debug("reverse: %s", exc)
    out["multiples"] = multiples(data, bars, price)
    return out


def _bounded(name, raw):
    v = iv.number(raw)
    if v is None:
        raise ValueError(f"{name.replace('_', ' ').capitalize()} must be a number.")
    if name in ("required_return", "margin_of_safety", "dilution", "cash_yield") and abs(v) > 1:
        v /= 100
    lo, hi = LIMITS[name]
    if not lo <= v <= hi:
        raise ValueError(f"{name.replace('_', ' ').capitalize()} must be between {lo:g} and {hi:g}.")
    return v


def projection_payload(full, price, request=None, *, hurdle=0.10):
    """The adjustable 10-year projection. ``request`` may override growth, margin, discount, terminal
    multiple, required return, margin of safety, dilution and retained-cash yield; each is validated."""
    request = dict(request or {})
    inputs = (full or {}).get("inputs") or {}
    baseline = (full or {}).get("assumptions")
    if inputs.get("filed_basis") and inputs.get("currency") != "USD":
        return {"available": False, "reason": "A verified USD share basis is needed first."}
    if not inputs or not baseline or inputs.get("missing") or inputs.get("method") not in ("fcff", "residual_income", "ddm"):
        return {"available": False, "reason": "A verified valuation model is needed first."}
    scenario = request.pop("scenario", "base")
    if scenario not in SCENARIOS:
        raise ValueError("Choose bear, base or bull.")
    model_fields = {k: request.pop(k) for k in ("growth", "margin", "discount", "terminal") if request.get(k) not in (None, "")}
    chosen = iv.parameters({scenario: {k: _pct(k, v) for k, v in model_fields.items()}}, baseline)[scenario] \
        if model_fields else dict(baseline[scenario])
    opts = {"margin_of_safety": 0.20, "required_return": 0.20}
    for k in ("required_return", "margin_of_safety", "terminal_multiple", "dilution", "cash_yield"):
        if request.get(k) not in (None, ""):
            opts[k] = _bounded(k, request[k])
    proj = fp.build(inputs, chosen, price=price, margin_of_safety=opts["margin_of_safety"], target=opts["required_return"],
                    terminal_multiple=opts.get("terminal_multiple"), cash_yield=opts.get("cash_yield", 0.0),
                    dilution=opts.get("dilution"))
    if not proj.get("available"):
        return {"available": False, "reason": proj.get("reason")}
    owner = bd.owner_earnings_value(inputs, chosen["discount"], chosen["growth"]) if inputs["method"] == "fcff" else {}
    proj = blend.combine(proj, inputs, owner)
    out = {"available": True, "scenario": scenario, "components": proj.get("components"), "price": price, "rows": proj["rows"], "method": proj["method"],
           "assumptions": proj["assumptions"], "discount": proj["discount"], "terminal": proj["terminal"],
           "terminal_multiple": proj["terminal_multiple"], "dilution": proj["dilution"], "cash_yield": proj["cash_yield"],
           "margin_of_safety": opts["margin_of_safety"], "required_return": opts["required_return"],
           "defaults": {s: {k: baseline[s].get(k) for k in ("growth", "margin", "discount", "terminal")} for s in SCENARIOS},
           "limits": LIMITS}
    if iv.positive(price):
        er = fp.expected_returns(proj, price)
        out["returns"] = {str(n): er[n] for n in (5, 10)}
        out["entry"] = {"hurdle": blend.strict_entry(proj, hurdle, owner),
                        "required": blend.strict_entry(proj, opts["required_return"], owner)}
        if owner.get("owner_per_share") and er[5]["expected"] is not None:
            out["returns"]["5"]["expected"] = min(er[5]["expected"], owner["owner_per_share"] / price + owner["growth_1_5"])
        out["rows"][0]["entry_target"] = out["entry"]["required"]
    saved_base = baseline[scenario]
    saved = fp.build(inputs, saved_base) if model_fields or opts.get("terminal_multiple") else None
    if saved is None:
        saved = proj["fair"][0]
    elif saved.get("available"):
        saved_owner = bd.owner_earnings_value(inputs, saved_base["discount"], saved_base["growth"]) if inputs["method"] == "fcff" else {}
        saved = blend.combine(saved, inputs, saved_owner)["fair"][0]
    else:
        saved = None
    out["saved_value"] = saved                       # the saved model, before any of your changes
    out["adjusted"] = bool(model_fields) or opts.get("terminal_multiple") is not None or "dilution" in opts
    out["fair_value"] = proj["fair"][0]
    out["discounted_buy"] = proj["fair"][0] * (1 - opts["margin_of_safety"])
    out["notes"] = [
        "Fair value uses the same eligible methods as the decision card. Changing the discount to value or return goal does not change fair value.",
        "The current entry uses all available return checks. Future entry examples assume the price reaches modeled value five years later.",
        "Expected return counts projected payouts, retained cash and the terminal value. Retained cash earns "
        f"{proj['cash_yield']:.0%} and shortfalls are funded at the discount rate.",
    ]
    return out


def _pct(key, value):
    v = iv.number(value)
    if v is None:
        raise ValueError(f"{key.capitalize()} must be a number.")
    return v / 100 if abs(v) > 1 else v
