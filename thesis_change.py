"""What changed between two saved valuations, and why. Deterministic: no model, no opinion.

It separates three questions the page must never blur:
  • Did the business get worth more or less? (intrinsic value, split into new filed
    results vs changed assumptions, using the saved bridge from intrinsic_research.change)
  • Did the price move? (the market's number, not the company's)
  • Is the stock cheaper because the price fell, or better because the value rose?

Every sentence is built from the numbers passed in. Missing numbers are named, never filled.
"""
from __future__ import annotations

MATERIAL = 0.03        # a value or price move smaller than this is noise
FEAR_DROP = 0.10       # a price fall this size with no matching fall in filed results
GATES = ("moat", "ceo", "financials", "future")


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _pct(v):
    return "—" if v is None else f"{v * 100:+.1f}%"


def _gate_moves(before, after):
    """Gates that flipped between two saved M.C.F.F. readings."""
    b = {g.get("key"): g for g in before or []}
    out = []
    for g in after or []:
        old = b.get(g.get("key"))
        if old is not None and bool(old.get("passed")) != bool(g.get("passed")):
            out.append({"key": g.get("key"), "name": g.get("name") or g.get("key"),
                        "was": bool(old.get("passed")), "now": bool(g.get("passed"))})
    return out


def classify(before, after, *, price_before=None, price_after=None, gates_before=None, gates_after=None):
    """Compare two saved valuation points (base case). Returns a plain dict; never raises."""
    try:
        v0 = _num(((before or {}).get("values") or {}).get("base"))
        v1 = _num(((after or {}).get("values") or {}).get("base"))
    except AttributeError:
        v0 = v1 = None
    if v0 is None or v1 is None or v0 <= 0:
        return {"kind": "unknown", "label": "No comparison yet",
                "summary": "Two comparable saved valuations are needed to say what changed.",
                "reasons": [], "gate_moves": []}
    p0 = _num(price_before if price_before is not None else (before or {}).get("price"))
    p1 = _num(price_after if price_after is not None else (after or {}).get("price"))
    dv = v1 / v0 - 1
    dp = p1 / p0 - 1 if p0 and p1 else None
    disc0 = p0 / v0 if p0 else None
    disc1 = p1 / v1 if p1 else None
    cheaper = disc0 is not None and disc1 is not None and disc1 <= disc0 * (1 - MATERIAL)
    pricier = disc0 is not None and disc1 is not None and disc1 >= disc0 * (1 + MATERIAL)

    import intrinsic_research as ir
    try:
        bridge = ir.change(before, after) or {}
    except Exception:
        bridge = {}
    input_fx = _num(bridge.get("input_effect"))
    assump_fx = _num(bridge.get("assumption_effect"))
    inputs_rel = input_fx / v0 if input_fx is not None else None
    filed_worse = inputs_rel is not None and inputs_rel <= -MATERIAL
    filed_better = inputs_rel is not None and inputs_rel >= MATERIAL
    assumptions_drive = (input_fx is not None and assump_fx is not None
                         and abs(assump_fx) > abs(input_fx) and abs(assump_fx) / v0 >= MATERIAL)

    reasons = [f"Intrinsic value (base) {v0:,.2f} → {v1:,.2f} ({_pct(dv)})."]
    if dp is not None:
        reasons.append(f"Price {p0:,.2f} → {p1:,.2f} ({_pct(dp)}). Price paid per $1 of value "
                       f"{disc0:.2f} → {disc1:.2f}.")
    else:
        reasons.append("The earlier price was not saved, so the price move cannot be compared.")
    if input_fx is not None and assump_fx is not None:
        reasons.append(f"Of the value change, new filed results account for {input_fx:+,.2f} and changed "
                       f"assumptions for {assump_fx:+,.2f}.")
    elif bridge:
        reasons.append("The value change cannot be split because the model version changed.")
    moved = [c["field"] for c in (bridge.get("inputs_changed") or [])
             if c["field"] in ("revenue", "fcf", "initial_margin", "earnings")]
    if moved:
        reasons.append("Filed figures that changed: " + ", ".join(moved) + ".")

    gate_moves = _gate_moves(gates_before, gates_after)
    for g in gate_moves:
        reasons.append(f"M.C.F.F. {g['name']} {'passed' if g['now'] else 'failed'} "
                       f"(was {'pass' if g['was'] else 'fail'}).")
    gate_fell = any(g["was"] and not g["now"] for g in gate_moves)

    if dv <= -MATERIAL or filed_worse or gate_fell:
        if cheaper or (dp is not None and dp < 0):
            kind, label = "cheaper_but_worse", "Cheaper, but the business got worse"
            summary = ("The price fell, but the value fell too" if dv <= -MATERIAL else
                       "The price fell and the thesis weakened") + ". A lower price here is not a bargain: it may be a value trap."
        else:
            kind, label = "worse", "The business is worth less"
            summary = "Intrinsic value or the quality gates deteriorated."
        fundamental = "deterioration"
    elif dv >= MATERIAL or filed_better:
        if cheaper:
            kind, label = "better_and_cheaper", "Better and cheaper"
            summary = "Value rose and the price per $1 of value fell: both help."
        else:
            kind, label = "better", "The business is worth more"
            summary = "Intrinsic value rose; the price did not get cheaper relative to it." if pricier or dp is not None else "Intrinsic value rose."
        fundamental = "improvement"
    elif cheaper:
        fear = dp is not None and dp <= -FEAR_DROP
        kind, label = "cheaper_not_better", ("Cheaper on fear, not on fundamentals" if fear else "Cheaper, not better")
        summary = ("The price fell while filed results and value held steady. That is the market changing its mind, "
                   "not the business improving, so the cheaper price is not by itself a reason to buy more.")
        fundamental = "none"
        reasons.append("Whether the fear is temporary or justified cannot be known from numbers alone: "
                       "check the next filing against what the market is worried about.")
    elif pricier:
        kind, label = "pricier_not_worse", "More expensive, not worse"
        summary = "The price rose against an unchanged value, so the margin of safety shrank."
        fundamental = "none"
    else:
        kind, label = "unchanged", "No material change"
        summary = "Value and price moved less than 3%."
        fundamental = "none"
    if assumptions_drive and kind in ("better", "better_and_cheaper"):
        summary += " Most of the rise comes from changed assumptions, not new results, so treat it with care."
    return {"kind": kind, "label": label, "summary": summary, "reasons": reasons,
            "fundamental": fundamental, "value_change": dv, "price_change": dp,
            "discount_before": disc0, "discount_after": disc1, "gate_moves": gate_moves,
            "assumptions_drive": assumptions_drive}


