"""How realistic is it for a stock to fall to each of the user's buy targets?

All arithmetic on the stock's own split-adjusted daily closes. Nothing is
estimated by AI, and a figure that the history cannot support is reported as
insufficient data, never filled in.

Two independent estimates are shown for each target and horizon:

* **Historical frequency** - of every past start day, in what share did the
  price touch a level this far below the start within the horizon? Start days
  overlap, so the effective number of independent windows is about
  ``history / horizon``; that count is shown next to the share.
* **Model range** - the probability that a geometric Brownian motion touches
  the level within the horizon (the standard first-passage formula), across a
  range of volatility estimates (last year, whole history) and two drifts
  (none, and the stock's own long-run drift when positive). The range is the
  honest output; the formula assumes constant volatility and no jumps, so a
  crash can be likelier than shown.

Neither is a forecast. Dividends are not in the closes.
"""
from __future__ import annotations

import math
from statistics import NormalDist

TRADING_DAYS = 252
HORIZONS = (12, 24, 36)                 # months
MIN_RETURNS_VOL = TRADING_DAYS          # one year for a volatility estimate
MIN_RETURNS_MODEL = 2 * TRADING_DAYS    # two years before any model range is shown
MIN_EXTRA_WINDOW = 2 * TRADING_DAYS     # frequency needs this many start days beyond one horizon
DRIFT_CAP = 0.25
_N = NormalDist()


def _clean(bars):
    """Dated closes with dates, highs and lows, oldest first; bad rows dropped."""
    if not bars:
        return []
    ts, closes = bars.get("timestamps") or [], bars.get("closes") or []
    highs, lows = bars.get("highs") or [], bars.get("lows") or []
    out = []
    for i in range(min(len(ts), len(closes))):
        c = closes[i]
        t = ts[i]
        if not isinstance(c, (int, float)) or c != c or c <= 0 or not t or not 0 < t < 4_000_000_000:
            continue
        hi = highs[i] if i < len(highs) and isinstance(highs[i], (int, float)) and highs[i] > 0 else c
        lo = lows[i] if i < len(lows) and isinstance(lows[i], (int, float)) and lows[i] > 0 else c
        out.append((t, float(c), float(hi), float(lo)))
    out.sort(key=lambda r: r[0])
    return out


def _date(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def volatility(closes, days=None):
    """Annualised standard deviation of daily log returns (None below a year of data)."""
    c = closes[-(days + 1):] if days else closes
    rets = [math.log(b / a) for a, b in zip(c, c[1:]) if a > 0 and b > 0]
    if len(rets) < MIN_RETURNS_VOL:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var * TRADING_DAYS)


def max_drawdown(rows):
    """Largest peak-to-trough fall in the closes, with the dates."""
    peak, peak_t, worst, w_peak, w_trough = None, None, 0.0, None, None
    for t, c, _, _ in rows:
        if peak is None or c > peak:
            peak, peak_t = c, t
        dd = c / peak - 1
        if dd < worst:
            worst, w_peak, w_trough = dd, peak_t, t
    return {"depth": worst, "peak": _date(w_peak), "trough": _date(w_trough)} if w_peak else None


def first_passage(spot, barrier, years, sigma, log_drift):
    """P(price touches ``barrier`` below ``spot`` within ``years``), GBM, drift in log terms."""
    if not (spot > 0 and 0 < barrier < spot and years > 0 and sigma and sigma > 0):
        return None
    b = math.log(barrier / spot)
    s = sigma * math.sqrt(years)
    nu = log_drift
    p = _N.cdf((b - nu * years) / s) + math.exp(2 * nu * b / sigma ** 2) * _N.cdf((b + nu * years) / s)
    return min(1.0, max(0.0, p))


def touch_frequency(closes, drop, months):
    """Share of start days after which the close fell at least ``drop`` within ``months``.

    Returns (share, windows, independent) or None when the history is too short."""
    h = round(months / 12 * TRADING_DAYS)
    n = len(closes)
    starts = n - h
    if starts < MIN_EXTRA_WINDOW:
        return None
    hits = 0
    # Running minimum over the window via a monotone deque keeps this linear.
    from collections import deque
    dq = deque()
    # window for start i covers closes[i+1 : i+h+1]
    for j in range(1, h + 1):
        while dq and closes[dq[-1]] >= closes[j]:
            dq.pop()
        dq.append(j)
    for i in range(starts):
        while dq and dq[0] <= i:
            dq.popleft()
        if closes[dq[0]] <= closes[i] * (1 - drop):
            hits += 1
        nxt = i + h + 1
        if nxt < n:
            while dq and closes[dq[-1]] >= closes[nxt]:
                dq.pop()
            dq.append(nxt)
    return hits / starts, starts, max(1, round(starts / h))


