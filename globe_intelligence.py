"""Market data for the Command Center globe. All return frames use SPY sessions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from math import isfinite
from threading import Lock, Thread
from time import monotonic
from zoneinfo import ZoneInfo

from globe_sectors import SECTOR_NAMES

SECTORS = {t: n for t, n in SECTOR_NAMES.items() if t.startswith("XL")}
ETF_GROUPS = {
    "Benchmarks": {"SPY": "S&P 500", "QQQ": "Nasdaq-100", "DIA": "Dow Industrials",
                   "IWM": "Russell 2000", "RSP": "S&P 500 Equal Weight", "VTI": "U.S. Total Market"},
    "Industries & themes": {"SMH": "Semiconductors", "SOXX": "Semiconductors", "HACK": "Cybersecurity",
                            "CIBR": "Cybersecurity", "IGV": "Software", "XBI": "Biotechnology",
                            "KRE": "Regional Banks", "ITA": "Aerospace & Defense", "URA": "Uranium"},
    "International": {"VEA": "Developed Markets", "VWO": "Emerging Markets", "EWJ": "Japan", "FXI": "China"},
    "Bonds & commodities": {"TLT": "Long Treasuries", "IEF": "Intermediate Treasuries",
                            "HYG": "High-Yield Bonds", "GLD": "Gold", "SLV": "Silver", "USO": "Oil"},
}
INDUSTRY_SECTORS = dict.fromkeys(("SMH", "SOXX", "HACK", "CIBR", "IGV"), "XLK")
INDUSTRY_SECTORS.update(XBI="XLV", KRE="XLF", ITA="XLI", URA="XLE")
CATALOG = [{"symbol": t, "name": name, "group": group,
            "sector": t if t in SECTORS else INDUSTRY_SECTORS.get(t, "INDEX")}
           for group, funds in {"Sectors": SECTORS, **ETF_GROUPS}.items() for t, name in funds.items()]
SYMBOLS = tuple(row["symbol"] for row in CATALOG)
ET = ZoneInfo("America/New_York")
_CACHE = {}
_CHECKED = {}
_ATTEMPTED = {}
_LOCK = Lock()
_ACTIVE = False


def number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if isfinite(n) else None


def quote_rows(quotes, catalog=CATALOG):
    return [{**row, "price": number(q.get("price")), "change_pct": number(q.get("change_pct")),
             "source": q.get("source"), "as_of": q.get("epoch"), "session": q.get("ext") or "regular"}
            for row in catalog for q in (quotes.get(row["symbol"]) or {},)]


def daily_closes(symbol):
    from data_fetcher import _fetch_ohlcv_via_chart_api
    payload = _fetch_ohlcv_via_chart_api(symbol, range_str="1y") or {}
    today = datetime.now(ET).date()
    # A daily candle for the current session can still be forming.
    return {day.isoformat(): value for timestamp, close in zip(payload.get("timestamps", []), payload.get("closes", []))
            if (day := datetime.fromtimestamp(timestamp, ET).date()) < today and (value := number(close)) and value > 0}


def history(*, refresh=True):
    """Nonblocking read. A single bounded background batch warms missing series."""
    global _ACTIVE
    with _LOCK:
        now = monotonic()
        snapshot = {t: bars for t, bars in _CACHE.items() if now - _CHECKED[t] < 86400}
        if refresh and not _ACTIVE:
            missing = [t for t in ("SPY", *SECTORS)
                       if now - _ATTEMPTED.get(t, float("-inf")) >= (1800 if t in _CACHE else 90)]
            if missing:
                _ACTIVE = True
                Thread(target=_refresh, args=(missing,), daemon=True, name="globe-replay").start()
        return snapshot, _ACTIVE


def _refresh(symbols):
    global _ACTIVE
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for t, task in [(t, pool.submit(daily_closes, t)) for t in symbols]:
                try:
                    bars = task.result()
                except Exception:
                    bars = {}
                with _LOCK:
                    _ATTEMPTED[t] = monotonic()
                    if bars:
                        _CACHE[t] = bars
                        _CHECKED[t] = _ATTEMPTED[t]
    finally:
        with _LOCK:
            _ACTIVE = False


def replay(series, *, start=None, window="1m"):
    if window not in ("5d", "1m", "ytd", "high"):
        raise ValueError("Choose a supported replay window.")
    if start:
        start = date.fromisoformat(start).isoformat()
    benchmark = series.get("SPY", {})
    days = sorted(benchmark)
    if len(days) < 2:
        return {"frames": [], "start": None, "end": None}
    if start:
        if start < days[0] or start > days[-1]:
            raise ValueError("Choose a date within the available replay history.")
        anchor = next(d for d in days if d >= start)
    elif window == "high":
        anchor = max(reversed(days), key=benchmark.get)
    elif window == "ytd":
        anchor = next((d for d in reversed(days) if d[:4] != days[-1][:4]), days[0])
    else:
        anchor = days[-min(len(days), 6 if window == "5d" else 22)]
    frames = []
    for day in days[days.index(anchor):]:
        rows = {}
        for t in ("SPY", *SECTORS):
            bars = series.get(t, {})
            if (base := bars.get(anchor)) and (close := bars.get(day)):
                rows[t] = {"price": round(close, 4), "change_pct": round(100 * (close / base - 1), 2)}
        frames.append({"date": day, "rows": rows})
    return {"frames": frames, "start": anchor, "end": days[-1], "earliest": days[0],
            "source": "Yahoo Finance daily closes", "basis": "Price return, excluding dividends"}


def overlap(candidate, peer, positions, snapshots, total_value=None):
    """Known direct and indirect exposure, with observed weights as lower bounds."""
    def weights(ticker):
        return {r["ticker"]: r["weight_pct"] for r in snapshots.get(ticker, {}).get("constituents", [])}

    target, other = weights(candidate), weights(peer)
    indirect_values = {}
    for fund, value in positions.items():
        for ticker, weight in weights(fund).items():
            indirect_values[ticker] = indirect_values.get(ticker, 0) + value * weight / 100
    rows = []
    for ticker, weight in target.items():
        direct = positions.get(ticker, 0) if ticker not in snapshots else 0
        indirect = indirect_values.get(ticker, 0)
        shared = min(weight, other.get(ticker, 0))
        if direct or indirect or shared:
            rows.append({"ticker": ticker, "weight_pct": weight, "shared_pct": shared,
                         "direct_value": round(direct, 2), "indirect_value": round(indirect, 2),
                         "portfolio_pct": round(100 * (direct + indirect) / total_value, 2) if total_value else None})
    rows.sort(key=lambda r: (-r["weight_pct"], r["ticker"]))
    return {"rows": rows[:30], "shared_pct": round(sum(r["shared_pct"] for r in rows), 2) if target and other else None,
            "candidate": candidate, "peer": peer, "position_count": len(positions),
            "sources": {t: {k: s[k] for k in ("as_of", "source", "coverage_pct")} for t, s in snapshots.items()}}


# Funds the globe cannot pin stock-by-stock, with the plain reason. Shown instead of a bare "not available".
NO_STOCK_PINS = {
    **{t: "holds U.S. Treasury or corporate bonds, not stocks" for t in ("TLT", "IEF", "HYG")},
    "GLD": "holds physical gold, not stocks", "SLV": "holds physical silver, not stocks",
    "USO": "holds oil futures, not stocks",
    **{t: "holds stocks listed outside the U.S., and the globe pins U.S.-listed stocks only"
       for t in ("EWJ", "FXI", "VEA", "VWO")},
}


def no_holdings_reason(fund, configured, failed):
    """Honest one-line reason a fund shows no pins. Never implies data exists."""
    if fund in NO_STOCK_PINS:
        return f"{fund} {NO_STOCK_PINS[fund]}, so there is nothing to pin. Its price still moves on the globe."
    if configured and failed:
        return (f"{fund}'s issuer file could not be verified right now (missing, out of date or dated in the "
                "future), so no holdings are shown rather than guessed.")
    return f"No verified holdings feed is connected for {fund} yet, so none are shown rather than guessed."
