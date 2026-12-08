"""The buy price: four valuation methods, real chart support, one answer.

The Thesis page's price ladder picks ONE method (the cash-flow model, or the
company's own valuation history when the model can't explain the stock).
This module answers the question the ladder can't answer on its own —
"at what price do I actually buy, and when do I load the boat?" — by:

  1. Valuing the stock four independent ways and showing each one:
       model    — cash earnings at a growth-scaled fair multiple (thesis.py)
       history  — its own P/E or P/FCF history (median = usual, 15th pct = cheap)
       forward  — analysts' earnings two years out at a fair multiple (FMP)
       peers    — its industry peers' multiple, adjusted for growth (Finnhub)
     A method that can't produce an honest number says why and is left out;
     nothing is filled in.

  2. Finding where buyers have actually stepped in: moving averages, the
     52-week low, swing lows, volume shelves and the 50 / 61.8% retracements,
     clustered so overlapping levels read as one stronger zone.

  3. Putting the two together: the buy price is a support zone INSIDE the
     value zone. Three tranches (25 / 25 / 50, the same split as the buy plan).

  4. "Load the boat" as a checklist, not a number: value (2+ methods say
     cheap), support (at a real level), confirmation (daily trend turning up),
     market (not risk-off: SPY, QQQ, VIX, DXY).

  5. A scorecard that replays the zone methods month by month over the full
     price history, using only the annual filings public at each date, and
     compares buy-zone months with simply buying every month.

Nothing here predicts a bottom. It makes sure that when you buy, the price is
cheap on more than one yardstick, buyers have defended it before, and the
method has worked for this stock before.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import thesis as th

logger = logging.getLogger(__name__)

_fmt = th._fmt_price

CLUSTER_PCT = 0.015          # levels within 1.5% read as one zone
AT_SUPPORT_PCT = 0.03        # "at support": within 3% above a zone
TRANCHE_WEIGHTS = (0.25, 0.25, 0.50)
# The deepest tranche looks for support no further down than this. Without a
# floor "the strongest support below" could be a years-old low: DELL at $352,
# already under its $434.71 load level, got "load the boat $116" (-67%).
DEEP_FLOOR = 0.70             # in the load zone: no lower than 30% under today
LOAD_FLOOR = 0.80             # above it: no lower than 20% under the load level
DISCOUNT_RATE = 0.10         # forward value is two years out: bring it back a year
PEER_GROWTH_SLOPE = 1.5      # each point of extra growth earns 1.5% more multiple
PEER_ADJ_BOUNDS = (0.70, 1.50)
MIN_SIGNALS = 6              # fewer buy-zone months than this = too few to judge
EDGE_PTS = 0.03              # 3 points a year either way = a real difference

METHOD_LABELS = {
    "model": "Earnings-power value",
    "history": "Own history",
    "forward": "Forward earnings",
    "peers": "Vs. peers",
}


def _q(vals: list[float], q: float) -> float:
    return th._quantile(vals, q)


def _pct(a: float, b: float) -> str:
    return f"{(a / b - 1) * 100:+.1f}%"


# --- 1. Support: where buyers have stepped in ---------------------------------

def _clean_bars(bars: dict | None) -> list[tuple]:
    b = bars or {}
    keys = ("timestamps", "opens", "highs", "lows", "closes", "volumes")
    cols = [b.get(k) or [] for k in keys]
    n = len(cols[4])
    out = []
    for i in range(n):
        c = cols[4][i]
        if not c:
            continue
        get = lambda col, d=None: col[i] if i < len(col) and col[i] else d
        out.append((get(cols[0], 0), get(cols[1], c), get(cols[2], c), get(cols[3], c), c, get(cols[5], 0) or 0))
    return out


def support_levels(bars: dict | None, price: float | None) -> list[dict]:
    """Raw support levels below (or just above) today's price."""
    rows = _clean_bars(bars)
    if not price or len(rows) < 60:
        return []
    closes = [r[4] for r in rows]
    highs = [r[2] for r in rows]
    lows = [r[3] for r in rows]
    vols = [r[5] for r in rows]
    levels = []

    def add(p, kind, label):
        if p and 0 < p <= price * 1.01:
            levels.append({"price": float(p), "kind": kind, "label": label})

    add(th._ema(closes, 50)[-1], "ema50", "50-day EMA")
    if len(closes) >= 200:
        add(th._ema(closes, 200)[-1], "ema200", "200-day EMA")
    yr = rows[-252:]
    add(min(r[3] for r in yr), "lo52", "52-week low")

    # Swing lows: a low that is the lowest of the 5 days either side, last 2 years.
    start = max(5, len(rows) - 504)
    for i in range(start, len(rows) - 5):
        window = lows[i - 5:i + 6]
        if lows[i] == min(window) and lows[i] < price:
            add(lows[i], "swing", "Swing low " + datetime.fromtimestamp(rows[i][0], timezone.utc).strftime("%b %Y")
                if rows[i][0] else "Swing low")

    # Volume shelves: price bands where the most shares traded over the last year.
    if sum(r[5] for r in yr) > 0:
        lo, hi = min(r[3] for r in yr), max(r[2] for r in yr)
        nb = 30
        if hi > lo:
            width = (hi - lo) / nb
            bins = [0.0] * nb
            for r in yr:
                tp = (r[2] + r[3] + r[4]) / 3
                bins[min(nb - 1, int((tp - lo) / width))] += r[5]
            avg = sum(bins) / nb
            for k in range(nb):
                left = bins[k - 1] if k > 0 else 0
                right = bins[k + 1] if k < nb - 1 else 0
                if bins[k] >= avg * 1.3 and bins[k] >= left and bins[k] >= right:
                    add(lo + (k + 0.5) * width, "volume", "Volume shelf")

    # Retracements of the last year's up-leg (low before high).
    i_lo = min(range(len(yr)), key=lambda k: yr[k][3])
    i_hi = max(range(len(yr)), key=lambda k: yr[k][2])
    if i_lo < i_hi:
        L, H = yr[i_lo][3], yr[i_hi][2]
        add(H - 0.5 * (H - L), "fib", "50% retracement")
        add(H - 0.618 * (H - L), "fib", "61.8% retracement")
    return levels


