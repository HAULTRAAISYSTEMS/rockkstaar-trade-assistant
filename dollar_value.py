"""What $1 buys: cents of value, earnings and cash for each dollar you pay.

Two ways to read a price, both in cents per dollar:

  • Price per $1 of fair value — price ÷ the app's fair value. 75¢ means a
    25% discount (the margin of safety); $1.12 means a 12% premium. The
    headline uses the ladder's fair value (the same number the zones, badges
    and alerts use), and each valuation method is shown on its own.
  • Yield per $1 paid — earnings ÷ price (P/E flipped) and free cash flow ÷
    price, next to the 10-year Treasury yield: what a safe dollar earns.

"Cheap" only matters for a business worth owning, so the scanner and the
alerts look at quality (report card grade A or B) together with the discount.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, localcontext

from intrinsic_value import number, positive

GAUGE_LO, GAUGE_HI = 50.0, 150.0          # cents shown on the gauge
ALERT_CHOICES = ("off", "90", "80", "75", "70")
ALERT_DEFAULT = "80"
GOOD_GRADES = ("A", "B")


def band(cents: float) -> dict:
    if cents <= 75:
        return {"key": "deep", "label": "Deep discount", "tone": "load"}
    if cents <= 90:
        return {"key": "discount", "label": "Discount", "tone": "accum"}
    if cents <= 110:
        return {"key": "near", "label": "Near fair value", "tone": "fair"}
    return {"key": "premium", "label": "Premium", "tone": "pricey"}


def per_dollar(price: float | None, fair: float | None) -> dict | None:
    """Cents paid for each $1 of fair value."""
    result = measures(price, fair)
    if not result:
        return None
    fair = positive(fair)
    cents = result["cents_paid"]
    b = band(cents)
    off = result["margin_of_safety"]
    return {"cents": cents, "cents_fmt": _cents(cents), "fair": fair, "fair_fmt": f"${fair:,.2f}",
            "discount": off, "discount_fmt": (f"{off * 100:.0f}% discount" if off > 0.005 else
                                              f"{-off * 100:.0f}% premium" if off < -0.005 else "at fair value"),
            "gauge": max(0.0, min(100.0, (cents - GAUGE_LO) / (GAUGE_HI - GAUGE_LO) * 100)),
            **{f"band_{k}": v for k, v in b.items()}}


def _cents(c: float) -> str:
    return f"{c:.0f}¢" if c < 99.5 else f"${c / 100:.2f}"


def yields(valuation: dict | None, treasury_pct: float | None = None) -> dict:
    """Cents of yearly earnings and free cash flow per $1 paid."""
    v = valuation or {}
    out = {}
    for key, mult, label in (("earnings", v.get("pe"), "earnings"), ("fcf", v.get("pfcf"), "free cash flow")):
        if isinstance(mult, (int, float)) and mult > 0:
            c = 100.0 / mult
            out[key] = {"cents": c, "fmt": f"{c:.1f}¢" if c < 10 else f"{c:.0f}¢", "label": label, "multiple": mult}
        else:
            out[key] = {"cents": None, "fmt": "—", "label": label,
                        "why": "losing money" if isinstance(mult, (int, float)) and mult <= 0 else "n/a"}
    t = treasury_pct if isinstance(treasury_pct, (int, float)) and 0 < treasury_pct < 25 else None
    out["treasury"] = {"cents": t, "fmt": f"{t:.1f}¢" if t is not None else "—"}
    best = max([x["cents"] for x in (out["earnings"], out["fcf"]) if x["cents"] is not None], default=None)
    if t is None or best is None:
        out["vs_treasury"] = None
    elif best >= t:
        out["vs_treasury"] = f"Each $1 earns more than a 10-year Treasury pays ({best:.1f}¢ vs {t:.1f}¢) — before any growth."
    else:
        out["vs_treasury"] = (f"Each $1 earns less than a 10-year Treasury pays ({best:.1f}¢ vs {t:.1f}¢). "
                              f"Growth has to make up the gap.")
    return out


def card(price: float | None, ladder_fair: float | None, methods: list[dict] | None = None,
         valuation: dict | None = None, treasury_pct: float | None = None) -> dict:
    """The 'What $1 buys' block for a stock page."""
    head = per_dollar(price, ladder_fair)
    rows = []
    for m in methods or []:
        pd = per_dollar(price, m.get("fair")) if m.get("fair") else None
        rows.append({"label": m.get("label"), "counted": bool(m.get("usable")), "pending": bool(m.get("pending")),
                     "cents_fmt": pd["cents_fmt"] if pd else "—", "tone": pd["band_tone"] if pd else None,
                     "fair_fmt": pd["fair_fmt"] if pd else "—"})
    return {"available": bool(head), "head": head, "methods": rows, "yields": yields(valuation, treasury_pct)}


def from_zone(zone: dict | None) -> dict | None:
    """Cents per $1 from a cached value-zone summary (fair = the ladder's
    accumulate top, i.e. its base / usual value)."""
    z = zone or {}
    if not z.get("available"):
        return None
    return per_dollar(z.get("price"), z.get("value") if "value" in z else z.get("accum_top"))


def scan_rows(tickers, zone_for, fund_for, grade_for) -> list[dict]:
    """One row per ticker for the discount scanner, cheapest first.
    zone_for / fund_for read caches only; a ticker not built yet says so."""
    rows = []
    for t in tickers:
        z = zone_for(t)
        pd = from_zone(z)
        data = fund_for(t) or {}
        g = grade_for(t, data) if data else None
        y = yields(data.get("valuation"))
        rows.append({"ticker": t, "name": data.get("company_name") or "", "ready": pd is not None,
                     "cents": pd["cents"] if pd else None, "cents_fmt": pd["cents_fmt"] if pd else "—",
                     "discount_fmt": pd["discount_fmt"] if pd else "", "tone": pd["band_tone"] if pd else None,
                     "band": pd["band_label"] if pd else ("Building…" if z is None else "No fair value"),
                     "price_fmt": f"${z['price']:,.2f}" if pd else "—", "fair_fmt": pd["fair_fmt"] if pd else "—",
                     "zone_label": (z or {}).get("zone_label") or "", "basis": (z or {}).get("basis") or "",
                     "grade": g, "quality": bool(g in GOOD_GRADES),
                     "earn_fmt": y["earnings"]["fmt"], "fcf_fmt": y["fcf"]["fmt"]})
    rows.sort(key=lambda r: (r["cents"] is None, r["cents"] if r["cents"] is not None else 0))
    return rows


def alert_hits(user_threshold: str | None, zones: dict, grades: dict, last: dict) -> tuple[list[str], dict]:
    """Quality names that just crossed under the user's cents-per-dollar line.

    Returns (lines, new_state). State per ticker is 'in' or 'out' so a name
    alerts once when it crosses, not every day it stays cheap.
    """
    thr = (user_threshold or ALERT_DEFAULT).strip()
    state = {}
    if thr == "off" or thr not in ALERT_CHOICES:
        return [], state
    limit = float(thr)
    lines = []
    for t, z in sorted(zones.items()):
        pd = from_zone(z)
        if not pd:
            continue
        inside = pd["cents"] <= limit and grades.get(t) in GOOD_GRADES
        state[t] = "in" if inside else "out"
        if inside and last.get(t) != "in":
            lines.append(f"💲 {t} at {pd['cents_fmt']} per $1 of fair value — grade {grades[t]} "
                         f"(${z['price']:,.2f} vs fair {pd['fair_fmt']})")
    return lines, state


LEVELS = (0, 1000, 2000, 2500, 3000, 4000, 5000, 6000)


def target(value, discount_bps):
    """The highest cent price that still meets the requested discount."""
    if type(discount_bps) is not int or not 0 <= discount_bps < 10000:
        return None
    value = positive(value)
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        amount = (Decimal(str(value)) * (10000 - discount_bps) / 10000).quantize(
            Decimal(".01"), rounding=ROUND_DOWN)
    return float(amount) if amount >= Decimal(".01") else None


def measures(price, value):
    price, value = positive(price), positive(value)
    if price is None or value is None:
        return {}
    cost = number(price / value)
    received = number(value / price)
    if cost is None or received is None:
        return {}
    return {"cents_paid": cost * 100, "value_received": received,
            "margin_of_safety": 1 - cost, "upside": received - 1}


def describe(point, *, hypothetical=False):
    point = point or {}
    base = positive(point.get("value"))
    price = positive(point.get("price"))
    assessment = point.get("confidence") or {}
    confidence = assessment.get("level", "insufficient")
    has_confidence = confidence in ("medium", "high")
    quote_current = bool(point.get("quote_current", point.get("current")))
    supported = bool(base and price and quote_current and has_confidence and point.get("decision_current")
                     and point.get("comparison_ready", True) and not point.get("estimate_source"))
    comparison = measures(price, base) if supported else {}
    quality = point.get("quality")
    from valuation_policy import alert_target
    policy = point.get("entry_policy") or {}
    matching = (policy.get("price") == price and policy.get("price_as_of") == point.get("price_as_of")
                and policy.get("model_id") == point.get("model_id"))
    actionable = (supported and matching and bool(comparison) and policy.get("buy_allowed") is True
                  and point.get("actionable") is True and quality == "Qualifies" and not hypothetical)
    can_alert = bool(supported and matching and quality == "Qualifies" and not hypothetical and alert_target(policy))
    ladder = []
    for bps in LEVELS:
        raw_target = target(base, bps)
        actual = alert_target(policy, raw_target) if can_alert and raw_target else raw_target if hypothetical and supported else None
        if actual:
            ladder.append({"discount_bps": bps, "price": actual, "capped": actual != raw_target})
    if base is None:
        unavailable = "A positive per-share valuation is unavailable."
    elif price is None:
        unavailable = "A market quote is unavailable."
    elif not quote_current:
        unavailable = "A current timestamped quote is required."
    elif not has_confidence:
        unavailable = "Valuation confidence is too low for a headline comparison."
    elif point.get("financial_current") is False:
        unavailable = "The financial snapshot needs to be refreshed or verified."
    elif point.get("financial_current") is True and not point.get("decision_current"):
        unavailable = "The quote is too old for an entry comparison."
    else:
        unavailable = "The quote or financial inputs need verification."

    reasons = []
    if not comparison:
        reasons.append(unavailable)
    if not has_confidence:
        if base:
            reasons.append("The scenario values are research estimates.")
        reasons.extend(assessment.get("reasons") or ())
    elif quote_current and not point.get("decision_current"):
        reasons.append("The model or quote needs a refresh before an entry price is set.")
    if point.get("estimate_source"):
        reasons.append("Estimated from " + point["estimate_source"] + " until the cash-flow model can run.")
    if hypothetical:
        reasons.append("Edited assumptions apply to this scenario only.")
    elif quality != "Qualifies":
        reasons.append("All four M.C.F.F. gates must pass." if quality == "Does not qualify" else
                       "A completed M.C.F.F. review is required.")
    elif comparison and not actionable:
        reasons.append("The saved valuation is awaiting entry verification.")
    return {
        "price": price, "value": base, "confidence": confidence,
        "quote_as_of": point.get("price_as_of"), "financials_as_of": point.get("as_of"),
        "quote_current": quote_current, "quality": quality,
        "research_only": not supported or hypothetical, "hypothetical": hypothetical,
        "estimate_source": point.get("estimate_source"),
        "measures": comparison, "comparison_reason": None if comparison else unavailable,
        "entry_reasons": reasons,
        "scenarios": [
            {"name": name, "value": value, **measures(price if supported else None, value)}
            for name, value in (("Bear", positive(point.get("bear"))),
                                ("Base", base), ("Bull", positive(point.get("bull"))))
        ],
        "can_alert": can_alert,
        "buy_allowed": actionable,
        "entry_policy": policy,
        "ladder": ladder,
    }


def rank(points, weights, limit=None):
    """Business quality leads the sort. Discount and room matter within a quality score."""
    rows = []
    for ticker, point in points.items():
        view = point.get("dollar_value") or describe(point)
        score = number(point.get("quality_score"))
        weight = number(weights.get(ticker))
        margin = view["measures"].get("margin_of_safety")
        if (not view.get("buy_allowed") or score is None or weight is None or margin is None
                or margin <= 0 or (limit and weight >= limit)):
            continue
        rows.append({"ticker": ticker, "score": score, "weight": weight,
                     **view["measures"], "confidence": view["confidence"], "value": view["value"], "price": view["price"]})
    return sorted(rows, key=lambda row: (-row["score"], row["confidence"] != "high",
                                        -(row["margin_of_safety"] * (1 - min(row["weight"], 100) / 100)),
                                        row["ticker"]))


def watch(points):
    """Every ticker with a value and a current quote, cheapest per dollar first.
    Research estimates are marked; only qualified rows can carry alerts."""
    rows = []
    for ticker, point in points.items():
        view = point.get("dollar_value") or describe(point)
        m = view["measures"]
        if m.get("cents_paid") is None:
            continue
        rows.append({"ticker": ticker, **m, "value": view["value"], "price": view["price"],
                     "confidence": view["confidence"], "research_only": view["research_only"],
                     "qualified": view["can_alert"], "estimate_source": view.get("estimate_source"),
                     "score": number(point.get("quality_score"))})
    return sorted(rows, key=lambda r: (r["cents_paid"], r["ticker"]))


def target_revision(point):
    evidence, financials = point.get("evidence"), point.get("financial_revision")
    return f"{evidence}:{financials}" if evidence and financials else None
