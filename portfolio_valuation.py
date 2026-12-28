"""Your holdings against their valuations: read-only, never an order.

For each position: shares, average cost, cost adjusted for dividends received,
today's price, the fair value range (bear / base / bull), margin of safety,
the next research entry, its weight against your position limit, M.C.F.F. and
thesis status, and what the valuation says to do with *new* money.

Rules the action follows, in order:
  1. a broken thesis means review, never add;
  2. at or over the position limit means no adds, whatever the price;
  3. low or insufficient valuation confidence means research, not buy;
  4. adding is only suggested inside the accumulate / strong-buy / qualified
     load-the-boat zones, and only when the M.C.F.F. gates pass;
  5. trading below your own cost is stated as a fact and is never a reason:
     your average cost says nothing about what the business is worth.
"""
from __future__ import annotations


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _money(v):
    return "—" if v is None else f"${v:,.2f}"


ADD_ZONES = {"accumulate", "strong", "load"}


def action(*, zone, confidence, thesis_status, weight, limit, mcff_ok, qualified) -> tuple[str, str, str]:
    """(key, headline, reason) for new money into this holding."""
    if thesis_status == "deteriorated":
        return "review", "Review the thesis — no adds", "A thesis check is failing."
    if weight is not None and limit and weight >= limit:
        return "limit", "At your position limit — no adds", f"{weight:.1f}% of the portfolio vs your {limit:g}% limit."
    if confidence in ("low", "insufficient", None):
        return "research", "Research before adding", "Valuation confidence is too low for an entry signal."
    if zone == "load" and not qualified:
        zone = "strong"
    if zone in ADD_ZONES and mcff_ok:
        return "add", "Eligible for new money", "In a buy zone with the M.C.F.F. gates passing — compare it in Next Dollar."
    if zone in ADD_ZONES:
        return "research", "Price is in range — business not qualified", "Not every M.C.F.F. gate passes."
    if zone == "fair":
        return "hold", "Hold — fairly valued", "No margin of safety for new money."
    if zone == "pricey":
        return "hold", "Hold — above fair value", "New money would pay more than the estimated value."
    return "research", "No valuation yet", "No base-case fair value for this stock."


def _gain(price, avg):
    """Gain against cost; one decimal under 1% so a small move never reads as +0% or -0%."""
    if not price or not avg:
        return "—"
    g = price / avg - 1
    return f"{g:+.1%}" if abs(g) < 0.01 else f"{g:+.0%}"


def row(h: dict, bt: dict | None, limit: float | None) -> dict:
    bt = bt or {}
    shares = _num(h.get("shares")) or 0.0
    cost = _num(h.get("cost_basis"))
    divs = _num(h.get("dividends")) or 0.0
    # The valuation's own quote wins so margin of safety uses one price. When it has none (thin data),
    # show the price implied by the broker position (market value / shares) instead of a blank.
    price = (_num(bt.get("price")) or _num(h.get("price"))) if bt.get("intrinsic") else (_num(h.get("price")) or _num(bt.get("price")))
    avg = cost / shares if cost is not None and shares else None
    adj = (cost - divs) / shares if cost is not None and shares else None
    fair = _num(bt.get("fair")) if bt.get("available") else None
    conf = (bt.get("confidence") or {}).get("level") if bt else None
    checks = {c["key"]: c for c in bt.get("checks") or []}
    thesis_ok = (checks.get("thesis") or {}).get("ok")
    thesis_status = "deteriorated" if thesis_ok is False else ("ok" if thesis_ok else "unknown")
    mcff_ok = (checks.get("mcff") or {}).get("ok") is True
    weight = _num(h.get("weight_pct"))
    key, head, why = action(zone=bt.get("zone") if fair else None, confidence=("low" if bt.get("intrinsic") and not bt.get("actionable") else conf), thesis_status=thesis_status,
                            weight=weight, limit=limit, mcff_ok=mcff_ok, qualified=bool(bt.get("qualified")))
    if key == "research" and fair and bt.get("zone") in ADD_ZONES and not bt.get("mcff_known"):
        why = "No M.C.F.F. research on file yet — run it before adding."
    below_cost = price is not None and avg is not None and price < avg
    note = ""
    if below_cost:
        note = (f"Below your average cost ({_money(avg)}). That is not a reason to buy: "
                "your cost says nothing about what the business is worth.")
        if key == "add":
            note = (f"Below your average cost ({_money(avg)}), but it's eligible because of its valuation, "
                    "not to lower your average.")
    scen = {s["key"]: s for s in bt.get("scenarios") or []}
    return {"ticker": h.get("ticker"), "shares": shares, "shares_fmt": f"{shares:,.4g}",
            "avg_cost": avg, "avg_cost_fmt": _money(avg),
            "adj_cost": adj, "adj_cost_fmt": _money(adj) if divs else "—", "dividends_fmt": _money(divs) if divs else "",
            "price": price, "price_fmt": _money(price),
            "gain_fmt": _gain(price, avg),
            "fair": fair, "fair_fmt": _money(fair),
            "bear_fmt": (scen.get("bear") or {}).get("value_fmt", "—"), "bull_fmt": (scen.get("bull") or {}).get("value_fmt", "—"),
            "mos": (1 - price / fair) if price and fair else None,
            "mos_fmt": ((f"{1 - price / fair:.0%}" if price <= fair else f"{price / fair - 1:.0%} premium")
                        if price and fair else "—"),
            "entry_fmt": bt.get("entry_fmt") if not bt.get("intrinsic") or bt.get("actionable") else "—",
            "zone_label": bt.get("zone_label") or "—", "zone": bt.get("zone") if fair else None,
            "confidence": conf or "insufficient", "dollar_value": bt.get("dollar_value") or {},
            "confidence_label": ((bt.get("confidence") or {}).get("label") or "Insufficient") if bt else "Insufficient",
            "weight": weight, "weight_fmt": f"{weight:.1f}%" if weight is not None else "—",
            "limit_fmt": f"{limit:g}%" if limit else "none set",
            "over_limit": bool(weight is not None and limit and weight >= limit),
            "thesis": thesis_status, "mcff": f"{bt.get('mcff_pass', 0)} of 4" if bt.get("mcff_known") else "not researched",
            "action": key, "action_text": head, "action_why": why, "cost_note": note}


def build(summary: dict, targets: dict, limit: float | None) -> dict:
    """`summary`: wealth_service.summarize output; `targets`: {ticker: buy_targets.build output}."""
    rows = [row(h, targets.get(h.get("ticker")), limit) for h in (summary or {}).get("holdings") or []
            if (h.get("shares") or 0) > 0]
    priced = [r for r in rows if r["mos"] is not None and r["weight"]]
    wmos = (sum(r["mos"] * r["weight"] for r in priced) / sum(r["weight"] for r in priced)) if priced else None
    return {"available": bool(rows), "rows": rows,
            "weighted_mos": wmos, "weighted_mos_fmt": (f"{wmos:.0%}" if abs(wmos) >= 0.005 else "0%") if wmos is not None else "—",
            "valued": sum(1 for r in rows if r["fair"]), "count": len(rows),
            "eligible": [r["ticker"] for r in rows if r["action"] == "add"],
            "over_limit": [r["ticker"] for r in rows if r["over_limit"]],
            "note": "Read-only. The app never places orders; buy and sell decisions stay with you."}