def support_zones(bars: dict | None, price: float | None) -> list[dict]:
    """Support levels clustered into zones, strongest evidence first in each.

    Strength = how many DIFFERENT kinds of evidence sit in the zone (an EMA,
    a swing low, a volume shelf...), plus one when price has bounced there
    more than once. Highest price first.
    """
    levels = sorted(support_levels(bars, price), key=lambda l: l["price"])
    zones: list[list[dict]] = []
    for l in levels:
        if zones and l["price"] <= zones[-1][0]["price"] * (1 + CLUSTER_PCT):
            zones[-1].append(l)
        else:
            zones.append([l])
    out = []
    for g in zones:
        kinds = {l["kind"] for l in g}
        swings = sum(1 for l in g if l["kind"] == "swing")
        strength = len(kinds) + (1 if swings >= 2 else 0)
        lo, hi = min(l["price"] for l in g), max(l["price"] for l in g)
        mid = sum(l["price"] for l in g) / len(g)
        names = []
        for l in g:
            name = l["label"] if l["kind"] != "swing" else "Swing low"
            if name not in names:
                names.append(name)
        if swings >= 2:
            names = [n if n != "Swing low" else f"Swing low ×{swings}" for n in names]
        out.append({"lo": lo, "hi": hi, "mid": mid, "strength": strength, "kinds": sorted(kinds),
                    "why": " · ".join(names),
                    "range_fmt": _fmt(mid) if hi / lo - 1 < 0.004 else f"{_fmt(lo)}–{_fmt(hi)}",
                    "pct_fmt": _pct(mid, price) if price else ""})
    out.sort(key=lambda z: -z["mid"])
    return out


# --- 2. Valuation methods ---------------------------------------------------------

def _method(key, fair=None, load=None, usable=False, note="", pending=False, detail=""):
    return {"key": key, "label": METHOD_LABELS[key], "fair": fair, "load": load,
            "fair_fmt": _fmt(fair) if fair else "—", "load_fmt": _fmt(load) if load else "—",
            "usable": bool(usable and fair and load and fair > 0 and load > 0),
            "pending": pending, "note": note, "detail": detail}


def model_method(t: dict, anchor: dict | None) -> dict:
    if not t.get("available"):
        return _method("model", note=t.get("note") or "Not enough filing data for the model.")
    base = t["base"]
    load = base * (1 - th.MARGIN_OF_SAFETY)
    if anchor:
        return _method("model", base, load, usable=False,
                       note=(f"Less than half of every price in the last year — the market prices this on growth "
                             f"well beyond today's {t['basis']}. Shown, not counted."),
                       detail=f"{t['basis']} × fair multiple")
    return _method("model", base, load, usable=True,
                   note=f"Base case on {t['basis']} at a fair multiple for {t['growth_pct']} growth; load 25% under.",
                   detail=f"{t['basis']} × fair multiple")


def history_method(hist: dict | None, price: float) -> dict:
    h = hist or {}
    series, today = h.get("series") or [], h.get("today")
    if not h.get("available") or (h.get("years") or 0) < 2 or len(series) < 250 or not today:
        return _method("history", note="Needs 2+ years of the company's own daily P/E or P/FCF.")
    fair = price * _q(series, 0.50) / today
    load = price * _q(series, 0.15) / today
    return _method("history", fair, load, usable=True,
                   note=(f"Usual (median) {h['label']} {_q(series, .5):.1f}x; cheap (15th percentile) "
                         f"{_q(series, .15):.1f}x, over {h['years']} years, at today's earnings."),
                   detail=f"{h['label']} {h['years']} yrs")


def parse_estimates(rows) -> list[dict]:
    """FMP analyst-estimates rows (stable or v3 field names) → [{year, eps, revenue, analysts}]."""
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "")[:10]
        eps = r.get("epsAvg", r.get("estimatedEpsAvg"))
        rev = r.get("revenueAvg", r.get("estimatedRevenueAvg"))
        n = r.get("numAnalystsEps", r.get("numberAnalystsEstimatedEps"))
        try:
            date = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if not isinstance(eps, (int, float)):
            continue
        out.append({"date": date, "year": date.year, "eps": float(eps),
                    "revenue": float(rev) if isinstance(rev, (int, float)) else None,
                    "analysts": int(n) if isinstance(n, (int, float)) else None})
    out.sort(key=lambda r: r["date"])
    return out


