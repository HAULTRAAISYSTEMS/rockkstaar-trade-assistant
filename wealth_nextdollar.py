"""Next Dollar engine: where the next investment dollar goes, or whether it stays cash.

Ranks the investor's own candidates against their own rules. It does not
pick stocks the investor has not researched, and it never ranks a company
up because its price fell or because buying would lower an average cost.

Eligibility, in order:
  1. M.C.F.F. status is BUY ZONE (all four gates pass, price inside the zone)
  2. the purchase keeps the position at or under the portfolio's max weight
  3. the base-case annual return clears the investor's hurdle, if one is set
Eligible candidates rank by base-case annual return, then by the
conservative case (the better downside wins a tie). Holding cash is always a
row: it ranks first when nothing is eligible.
"""
from __future__ import annotations

from valuation_policy import VERSION as ENTRY_POLICY_VERSION


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    import math
    return x if math.isfinite(x) else None


def rank(amount: float, candidates: list[dict], *, total_value: float, holdings: dict,
         sectors: dict, max_position_pct: float | None = None, hurdle_pct: float | None = None,
         cash_available: float | None = None, max_sector_pct: float | None = None) -> dict:
    """`candidates`: [{ticker, price, sector, evaluation, scenarios}]
    `holdings`: {ticker: market_value}; `sectors`: {sector: market_value}.
    Total value includes cash, which is where `amount` comes from, so buying
    moves money from cash to the stock and the total does not change."""
    amount = _f(amount) or 0.0
    tv = _f(total_value) or 0.0
    hurdle = _f(hurdle_pct)
    rows = []
    for c in candidates:
        tk = c["ticker"]
        ev = c.get("evaluation") or {}
        sc = {s["case"]: s for s in c.get("scenarios") or []}
        policy = (ev.get("valuation") or {}).get("entry_policy") or {}
        modeled = policy.get("scenario_returns") or {}
        def pct(v):
            n = _f(v)
            return 100 * n if n is not None else None
        base, cons, opt = (pct(policy.get("expected_return")), pct(modeled.get("bear")), pct(modeled.get("bull")))
        price = _f(c.get("price"))
        held = _f(holdings.get(tk)) or 0.0
        after = held + amount
        w_before = held / tv * 100 if tv > 0 else None
        w_after = after / tv * 100 if tv > 0 else None
        sec = c.get("sector") or "Unclassified"
        s_after = ((_f(sectors.get(sec)) or 0.0) + amount) / tv * 100 if tv > 0 else None
        why, blocks = [], []
        status = ev.get("status") or "DO NOT BUY"
        if status != "BUY ZONE" or policy.get("buy_allowed") is not True or policy.get("version") != ENTRY_POLICY_VERSION or policy.get("price") != price:
            blocks.append(status + ": canonical valuation or M.C.F.F. not qualified")
        if tv <= 0 or not price or price <= 0 or amount <= 0:
            blocks.append("Portfolio total, price or amount unavailable")
        if cash_available is not None and amount > cash_available + .005:
            blocks.append("Insufficient available cash")
        if max_sector_pct is not None and (sec == "Unclassified" or s_after is None or s_after > max_sector_pct):
            blocks.append("Sector concentration exceeds limit or is unverified")
        if max_position_pct and w_after is not None and w_after > max_position_pct:
            blocks.append(f"Would be {w_after:.1f}% of the portfolio, over your {max_position_pct:g}% limit.")
        if base is None:
            blocks.append("No verified projected base-case return.")
        elif hurdle is not None and base < hurdle:
            blocks.append(f"Base case {base:.1f}%/yr is under your {hurdle:g}% hurdle.")
        # Intelligence Hub evidence: thesis status, latest verified earnings, red flags.
        intel = c.get("intel") or {}
        th = intel.get("thesis") or {}
        evidence, uncertainty = [], []
        if th.get("status") == "Broken":
            blocks.append("Thesis broken: " + " ".join(th.get("reasons") or []))
        elif th.get("status") == "Weakening":
            uncertainty.append("Thesis weakening: " + " ".join((th.get("reasons") or [])[:2]))
        elif th.get("status") == "Insufficient Evidence":
            uncertainty.append("Too little filed history to judge the thesis.")
        if th.get("status") in ("Strengthening", "Intact"):
            evidence.append(f"Thesis {th['status'].lower()}: " + " ".join((th.get("reasons") or [])[:2]))
        e = intel.get("earnings") or {}
        if e.get("label"):
            evidence.append(f"Latest verified results {e['label']}: EPS {e.get('eps') or 'no estimate'}, revenue {e.get('rev') or 'no estimate'}.")
        else:
            uncertainty.append("No verified earnings release on record yet.")
        for f in (intel.get("red_flags") or [])[:2]:
            uncertainty.append(f.get("text") if isinstance(f, dict) else str(f))
        if status == "BUY ZONE":
            why.append(ev.get("valuation", {}).get("zone_text") or "Inside the buy zone.")
        if base is not None:
            why.append(f"Shared filed-model base case {base:+.1f}%/yr over 5 years.")
        if cons is not None:
            why.append(f"Conservative case {cons:+.1f}%/yr.")
        if s_after is not None:
            why.append(f"{sec} would be {s_after:.1f}% of the portfolio after this.")
        rows.append({"ticker": tk, "price": price, "status": status, "eligible": not blocks,
                     "base_pct": base, "conservative_pct": cons, "optimistic_pct": opt, "entry_policy": policy,
                     "shares": (amount / price) if price else None,
                     "weight_before_pct": w_before, "weight_after_pct": w_after,
                     "sector": sec, "sector_after_pct": s_after,
                     "why": why, "blocks": blocks, "evidence": evidence, "uncertainty": uncertainty,
                     "thesis": th.get("status")})
    eligible = sorted([r for r in rows if r["eligible"]],
                      key=lambda r: (-(r["base_pct"] or -999), -(r["conservative_pct"] or -999), r["ticker"]))
    others = sorted([r for r in rows if not r["eligible"]],
                    key=lambda r: ({"BUY ZONE": 0, "HOLD": 1}.get(r["status"], 2), -(r["base_pct"] or -999)))
    cash = {"ticker": "CASH", "status": "HOLD CASH", "eligible": True, "base_pct": 0.0,
            "why": ["Keeps the money ready for a company that reaches its buy zone. "
                    "Cash interest, if any, is not included."], "blocks": [], "evidence": [], "uncertainty": []}
    ordered = (eligible + [cash] if eligible else [cash]) + others
    for i, r in enumerate(ordered, start=1):
        r["rank"] = i
    top = ordered[0]
    if top["ticker"] == "CASH":
        verdict = ("Hold the cash. None of these candidates passes all four gates inside its buy zone"
                   + (" and clears your hurdle" if hurdle is not None else "") + " right now.")
    else:
        verdict = (f"{top['ticker']} ranks first: it passes all four gates inside its buy zone and has the "
                   f"highest base-case return of the eligible candidates ({top['base_pct']:+.1f}%/yr).")
    return {"amount": amount, "rows": ordered, "verdict": verdict, "eligible_count": len(eligible)}
