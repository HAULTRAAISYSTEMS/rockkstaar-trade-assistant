"""Single-symbol, long-only daily simulations with next-open fills."""
from datetime import datetime
from math import isfinite
from statistics import mean
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
STRATEGIES = {"breakout": "20-session breakout", "trend": "20 / 50-session trend"}
LOOKBACK = {"breakout": 21, "trend": 50}


def simulate(bars, strategy, capital, cost_bps, today, sessions):
    days = {}
    for timestamp, opening, closing in zip(bars.get("timestamps", []), bars.get("opens", []), bars.get("closes", [])):
        try:
            day = datetime.fromtimestamp(timestamp, ET).date()
            opening, closing = float(opening), float(closing)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if day < today and all(isfinite(price) and price > 0 for price in (opening, closing)):
            days[day] = opening, closing
    indexed = sorted(days.items())
    warm = LOOKBACK[strategy]
    start = max(warm, len(indexed) - sessions)
    if len(indexed) - start < 2:
        raise ValueError("There are too few completed daily bars for this strategy.")
    closes = [prices[1] for _, prices in indexed]
    rate = cost_bps / 10_000
    cash, shares = capital, 0.0
    costs, fills = 0.0, []
    curve, peak, drawdown = [], capital, 0.0
    baseline_shares = capital / (indexed[start][1][0] * (1 + rate))
    for index in range(start, len(indexed)):
        day, (opening, closing) = indexed[index]
        prior = closes[index - 1]
        previous = closes[max(0, index - 21):index - 1]
        if strategy == "trend":
            long_signal = mean(closes[index - 20:index]) > mean(closes[index - 50:index])
        else:
            long_signal = prior >= min(previous[-10:]) if shares else prior > max(previous)
        if long_signal and not shares:
            shares = cash / (opening * (1 + rate))
            costs += shares * opening * rate
            cash, side = 0.0, "Buy"
        elif not long_signal and shares:
            costs += shares * opening * rate
            cash, shares, side = shares * opening * (1 - rate), 0.0, "Sell"
        else:
            side = None
        if side:
            fills.append({"date": day.isoformat(), "side": side, "price": opening})
        equity = cash + shares * closing
        peak = max(peak, equity)
        drawdown = min(drawdown, 100 * (equity / peak - 1))
        curve.append({"date": day.isoformat(), "value": round(equity, 2),
                      "hold": round(baseline_shares * closing, 2)})
    return {"curve": curve, "fills": fills, "costs": costs,
            "return_pct": 100 * (curve[-1]["value"] / capital - 1),
            "hold_pct": 100 * (curve[-1]["hold"] / capital - 1), "drawdown": drawdown,
            "in_market": bool(shares)}