def forward_method(est: dict | None, price: float, now: datetime | None = None) -> dict:
    """Analysts' fiscal-year-after-next EPS at a fair multiple for the growth
    they expect, brought back one year at 10%. est = {"rows": [...]} or
    {"reason": "..."}; None = still loading."""
    if est is None:
        return _method("forward", pending=True, note="Loading analyst estimates…")
    if est.get("reason"):
        return _method("forward", note=f"Unavailable: {est['reason']}.")
    now = now or datetime.now(timezone.utc)
    # A fiscal year that just ended is usually unreported for up to ~3 months
    # (AVGO's FY ends early November and reports mid-December); its estimate
    # is still the consensus, so it stays in as the first year.
    rows = [r for r in parse_estimates(est.get("rows")) if r["date"] > now - timedelta(days=100)]
    if len(rows) < 2:
        return _method("forward", note="Analysts' estimates don't reach two fiscal years ahead.")
    fy1, fy2 = rows[0], rows[1]
    if fy2["eps"] <= 0:
        return _method("forward", note=f"Analysts expect a loss or no profit in FY{fy2['year']}; no forward value.")
    g = None
    if fy1.get("revenue") and fy2.get("revenue") and fy1["revenue"] > 0:
        g = fy2["revenue"] / fy1["revenue"] - 1
    elif fy1["eps"] > 0:
        g = fy2["eps"] / fy1["eps"] - 1
    if g is None:
        return _method("forward", note="Comparable revenue or positive earnings estimates are missing.")
    g = max(th._GROWTH_MIN, min(th._GROWTH_MAX, g))
    mult = th._base_multiple(g)
    fair = fy2["eps"] * mult / (1 + DISCOUNT_RATE)
    load = fair * (1 - th.MARGIN_OF_SAFETY)
    who = f"{fy2['analysts']} analysts" if fy2.get("analysts") else "analysts"
    return _method("forward", fair, load, usable=True,
                   note=(f"FY{fy2['year']} EPS estimate ${fy2['eps']:.2f} ({who}"
                         + (f", {est['source']}" if est.get("source") else "")
                         + f") × {mult:.0f}x fair multiple for {g * 100:+.0f}% expected growth, one year back at 10%."),
                   detail=f"FY{fy2['year']} EPS ${fy2['eps']:.2f}")


def peers_method(peers: dict | None, price: float, growth: float | None) -> dict:
    """Peers' median multiple, adjusted for growth, applied to today's earnings."""
    if peers is None:
        return _method("peers", pending=True, note="Loading peers…")
    if not peers.get("available"):
        return _method("peers", note=peers.get("reason") or "Not enough comparable peers with usable multiples.")
    rows = peers.get("peers") or []
    vals = [r["value"] for r in rows if isinstance(r.get("value"), (int, float))]
    med, prem = peers.get("median_pe"), peers.get("premium")
    if len(vals) < 3 or not med or prem is None:
        return _method("peers", note="Not enough comparable peers with usable multiples.")
    today = med * (1 + prem)
    # Like for like: this company's growth is a multi-year revenue trend, so it
    # is compared with peers' 5-year revenue growth. Their last-12-months rate
    # (+33% for KLAC's peers in an AI-boom year) against a 5-year trend (+13%)
    # cut KLAC's peer value by 30% for a difference that wasn't real.
    gmed = peers.get("median_growth5")
    adj, adj_note = 1.0, ""
    if growth is not None and gmed is not None:
        adj = max(PEER_ADJ_BOUNDS[0], min(PEER_ADJ_BOUNDS[1], 1 + PEER_GROWTH_SLOPE * (growth - gmed)))
        adj_note = (f" Adjusted ×{adj:.2f} for growth ({growth * 100:+.0f}%/yr vs peers' {gmed * 100:+.0f}%/yr, both multi-year).")
    elif growth is not None:
        adj_note = " No growth adjustment: peers' multi-year growth isn't available to compare like for like."
    label = peers.get("metric_label") or "P/E"
    fair = price * med * adj / today
    load = price * _q(vals, 0.25) * adj / today
    return _method("peers", fair, load, usable=True,
                   note=(f"{len(vals)} industry peers: median {label} {med:.1f}x, cheapest quarter "
                         f"{_q(vals, .25):.1f}x; this stock {today:.1f}x.{adj_note}"),
                   detail=f"{label} vs {len(vals)} peers")


# --- 3. Market gate ---------------------------------------------------------------

_GATE: dict = {"at": 0.0, "value": None}
_GATE_LOCK = threading.Lock()
_GATE_TTL = 15 * 60
GATE_SYMBOLS = ("SPY", "QQQ", "^VIX", "DX-Y.NYB", "^TNX")


def _trend_word(closes: list[float]) -> str | None:
    c = [x for x in closes or [] if x]
    if len(c) < 50:
        return None
    e20, e50 = th._ema(c, 20)[-1], th._ema(c, 50)[-1]
    if c[-1] > e20 and c[-1] > e50:
        return "bullish"
    if c[-1] < e20 and c[-1] < e50:
        return "bearish"
    return "neutral"


