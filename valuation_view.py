"""One valuation answer per company, everywhere it is shown.

The app grew three valuation systems: the intrinsic-value (DCF) model with
its filed-cash-flow inputs, the Valuation Intelligence engine (fair value
bands), and the older value zones (P/E bands behind the Load / Accum / Fair /
Pricey badges). Each page picked one, so a stock could read "Undervalued" in
M.C.F.F., "Pricey" on the watchlist and "Fair value" on Holdings at once.

``resolve`` picks one, in this order, and says which it used:

1. the intrinsic-value model, when it is current (fresh filing, fresh price);
2. the Valuation Intelligence zone saved for this investor;
3. nothing (the caller may still fall back to the old value zone, labelled).

Reads saved results only: no filing downloads, no model runs.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

SOURCE_INTRINSIC = "Intrinsic value model"
SOURCE_ENGINE = "Valuation Intelligence"
SOURCE_ZONE = "App value zone"

# Intrinsic classes onto the badge vocabulary every list already uses.
BADGE = {"Aggressive accumulation": "load", "Strong buy": "accumulate", "Gradual accumulation": "accumulate",
         "Fair value": "fair", "Overvalued": "pricey", "Significantly overvalued": "pricey",
         "Deeply undervalued": "load", "Undervalued": "accumulate", "Fairly valued": "fair"}
ZONE_LABEL = {"load": "Load the boat", "accumulate": "Accumulate", "fair": "Fair value", "pricey": "Pricey"}
ENGINE_CLASS = {"deep": "Deeply undervalued", "attractive": "Undervalued", "fair": "Fairly valued",
                "expensive": "Overvalued", "extreme": "Significantly overvalued"}


def _range_top(ranges, label):
    return next((r.get("to") for r in ranges or [] if r.get("label") == label), None)


def from_intrinsic(t: str, m: dict) -> dict | None:
    if not m:
        return None
    classification = m.get("class")
    if classification:
        import intrinsic_value as _iv
        classification = _iv.zone_class(classification)
    research_only = (m.get("confidence") or {}).get("level") in ("low", "insufficient")
    if research_only:
        classification = "Valuation research only"
    if not classification:
        return None
    ranges = m.get("ranges") or []
    return {"ticker": t, "class": classification, "badge": "research" if research_only else BADGE.get(classification),
            "value": m.get("value"),
            "price": m.get("price"), "margin_of_safety": m.get("margin_of_safety"),
            "accum_top": _range_top(ranges, "Gradual accumulation") or _range_top(ranges, "Accumulation zone"),
            "load_top": _range_top(ranges, "Aggressive accumulation") or _range_top(ranges, "Strong accumulation zone"),
            "as_of": m.get("as_of"), "price_as_of": m.get("price_as_of"), "source": SOURCE_INTRINSIC,
            "actionable": m.get("actionable") is True, "confidence": m.get("confidence"),
            "model_version": m.get("model_version"), "model_id": m.get("model_id")}


def from_engine(t: str, zone: dict | None) -> dict | None:
    cur = (zone or {}).get("current") or {}
    cls = ENGINE_CLASS.get(cur.get("zone"))
    if not cls:
        return None
    fair, price = cur.get("fair"), cur.get("price")
    if cur.get("zone") in ("deep", "attractive"):
        cls, badge = "Relative valuation research", "research"
    else:
        badge = BADGE.get(cls)
    return {"ticker": t, "class": cls, "badge": badge, "value": fair, "price": price,
            "margin_of_safety": (1 - price / fair) if fair and price else None,
            "accum_top": None, "load_top": None, "as_of": cur.get("date"), "price_as_of": cur.get("date"),
            "source": SOURCE_ENGINE, "actionable": False}


def resolve(user_id: int | None, tickers: list[str], quotes: dict | None = None) -> dict:
    """{ticker: answer} for the tickers that have one; see module docstring."""
    out = {}
    if not tickers:
        return out
    try:
        import intrinsic_research
        modeled = intrinsic_research.portfolio_view(list(tickers), user_id, quotes=quotes) if user_id else {}
    except Exception as exc:
        logger.debug("valuation_view intrinsic: %s", exc)
        modeled = {}
    for t in tickers:
        a = from_intrinsic(t, modeled.get(t))
        if a is None and user_id:
            try:
                import wealth_store
                a = from_engine(t, wealth_store.valuation_zone(user_id, t))
            except Exception as exc:
                logger.debug("valuation_view engine %s: %s", t, exc)
        if a:
            out[t] = a
    return out


def as_badge_zone(a: dict, previous: dict | None = None) -> dict:
    """Shape an answer like the value-zone payload the badges already paint.
    Keeps the old zone's signal (anchor) only when it agrees."""
    z = dict(previous or {})
    z.update({"ticker": a["ticker"], "available": True, "zone": a["badge"],
              "price": a.get("price"), "value": a.get("value"),
              "zone_label": f"{a['class']} ({a['source']})", "source": a["source"],
              "accum_top": a.get("accum_top"), "load_top": a.get("load_top"),
              "actionable": a.get("actionable") is True, "confidence": a.get("confidence"),
              "model_version": a.get("model_version"), "as_of": a.get("price_as_of"),
              "signal": None})
    return z


