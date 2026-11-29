"""One call for the stock page: ENTER, WAIT or AVOID, and why.

The stock page used to show five badges in its header (simplified action,
execution state, bias, setup type, trade permission) plus a grade and a
probability further down. They were each right about their own thing and
together they contradicted each other: "TRADE ALLOWED — A+ swing" sat above
"Watch" and a red "52% probability" while the checklist said price had not
reached the entry zone.

This makes one decision with Rockkstaar's engine, in order:

  1. Scores    Catalyst, Setup and Volume out of 10 each, total out of 30
               (setup_cards.build_card: the same numbers as Command Center).
  2. Decision  ENTER needs 24+ AND confirmation; under 15 or no setup is AVOID;
               everything else is WAIT.
  3. Market    the one market verdict gates it: Neutral (CAUTION) needs 22+,
               Risk-Off needs 27+, No Trade allows no new entries.
  4. Location  ENTER also needs price inside the entry zone; otherwise it is
               WAIT with the level that would change it.

It also sizes the plan from the user's risk settings (account size x risk %
/ risk per share) and lays the plan out on a 0-100 track for the visual bar.

Pure: the route passes in the stock row, the market reading, the checklist
and the risk settings.
"""
from __future__ import annotations

import math

import setup_cards

GATES = {"NEUTRAL": 22, "RISK_OFF": 27}
ENV = {
    "RISK_ON": ("RISK-ON", "is-on", "Full green light for clean setups."),
    "NEUTRAL": ("CAUTION", "is-caution", "Only A+ setups (22+/30)."),
    "RISK_OFF": ("RISK-OFF", "is-off", "Wait unless the setup scores 27+/30."),
    "NO_TRADE": ("NO TRADE", "is-off", "Volatility is extreme — no new entries."),
}


def _f(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _money(v):
    return "—" if v is None else f"${v:,.2f}"


def _env(market: dict | None):
    key = str((market or {}).get("regime") or "").upper()
    if key not in ENV:
        return {"key": None, "label": "MARKET ?", "css": "is-unknown",
                "note": "Market reading unavailable — judge the setup on its own."}
    label, css, note = ENV[key]
    return {"key": key, "label": label, "css": css, "note": note}


def _confidence(total):
    if total is None:
        return None
    return "HIGH" if total >= 24 else ("MEDIUM" if total >= 15 else "LOW")


def _size(plan: dict, risk: dict | None, price):
    acct, pct = _f((risk or {}).get("account_size")), _f((risk or {}).get("risk_pct"))
    entry = price if plan.get("lo") is None else (plan["hi"] if plan["dir"] > 0 else plan["lo"])
    stop = plan.get("stop")
    if entry is None or stop is None or not acct or not pct:
        return None
    per_share = abs(entry - stop)
    if per_share <= 0:
        return None
    budget = acct * pct / 100
    shares = int(budget // per_share)
    return {"entry": round(entry, 2), "per_share": round(per_share, 2),
            "budget": round(budget, 2), "shares": shares,
            "position": round(shares * entry, 2),
            "position_pct": round(shares * entry / acct * 100, 1) if acct else None,
            "account": acct, "risk_pct": pct}


def _track(plan: dict, price):
    """Plan levels as 0-100 positions on one bar (stop → target 2)."""
    pts = [p for p in (plan.get("stop"), plan.get("lo"), plan.get("hi"),
                       plan.get("t1"), plan.get("t2"), price) if p is not None]
    if len(pts) < 3:
        return None
    lo, hi = min(pts), max(pts)
    pad = (hi - lo) * 0.06 or 1
    lo, hi = lo - pad, hi + pad

    def at(v):
        return None if v is None else round((v - lo) / (hi - lo) * 100, 2)

    flip = plan.get("dir", 1) < 0
    pos = {k: at(plan.get(k)) for k in ("stop", "lo", "hi", "t1", "t2")}
    pos["price"] = at(price)
    if flip:
        pos = {k: (None if v is None else round(100 - v, 2)) for k, v in pos.items()}
        pos["lo"], pos["hi"] = pos["hi"], pos["lo"]
    return pos


def build(stock: dict, market: dict | None = None, watch: list | None = None,
          risk: dict | None = None) -> dict:
    card = setup_cards.build_card(stock or {})
    price = _f((stock or {}).get("current_price"))
    env = _env(market)
    decision = card["decision"]
    total = card["total"]
    why = ""

    # Market gate.
    gate = GATES.get(env["key"] or "")
    if env["key"] == "NO_TRADE" and decision == "ENTER":
        decision, why = "WAIT", "Market reads No Trade — no new entries until volatility settles."
    elif gate and decision == "ENTER" and (total or 0) < gate:
        decision, why = "WAIT", f"{env['label']} market needs {gate}+/30 — this scores {total}."

    # Location: the plan's entry zone.
    lo, hi, stop = card["lo"], card["hi"], card["stop"]
    needs = None
    if price is not None and lo is not None and hi is not None:
        if card["dir"] > 0:
            if price < lo:
                needs = f"Reclaim {_money(lo)} (entry zone {_money(lo)}–{_money(hi)})"
            elif price > hi:
                needs = f"Pull back into {_money(lo)}–{_money(hi)} ({(price / hi - 1) * 100:.1f}% above)"
        else:
            if price > hi:
                needs = f"Lose {_money(hi)} (entry zone {_money(lo)}–{_money(hi)})"
            elif price < lo:
                needs = f"Bounce into {_money(lo)}–{_money(hi)}"
        if stop is not None and ((card["dir"] > 0 and price <= stop) or (card["dir"] < 0 and price >= stop)):
            decision, needs = "AVOID", f"Price is through the stop {_money(stop)} — the plan is invalid"
    if decision == "ENTER" and needs:
        decision = "WAIT"

    if not why:
        if decision == "ENTER":
            why = "Setup confirmed, in the entry zone, and the market allows it."
        elif decision == "AVOID":
            why = needs if needs and "stop" in needs else (
                "No valid setup right now." if total is None or total >= 15 else
                f"Scores {total}/30 — too weak to trade.")
        elif needs:
            why = needs + "."
        elif total is not None and total < 24:
            why = f"Scores {total}/30 — needs 24+ for an entry."
        elif not card["confirmed"]:
            why = "Waiting for a confirmation candle at the level."
        else:
            why = "Waiting on the plan."

    open_items = [w["text"] for w in (watch or []) if not w.get("ok")]
    plan = {k: card[k] for k in ("lo", "hi", "stop", "t1", "t2", "rr", "dir")}
    return {
        "decision": decision,
        "css": {"ENTER": "is-enter", "WAIT": "is-wait", "AVOID": "is-avoid"}[decision],
        "why": why,
        "needs": needs,
        "env": env,
        "scores": {"cat": card["cat"], "setup": card["setup"], "vol": card["vol"], "total": total},
        "confidence": _confidence(total),
        "confirmed": card["confirmed"],
        "plan": plan,
        "has_plan": card["has_plan"],
        "size": _size(plan, risk, price) if card["has_plan"] else None,
        "track": _track(plan, price) if card["has_plan"] else None,
        "open_items": open_items,
        "age": card["age"], "stale": card["stale"],
    }