SPLIT_RATIOS = (3, 4, 5, 6, 8, 10, 15, 20, 25, 50)


def split_suspect(rows, price):
    """A message when the closes look unadjusted for a stock split, else None.

    A split-adjusted series has no one-day collapse to exactly 1/k of the prior close. A raw one does, and it would
    show up as a fake 90% fall (KLAC split 10-for-1 on 2026-06-12). Likewise a latest close that is nowhere near
    today's price means the two are on different share bases. Either way the honest answer is no answer.
    """
    for (t0, c0, *_), (t1, c1, *_) in zip(rows, rows[1:]):
        ratio = c1 / c0
        for k in SPLIT_RATIOS:
            if abs(ratio - 1 / k) <= 0.03 / k or abs(ratio - k) <= 0.03 * k:
                return (f"the price history has a one-day move of about {k}x on {_date(t1)} that looks like an unadjusted "
                        f"stock split")
    if price and not 0.5 <= price / rows[-1][1] <= 2.0:
        return "the latest close in the price history is far from today's price (a different share basis?)"
    return None


def analyse(bars, price, targets, *, today=None):
    """Reachability of every target below ``price``.

    ``targets``: {key: {"label": str, "price": float}}. Returns a payload with
    the history facts and one block per target; ``available`` is False with a
    reason when no usable history exists.
    """
    rows = _clean(bars)
    if not price or price <= 0:
        return {"available": False, "reason": "A current price is needed."}
    if len(rows) < MIN_RETURNS_VOL + 1:
        return {"available": False,
                "reason": "Insufficient data: under a year of daily price history is available."}
    suspect = split_suspect(rows, price)
    if suspect:
        return {"available": False, "reason": "Insufficient data: " + suspect + ". Reachability is withheld rather than shown wrong."}
    closes = [r[1] for r in rows]
    last_ts = rows[-1][0]
    year = [r for r in rows if r[0] >= last_ts - 365 * 86400]
    hi52, lo52 = max(r[2] for r in year), min(r[3] for r in year)
    vol_1y, vol_all = volatility(closes, TRADING_DAYS), volatility(closes)
    years_of_data = (rows[-1][0] - rows[0][0]) / (365.25 * 86400)
    rets = len(closes) - 1
    log_drift_all = None
    if rets >= MIN_RETURNS_MODEL:
        log_drift_all = math.log(closes[-1] / closes[0]) / years_of_data
    facts = {
        "price": price, "high_52w": hi52, "low_52w": lo52,
        "from_high": price / hi52 - 1, "from_low": price / lo52 - 1,
        "vol_1y": vol_1y, "vol_all": vol_all, "years": round(years_of_data, 1),
        "drawdown": max_drawdown(rows), "as_of": _date(last_ts),
        "first_close": _date(rows[0][0]),
    }
    out = {"available": True, "facts": facts, "targets": [],
           "method": ("Historical frequency counts past start days whose close later fell at least as far within the "
                      "horizon (overlapping windows, so the independent count is shown). The model range is a "
                      "first-passage probability under constant volatility across the 1-year and full-history "
                      "estimates, with no drift and with the stock's own long-run drift. Neither is a forecast, and "
                      "dividends are not in the closes.")}
    for key, t in targets.items():
        tp = t.get("price")
        block = {"key": key, "label": t.get("label"), "price": tp}
        if not tp or tp <= 0:
            block.update(status="none", note="No price meets this target under the current assumptions.")
        elif tp >= price:
            block.update(status="reached", decline=0.0, note="The price is already at or below this target.")
        else:
            drop = 1 - tp / price
            block.update(status="below", decline=drop, horizons=[])
            sigmas = sorted(v for v in (vol_1y, vol_all) if v)
            for m in HORIZONS:
                row = {"months": m, "frequency": None, "model": None}
                f = touch_frequency(closes, drop, m)
                if f:
                    row["frequency"] = {"share": f[0], "windows": f[1], "independent": f[2]}
                if rets >= MIN_RETURNS_MODEL and sigmas:
                    cases = []
                    for s in sigmas:
                        cases.append(first_passage(price, tp, m / 12, s, -0.5 * s * s))     # price drift 0
                        if log_drift_all is not None and log_drift_all > 0:
                            cases.append(first_passage(price, tp, m / 12, s,
                                                       min(log_drift_all, DRIFT_CAP)))
                    cases = [c for c in cases if c is not None]
                    if cases:
                        row["model"] = {"low": min(cases), "high": max(cases)}
                row["insufficient"] = row["frequency"] is None and row["model"] is None
                block["horizons"].append(row)
        out["targets"].append(block)
    return out