def research_zone(zone):
    """Present legacy calculations as comparisons without emitting buy signals."""
    if zone.get("zone") in ("load", "accumulate"):
        zone = {**zone, "zone": "research", "zone_label": "Relative valuation research",
                "accum_top": None, "load_top": None}
    return {**zone, "source": SOURCE_ZONE, "actionable": False, "signal": None}


def decision_zone(point, evaluation):
    """Intersect the investor's limits with a current, qualifying model."""
    from datetime import datetime, timezone
    import intrinsic_research as research
    import intrinsic_value as iv
    from mcff_policy import fetched_day, number

    qual = research.qualification({k: v.get("passed") for k, v in (evaluation.get("gates") or {}).items()})
    decision = dict(evaluation.get("valuation") or {})
    high = number(decision.get("investor_high", decision.get("buy_high")))
    low = number(decision.get("buy_low"))
    blocked = evaluation["status"] in ("DO NOT BUY", "INSUFFICIENT EVIDENCE")
    today = datetime.now(timezone.utc).date()
    ready = (not blocked and research.entry_ready(point, quality=qual)
             and point.get("decision_current") is True and (number(point.get("value")) or 0) > 0
             and iv.recent(fetched_day(point.get("price_as_of")), today, research.ACTION_QUOTE_MAX_AGE)
             and iv.recent(fetched_day(point.get("as_of")), today, research.ACTION_FILING_MAX_AGE))
    zone = from_intrinsic("", point) if ready else None
    model = number((zone or {}).get("accum_top"))
    price = number((zone or {}).get("price"))
    ceiling = None
    inside = None
    text = "Research only · verified intrinsic entry unavailable"
    if zone and price and price > 0 and model and model > 0:
        text = "Intrinsic value model: " + zone["class"]
        if not high or high <= 0 or (decision.get("buy_low") is not None and
                                     (low is None or not 0 < low <= high)):
            text += ". Set a valid personal buy zone before adding."
        else:
            ceiling = min(high, model)
            inside = zone["badge"] in ("load", "accumulate") and price <= ceiling
            if low and price < low:
                inside = False
                text += f". Below your ${low:,.2f} floor. Review the thesis before buying."
            elif low and low > ceiling:
                inside = False
                text += ". Your zone and the model do not overlap."
            else:
                text += f". Your maximum ${high:,.2f} · model maximum ${model:,.2f}."
                if price > ceiling:
                    text += f" Above ${ceiling:,.2f}. Hold and do not chase."
    decision.update(in_zone=inside, zone_text=text, investor_high=high, model_high=model, buy_high=ceiling,
                    zone_source="intrinsic" if zone else None, value_zone=zone["badge"] if zone else None)
    if zone:
        decision["price"] = price
    if blocked:
        return {**evaluation, "valuation": decision}
    return {**evaluation, "status": "BUY ZONE" if inside else "HOLD", "valuation": decision, "reasons": [text]}