def market_gate(closes: dict) -> dict:
    """SPY / QQQ / VIX / DXY read the Rockkstaar way (risk-on, caution, risk-off)."""
    spy, qqq = _trend_word(closes.get("SPY")), _trend_word(closes.get("QQQ"))
    vix_c = [x for x in closes.get("^VIX") or [] if x]
    dxy_c = [x for x in closes.get("DX-Y.NYB") or [] if x]
    if spy is None or qqq is None or not vix_c:
        return {"available": False, "env": None, "text": "Market data unavailable right now."}
    vix = vix_c[-1]
    dxy_chg = (dxy_c[-1] / dxy_c[-21] - 1) if len(dxy_c) > 21 else None
    dxy_word = ("rising sharply" if dxy_chg is not None and dxy_chg > 0.02 else
                "falling" if dxy_chg is not None and dxy_chg < -0.01 else
                "flat" if dxy_chg is not None else "n/a")
    if "bearish" in (spy, qqq) or vix > 25 or dxy_word == "rising sharply":
        env = "risk-off"
    elif spy == qqq == "bullish" and vix < 20:
        env = "risk-on"
    else:
        env = "caution"
    tnx = [x for x in closes.get("^TNX") or [] if x]
    parts = [f"SPY {spy}", f"QQQ {qqq}", f"VIX {vix:.1f}", f"DXY {dxy_word}"]
    return {"available": True, "env": env, "vix": vix, "spy": spy, "qqq": qqq, "dxy": dxy_word,
            "treasury_10y": tnx[-1] if tnx else None,
            "label": {"risk-on": "Risk-on", "caution": "Caution", "risk-off": "Risk-off"}[env],
            "text": " · ".join(parts)}


def current_gate(fetch=None) -> dict:
    """Cached 15 minutes."""
    if _GATE["value"] is not None and time.time() - _GATE["at"] < _GATE_TTL:
        return _GATE["value"]
    with _GATE_LOCK:
        if _GATE["value"] is not None and time.time() - _GATE["at"] < _GATE_TTL:
            return _GATE["value"]
        try:
            if fetch is None:
                from market_engine import _fetch_prices_chart
                fetch = lambda: _fetch_prices_chart(list(GATE_SYMBOLS), period="6mo")
            value = market_gate(fetch() or {})
        except Exception as exc:
            logger.info("market gate unavailable: %s", exc)
            value = {"available": False, "env": None, "text": "Market data unavailable right now."}
        _GATE.update(value=value, at=time.time() if value.get("available") else time.time() - _GATE_TTL + 60)
        return value


# --- 4. Forward estimates (FMP) ----------------------------------------------------

_EST: dict = {}
_EST_TTL, _EST_FAIL_TTL = 12 * 3600, 600


def _store_get(key: str, max_age: float):
    """A value saved in the settings table, if younger than max_age seconds."""
    import json
    try:
        from database import get_setting
        raw = get_setting(key)
        if raw:
            saved = json.loads(raw)
            if time.time() - float(saved.get("t", 0)) < max_age:
                return saved.get("v")
    except Exception:
        pass
    return None


def _store_put(key: str, value) -> None:
    import json
    try:
        from database import set_setting
        set_setting(key, json.dumps({"t": time.time(), "v": value}))
    except Exception:
        logger.debug("could not save %s", key, exc_info=True)


_EST_STORE_AGE = 7 * 86400
_SKIP = {"fmp": 0.0, "yahoo": 0.0}   # providers known to refuse, until this time          # consensus moves slowly; a week-old copy beats none


def fetch_estimates(ticker: str, fy_end: str | None = None) -> dict:
    """{"rows": [...]} or {"reason": "..."}; cached 12 h (failures 10 min).
    FMP first, then Yahoo, then Nasdaq; the last good answer is kept in the
    database for a week so a rate-limited provider doesn't blank the row."""
    hit = _EST.get(ticker)
    if hit and time.time() - hit[0] < (_EST_TTL if hit[1].get("rows") else _EST_FAIL_TTL):
        return hit[1]
    reasons = []
    value = None
    if time.time() < _SKIP["fmp"]:
        reasons.append("FMP: your plan does not include this data")
    else:
        try:
            from quarter_fmp import _get_detail
            data, reason = _get_detail("analyst-estimates", {"period": "annual", "limit": 10}, ticker)
            if data and not reason:
                value = {"rows": data}
            else:
                reasons.append(f"FMP: {reason or 'no estimates'}")
                if reason and "plan" in reason:
                    _SKIP["fmp"] = time.time() + 86400    # a plan limit won't change by the next stock
        except Exception as exc:
            reasons.append(f"FMP: unavailable ({type(exc).__name__})")
    # Nasdaq before Yahoo: it answers from the server; Yahoo rate-limits
    # shared cloud addresses and each refusal cost a retry.
    for name, fn in (("Nasdaq", lambda: nasdaq_estimates(ticker)),
                     ("Yahoo", lambda: yahoo_estimates(ticker, fy_end=fy_end))):
        if value:
            break
        if name == "Yahoo" and time.time() < _SKIP["yahoo"]:
            reasons.append("Yahoo: rate-limited")
            continue
        got = fn()
        if name == "Yahoo" and got.get("reason") == "rate-limited":
            _SKIP["yahoo"] = time.time() + 900
        if got.get("rows"):
            value = got
        else:
            reasons.append(f"{name}: {got.get('reason')}")
    key = f"estimates:{ticker}"
    if value:
        _store_put(key, value)
    else:
        saved = _store_get(key, _EST_STORE_AGE)
        value = saved if saved and saved.get("rows") else {"reason": "; ".join(reasons)}
    if len(_EST) > 500:
        _EST.clear()
    _EST[ticker] = (time.time(), value)
    return value


def _yahoo_ticker(symbol):
    import yfinance as yf
    return yf.Ticker(symbol)


def _cell(df, row, col):
    try:
        v = float(df.loc[row, col])
    except Exception:
        return None
    return None if v != v else v


def _plus_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:            # 29 February
        return d + timedelta(days=365 * n)


