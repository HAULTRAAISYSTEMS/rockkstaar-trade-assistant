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

CNN's own published number is shown first when its data feed answers
(cnn_reading); this index is the fallback and the side-by-side check.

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


# ── CNN's published number ───────────────────────────────────────────────────

CNN_FEED = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
CNN_PARTS = (
    ("market_momentum_sp500", "Momentum", "S&P 500 vs its 125-day average"),
    ("stock_price_strength", "Price strength", "NYSE 52-week highs vs lows"),
    ("stock_price_breadth", "Breadth", "McClellan volume summation"),
    ("put_call_options", "Put/call", "5-day put/call ratio"),
    ("market_volatility_vix", "Volatility", "VIX vs its 50-day average"),
    ("safe_haven_demand", "Safe haven", "Stocks vs bonds, 20-day return"),
    ("junk_bond_demand", "Junk bonds", "High-yield vs investment-grade spread"),
)


def _score(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if 0 <= f <= 100 else None


def cnn_parse(data: dict) -> dict | None:
    """CNN's feed → the card's shape. None when the feed changed or is empty."""
    fg = (data or {}).get("fear_and_greed") or {}
    score = _score(fg.get("score"))
    if score is None:
        return None
    hist = {}
    for key, src in (("yesterday", "previous_close"), ("week", "previous_1_week"),
                     ("month", "previous_1_month"), ("year", "previous_1_year")):
        v = _score(fg.get(src))
        if v is not None:
            hist[key] = {"score": round(v), "label": label(v)}
    parts = []
    for key, name, how in CNN_PARTS:
        v = _score(((data.get(key) or {}).get("score")))
        if v is not None:
            parts.append({"key": key, "name": name, "how": how, "score": round(v), "label": label(v)})
    return {"score": round(score), "label": label(score), "history": hist, "parts": parts,
            "updated": str(fg.get("timestamp") or "")[:25]}


def fetch_cnn() -> dict | None:
    """CNN's published Fear & Greed. CNN offers no official API: this reads the
    feed its own page uses, so it can stop answering; callers fall back."""
    import requests
    r = requests.get(CNN_FEED, timeout=8, headers={
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.cnn.com/", "Origin": "https://www.cnn.com"})
    if r.status_code != 200:
        logger.info("cnn fear & greed: HTTP %s", r.status_code)
        return None
    return cnn_parse(r.json())


def combine(own: dict, cnn: dict | None) -> dict:
    """CNN's number leads when available; the app's own reading stays beside it."""
    if not cnn:
        return dict(own, source="tradestaar", cnn=None)
    trend = None
    week = (cnn["history"].get("week") or {}).get("score")
    if week is not None:
        d = cnn["score"] - week
        trend = "steady" if abs(d) < 5 else ("toward greed" if d > 0 else "toward fear")
    vix = own.get("vix")
    out = {"known": True, "source": "cnn", "score": cnn["score"], "label": cnn["label"],
           "history": cnn["history"], "parts": cnn["parts"] or own.get("parts") or [], "trend": trend,
           "updated": cnn["updated"], "vix": vix, "note": note(cnn["label"], vix),
           "compare_url": CNN_URL, "cnn": cnn}
    if own.get("known"):
        out["own"] = {"score": own["score"], "label": own["label"], "inputs": own.get("inputs")}
    return out


# ── Cached live reading ──────────────────────────────────────────────────────

_CACHE: dict = {"at": 0.0, "value": None}
_LOCK = threading.Lock()
TTL = 15 * 60          # fallback when the session can't be read
REFRESH = {"regular": 5 * 60, "pre": 15 * 60, "post": 15 * 60, "closed": 60 * 60}


def ttl(now=None) -> int:
    """How long a reading stays fresh: 5 min while the market is open,
    15 min pre/after hours, an hour when closed. Read at check time, so a
    reading cached overnight goes stale as soon as the bell rings."""
    try:
        from market_engine import market_session
        return REFRESH.get(market_session(now), TTL)
    except Exception:
        return TTL


def fetch_closes() -> dict:
    from market_engine import _fetch_prices_chart
    return _fetch_prices_chart(list(SYMBOLS), period="2y")


def current(fetch=None, cnn_fetch=None) -> dict:
    """The reading, refreshed every 5 minutes while the market is open (see ttl)."""
    fresh = ttl()
    if _CACHE["value"] is not None and time.time() - _CACHE["at"] < fresh:
        return dict(_CACHE["value"], refresh_s=fresh)
    with _LOCK:
        if _CACHE["value"] is not None and time.time() - _CACHE["at"] < fresh:
            return dict(_CACHE["value"], refresh_s=fresh)
        try:
            own = build((fetch or fetch_closes)())
        except Exception as exc:
            logger.warning("fear & greed: %s", exc)
            own = {"known": False, "error": "Market data is unavailable right now."}
        try:
            cnn = (cnn_fetch or fetch_cnn)()
        except Exception as exc:
            logger.info("cnn fear & greed: %s", exc)
            cnn = None
        value = combine(own, cnn)
        value["as_of"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        # Keep a good reading over a failed refresh; retry a failure in a minute.
        if value.get("known") or _CACHE["value"] is None or not _CACHE["value"].get("known"):
            _CACHE.update(value=value, at=time.time() if value.get("known") else time.time() - fresh + 60)
        else:
            _CACHE["at"] = time.time() - fresh + 60
        return dict(_CACHE["value"], refresh_s=fresh)
