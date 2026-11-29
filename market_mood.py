"""Fear & Greed: a 0-100 reading of how fearful or greedy the market is.

Built from daily closes with the method CNN publishes for its index, using
the five of its seven inputs that free market prices can measure:

  Momentum     S&P 500 (SPY) vs its 125-day average
  Volatility   VIX vs its 50-day average            (higher VIX = fear)
  Safe haven   stocks minus Treasuries (SPY - TLT), 20-day return
  Junk bonds   high-yield minus Treasuries (HYG - IEF), 20-day return
  Breadth      equal-weight minus cap-weight S&P (RSP - SPY), 20-day return

Each input is scored 0-100 by where today's value sits in its own last year
(its percentile), and the index is their average. CNN's other two inputs
(put/call ratio, NYSE new highs vs lows) need data with no free reliable
source, so they are left out and the card says so.

This is the multi-week sentiment gauge. The Command Center's "App mood" dial
is a different, intraday read (today's moves, futures, news tone).
"""
from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

SYMBOLS = ("SPY", "^VIX", "TLT", "HYG", "IEF", "RSP")
WINDOW = 252          # one trading year of history to rank today against
CNN_URL = "https://www.cnn.com/markets/fear-and-greed"

BANDS = ((25, "Extreme fear"), (45, "Fear"), (55, "Neutral"), (75, "Greed"), (101, "Extreme greed"))


def label(score: float) -> str:
    for top, name in BANDS:
        if score < top:
            return name
    return "Extreme greed"


def _ret(s: list[float], i: int, n: int = 20) -> float | None:
    if i - n < 0 or not s[i - n]:
        return None
    return s[i] / s[i - n] - 1


def _vs_avg(s: list[float], i: int, n: int) -> float | None:
    if i - n + 1 < 0:
        return None
    avg = sum(s[i - n + 1:i + 1]) / n
    return s[i] / avg - 1 if avg else None


PARTS = (
    # key, name, how today's value is computed, True when a higher value means greed
    ("momentum", "Momentum", "S&P 500 vs its 125-day average",
     lambda c, i: _vs_avg(c["SPY"], i, 125), True),
    ("volatility", "Volatility", "VIX vs its 50-day average",
     lambda c, i: _vs_avg(c["^VIX"], i, 50), False),
    ("safe_haven", "Safe haven", "Stocks vs Treasuries, 20-day return",
     lambda c, i: _diff(_ret(c["SPY"], i), _ret(c["TLT"], i)), True),
    ("junk", "Junk bonds", "High-yield vs Treasuries, 20-day return",
     lambda c, i: _diff(_ret(c["HYG"], i), _ret(c["IEF"], i)), True),
    ("breadth", "Breadth", "Equal-weight vs regular S&P, 20-day return",
     lambda c, i: _diff(_ret(c["RSP"], i), _ret(c["SPY"], i)), True),
)


def _diff(a, b):
    return None if a is None or b is None else a - b


def _align(closes: dict) -> tuple[dict, int]:
    """Same length for every symbol, ending today (trailing alignment)."""
    have = {k: [float(x) for x in (closes.get(k) or []) if x] for k in SYMBOLS}
    n = min((len(v) for v in have.values()), default=0)
    return {k: v[-n:] for k, v in have.items()} if n else {}, n


def _part(c: dict, n: int, fn, up_is_greed: bool, back: int):
    """Score one input at (today - back): percentile of its value vs the year before."""
    i = n - 1 - back
    today = fn(c, i)
    if today is None:
        return None, None
    hist = [v for v in (fn(c, j) for j in range(max(0, i - WINDOW), i)) if v is not None]
    if len(hist) < 60:
        return None, today
    below = sum(1 for v in hist if v < today) + 0.5 * sum(1 for v in hist if v == today)
    pct = 100 * below / len(hist)
    return (pct if up_is_greed else 100 - pct), today


def reading(closes: dict, back: int = 0) -> dict | None:
    c, n = _align(closes)
    if n < 200 or back >= n:
        return None
    parts = []
    for key, name, how, fn, up in PARTS:
        score, raw = _part(c, n, fn, up, back)
        if score is not None:
            parts.append({"key": key, "name": name, "how": how, "score": round(score),
                          "label": label(score), "value": round(raw * 100, 2)})
    if len(parts) < 3:
        return None
    score = round(sum(p["score"] for p in parts) / len(parts))
    return {"score": score, "label": label(score), "parts": parts}


def build(closes: dict) -> dict:
    now = reading(closes)
    if not now:
        return {"known": False, "error": "Not enough market history to read Fear & Greed right now."}
    hist = {}
    for key, back in (("yesterday", 1), ("week", 5), ("month", 21)):
        r = reading(closes, back)
        if r:
            hist[key] = {"score": r["score"], "label": r["label"]}
    week = (hist.get("week") or {}).get("score")
    trend = None
    if week is not None:
        d = now["score"] - week
        trend = "steady" if abs(d) < 5 else ("toward greed" if d > 0 else "toward fear")
    vix = (closes.get("^VIX") or [None])[-1]
    return {"known": True, **now, "history": hist, "trend": trend,
            "vix": round(vix, 2) if vix else None, "note": note(now["label"], vix),
            "inputs": f"{len(now['parts'])} of CNN's 7 inputs", "compare_url": CNN_URL}


def note(lbl: str, vix=None) -> dict:
    """What the reading means for a long-term investor and for a swing trader."""
    invest = {
        "Extreme fear": "Others are fearful — the time to check your buy-zone names and buy in steps.",
        "Fear": "Prices are getting cheaper. Build your list; buy in steps, not all at once.",
        "Neutral": "No edge from the crowd's mood. Stick to your zones.",
        "Greed": "Don't chase. Let pullbacks come to your buy zones.",
        "Extreme greed": "Others are greedy — a time to be patient, not to add at any price.",
    }[lbl]
    trade = "Swing trades: VIX is elevated — only A setups, smaller size." if vix and vix > 20 else {
        "Extreme fear": "Swing trades: expect fast swings — wait for confirmation.",
        "Fear": "Swing trades: wait for confirmation at your levels.",
        "Neutral": "Swing trades: trade your setups as usual.",
        "Greed": "Swing trades: no late entries after big moves.",
        "Extreme greed": "Swing trades: tighten stops; no late entries.",
    }[lbl]
    return {"invest": invest, "trade": trade}


# ── Cached live reading ──────────────────────────────────────────────────────

_CACHE: dict = {"at": 0.0, "value": None}
_LOCK = threading.Lock()
TTL = 15 * 60


def fetch_closes() -> dict:
    from market_engine import _fetch_prices_chart
    return _fetch_prices_chart(list(SYMBOLS), period="2y")


def current(fetch=None) -> dict:
    """The reading, refreshed at most every 15 minutes (daily inputs)."""
    if _CACHE["value"] is not None and time.time() - _CACHE["at"] < TTL:
        return _CACHE["value"]
    with _LOCK:
        if _CACHE["value"] is not None and time.time() - _CACHE["at"] < TTL:
            return _CACHE["value"]
        try:
            value = build((fetch or fetch_closes)())
        except Exception as exc:
            logger.warning("fear & greed: %s", exc)
            value = {"known": False, "error": "Market data is unavailable right now."}
        value["as_of"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        # Keep a good reading over a failed refresh; retry a failure in a minute.
        if value.get("known") or _CACHE["value"] is None or not _CACHE["value"].get("known"):
            _CACHE.update(value=value, at=time.time() if value.get("known") else time.time() - TTL + 60)
        else:
            _CACHE["at"] = time.time() - TTL + 60
        return _CACHE["value"]