def yahoo_estimates(ticker: str, yt=None, fy_end: str | None = None, sleep=time.sleep) -> dict:
    """Yahoo consensus for this fiscal year ("0y") and next ("+1y"), shaped
    like FMP's analyst-estimates rows so forward_method reads either.
    fy_end: the last reported fiscal year end (from the filings), which
    saves the extra Yahoo call that tripped its rate limit."""
    eps = rev = None
    for attempt in range(2):
        try:
            t = yt or _yahoo_ticker(ticker)
            eps = t.earnings_estimate
            break
        except Exception as exc:
            if "RateLimit" in type(exc).__name__ and attempt == 0:
                sleep(2.0)
                continue
            return {"reason": "rate-limited" if "RateLimit" in type(exc).__name__
                    else f"unavailable ({type(exc).__name__})"}
    if eps is None or getattr(eps, "empty", True):
        return {"reason": "no estimates"}
    try:
        rev = t.revenue_estimate
    except Exception:
        rev = None
    base = None
    if fy_end:
        try:
            base = _plus_years(datetime.strptime(str(fy_end)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc), 1)
        except ValueError:
            base = None
    if base is None:
        try:
            info = t.info or {}
        except Exception:
            info = {}
        for key, add_years in (("nextFiscalYearEnd", 0), ("lastFiscalYearEnd", 1)):
            ts = info.get(key)
            if isinstance(ts, (int, float)) and ts > 0:
                base = _plus_years(datetime.fromtimestamp(ts, tz=timezone.utc), add_years)
                break
    if base is None:
        return {"reason": "fiscal year end unknown"}
    rows = []
    for i, period in enumerate(("0y", "+1y")):
        e = _cell(eps, period, "avg")
        if e is None:
            continue
        r = _cell(rev, period, "avg") if rev is not None and not getattr(rev, "empty", True) else None
        n = _cell(eps, period, "numberOfAnalysts")
        rows.append({"date": _plus_years(base, i).strftime("%Y-%m-%d"),
                     "epsAvg": e, "revenueAvg": r,
                     "numAnalystsEps": int(n) if n is not None else None})
    if len(rows) < 2:
        return {"reason": "estimates don't reach two fiscal years ahead"}
    return {"rows": rows, "source": "Yahoo consensus"}


def parse_nasdaq_forecast(payload) -> list[dict]:
    """Nasdaq's earnings-forecast JSON → FMP-shaped rows. Fiscal ends come as
    "Oct 2026"; the row is dated the last day of that month."""
    import calendar
    rows = (((payload or {}).get("data") or {}).get("yearlyForecast") or {}).get("rows") or []
    out = []
    for r in rows:
        try:
            when = datetime.strptime(str(r.get("fiscalEnd", "")).strip(), "%b %Y")
            eps = float(str(r.get("consensusEPSForecast")).replace("$", "").replace(",", ""))
        except (TypeError, ValueError):
            continue
        last = calendar.monthrange(when.year, when.month)[1]
        n = r.get("noOfEstimates")
        try:
            n = int(n)
        except (TypeError, ValueError):
            n = None
        out.append({"date": f"{when.year:04d}-{when.month:02d}-{last:02d}", "epsAvg": eps,
                    "revenueAvg": None, "numAnalystsEps": n})
    return out


def nasdaq_estimates(ticker: str, get=None) -> dict:
    """Nasdaq's public analyst forecast (no key)."""
    try:
        if get is None:
            import requests
            get = requests.get
        resp = get(f"https://api.nasdaq.com/api/analyst/{ticker}/earnings-forecast",
                   headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                            "Accept": "application/json, text/plain, */*",
                            "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"},
                   timeout=8)
        if getattr(resp, "status_code", 200) != 200:
            return {"reason": f"HTTP {resp.status_code}"}
        rows = parse_nasdaq_forecast(resp.json())
    except Exception as exc:
        return {"reason": f"unavailable ({type(exc).__name__})"}
    if len(rows) < 2:
        return {"reason": "no estimates"}
    return {"rows": rows, "source": "Nasdaq consensus"}


# --- 5. Scorecard -------------------------------------------------------------------

def _monthly(bars: dict | None) -> list[tuple[datetime, float]]:
    """(month end, close), one per calendar month, from daily or monthly bars."""
    out: dict = {}
    for t, c in zip((bars or {}).get("timestamps") or [], (bars or {}).get("closes") or []):
        if not c or not t:
            continue
        d = datetime.fromtimestamp(t, timezone.utc)
        out[(d.year, d.month)] = (d, float(c))
    return [out[k] for k in sorted(out)]