def series(points, limit=24):
    """Saved valuation history for the chart and the audit table: values, price, period, what moved."""
    out = []
    for p in (points or [])[-limit:]:
        v = p.get("values") or {}
        a = (p.get("assumptions") or {}).get("base") or {}
        out.append({"period_end": p.get("period_end"), "saved_at": p.get("created_at"),
                    "bear": v.get("bear"), "base": v.get("base"), "bull": v.get("bull"),
                    "price": p.get("price"), "method": p.get("method"), "version": p.get("version"),
                    "assumptions": {k: a.get(k) for k in ("growth", "margin", "discount", "terminal_growth", "terminal_multiple")
                                    if a.get(k) is not None}})
    return out


def chart(rows, width=640, height=170, pad=8):
    """Polyline points for bear/base/bull value and recorded price. Needs two or more saved valuations."""
    rows = [r for r in rows or [] if r.get("base") is not None]
    if len(rows) < 2:
        return None
    vals = [v for r in rows for v in (r.get("bear"), r.get("base"), r.get("bull"), r.get("price")) if v is not None]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    x = lambda i: pad + (width - 2 * pad) * i / (len(rows) - 1)
    y = lambda v: pad + (height - 2 * pad) * (1 - (v - lo) / span)
    def line(key):
        pts = [f"{x(i):.1f},{y(r[key]):.1f}" for i, r in enumerate(rows) if r.get(key) is not None]
        return " ".join(pts) if len(pts) > 1 else ""
    return {"width": width, "height": height, "base": line("base"), "bear": line("bear"), "bull": line("bull"),
            "price": line("price"), "low": lo, "high": hi, "first": rows[0].get("period_end"), "last": rows[-1].get("period_end")}


def view(conn, ticker, price=None, gates=None):
    """History, previous-vs-current comparison and its classification. Never raises."""
    try:
        import intrinsic_research as ir
        pts = ir.history(conn, ticker)
    except Exception:
        return {"available": False, "reason": "Saved valuation history could not be read."}
    pts = [p for p in pts if (p.get("values") or {}).get("base") is not None]
    if not pts:
        return {"available": False, "reason": "No valuation has been saved for this company yet."}
    cur = pts[-1]
    prev = next((p for p in reversed(pts[:-1]) if p.get("period_end") != cur.get("period_end")), None) \
        or (pts[-2] if len(pts) > 1 else None)
    change = classify(prev, cur, price_before=(prev or {}).get("price"),
                      price_after=price if price else cur.get("price")) if prev else None
    rows = series(pts)
    return {"available": True, "series": rows, "chart": chart(rows), "count": len(pts), "change": change,
            "previous": series([prev])[0] if prev else None, "current": series([cur])[0]}
