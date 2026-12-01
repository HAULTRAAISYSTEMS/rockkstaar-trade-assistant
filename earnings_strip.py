"""Normalize dated earnings for the Command Center strip and Earnings Center.

The default strip displays up to five watchlist symbols within three calendar
days. The center can expand the window and keep distinct dates per symbol.

  soon      reports after today
  today     reports today, EPS pending
  live      inside its scheduled release window
            (before the open 4:00-9:30 ET, or after the close 4:00-8:00 PM ET)
  reported  the actual EPS is in           beat / miss / in line vs the estimate

The beat/miss read uses only the calendar's own estimate and actual; when
either is missing the item shows the date and nothing is guessed.
"""
from __future__ import annotations

from datetime import date, datetime
from math import isfinite

WINDOW_DAYS = 3
LIMIT = 5
_SESSION = {"bmo": "before open", "amc": "after close", "dmh": "during market"}
_RANK = {"live": 0, "reported": 1, "today": 2, "soon": 3}


def _num(v):
    try:
        number = float(v)
        return number if isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _when(days: int, iso: str) -> str:
    if days == 0:
        return "Today"
    if days == 1:
        return "Tomorrow"
    try:
        return date.fromisoformat(str(iso)[:10]).strftime("%a %b %-d")
    except ValueError:
        return f"In {days} days"


def _state(days: int, code: str, actual, now_et: datetime) -> str:
    if days > 0:
        return "soon"
    if actual is not None:
        return "reported"
    mins = now_et.hour * 60 + now_et.minute
    if code == "bmo" and 240 <= mins < 570:
        return "live"
    if code == "amc" and 960 <= mins < 1200:
        return "live"
    return "today"


def _result(actual, est):
    if actual is None or est is None:
        return None, None
    if actual > est + 0.005:
        verdict, label = "beat", "Beat"
    elif actual < est - 0.005:
        verdict, label = "miss", "Missed"
    else:
        verdict, label = "inline", "In line"
    return verdict, f"{label} · EPS ${actual:,.2f} vs ${est:,.2f}"


def build_strip(rows, now_et: datetime, window: int = WINDOW_DAYS, limit: int = LIMIT, *, one_per_symbol: bool = True) -> list[dict]:
    """Strip items from the catalyst calendar rows (see app._build_catalyst_calendar)."""
    out, seen = [], set()
    for r in rows or []:
        if r.get("kind") != "EARNINGS" or not r.get("on_watchlist"):
            continue
        t = str(r.get("ticker") or "").upper()
        try:
            event_date = date.fromisoformat(str(r.get("date") or "")[:10])
        except ValueError:
            continue
        days = (event_date - now_et.date()).days
        if not t or days < 0 or days > window:
            continue
        key = t if one_per_symbol else (t, event_date)
        if key in seen:
            continue
        seen.add(key)
        code = str(r.get("time_code") or "").lower()
        actual, est = _num(r.get("eps_actual")), _num(r.get("eps_est"))
        state = _state(days, code, actual, now_et)
        verdict, result = _result(actual, est) if state == "reported" else (None, None)
        out.append({
            "ticker": t, "days": days, "date": event_date.isoformat(),
            "month": event_date.strftime("%b"), "day": event_date.day,
            "when": _when(days, r.get("date") or ""), "session": _SESSION.get(code, ""),
            "state": state, "verdict": verdict, "result": result,
            "eps_est": est, "eps_actual": actual, "provisional": bool(r.get("date_provisional")),
        })
    out.sort(key=lambda e: (_RANK[e["state"]], e["days"], 0 if e["session"] == "before open" else 1, e["ticker"]))
    return out[:limit]