def scorecard(data: dict, bars: dict | None, shares: float | None, basis_key: str = "earnings") -> dict:
    """Replay both zone methods month by month and measure the next 6 and 12
    months, against simply buying every month (the baseline).

    No look-ahead: each month uses only annual reports public by then (75
    days after year end) and only the multiples seen up to that month.
    Prices are split-adjusted, so per-share figures use today's share count.
    """
    months = _monthly(bars)
    hist = [r for r in (data.get("history") or []) if isinstance(r, dict) and r.get("period_end")]
    if len(months) < 36 or len(hist) < 2 or not shares:
        return {"available": False,
                "reason": "Needs about 3 years of prices and 2+ annual reports."}
    rows = []
    for r in hist:
        try:
            end = datetime.strptime(str(r["period_end"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        rows.append({"end": end, "revenue": r.get("revenue_num"), "net_income": r.get("net_income_num"),
                     "fcf": r.get("fcf_num")})
    rows.sort(key=lambda r: r["end"], reverse=True)
    field = "fcf" if basis_key == "fcf" else "net_income"
    lag = timedelta(days=th.FILING_LAG_DAYS)
    seen: list[float] = []
    samples = []                                  # {date, close, hz, mz, r6, r12}
    for i, (d, c) in enumerate(months):
        known = [r for r in rows if r["end"] + lag <= d]
        if not known:
            continue
        v = known[0].get(field)
        mult = c / (v / shares) if isinstance(v, (int, float)) and v > 0 else None
        hz = None
        if mult:
            if len(seen) >= 24:
                q15, q50, q85 = _q(seen, .15), _q(seen, .50), _q(seen, .85)
                hz = "load" if mult <= q15 else "accumulate" if mult <= q50 else "fair" if mult <= q85 else "pricey"
            seen.append(mult)
        mz = None
        if len(known) >= 2:
            g = th._revenue_cagr(known)
            power, basis = th._earnings_power(known, g)
            if power and not basis.startswith("sales"):
                m = th._base_multiple(g)
                base = power * (1 + g) * m / shares
                bull = power * (1 + g + th._SCENARIO_G_ADJ["bull"]) * m * th._SCENARIO_MULT["bull"] / shares
                mz = th.zone_for(c, base, bull)
        r6 = months[i + 6][1] / c - 1 if i + 6 < len(months) else None
        r12 = months[i + 12][1] / c - 1 if i + 12 < len(months) else None
        samples.append({"date": d, "hz": hz, "mz": mz, "r6": r6, "r12": r12})
    base12 = [s["r12"] for s in samples if s["r12"] is not None]
    base6 = [s["r6"] for s in samples if s["r6"] is not None]
    if len(base12) < 12:
        return {"available": False, "reason": "Not enough months with a full year after them yet."}
    avg = lambda xs: sum(xs) / len(xs) if xs else None
    baseline = {"avg6": avg(base6), "avg12": avg(base12),
                "hit12": sum(1 for x in base12 if x > 0) / len(base12), "months": len(base12)}

    def stats(key, zones):
        s = [x for x in samples if x[key] in zones]
        r12 = [x["r12"] for x in s if x["r12"] is not None]
        r6 = [x["r6"] for x in s if x["r6"] is not None]
        return {"months": len(r12), "avg6": avg(r6), "avg12": avg(r12),
                "hit12": (sum(1 for x in r12 if x > 0) / len(r12)) if r12 else None,
                "last": max((x["date"] for x in s), default=None)}

    methods = []
    for key, mk, label in (("history", "hz", "Own-history zones"), ("model", "mz", "Cash-flow model zones")):
        ever = sum(1 for s in samples if s[mk])
        if ever < 12:
            methods.append({"key": key, "label": label, "available": False,
                            "reason": "Too few months with the data this method needs."})
            continue
        buy, load = stats(mk, ("load", "accumulate")), stats(mk, ("load",))
        edge = buy["avg12"] - baseline["avg12"] if buy["avg12"] is not None else None
        if buy["months"] < MIN_SIGNALS:
            grade, text = "thin", f"Only {buy['months']} buy-zone month{'s' if buy['months'] != 1 else ''} with a year after — too few to judge."
        elif edge > EDGE_PTS:
            grade, text = "worked", f"Buy-zone months beat buying every month by {edge * 100:.0f} points over the next year."
        elif edge < -EDGE_PTS:
            grade, text = "failed", f"Buy-zone months did WORSE than buying every month ({edge * 100:+.0f} points). Trust this method less here."
        else:
            grade, text = "even", "Buy-zone months did about the same as buying every month."
        f = lambda x: f"{x * 100:+.0f}%" if x is not None else "—"
        h = lambda x: f"{x * 100:.0f}%" if x is not None else "—"
        methods.append({"key": key, "label": label, "available": True, "grade": grade, "text": text,
                        "edge": edge, "edge_fmt": f(edge),
                        "buy": dict(buy, avg6_fmt=f(buy["avg6"]), avg12_fmt=f(buy["avg12"]), hit12_fmt=h(buy["hit12"])),
                        "load": dict(load, avg6_fmt=f(load["avg6"]), avg12_fmt=f(load["avg12"]), hit12_fmt=h(load["hit12"]),
                                     last_fmt=load["last"].strftime("%b %Y") if load["last"] else "")})
    first = samples[0]["date"].strftime("%b %Y")
    last = next((s["date"] for s in reversed(samples) if s["r12"] is not None), samples[-1]["date"]).strftime("%b %Y")
    return {"available": True, "methods": methods, "first": first, "last": last,
            "baseline": dict(baseline, avg6_fmt=f"{baseline['avg6'] * 100:+.0f}%" if baseline["avg6"] is not None else "—",
                             avg12_fmt=f"{baseline['avg12'] * 100:+.0f}%", hit12_fmt=f"{baseline['hit12'] * 100:.0f}%")}


# --- 6. Putting it together ----------------------------------------------------------

def tranches(price: float, accum_top: float, load_top: float, zones: list[dict]) -> list[dict]:
    """Starter / Add / Load, each on the strongest support inside its band;
    the value level itself when no chart support sits there."""
    def best(lo, hi):
        cands = [z for z in zones if lo < z["mid"] <= hi]
        return max(cands, key=lambda z: (z["strength"], z["mid"])) if cands else None

    in_zone = price <= accum_top
    if price <= load_top:                           # already deep value: today, then the next two supports down
        below = [z for z in zones if z["mid"] < price * 0.98]
        s2 = max([z for z in below if z["mid"] >= price * 0.85], key=lambda z: (z["strength"], z["mid"]), default=None)
        s3 = max([z for z in below if price * DEEP_FLOOR <= z["mid"] < (s2["mid"] if s2 else price * 0.85) * (1 - CLUSTER_PCT * 2)],
                 key=lambda z: (z["strength"], z["mid"]), default=None)
        mk = lambda label, w, z, lv, why: {"label": label, "weight_pct": f"{w * 100:.0f}%",
                                           "level": z["mid"] if z else lv, "range_fmt": z["range_fmt"] if z else _fmt(lv),
                                           "why": z["why"] if z else why, "support": bool(z),
                                           "strength": z["strength"] if z else 0, "pct_fmt": _pct(z["mid"] if z else lv, price)}
        return [mk("Starter", TRANCHE_WEIGHTS[0], None, price, "Today's price — already in the load zone"),
                mk("Add", TRANCHE_WEIGHTS[1], s2, price * 0.92, "8% under today — no chart support here yet"),
                mk("Third buy", TRANCHE_WEIGHTS[2], s3, price * 0.85, "15% under today — no chart support here yet")]
    top = min(price, accum_top)
    lt = min(load_top, top)
    starter = best(lt, top)
    add_hi = (starter["mid"] * (1 - CLUSTER_PCT * 2)) if starter else (top + lt) / 2
    add = best(lt, add_hi) if add_hi > lt else None
    load = best(lt * LOAD_FLOOR, lt)

    def step(label, weight, z, fallback, why_none):
        if z:
            lv, rng, why, sup = z["mid"], z["range_fmt"], z["why"], True
        else:
            lv, rng, sup, why = fallback, _fmt(fallback), False, why_none
        return {"label": label, "weight_pct": f"{weight * 100:.0f}%", "level": lv, "range_fmt": rng,
                "why": why, "support": sup, "strength": z["strength"] if z else 0,
                "pct_fmt": _pct(lv, price)}
    starter_why = ("Today's price — already in the buy zone; no stronger support between here and the load zone"
                   if in_zone else "Top of the buy zone — no chart support here yet; set an alert")
    return [step("Starter", TRANCHE_WEIGHTS[0], starter, top, starter_why),
            step("Add", TRANCHE_WEIGHTS[1], add, (top + lt) / 2, "Halfway to the load zone — no chart support here yet"),
            step("Third buy", TRANCHE_WEIGHTS[2], load, lt,
                 "Load-zone level — no chart support here yet; set an alert" if lt < price else
                 "Today's price — already in the load zone")]


def _trusted(method: dict, card: dict) -> bool:
    """A method whose own replay failed for this stock doesn't vote."""
    for m in (card or {}).get("methods") or []:
        if m["key"] == method["key"] and m.get("available") and m.get("grade") == "failed":
            return False
    return True


METHODS_STORE_AGE = 2 * 86400


def remember_methods(ticker: str, methods: list[dict], card: dict | None = None) -> None:
    """Save each method's fair value so the report card's confidence reads the
    same methods this card shows (it used to count two and say "only one")."""
    keep = [{"key": m["key"], "label": m["label"], "fair": m["fair"],
             "usable": bool(m["usable"] and _trusted(m, card or {})), "note": m.get("note") or "",
             "detail": m.get("detail"), "source": ("FMP analyst consensus" if m["key"] == "forward" else
                 "Peer multiples" if m["key"] == "peers" else "Historical prices and filing-based fundamentals")}
            for m in methods if not m.get("pending")]
    _store_put(f"bp_methods:{ticker}", keep)


def cached_methods(ticker: str) -> list[dict] | None:
    return _store_get(f"bp_methods:{ticker}", METHODS_STORE_AGE)


def checklist(price, zone, methods, zones, trend, gate, card) -> list[dict]:
    voters = [m for m in methods if m["usable"] and _trusted(m, card)]
    cheap = [m for m in voters if price <= m["fair"]]
    pending = any(m["pending"] for m in methods)
    near = next((z for z in zones if z["strength"] >= 2 and z["lo"] * 0.995 <= price <= z["hi"] * (1 + AT_SUPPORT_PCT)), None)
    items = [
        {"key": "value", "label": "Cheap on 2+ methods",
         "ok": len(cheap) >= 2, "pending": pending and len(cheap) < 2,
         "detail": (f"{len(cheap)} of {len(voters)} methods say under fair value"
                    + (f" ({', '.join(m['label'] for m in cheap)})" if cheap else "")
                    + (" · more loading" if pending else ""))},
        {"key": "support", "label": "At real support",
         "ok": near is not None,
         "detail": (f"{near['range_fmt']} · {near['why']}" if near else
                    "Not within 3% of a level buyers have defended")},
        {"key": "confirm", "label": "Daily chart turning up",
         "ok": bool(trend.get("confirmed")),
         "detail": f"{trend.get('score', 0)} of 4 trend checks" if trend.get("available") else "Not enough chart history"},
        {"key": "market", "label": "Market not risk-off",
         "ok": bool(gate and gate.get("available") and gate.get("env") != "risk-off"),
         "pending": gate is None,
         "detail": ("Loading SPY, QQQ, VIX, DXY…" if gate is None else
                    f"{gate.get('label', '—')} · {gate.get('text', '')}" if gate.get("available") else gate.get("text", ""))},
    ]
    return items


def build(th_out: dict, data: dict, bars: dict | None, long_bars: dict | None = None,
          estimates: dict | None = None, peers: dict | None = None, gate: dict | None = None) -> dict:
    """The buy-price card. estimates / peers / gate None = still loading
    (the page fetches them after it paints). Never raises."""
    try:
        return _build(th_out, data, bars, long_bars, estimates, peers, gate)
    except Exception as exc:
        logger.exception("buy price failed for %s", (th_out or {}).get("ticker"))
        return {"available": False, "reason": str(exc)}


def _build(th_out, data, bars, long_bars, estimates, peers, gate):
    v = (th_out or {}).get("value") or {}
    t = (th_out or {}).get("targets") or {}
    price = (th_out or {}).get("price")
    if not v.get("available") or not price:
        return {"available": False, "reason": "No live price or valuation for this stock right now."}
    z = v["zones"]
    accum_top, load_top, zone = z["accum_top"], z["load_top"], z["current"]
    methods = [model_method(t, v.get("anchor")), history_method(v.get("history"), price),
               forward_method(estimates, price), peers_method(peers, price, t.get("growth"))]
    card = scorecard(data, long_bars or bars, t.get("shares"), t.get("basis_key") or "earnings")
    sup = support_zones(bars, price)
    trend = v.get("trend") or {}
    steps = tranches(price, accum_top, load_top, sup)
    items = checklist(price, zone, methods, sup, trend, gate, card)
    ok = {i["key"]: i["ok"] for i in items}
    met = sum(1 for i in items if i["ok"])

    voters = [m for m in methods if m["usable"] and _trusted(m, card)]
    fairs = sorted(m["fair"] for m in voters)
    consensus = th._median(fairs)
    spread = (fairs[-1] / fairs[0] - 1) if len(fairs) >= 2 and fairs[0] > 0 else None

    s1 = steps[0]
    split = (v.get("signal") or {}).get("key") == "split"
    if split and zone in ("load", "accumulate"):
        tone, title = "fair", "Starter size at most — the methods disagree"
        text = ((v.get("signal") or {}).get("text") or
                "The valuation methods disagree badly, so the discount is uncertain.")
    elif zone == "load" and met == 4:
        tone, title = "load", "All four timing checks pass"
        text = "Deep in the load zone, cheap on several methods, at support, chart turning, market OK. All four checks pass."
    elif zone in ("load", "accumulate") and ok["confirm"] and ok["value"]:
        tone, title = "accum", "Buy"
        text = "In the buy zone, cheap on 2+ methods and the daily chart is turning up. A starter buy here fits the plan."
    elif zone in ("load", "accumulate"):
        tone, title = "accum", "In the buy zone — wait for the turn"
        text = "The price is in the buy zone, but not every check passes yet. Set alerts at the levels below; scale in only on confirmation."
    else:
        tone, title = ("fair" if zone == "fair" else "pricey"), f"Wait — first buy {s1['range_fmt']}"
        text = f"Above the buy zone. The first buy is {s1['range_fmt']} ({s1['pct_fmt']} from here){'' if s1['support'] else ', where no chart support has formed yet'}."
    first = f"Buy now {s1['range_fmt']}" if abs(s1["level"] / price - 1) < 0.001 else f"Buy {s1['range_fmt']}"
    answer = f"{first} · add {steps[1]['range_fmt']} · third buy {steps[2]['range_fmt']}"
    # The buy-targets card won't call a buy when valuation confidence is Low;
    # this card must not either (same confidence rule, same methods).
    confidence = None
    if not (estimates is None or peers is None):
        try:
            import report_card
            zone_like = {"price": price, "accum_top": accum_top,
                         "earnings_trough": v.get("earnings_trough") or t.get("earnings_trough"),
                         "fcf_surge": t.get("fcf_surge"), "tax_adjusted": t.get("tax_adjusted"),
                         "cyclical": bool(t.get("cyclical_note"))}
            confidence = report_card.price_confidence(zone_like, data, None, methods)
        except Exception:
            logger.debug("buy price confidence failed", exc_info=True)
    research_only = (confidence or {}).get("level") in ("low", "insufficient")
    if research_only:
        tone, title = "fair", "Research levels only — valuation confidence is Low"
        text = ("These are where the tranches would sit, not buy signals: "
                + "; ".join((confidence.get("reasons") or [])[:3]) + ".")
        answer = f"Research levels {s1['range_fmt']} · {steps[1]['range_fmt']} · {steps[2]['range_fmt']}"
    if not (estimates is None or peers is None):
        remember_methods(th_out["ticker"], methods, card)
    import dollar_value
    dollar = dollar_value.card(price, accum_top, methods, (data or {}).get("valuation"),
                               (gate or {}).get("treasury_10y"))
    return {"available": True, "ticker": th_out["ticker"], "price": price, "price_fmt": _fmt(price),
            "zone": zone, "method": ((v.get("model") or {}).get("method") or ("history" if v.get("anchor") else "model")),
            "tone": tone, "title": title, "text": text, "answer": answer,
            "research_only": research_only, "confidence": confidence,
            "steps": steps, "checks": items, "met": met,
            "methods": methods, "consensus": consensus, "consensus_fmt": _fmt(consensus) if consensus else "—",
            "spread": spread, "range_fmt": f"{_fmt(fairs[0])} – {_fmt(fairs[-1])}" if len(fairs) >= 2 else "",
            "voters": len(voters), "supports": sup[:6], "scorecard": card, "gate": gate, "dollar": dollar,
            "pending": estimates is None or peers is None or gate is None}
