"""Phase 4: transparent balanced allocation scoring and risk controls.

No trade execution, no ledger writes. Unknown evidence never becomes zero.
"""
from __future__ import annotations

from valuation_policy import VERSION as ENTRY_POLICY_VERSION
import math

WEIGHTS = {"quality": 20, "valuation": 20, "financials": 15, "growth": 10, "confidence": 10,
           "return": 10, "diversification": 15}
DEFAULT_RETURN_OBJECTIVE = 0.20
CONVERGENCE_YEARS = 10
# Share of the room left in a position that each zone justifies deploying.
ZONE_DEPLOY = {"Aggressive accumulation": 1.0, "Strong buy": 2 / 3, "Gradual accumulation": 1 / 3}
CONFIDENCE_SCORE = {"high": 100, "medium": 70, "low": 0, "insufficient": 0}


def expected_return(intrinsic, years=CONVERGENCE_YEARS):
    """Expected annualized total return if price converges to intrinsic value
    over `years` and the business then earns the model's own discount rate:
        (1 + r) × (value / price) ^ (1 / years) − 1
    r is the model's cost of capital; the investor's return goal is never used here."""
    i = intrinsic or {}
    policy = i.get("entry_policy") or {}
    if policy.get("version"):
        annual = number(policy.get("expected_return"))
        if policy.get("model_ready") and policy.get("quote_ready") and annual is not None:
            return {"annual": annual, "years": 5, "discount": None, "basis": "verified projection"}
        return None
    value, price = number(i.get("value")), number(i.get("price"))
    r = number(((i.get("assumptions") or {}).get("base") or {}).get("discount"))
    if not value or not price or value <= 0 or price <= 0 or r is None:
        return None
    return {"annual": (1 + r) * (value / price) ** (1 / years) - 1, "discount": r, "years": years}


def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def portfolio_state(ledger_summary, broker_positions, *, broker_cash=None):
    """Broker positions supersede matching ledger tickers; no duplicate exposure."""
    positions = {}
    for h in ledger_summary.get("holdings") or []:
        v = number(h.get("market_value"))
        if v is not None and v >= 0:
            positions[h["ticker"]] = v
    unknown = []
    for h in broker_positions:
        v = number(h.get("market_value"))
        if v is None or v < 0:
            unknown.append(h["ticker"])
            positions.pop(h["ticker"], None)
        else:
            positions[h["ticker"]] = v
    cash = number(broker_cash)
    if cash is None:
        cash = number(ledger_summary.get("cash"))
    if cash is None or cash < 0:
        cash = 0.0
    total = sum(positions.values()) + cash
    return {"holdings": positions, "cash": cash, "total_value": total,
            "unknown_market_values": sorted(set(unknown)), "source": "broker snapshots + nonoverlapping ledger"}


