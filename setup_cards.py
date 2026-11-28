"""Setup cards: what the scanner concluded about a ticker, as a trade plan.

The Command Center's setup rows used to show a ticker, a label and a grade.
The scanner already stores the plan (entry zone, stop, two targets, R:R),
its status and when it ran; this turns that into one card:

  plan      entry zone, stop, T1, T2, R:R and direction (long or short)
  scores    Catalyst, Setup and Volume, each out of 10, and the total of 30
            (Rockkstaar's engine: Catalyst = catalyst_score, Setup =
            swing_score, Volume from relative volume)
  decision  ENTER / WAIT / AVOID before the market gate:
              ENTER  30-point total 24+ AND the scanner saw confirmation
              WAIT   15-23, or no confirmation yet
              AVOID  under 15, or the scanner found no setup
            The market gate (Game Plan: CAUTION needs 22+, RISK-OFF 27+) is
            applied live in the browser, where the verdict arrives.
  age       when the scan ran, and whether that is stale

Pure; the route reads the stored row and passes it in.
"""
from __future__ import annotations

from datetime import datetime, timezone

STALE_HOURS = 24


def _num(v):
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def volume_score(rvol) -> int | None:
    """Relative volume → 1-10, per the engine's Volume rubric."""
    r = _num(rvol)
    if r is None:
        return None
    if r >= 3:
        return 10
    if r >= 2:
        return 9
    if r >= 1.5:
        return 7
    if r >= 1.2:
        return 6
    if r >= 1.0:
        return 5
    if r >= 0.8:
        return 4
    if r >= 0.5:
        return 2
    return 1


def _clamp10(v):
    n = _num(v)
    return None if n is None else int(max(1, min(10, round(n))))


def _age(fetched, now: datetime):
    if not fetched:
        return None, None
    try:
        t = datetime.fromisoformat(str(fetched).replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    hours = max(0.0, (now - t).total_seconds() / 3600)
    if hours < 1:
        label = f"scanned {max(1, int(hours * 60))}m ago"
    elif hours < 48:
        label = f"scanned {int(hours)}h ago"
    else:
        label = f"scanned {int(hours // 24)}d ago"
    return round(hours, 1), label


def build_card(data: dict, now: datetime | None = None) -> dict:
    """The card for one scanned ticker (never raises on missing fields)."""
    now = now or datetime.now(timezone.utc)
    lo, hi = _num(data.get("entry_zone_low")), _num(data.get("entry_zone_high"))
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    stop, t1, t2 = _num(data.get("stop_level")), _num(data.get("target_1")), _num(data.get("target_2"))
    has_plan = None not in (lo, hi, stop, t1)
    direction = 1
    if has_plan and t1 < stop:
        direction = -1
    cat, setup, vol = _clamp10(data.get("catalyst_score")), _clamp10(data.get("swing_score") or data.get("setup_score")), volume_score(data.get("rel_volume"))
    total = sum(x for x in (cat, setup, vol) if x is not None) if None not in (cat, setup, vol) else None
    status = str(data.get("swing_status") or "").upper()
    confirmed = status.startswith("READY")
    no_setup = status.startswith("WAIT") or str(data.get("trade_bias") or "") == "Avoid"
    if total is None:
        decision = "WAIT"
    elif no_setup or total < 15:
        decision = "AVOID"
    elif total >= 24 and confirmed:
        decision = "ENTER"
    else:
        decision = "WAIT"
    hours, age_label = _age(data.get("swing_data_fetched_at"), now)
    rr = _num(data.get("risk_reward"))
    return {
        "has_plan": has_plan, "dir": direction,
        "lo": lo, "hi": hi, "stop": stop, "t1": t1, "t2": t2,
        "rr": round(rr, 1) if rr is not None else None,
        "cat": cat, "setup": setup, "vol": vol, "total": total,
        "decision": decision, "confirmed": confirmed,
        "status": data.get("swing_status") or "",
        "reason": data.get("swing_reason") or "",
        "age_h": hours, "age": age_label, "stale": hours is not None and hours > STALE_HOURS,
    }
