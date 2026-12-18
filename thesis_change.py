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
    if v0 is None or v1 is None or v0 <= 0 or v1 <= 0:
        return {"kind": "unknown", "label": "No comparison yet",
                "summary": "Two comparable saved valuations are needed to say what changed.",
                "reasons": [], "gate_moves": []}
    import intrinsic_research as ir
    if (before.get("version") != after.get("version") or before.get("method") != after.get("method")
            or ir.split_since_filing((before.get("inputs") or {}).get("shares"),
                                     (after.get("inputs") or {}).get("shares")) != 1):
        return {"kind": "incomparable", "label": "Different valuation basis",
                "summary": "The model, method or share basis changed. A direct comparison could misstate the change in the business.",
                "reasons": [], "gate_moves": [], "fundamental": "unknown", "value_change": None}
    p0 = _num(price_before if price_before is not None else (before or {}).get("price"))
    p1 = _num(price_after if price_after is not None else (after or {}).get("price"))
    dv = v1 / v0 - 1
    dp = p1 / p0 - 1 if p0 and p1 else None
    disc0 = p0 / v0 if p0 else None
    disc1 = p1 / v1 if p1 else None
    cheaper = disc0 is not None and disc1 is not None and disc1 <= disc0 * (1 - MATERIAL)
    pricier = disc0 is not None and disc1 is not None and disc1 >= disc0 * (1 + MATERIAL)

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

    same_period = bool(before.get("period_end") and before.get("period_end") == after.get("period_end"))
    reasons = [f"Primary model (base) ${v0:,.2f} → ${v1:,.2f} ({_pct(dv)})."]
    old_overview = _num((before.get("overview") or {}).get("value"))
    new_overview = _num((after.get("overview") or {}).get("value"))
    if old_overview and new_overview:
        reasons.append(f"Saved Overview ${old_overview:,.2f} → ${new_overview:,.2f} "
                       f"({_pct(new_overview / old_overview - 1)}).")
    if dp is not None:
        reasons.append(f"Price ${p0:,.2f} → ${p1:,.2f} ({_pct(dp)}).")
    else:
        reasons.append("The earlier price was not saved, so the price move cannot be compared.")
    if input_fx is not None and assump_fx is not None:
        source = "Revised inputs for the same period" if same_period else "Updated financial inputs"
        reasons.append(f"{source} account for ${input_fx:+,.2f} per share and changed assumptions for ${assump_fx:+,.2f}.")
    elif bridge:
        reasons.append("The value change cannot be split because the model version changed.")
    moved = [c["field"].replace("_", " ") for c in (bridge.get("inputs_changed") or [])]
    if moved:
        reasons.append("Changed inputs · " + ", ".join(moved) + ".")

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
    if not gate_fell and abs(v1 - v0) >= .005:
        if not bridge or input_fx is None:
            kind, label, fundamental = "unknown", "Estimate changed", "unknown"
            summary = "The saved evidence is insufficient to isolate the cause."
        elif assumptions_drive or (assump_fx is not None and abs(assump_fx) > abs(input_fx)):
            kind, label, fundamental = "assumptions", "Assumptions changed", "unknown"
            summary = "The estimate moved mainly because of changed assumptions. Check growth, margins and discount rates."
        elif same_period:
            kind, label, fundamental = "revision", "Same period revised", "unknown"
            summary = "The estimates cover the same financial period. Check the revised inputs before drawing conclusions about business performance."
    if (old_overview and new_overview and abs(new_overview - old_overview) >= .005
            and abs(v1 - v0) < .005 and not gate_fell):
        kind, label, fundamental = "blend", "Overview estimate revised", "unknown"
        summary = "The primary estimate held steady. Compare the secondary method and its weight below."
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
        overview = p.get("overview") or {}
        inputs = p.get("inputs") or {}
        out.append({"period_end": p.get("period_end"), "saved_at": p.get("created_at"),
                    "overview": overview.get("value"), "components": overview.get("components") or [],
                    "bridge_investments": inputs.get("bridge_investments"), "shares": inputs.get("shares"),
                    "beta": inputs.get("beta"), "risk_free": (inputs.get("risk_free") or {}).get("rate"),
                    "bear": v.get("bear"), "base": v.get("base"), "bull": v.get("bull"),
                    "price": p.get("price"), "method": p.get("method"), "version": p.get("version"),
                    "assumptions": {k: a.get(k) for k in ("growth", "margin", "discount", "terminal", "terminal_multiple")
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
            "price": line("price"), "low": lo, "high": hi,
            "first": str(rows[0].get("saved_at") or rows[0].get("period_end"))[:10],
            "last": str(rows[-1].get("saved_at") or rows[-1].get("period_end"))[:10]}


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
    prev = pts[-2] if len(pts) > 1 else None
    change = classify(prev, cur, price_before=(prev or {}).get("price"),
                      price_after=price if price else cur.get("price")) if prev else None
    rows = series(pts)
    # Do not connect per-share points across a possible split or a model migration.
    start = 0
    for i, (a, b) in enumerate(zip(rows, rows[1:]), 1):
        if (a["method"] != b["method"] or a["version"] != b["version"]
                or ir.split_since_filing(a["shares"], b["shares"]) != 1):
            start = i
    return {"available": True, "series": rows, "chart": chart(rows[start:]), "count": len(pts), "change": change,
            "previous": series([prev])[0] if prev else None, "current": series([cur])[0]}
