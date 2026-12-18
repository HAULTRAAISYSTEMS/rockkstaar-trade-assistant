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
    research_only = (m.get("comparison_ready") is False or
                     (m.get("confidence") or {}).get("level") in ("low", "insufficient"))
    if research_only:
        classification = "Valuation research only"
    if not classification:
        return None
    from valuation_policy import verified_entry
    contract = dict(m.get("entry_policy") or {})
    contract["buy_allowed"] = verified_entry(contract, m.get("price"))
    # Attractive price class is descriptive, not permission to add.
    if BADGE.get(classification) in ("load", "accumulate") and contract.get("buy_allowed") is not True:
        classification, research_only = "Valuation research only", True
    ranges = m.get("ranges") or []
    return {"ticker": t, "class": classification, "badge": "research" if research_only else BADGE.get(classification),
            "value": m.get("value"),
            "price": m.get("price"), "margin_of_safety": m.get("margin_of_safety"),
            "accum_top": contract.get("entry_ceiling") if contract.get("buy_allowed") else None,
            "load_top": min(contract["entry_ceiling"], (_range_top(ranges, "Aggressive accumulation") or _range_top(ranges, "Strong accumulation zone") or contract["entry_ceiling"]))
                        if contract.get("buy_allowed") and contract.get("entry_ceiling") else None,
            "as_of": m.get("as_of"), "price_as_of": m.get("price_as_of"), "source": SOURCE_INTRINSIC,
            "actionable": contract.get("buy_allowed") is True, "confidence": m.get("confidence"),
            "entry_policy": contract,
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
              "entry_policy": a.get("entry_policy"),
              "model_version": a.get("model_version"), "as_of": a.get("price_as_of"),
              "signal": None})
    return z


def research_zone(zone):
    """Present legacy calculations as comparisons without emitting buy signals."""
    if zone.get("zone") in ("load", "accumulate"):
        zone = {**zone, "zone": "research", "zone_label": "Relative valuation research",
                "accum_top": None, "load_top": None}
    return {**zone, "source": SOURCE_ZONE, "actionable": False, "signal": None}


def decision_zone(point, evaluation, *, today=None):
    """Apply the authoritative modeled ceiling to the just-reviewed M.C.F.F. gates."""
    from datetime import datetime, timezone
    import intrinsic_research as research
    import intrinsic_value as iv
    import valuation_policy as vp
    from mcff_policy import fetched_day

    p = point or {}
    qual = research.qualification({k: v.get("passed") for k, v in (evaluation.get("gates") or {}).items()})
    decision = dict(evaluation.get("valuation") or {})
    raw_high = decision.get("investor_high", decision.get("buy_high"))
    raw_low = decision.get("buy_low")
    blocked = evaluation["status"] in ("DO NOT BUY", "INSUFFICIENT EVIDENCE")
    contract = dict(p.get("entry_policy") or {})
    today = today or datetime.now(timezone.utc).date()
    # Never accept a cached/altered contract with a different price or stale dates.
    if (contract.get("price") != vp.positive(p.get("price")) or not vp.positive(p.get("value"))
            or not p.get("class")
            or contract.get("model_id") != p.get("model_id")
            or contract.get("model_version") != p.get("model_version")
            or contract.get("price_as_of") != p.get("price_as_of")
            or contract.get("financial_as_of") != p.get("as_of")
            or contract.get("financial_revision") != p.get("financial_revision")
            or
            p.get("decision_current") is not True or
            not iv.recent(fetched_day(p.get("price_as_of")), today, research.ACTION_QUOTE_MAX_AGE) or
            not iv.recent(fetched_day(p.get("as_of")), today, research.ACTION_FILING_MAX_AGE) or
            (p.get("confidence") or {}).get("level") not in ("medium", "high")):
        contract.update(quote_ready=False, price_eligible=False)
        contract["model_reason_codes"] = [*(contract.get("model_reason_codes") or []), "CURRENT_VALUATION_UNVERIFIED"]
    auth = vp.authorize(contract, qual, low=raw_low, high=raw_high, today=today)
    model, ceiling, price = auth.get("model_ceiling"), auth.get("entry_ceiling"), auth.get("price")
    ready = auth.get("model_ready") is True and auth.get("quote_ready") is True
    label = iv.zone_class(p.get("class"))
    inside = auth["buy_allowed"] and not blocked and label in iv.ACCUMULATION_CLASSES
    text = "Research only · verified intrinsic entry unavailable"
    if ready and model:
        text = "Intrinsic value model: " + (label or "Verified projection")
        if ceiling:
            text += f". Your maximum ${auth['investor_high']:,.2f} · model maximum ${model:,.2f}."
            if price and price > ceiling:
                text += f" Above ${ceiling:,.2f}. Hold and do not chase."
        if auth["reason_codes"]:
            text += " Review: " + ", ".join(code.replace("_", " ").lower() for code in auth["reason_codes"]) + "."
    decision.update(in_zone=inside if ready else None, zone_text=text, investor_high=vp.positive(raw_high),
                    model_high=model if ready else None, buy_high=ceiling if ready else None,
                    zone_source="intrinsic" if ready else None, value_zone=BADGE.get(label) if ready else None,
                    entry_policy={**auth,"buy_allowed":inside})
    if price and ready:
        decision["price"] = price
    if blocked:
        return {**evaluation, "valuation": decision}
    return {**evaluation, "status": "BUY ZONE" if inside else "HOLD", "valuation": decision, "reasons": [text]}
