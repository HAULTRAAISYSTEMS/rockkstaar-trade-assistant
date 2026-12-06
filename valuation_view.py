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
BADGE = {"Deeply undervalued": "load", "Undervalued": "accumulate", "Fairly valued": "fair",
         "Overvalued": "pricey", "Significantly overvalued": "pricey"}
ZONE_LABEL = {"load": "Load the boat", "accumulate": "Accumulate", "fair": "Fair value", "pricey": "Pricey"}
ENGINE_CLASS = {"deep": "Deeply undervalued", "attractive": "Undervalued", "fair": "Fairly valued",
                "expensive": "Overvalued", "extreme": "Significantly overvalued"}


def _range_top(ranges, label):
    return next((r.get("to") for r in ranges or [] if r.get("label") == label), None)


def from_intrinsic(t: str, m: dict) -> dict | None:
    if not m or not m.get("class"):
        return None
    ranges = m.get("ranges") or []
    return {"ticker": t, "class": m["class"], "badge": BADGE.get(m["class"]), "value": m.get("value"),
            "price": m.get("price"), "margin_of_safety": m.get("margin_of_safety"),
            "accum_top": _range_top(ranges, "Accumulation zone"), "load_top": _range_top(ranges, "Strong accumulation zone"),
            "as_of": m.get("as_of"), "price_as_of": m.get("price_as_of"), "source": SOURCE_INTRINSIC}


def from_engine(t: str, zone: dict | None) -> dict | None:
    cur = (zone or {}).get("current") or {}
    cls = ENGINE_CLASS.get(cur.get("zone"))
    if not cls:
        return None
    fair, price = cur.get("fair"), cur.get("price")
    return {"ticker": t, "class": cls, "badge": BADGE.get(cls), "value": fair, "price": price,
            "margin_of_safety": (1 - price / fair) if fair and price else None,
            "accum_top": None, "load_top": None, "as_of": cur.get("date"), "price_as_of": cur.get("date"),
            "source": SOURCE_ENGINE}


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
              "price": a.get("price") if a.get("price") is not None else z.get("price"),
              "zone_label": f"{a['class']} ({a['source']})", "source": a["source"],
              "accum_top": a.get("accum_top") or z.get("accum_top"),
              "load_top": a.get("load_top") or z.get("load_top")})
    if (previous or {}).get("zone") != a["badge"]:
        z["signal"] = None
    return z