def balanced_rank(amount, candidates, state, *, position_limit=25, sector_limit=40,
                  cash_is_existing=False, cash_reserve=0, return_objective=DEFAULT_RETURN_OBJECTIVE):
    amount = number(amount)
    if amount is None or amount <= 0:
        raise ValueError("Investment amount must be positive")
    total = number(state.get("total_value")) or 0
    holdings = state.get("holdings") or {}
    cash = number(state.get("cash")) or 0
    denom = total if cash_is_existing else total + amount
    reserve = max(number(cash_reserve) or 0, 0)
    rows = []
    for c in candidates:
        ev = c.get("evaluation") or {}
        gates = ev.get("gates") or {}
        valuation = ev.get("valuation") or {}
        sec = c.get("sector") or "Unclassified"
        current = number(holdings.get(c["ticker"])) or 0
        pos_after = 100 * (current + amount) / denom if denom else None
        # The caller supplies a complete sector-value mapping where possible.
        sector_value = number((state.get("sectors") or {}).get(sec))
        if sector_value is None and state.get("sectors") is not None and c.get("sector_verified") and not state.get("unknown_sectors"):
            sector_value = 0.0
        sector_after = 100 * (sector_value + amount) / denom if sector_value is not None and denom else None
        components = {}
        for label, gate in (("quality", "moat"), ("financials", "financials"), ("growth", "future")):
            score = number((gates.get(gate) or {}).get("score"))
            components[label] = min(100, max(0, score * 10)) if score is not None else None
        intrinsic = c.get("intrinsic") or {}
        level = (intrinsic.get("confidence") or {}).get("level")
        policy = valuation.get("entry_policy") or intrinsic.get("entry_policy") or {}
        trusted = intrinsic.get("current") and level in ("medium", "high")
        mos = number(intrinsic.get("margin_of_safety")) if trusted else None
        # Valuation: margin of safety against a trusted intrinsic value (30%+ = full
        # marks); without one it stays the M.C.F.F. zone gate. Never a made-up value.
        if mos is not None:
            components["valuation"] = round(min(100, max(0, mos / 0.30 * 100)), 1)
        else:
            components["valuation"] = (100 if valuation.get("in_zone") is True
                                        else 0 if valuation.get("in_zone") is False else None)
        components["confidence"] = CONFIDENCE_SCORE.get(level) if intrinsic else None
        er = expected_return({**intrinsic, "entry_policy": policy}) if trusted else None
        hurdle = number(return_objective) or DEFAULT_RETURN_OBJECTIVE
        components["return"] = (round(min(100, max(0, er["annual"] / hurdle * 100)), 1) if er else None)
        components["diversification"] = (max(0, 100 - max(0, pos_after - 10) * 4)
                                          if pos_after is not None else None)
        available = sum(WEIGHTS[k] for k, v in components.items() if v is not None)
        score = (round(sum(WEIGHTS[k] * v for k, v in components.items() if v is not None) / available, 1)
                 if available else None)
        blocks = []
        if ev.get("status") != "BUY ZONE" or policy.get("buy_allowed") is not True or policy.get("version") != ENTRY_POLICY_VERSION or policy.get("price") != number(c.get("price")):
            blocks.append("M.C.F.F. gates or canonical valuation do not qualify: " + str(ev.get("status") or "unverified"))
        if policy.get("version") and (er is None or er["annual"] < hurdle):
            blocks.append("Verified projected return is below the portfolio return objective or unavailable")
        if pos_after is None:
            blocks.append("Portfolio total is unknown")
        elif pos_after > position_limit:
            blocks.append("Position would exceed the " + str(position_limit) + "% limit")
        if sector_after is None:
            blocks.append("Sector concentration cannot be verified")
        if sector_after is not None and sector_after > sector_limit:
            blocks.append("Sector would exceed the " + str(sector_limit) + "% limit")
        if cash_is_existing and amount > cash - reserve:
            blocks.append("Insufficient available cash after reserve")
        if state.get("unknown_market_values"):
            blocks.append("Missing broker market values: concentration cannot be verified")
        if available < 80:
            blocks.append("Insufficient verified evidence for a confident balanced ranking")
        if not c.get("valuation_verified"):
            blocks.append("Valuation source or freshness unverified")
        zone_name = None
        if intrinsic.get("class"):
            import intrinsic_value as _iv
            zone_name = _iv.zone_class(intrinsic["class"])
        if intrinsic.get("current") and zone_name in ("Overvalued", "Significantly overvalued"):
            blocks.append("Current intrinsic valuation is above the configured fair-value range")
        if not c.get("sector_verified"):
            blocks.append("Sector classification unverified")
        if total <= 0:
            blocks.append("No verified portfolio denominator")
        position_room = max(0.0, ((position_limit / 100.0) * (total if cash_is_existing else total) - current) / (1 if cash_is_existing else (1 - position_limit / 100.0))) if position_limit < 100 or cash_is_existing else None
        sector_room = (max(0.0, ((sector_limit / 100.0) * total - sector_value) / (1 if cash_is_existing else (1 - sector_limit / 100.0))) if sector_value is not None and (sector_limit < 100 or cash_is_existing) else None)
        caps = [x for x in (position_room, sector_room, cash - reserve if cash_is_existing else None) if x is not None]
        max_amount = min(caps) if caps else None
        deploy_share = ZONE_DEPLOY.get(zone_name, 0.0) if trusted and policy.get("buy_allowed") is True else 0.0
        zone_allocation = (round(max(0.0, max_amount) * deploy_share, 2) if max_amount is not None and not blocks else None)
        rows.append({"ticker": c["ticker"], "company": c.get("company"), "sector": sec,
                     "zone_name": zone_name if trusted else None, "margin_of_safety": mos,
                     "confidence": level, "expected_return": er["annual"] if er else None,
                     "expected_return_basis": ("5-year conservative projection (payouts and exit value)" if er and er.get("basis")
                                               else f"Research only: convergence over {er['years']} years at the model discount rate" if er else None),
                     "entry_policy": policy,
                     "meets_objective": (er["annual"] >= hurdle) if er else None, "return_objective": hurdle,
                     "zone_deploy_share": round(deploy_share, 4), "zone_allocation": zone_allocation,
                     "price": c.get("price"), "status": ev.get("status"), "eligible": not blocks,
                     "score": score, "score_label": "Provisional research score" if available < 100 else "Research score", "coverage_pct": available, "components": components,
                     "max_allocation": round(max(0.0, max_amount), 2) if max_amount is not None else None, "sector_verified": bool(c.get("sector_verified")),
                     "valuation_verified": bool(c.get("valuation_verified")), "valuation_as_of": c.get("valuation_as_of"),
                     "weight_before_pct": round(100 * current / total, 2) if total else None,
                     "weight_after_pct": round(pos_after, 2) if pos_after is not None else None,
                     "sector_after_pct": round(sector_after, 2) if sector_after is not None else None,
                     "zone": valuation.get("zone_text"), "intrinsic": c.get("intrinsic"), "blocks": blocks,
                     "reasons": ev.get("reasons") or []})
    rows.sort(key=lambda r: (not r["eligible"], -(r["score"] if r["score"] is not None else -1),
                             -(r["expected_return"] if r["expected_return"] is not None else -9), r["ticker"]))
    return {"amount": amount, "mode": "balanced", "portfolio_value": total,
            "assumed_new_money": not cash_is_existing,
            "rows": rows, "verdict": (rows[0]["ticker"] + " leads eligible candidates"
                      if rows and rows[0]["eligible"] else "HOLD CASH — no candidate passes all controls"),
            "limits": {"position_pct": position_limit, "sector_pct": sector_limit},
            "return_objective": number(return_objective) or DEFAULT_RETURN_OBJECTIVE,
            "objective_note": "Your return objective is a hurdle each candidate is compared against. It is never "
                              "used as a discount rate and never changes a valuation.",
            "warnings": (["Broker market values missing: allocation may be incomplete"]
                         if state.get("unknown_market_values") else [])}
