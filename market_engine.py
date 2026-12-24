"""
market_engine.py — Market Regime, Sector Rotation & Relative Strength Engine

Provides market-wide intelligence for the Rockkstaar Trade Assistant:

  get_market_context()           → cached regime + sector strengths + VIX
  get_sector_for_ticker(ticker)  → (etf_symbol, sector_name)
  rs_score_intraday(stock_gap, qqq_gap) → int 1-100 (quick intraday RS)
  compute_rs_score_20d(ticker)   → int 1-100 (20-day RS vs QQQ, slower)

Market Regime:
  RISK_ON    — QQQ & SPY above 20 EMA, trending up, VIX calm
  NEUTRAL    — mixed signals
  CAUTION    — near EMA, elevated VIX, choppy
  RISK_OFF   — below EMAs, bearish structure
  NO_TRADE   — VIX extreme (>30)

Sector ETFs tracked:
  XLK, SMH, XLF, XLE, XLY, XLP, XLC, XLB, XLI, XLV, XLU, XLRE, IWM

All data cached with 60-minute TTL.
Data source: yfinance + Yahoo Finance chart API (no paid key required).
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_YF_AVAILABLE = False
try:
    import yfinance as yf
    _YF_AVAILABLE = True
except ImportError:
    pass

# ── Cache ──────────────────────────────────────────────────────────────────────

_cache_lock      = threading.Lock()
_market_cache:   dict = {}
_market_cache_at: Optional[datetime] = None
_CACHE_TTL_MIN   = 2           # VIX can move quickly, including before the cash open

_rs_cache: dict  = {}          # {ticker: (score, vs_qqq, fetched_at)}
_RS_TTL_MIN      = 120         # 2-hour RS cache (intraday drift is slow)

# Guards against spawning multiple concurrent background refreshes
_bg_refresh_lock    = threading.Lock()
_bg_refresh_active  = False

# ── Sector registry ────────────────────────────────────────────────────────────

SECTOR_ETFS: dict[str, str] = {
    "XLK":  "Technology",
    "SMH":  "Semiconductors",
    "XLF":  "Financials",
    "XLE":  "Energy",
    "XLY":  "Consumer Disc",
    "XLP":  "Consumer Staples",
    "XLC":  "Communication",
    "XLB":  "Materials",
    "XLI":  "Industrials",
    "XLV":  "Healthcare",
    "XLU":  "Utilities",
    "XLRE": "Real Estate",
    "IWM":  "Small Cap",
}

# Prebuilt ticker → sector ETF mapping (avoids extra yfinance calls)
_TICKER_SECTOR: dict[str, str] = {
    # Technology / AI / Software
    "NVDA": "XLK", "AMD":  "XLK", "MSFT": "XLK", "AAPL": "XLK",
    "META": "XLK", "GOOGL":"XLK", "GOOG": "XLK", "ORCL": "XLK",
    "CRM":  "XLK", "NOW":  "XLK", "ADBE": "XLK", "INTC": "SMH",
    "QCOM": "SMH", "TXN":  "SMH", "AVGO": "SMH", "MU":   "SMH",
    "MRVL": "SMH", "AMAT": "SMH", "LRCX": "SMH", "KLAC": "SMH",
    "ASML": "SMH", "ONTO": "SMH", "ACLS": "SMH",
    # AI / Cloud / Cybersecurity
    "PLTR": "XLK", "AI":   "XLK", "SOUN": "XLK", "BBAI": "XLK",
    "PATH": "XLK", "CRWD": "XLK", "PANW": "XLK", "ZS":   "XLK",
    "DDOG": "XLK", "NET":  "XLK", "SNOW": "XLK", "OKTA": "XLK",
    "GTLB": "XLK", "RDDT": "XLC", "PINS": "XLC",
    # Consumer / E-Commerce
    "AMZN": "XLY", "TSLA": "XLY", "NFLX": "XLC", "HD":   "XLY",
    "MCD":  "XLY", "SBUX": "XLY", "NKE":  "XLY", "TGT":  "XLY",
    "WMT":  "XLY", "COST": "XLY",
    # Financials / Crypto
    "JPM":  "XLF", "GS":   "XLF", "MS":   "XLF", "BAC":  "XLF",
    "WFC":  "XLF", "V":    "XLF", "MA":   "XLF", "COIN": "XLF",
    "HOOD": "XLF", "PYPL": "XLF", "SQ":   "XLF",
    # Healthcare / Biotech
    "LLY":  "XLV", "UNH":  "XLV", "JNJ":  "XLV", "ABBV": "XLV",
    "MRK":  "XLV", "PFE":  "XLV", "MRNA": "XLV", "BNTX": "XLV",
    # Energy
    "XOM":  "XLE", "CVX":  "XLE", "COP":  "XLE", "SLB":  "XLE",
    # Communication
    "GOOGL":"XLC", "META": "XLC", "DIS":  "XLC", "T":    "XLC",
}

_REFERENCE_TICKER_SECTOR = _TICKER_SECTOR.copy()

# yfinance sector → ETF symbol
_YF_SECTOR_MAP: dict[str, str] = {
    "Technology":             "XLK",
    "Communication Services": "XLC",
    "Consumer Cyclical":      "XLY",
    "Financial Services":     "XLF",
    "Healthcare":             "XLV",
    "Energy":                 "XLE",
    "Basic Materials":        "XLB",
    "Industrials":            "XLI",
    "Utilities":              "XLU",
    "Real Estate":            "XLRE",
    "Consumer Defensive":     "XLP",
    "Technology (Semis)":     "SMH",
}


# ── Public: ticker → sector ────────────────────────────────────────────────────


def _yahoo_sym(sym: str) -> str:
    """BRK.B → BRK-B: Yahoo spells US share classes with a dash, while the
    app, Schwab and Alpaca use a dot, so share-class tickers came back
    empty (the tape showed BRK.B —). Exchange suffixes such as SHOP.TO or
    BP.L are left alone."""
    import re as _re
    m = _re.fullmatch(r"([A-Z]{1,5})\.([A-DK])", (sym or "").upper())
    return f"{m.group(1)}-{m.group(2)}" if m else sym


def get_sector_for_ticker(ticker: str) -> tuple[str, str]:
    """
    Return (etf_symbol, sector_name) for a ticker.
    Uses built-in map only — never makes a blocking API call during a request.
    Returns ("", "") if unknown.
    """
    t = (ticker or "").upper().strip()
    etf = _TICKER_SECTOR.get(t)
    if etf:
        return etf, SECTOR_ETFS.get(etf, "")
    return "", ""


def get_sector_for_ticker_bg(ticker: str) -> tuple[str, str]:
    """
    Slow fallback: lookup sector via yfinance and cache result for the session.
    Call this ONLY from background threads, never from a request handler.
    """
    t = (ticker or "").upper().strip()
    etf = _TICKER_SECTOR.get(t)
    if etf:
        return etf, SECTOR_ETFS.get(etf, "")

    if _YF_AVAILABLE:
        try:
            info   = yf.Ticker(t).info
            sector = info.get("sector", "")
            etf    = _YF_SECTOR_MAP.get(sector, "")
            if etf:
                _TICKER_SECTOR[t] = etf
                return etf, SECTOR_ETFS.get(etf, sector)
        except Exception:
            pass

    return "", ""


# ── Intraday RS (fast — no API call) ─────────────────────────────────────────

def rs_score_intraday(stock_gap_pct: float | None, qqq_1d_pct: float | None) -> int:
    """
    Fast intraday RS score based on today's gap vs QQQ's move.

    Returns 1-100 where:
      >80 = RS leader (outperforming strongly)
      >65 = strong RS
      ~50 = in-line with market
      <35 = weak RS
      <20 = laggard
    """
    sg = stock_gap_pct or 0.0
    qg = qqq_1d_pct    or 0.0
    out_pct = sg - qg
    raw = 50 + out_pct * 7.5
    return max(1, min(100, round(raw)))


def rs_label(score: int) -> str:
    """Human-readable RS strength label."""
    if score >= 85:
        return "RS Leader"
    if score >= 70:
        return "Strong RS"
    if score >= 55:
        return "Above Avg"
    if score >= 40:
        return "Neutral RS"
    if score >= 25:
        return "Weak RS"
    return "RS Laggard"


def rs_css_class(score: int) -> str:
    """CSS class for the RS badge."""
    if score >= 80:
        return "rs-leader"
    if score >= 65:
        return "rs-strong"
    if score >= 45:
        return "rs-avg"
    if score >= 30:
        return "rs-weak"
    return "rs-laggard"


# ── Low-level price helpers ────────────────────────────────────────────────────

def _daily_closes(node: dict) -> list[float]:
    """Pure: one close per trading day from a Yahoo 1d chart, today included.

    Yahoo's daily chart does not always carry the latest session as a bar:
    after the evening session its last bar can come back with a null close
    (or not at all), and the bars before it were all we kept. Every caller
    reads the day's move as closes[-1] / closes[-2], so on Monday night the
    app showed Friday's move as Monday's. The chart's meta always knows the
    last regular-session price and when it printed; when that day is newer
    than the last bar, it is appended. Two bars for one day (Yahoo sometimes
    adds a live bar beside the daily one) collapse to the later.
    """
    from zoneinfo import ZoneInfo
    meta = node.get("meta") or {}
    closes = ((node.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    stamps = node.get("timestamp") or []
    if len(stamps) != len(closes):
        # No usable timestamps: the old behaviour, closes only.
        return [float(c) for c in closes if c is not None and c > 0]
    try:
        tz = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    except Exception:
        tz = ZoneInfo("America/New_York")
    days: list[tuple] = []
    for ts, c in zip(stamps, closes):
        if c is None or not c > 0 or not ts:
            continue
        d = datetime.fromtimestamp(int(ts), tz).date()
        if days and days[-1][0] == d:
            days[-1] = (d, float(c))
        else:
            days.append((d, float(c)))
    px, pt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if isinstance(px, (int, float)) and px > 0 and pt:
        last_day = datetime.fromtimestamp(int(pt), tz).date()
        if not days or last_day > days[-1][0]:
            days.append((last_day, float(px)))
    return [c for _d, c in days]


def _fetch_prices_chart(tickers: list[str], period: str = "60d") -> dict[str, list[float]]:
    """
    Fetch daily close prices via Yahoo Finance chart API — all tickers in parallel.
    Total wall-clock time is capped at ~12 s regardless of how many tickers are fetched.
    Returns {ticker: [close_prices]} (may be empty list on failure).
    """
    result: dict[str, list[float]] = {t: [] for t in tickers}
    if not tickers:
        return result

    try:
        import requests as _req
        from concurrent.futures import ThreadPoolExecutor, as_completed as _as_completed
    except ImportError:
        return result

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }

    def _fetch_one(ticker: str) -> tuple[str, list[float]]:
        for base in (
            "https://query1.finance.yahoo.com/v8/finance/chart",
            "https://query2.finance.yahoo.com/v8/finance/chart",
        ):
            try:
                url = f"{base}/{_yahoo_sym(ticker)}"
                r   = _req.get(
                    url,
                    params={"interval": "1d", "range": period},
                    headers=headers,
                    timeout=8,
                )
                if r.status_code != 200:
                    continue
                node = r.json()["chart"]["result"][0]
                prices = _daily_closes(node)
                if prices:
                    return ticker, prices
            except Exception as _e:
                logger.debug("market_engine chart fetch %s: %s", ticker, _e)
                continue
        return ticker, []

    workers = min(len(tickers), 10)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_fetch_one, t): t for t in tickers}
        try:
            for fut in _as_completed(futs, timeout=12):
                try:
                    ticker, prices = fut.result()
                    result[ticker] = prices
                except Exception as _e:
                    logger.debug("market_engine fetch_one result error: %s", _e)
        except Exception:
            pass  # timeout — return whatever we collected so far

    # Yahoo is the first choice but is often refused from a cloud host. For the
    # few symbols it left empty, ask the sources already on this account.
    missing = [t for t in tickers if not result.get(t)]
    if missing:
        days = _period_days(period)
        with ThreadPoolExecutor(max_workers=min(len(missing), 4)) as pool:
            for t, closes in zip(missing, pool.map(lambda x: _backup_daily_closes(x, days), missing)):
                if closes:
                    result[t] = closes
    return result


# Index symbols Yahoo spells with a caret, as Schwab spells them.
_SCHWAB_INDEX = {"^VIX": "$VIX"}


def _period_days(period: str) -> int:
    """'60d' -> 60, '1mo' -> 32, '2y' -> 740. 90 when unrecognised."""
    import re as _re
    m = _re.fullmatch(r"(\d+)(d|mo|y)", str(period or "").strip().lower())
    if not m:
        return 90
    n, unit = int(m.group(1)), m.group(2)
    return n if unit == "d" else n * 32 if unit == "mo" else n * 370


def _backup_daily_closes(ticker: str, days: int) -> list[float]:
    """Daily closes from Schwab (VIX) or Alpaca (liquid ETFs); [] if neither has it."""
    try:
        if ticker in _SCHWAB_INDEX:
            import schwab
            return schwab.fetch_daily_closes(_SCHWAB_INDEX[ticker], days)
        import market_data
        return market_data.daily_closes_fallback(ticker, days)
    except Exception as exc:
        logger.debug("backup daily closes %s: %s", ticker, exc)
        return []


def _fetch_vix_quote() -> dict:
    """Return Yahoo's current VIX quote rather than yesterday's daily close.

    A cache built before Cboe starts publishing the new session can contain the
    prior close for as long as the market-context TTL.  Yahoo's chart metadata
    exposes the current index value and its exchange timestamp even when the
    daily candle list has not caught up yet, so use that field for the live
    pulse and retain daily candles only for trend history.
    """
    try:
        import requests as _req

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        }
        for base in (
            "https://query1.finance.yahoo.com/v8/finance/chart",
            "https://query2.finance.yahoo.com/v8/finance/chart",
        ):
            try:
                response = _req.get(
                    f"{base}/^VIX",
                    params={"interval": "5m", "range": "5d"},
                    headers=headers,
                    timeout=8,
                )
                if response.status_code != 200:
                    continue
                node = response.json()["chart"]["result"][0]
                meta = node.get("meta") or {}
                level = meta.get("regularMarketPrice")
                stamp = meta.get("regularMarketTime")

                # Some Yahoo responses omit quote metadata while still
                # carrying fresh bars.  The newest valid close is equivalent.
                if level is None:
                    quote = (node.get("indicators") or {}).get("quote") or []
                    closes = quote[0].get("close", []) if quote else []
                    timestamps = node.get("timestamp") or []
                    valid = [(ts, close) for ts, close in zip(timestamps, closes)
                             if close is not None and float(close) > 0]
                    if valid:
                        stamp, level = valid[-1]

                level = float(level)
                if level <= 0:
                    continue
                as_of = None
                label = ""
                if stamp:
                    dt = datetime.fromtimestamp(float(stamp), tz=timezone.utc)
                    as_of = dt.isoformat()
                    label = dt.astimezone(ZoneInfo("America/New_York")).strftime(
                        "%I:%M %p ET"
                    ).lstrip("0")
                return {
                    "level": level,
                    "as_of": as_of,
                    "as_of_label": label,
                    "source": "Yahoo 5-minute VIX",
                }
            except Exception as exc:
                logger.debug("market_engine VIX quote fetch failed: %s", exc)
                continue
    except Exception as exc:
        logger.debug("market_engine VIX quote unavailable: %s", exc)
    return _schwab_vix_quote()


def _schwab_vix_quote() -> dict:
    """The VIX from Schwab's real-time index quote, in the same shape; {} if unavailable."""
    try:
        import schwab
        entry = (schwab.fetch_quotes(["$VIX"], fields="quote") or {}).get("$VIX")
        q = schwab.parse_quote_entry(entry) if entry else None
        if not q or not q.get("price"):
            return {}
        dt = datetime.fromtimestamp(q["epoch"], tz=timezone.utc)
        return {"level": float(q["price"]), "as_of": dt.isoformat(),
                "as_of_label": dt.astimezone(ZoneInfo("America/New_York")).strftime("%I:%M %p ET").lstrip("0"),
                "source": "Schwab VIX quote"}
    except Exception as exc:
        logger.debug("schwab VIX quote unavailable: %s", exc)
        return {}


def _pct_change(prices: list[float], lookback: int) -> Optional[float]:
    """% change over last `lookback` bars. None if insufficient data."""
    if not prices or len(prices) < lookback + 1:
        return None
    base = prices[-lookback - 1]
    if base == 0:
        return None
    return (prices[-1] - base) / base * 100


def _ema(prices: list[float], period: int) -> Optional[float]:
    """Exponential moving average. Returns the last EMA value."""
    if not prices or len(prices) < period:
        return None
    mult = 2 / (period + 1)
    ema  = sum(prices[:period]) / period
    for p in prices[period:]:
        ema = p * mult + ema * (1 - mult)
    return ema


# ── Market regime ──────────────────────────────────────────────────────────────

def _compute_regime(
    qqq: list[float],
    spy: list[float],
    vix: list[float],
) -> dict:
    """Derive market regime from index prices."""
    if not qqq or not spy:
        return _empty_regime()

    qqq_last  = qqq[-1]
    spy_last  = spy[-1]
    q_ema20   = _ema(qqq, min(20, len(qqq)))
    q_ema50   = _ema(qqq, min(50, len(qqq)))
    s_ema20   = _ema(spy, min(20, len(spy)))
    s_ema50   = _ema(spy, min(50, len(spy)))
    q_1d      = _pct_change(qqq, 1)
    s_1d      = _pct_change(spy, 1)
    q_5d      = _pct_change(qqq, 5)
    q_20d     = _pct_change(qqq, 20)
    vix_last  = vix[-1] if vix else None

    def _trend(last, ema20, ema50, chg):
        if ema20 and ema50 and last > ema20 > ema50 and (chg or 0) > 0:
            return "Bullish"
        if ema20 and ema50 and last < ema20 < ema50 and (chg or 0) < 0:
            return "Bearish"
        if ema20 and last > ema20:
            return "Above 20 EMA"
        if ema20 and last < ema20:
            return "Below 20 EMA"
        return "Neutral"

    qqq_trend = _trend(qqq_last, q_ema20, q_ema50, q_1d)
    spy_trend = _trend(spy_last, s_ema20, s_ema50, s_1d)

    vix_extreme  = vix_last is not None and vix_last > 30
    vix_elevated = vix_last is not None and vix_last > 20
    both_bull = "Bullish" in qqq_trend and "Bullish" in spy_trend
    both_bear = "Bearish" in qqq_trend and "Bearish" in spy_trend
    both_above = "Above" in qqq_trend or both_bull

    if vix_extreme:
        regime, label = "NO_TRADE", "No Trade — VIX Extreme"
        signal = f"VIX {vix_last:.0f} — too volatile for new entries"
    elif both_bull and not vix_elevated and (q_5d or 0) > 0:
        regime, label = "RISK_ON", "Risk-On"
        signal = "QQQ & SPY trending bullish — momentum environment"
    elif both_bear or ((q_1d or 0) < -1.0 and (s_1d or 0) < -0.8):
        regime, label = "RISK_OFF", "Risk-Off"
        signal = "Indices below EMAs — defensive posture required"
    elif vix_elevated or (not both_above and not both_bull):
        regime, label = "CAUTION", "Caution — Choppy"
        signal = f"Mixed signals{f', VIX {vix_last:.0f}' if vix_last else ''} — reduce size"
    elif both_above:
        regime, label = "RISK_ON", "Risk-On"
        signal = "Indices holding above 20 EMA — favorable for longs"
    else:
        regime, label = "NEUTRAL", "Neutral"
        signal = "Mixed market signals — be selective"

    return {
        "regime":       regime,
        "regime_label": label,
        "qqq_trend":    qqq_trend,
        "spy_trend":    spy_trend,
        "vix_level":    round(vix_last, 1) if vix_last else None,
        "qqq_1d_pct":   round(q_1d,  2) if q_1d  is not None else None,
        "spy_1d_pct":   round(s_1d,  2) if s_1d  is not None else None,
        "qqq_5d_pct":   round(q_5d,  2) if q_5d  is not None else None,
        "qqq_20d_pct":  round(q_20d, 2) if q_20d is not None else None,
        "signal":       signal,
        "longs_ok":     regime not in ("RISK_OFF", "NO_TRADE"),
        "shorts_ok":    regime not in ("RISK_ON",),
        "reduce_size":  regime == "CAUTION",
        "no_trade":     regime == "NO_TRADE",
    }


def _empty_regime() -> dict:
    # NOTE: regime "NEUTRAL" here is a placeholder so arithmetic consumers do
    # not have to special-case None — it is NOT a finding. `fallback` is what
    # says so, and anything that shows a conclusion to a reader must check it
    # (see context_is_real). Without it the command centre printed
    # "Regime · Neutral · longs OK" off an empty cache.
    return {
        "fallback":     True,
        "regime":       "NEUTRAL",
        "regime_label": "Neutral",
        "qqq_trend":    "Unknown",
        "spy_trend":    "Unknown",
        "vix_level":    None,
        "qqq_1d_pct":   None,
        "spy_1d_pct":   None,
        "qqq_5d_pct":   None,
        "qqq_20d_pct":  None,
        "signal":       "Market data unavailable",
        "longs_ok":     True,
        "shorts_ok":    True,
        "reduce_size":  False,
        "no_trade":     False,
    }


# ── Sector strengths ───────────────────────────────────────────────────────────

def _compute_sectors(prices: dict[str, list[float]]) -> list[dict]:
    """Rank sector ETFs by 1-day and 5-day performance."""
    sectors = []
    for etf, name in SECTOR_ETFS.items():
        px = prices.get(etf, [])
        if not px:
            continue
        chg_1d = _pct_change(px, 1)
        chg_5d = _pct_change(px, 5)
        ema20  = _ema(px, min(20, len(px)))
        last   = px[-1]
        above  = bool(ema20 and last > ema20)

        if chg_1d is None:
            continue

        if chg_1d >= 1.5 or (chg_1d >= 0.5 and above and (chg_5d or 0) > 2):
            strength = "leading"
        elif chg_1d >= 0.3:
            strength = "strong"
        elif chg_1d <= -1.5 or (chg_1d <= -0.5 and not above):
            strength = "weak"
        elif chg_1d <= -0.3:
            strength = "lagging"
        else:
            strength = "neutral"

        sectors.append({
            "etf":        etf,
            "name":       name,
            "price":      round(last, 2),
            "change_1d":  round(chg_1d, 2),
            "change_5d":  round(chg_5d, 2) if chg_5d is not None else None,
            "above_ema20": above,
            "strength":   strength,
            "css":        _sector_css(strength),
        })

    sectors.sort(key=lambda x: x["change_1d"], reverse=True)
    for i, s in enumerate(sectors):
        s["rank"] = i + 1
    return sectors


def _sector_css(strength: str) -> str:
    return {
        "leading":  "sector-leading",
        "strong":   "sector-strong",
        "neutral":  "sector-neutral",
        "lagging":  "sector-lagging",
        "weak":     "sector-weak",
    }.get(strength, "sector-neutral")


# ── Context builder ────────────────────────────────────────────────────────────

_MACRO_TICKERS = {
    "DX-Y.NYB": "dxy",        # DXY dollar index
    "^TNX":     "yield_10y",   # 10-Year Treasury Yield
    "CL=F":     "oil_price",   # WTI Crude Oil Futures
    "ES=F":     "es_futures",  # S&P 500 E-mini futures
    "NQ=F":     "nq_futures",  # Nasdaq 100 E-mini futures
}


def _fetch_macro() -> dict:
    """
    Fetch macro tickers separately from the core market data.
    Runs in parallel with _fetch_prices_chart but on its own set of tickers.
    Returns a flat macro dict with None values on failure.
    """
    macro: dict = {
        "dxy": None, "dxy_1d_chg": None,
        "yield_10y": None, "yield_1d_chg": None,
        "oil_price": None, "oil_1d_chg": None,
        "es_futures": None, "es_1d_chg": None,
        "nq_futures": None, "nq_1d_chg": None,
    }
    try:
        prices = _fetch_prices_chart(list(_MACRO_TICKERS.keys()), period="10d")
        for ticker_sym, field in _MACRO_TICKERS.items():
            px = prices.get(ticker_sym, [])
            if px and len(px) >= 2:
                macro[field] = round(px[-1], 3)
                chg = (px[-1] - px[-2]) / max(abs(px[-2]), 0.001) * 100
                # Build the specific chg key each field expects
                if field == "yield_10y":
                    macro["yield_1d_chg"] = round(chg, 3)
                elif field == "dxy":
                    macro["dxy_1d_chg"] = round(chg, 3)
                elif field == "oil_price":
                    macro["oil_1d_chg"] = round(chg, 3)
                elif field == "es_futures":
                    macro["es_1d_chg"] = round(chg, 3)
                elif field == "nq_futures":
                    macro["nq_1d_chg"] = round(chg, 3)
    except Exception as exc:
        logger.debug("_fetch_macro failed: %s", exc)
    return macro


def _build_context() -> dict:
    """
    Full market context fetch. Called at most once per _CACHE_TTL_MIN.

    Core tickers (QQQ/SPY/VIX + 12 sector ETFs) and macro tickers are fetched
    in two SEPARATE parallel calls so slow/failing macro symbols (ES=F, CL=F)
    never starve the sector ETF fetch that the dashboard depends on.
    """
    # ── Core: indices + sector ETFs — must succeed for the dashboard ───────────
    core_tickers = ["QQQ", "SPY", "^VIX"] + list(SECTOR_ETFS.keys())
    core_prices  = _fetch_prices_chart(core_tickers, period="60d")

    qqq = core_prices.get("QQQ", [])
    spy = core_prices.get("SPY", [])
    vix = list(core_prices.get("^VIX", []))

    # Do not let the previous daily close masquerade as a live VIX reading.
    # This matters most between Cboe's early-session start and the cash open,
    # when the new daily candle may lag the quote metadata.
    vix_quote = _fetch_vix_quote()
    if vix_quote.get("level") is not None:
        if vix:
            vix[-1] = float(vix_quote["level"])
        else:
            vix = [float(vix_quote["level"])]

    regime  = _compute_regime(qqq, spy, vix)
    sectors = _compute_sectors(core_prices)

    leading = [s["etf"] for s in sectors if s["strength"] in ("leading", "strong")][:4]
    weak    = [s["etf"] for s in sectors if s["strength"] in ("weak", "lagging")][:3]

    # ── Macro: best-effort, never blocks the core result ──────────────────────
    macro = _fetch_macro()

    return {
        **regime,
        **macro,
        # Whether this one is real is decided by the regime block, not by the
        # fact that this function ran: _compute_regime hands back
        # _empty_regime() when the index prices did not arrive, and a context
        # assembled around that is no more of a read than an empty one.
        "fallback":        bool(regime.get("fallback")),
        "sectors":         sectors,
        "leading_sectors": leading,
        "weak_sectors":    weak,
        "top_sector":      sectors[0] if sectors else None,
        "bottom_sector":   sectors[-1] if sectors else None,
        "qqq_price":       round(qqq[-1], 2) if qqq else None,
        "spy_price":       round(spy[-1], 2) if spy else None,
        "_qqq_prices":     qqq,     # kept for compute_rs_score_20d
        "fetched_at":      datetime.now().isoformat(),
        "vix_as_of":       vix_quote.get("as_of"),
        "vix_as_of_label": vix_quote.get("as_of_label") or "",
        "vix_source":      vix_quote.get("source") or "Yahoo daily VIX",
    }


def _empty_context() -> dict:
    return {
        **_empty_regime(),
        "sectors":         [],
        "leading_sectors": [],
        "weak_sectors":    [],
        "top_sector":      None,
        "bottom_sector":   None,
        "qqq_price":       None,
        "spy_price":       None,
        "_qqq_prices":     [],
        "fetched_at":      None,
        # Macro fields
        "dxy":             None,
        "dxy_1d_chg":      None,
        "yield_10y":       None,
        "yield_1d_chg":    None,
        "oil_price":       None,
        "oil_1d_chg":      None,
        "es_futures":      None,
        "es_1d_chg":       None,
        "nq_futures":      None,
        "nq_1d_chg":       None,
        "vix_as_of":       None,
        "vix_as_of_label": "",
        "vix_source":      "",
    }


def _do_refresh() -> None:
    """Background worker: fetch all market data and update the cache."""
    global _market_cache, _market_cache_at, _bg_refresh_active
    try:
        ctx = refresh_market_context()
        logger.info("market_engine: cache refreshed  regime=%s", ctx.get("regime"))
    except Exception as exc:
        logger.warning("market_engine._build_context failed: %s", exc)
    finally:
        with _bg_refresh_lock:
            _bg_refresh_active = False


def refresh_market_context() -> dict:
    """Fetch a new context now and atomically replace the shared cache."""
    global _market_cache, _market_cache_at
    ctx = _build_context()
    with _cache_lock:
        _market_cache = ctx
        _market_cache_at = datetime.now()
    return dict(ctx)


def market_session(now=None) -> str:
    """US equity session in ET: 'pre' 04:00-09:30, 'regular' 09:30-16:00,
    'post' 16:00-20:00, else 'closed' (including weekends)."""
    from exchange_schedule import session_status
    status = session_status(now)["session"]
    return {"pre_market": "pre", "after_hours": "post", "unknown": "closed"}.get(status, status)


def overnight_window_start(now=None):
    """Start (ET datetime) of the 24-hour-market overnight session in
    progress, or None outside it.

    The overnight session runs 8 PM-4 AM ET on the night before a trading
    day (Sun-Thu nights, holidays excepted) — the hours Robinhood's 24 Hour
    Market and other ATS venues trade that the exchanges do not.
    """
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from exchange_schedule import is_trading_day
    et = ZoneInfo("America/New_York")
    now = (now or datetime.now(et)).astimezone(et)
    minute = now.hour * 60 + now.minute
    if minute >= 20 * 60:
        start = now.replace(hour=20, minute=0, second=0, microsecond=0)
        trading = is_trading_day((now + timedelta(days=1)).date())
    elif minute < 4 * 60:
        start = (now - timedelta(days=1)).replace(hour=20, minute=0, second=0, microsecond=0)
        trading = is_trading_day(now.date())
    else:
        return None
    return start if trading else None


def pulse_session(now=None) -> str:
    """market_session(), plus 'overnight' for the 8 PM-4 AM ATS session."""
    session = market_session(now)
    if session == "closed" and overnight_window_start(now) is not None:
        return "overnight"
    return session


# ── One verdict ──────────────────────────────────────────────────────────────
# The app registers a provider (the Today dial) and every caller of
# get_market_context() gets its regime from it — see market_verdict.py.
# raw=True returns the trend engine's own reading, which the dial uses as one
# of its inputs.
_verdict_provider = None
_verdict_local = threading.local()


def set_verdict_provider(fn) -> None:
    global _verdict_provider
    _verdict_provider = fn


def get_market_context(raw: bool = False) -> dict:
    ctx = _market_context_raw()
    if raw or _verdict_provider is None or getattr(_verdict_local, "busy", False):
        return ctx
    _verdict_local.busy = True
    try:
        import market_verdict
        return market_verdict.apply(ctx, _verdict_provider())
    except Exception as exc:
        logger.debug("market verdict overlay failed: %s", exc)
        return ctx
    finally:
        _verdict_local.busy = False


def _market_context_raw() -> dict:
    """
    Return cached market context immediately — NEVER blocks the calling thread.

    If the cache is fresh, returns it directly.
    If the cache is stale or cold, returns stale/empty data immediately and
    triggers a background refresh so the next call gets updated data.
    This prevents the dashboard request thread from blocking on API calls.
    """
    global _bg_refresh_active

    now = datetime.now()
    with _cache_lock:
        has_data  = bool(_market_cache)
        cache_age = (
            (now - _market_cache_at).total_seconds()
            if _market_cache_at is not None else float("inf")
        )
        is_fresh = has_data and cache_age < _CACHE_TTL_MIN * 60
        if is_fresh:
            return dict(_market_cache)
        # Return whatever we have right now (stale or empty) without waiting
        snapshot = dict(_market_cache) if has_data else {}

    # Kick off one background refresh at a time
    with _bg_refresh_lock:
        if not _bg_refresh_active:
            _bg_refresh_active = True
            threading.Thread(
                target=_do_refresh, daemon=True, name="mkt-ctx-refresh"
            ).start()

    return snapshot if snapshot else _empty_context()


def refresh_market_context_bg() -> None:
    """Kick off a background refresh without blocking the caller."""
    global _bg_refresh_active
    with _bg_refresh_lock:
        if not _bg_refresh_active:
            _bg_refresh_active = True
            threading.Thread(
                target=_do_refresh, daemon=True, name="mkt-ctx-refresh"
            ).start()


# ── 20-day RS score (slower — fetches per-ticker data) ───────────────────────

def compute_rs_score_20d(ticker: str, period_days: int = 20) -> tuple[int, float]:
    """
    Compute Relative Strength score vs QQQ over `period_days` days.

    Returns (rs_score: int 1-100, rs_vs_qqq_pct: float).
    Uses cached QQQ prices when available.

    Scoring:
      100 = extreme outperformer
      75  = strong RS leader
      50  = in-line with QQQ
      25  = weak RS
      1   = extreme laggard
    """
    t = (ticker or "").upper().strip()
    if not t:
        return 50, 0.0

    # Check cache
    with _cache_lock:
        cached = _rs_cache.get(t)
        if cached:
            score, vs_qqq, at = cached
            if (datetime.now() - at).total_seconds() < _RS_TTL_MIN * 60:
                return score, vs_qqq

    try:
        # Try to reuse QQQ prices from market context cache
        qqq_prices: list[float] = []
        with _cache_lock:
            if _market_cache:
                qqq_prices = _market_cache.get("_qqq_prices", [])

        # Fetch stock prices (and QQQ if not cached)
        need = [t] if qqq_prices else [t, "QQQ"]
        prices = _fetch_prices_chart(need, period=f"{period_days + 15}d")

        stock_px = prices.get(t, [])
        if not qqq_prices:
            qqq_prices = prices.get("QQQ", [])

        n = min(len(stock_px), len(qqq_prices), period_days + 1)
        if n < 5:
            return 50, 0.0

        stock_ret = (stock_px[-1]  - stock_px[-n])  / stock_px[-n]  * 100
        qqq_ret   = (qqq_prices[-1] - qqq_prices[-n]) / qqq_prices[-n] * 100
        vs_qqq    = round(stock_ret - qqq_ret, 2)

        # Map ±20% outperformance → 1-100 scale
        raw   = 50 + vs_qqq * 2.5
        score = max(1, min(100, round(raw)))

        with _cache_lock:
            _rs_cache[t] = (score, vs_qqq, datetime.now())

        return score, vs_qqq

    except Exception as e:
        logger.debug("compute_rs_score_20d %s: %s", ticker, e)
        return 50, 0.0


# ── Sector alignment helper ────────────────────────────────────────────────────

def is_sector_leading(ticker_etf: str, ctx: dict | None = None) -> bool:
    """Return True if the ticker's sector ETF is in the current leading sectors."""
    if not ticker_etf:
        return False
    c = ctx or get_market_context()
    return ticker_etf in (c.get("leading_sectors") or [])


# ── AI Market Story Engine ─────────────────────────────────────────────────────

def _day_label(now: datetime | None = None) -> str:
    """'today' when the latest daily candle is today's, else its day name.

    Index day-changes are computed on daily candles, so on a Monday morning
    the "1-day change" is Friday's move. Calling it "today" then is wrong,
    and it is the kind of wrong a reader notices before anything else.

    The window after the close belongs to today, not to the session before
    it. This used to walk back a weekday unconditionally outside 09:30–16:00,
    so from 4 PM Monday until Tuesday's open the page reported Monday's move
    as Friday's — every weekday evening, which is when the day gets reviewed.
    """
    et = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    from exchange_schedule import is_trading_day
    if is_trading_day(et.date()) is None:
        return "unverified"
    # A trading day from the open onwards: today's candle exists (partial during
    # the session, final after the close), so the change is today's.
    if is_trading_day(et.date()) and (et.hour, et.minute) >= (9, 30):
        return "today"
    d = et.date()
    while True:
        d -= timedelta(days=1)
        if is_trading_day(d) is None:
            return "unverified"
        if is_trading_day(d):
            return d.strftime("%A")


def snapshot_age_minutes(mkt_ctx: dict) -> float | None:
    """How old the cached market snapshot is, in minutes, or None.

    get_market_context returns a stale snapshot immediately and refreshes in
    the background, so what the page renders can be any age. The age was
    never surfaced, which meant an hours-old regime read the same as a
    seconds-old one.
    """
    stamp = (mkt_ctx or {}).get("fetched_at")
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    now = datetime.now(then.tzinfo) if then.tzinfo else datetime.now()
    return max(0.0, round((now - then).total_seconds() / 60, 1))


def context_is_real(mkt_ctx: dict) -> bool:
    """Did this market context come from actual market data?

    _empty_context() carries regime "NEUTRAL", qqq_trend "Unknown" and
    longs_ok True — a complete, confident-looking read assembled from nothing.
    Callers that present a conclusion to a reader have to be able to tell it
    apart from a real neutral market, so every context now says which it is.
    """
    ctx = mkt_ctx or {}
    if ctx.get("fallback") is True:
        return False
    if ctx.get("fallback") is False:
        return True
    # A context from before this flag existed, or one assembled by hand: fall
    # back to the thing an empty context can never have, which is an actual
    # index move. _empty_regime leaves both of these None.
    return ctx.get("qqq_1d_pct") is not None or ctx.get("spy_1d_pct") is not None


def generate_market_story(mkt_ctx: dict, liq_score: int | None = None) -> dict:
    """
    Generate a human-readable AI market narrative for the Morning Command Center.

    Returns:
        {
          headline:    str   — one punchy sentence
          body:        str   — regime signal text
          sentiment:   str   — "bullish" | "bearish" | "cautious" | "neutral"
          bullets:     list  — up to 4 supporting observations
          permissions: list  — e.g. ["Longs ✓", "Reduce size"]
          regime:      str   — raw regime code
        }

    Returns None when the context did not come from market data. With an empty
    cache this function used to compose "Mixed market signals — patience and
    selectivity required", sentiment neutral, badges and all, from regime
    "NEUTRAL" and a qqq_1d of None — a read indistinguishable from a real
    neutral market, at the top of the first page, granting long permission.
    A missing read is a thing the page can say; a manufactured one is not.
    """
    if not context_is_real(mkt_ctx):
        return None

    regime      = mkt_ctx.get("regime", "NEUTRAL")
    vix         = mkt_ctx.get("vix_level")
    qqq_trend   = mkt_ctx.get("qqq_trend", "Unknown")
    spy_trend   = mkt_ctx.get("spy_trend", "Unknown")
    leading     = mkt_ctx.get("leading_sectors") or []
    weak        = mkt_ctx.get("weak_sectors")    or []
    longs_ok    = mkt_ctx.get("longs_ok", True)
    shorts_ok   = mkt_ctx.get("shorts_ok", False)
    signal      = mkt_ctx.get("signal", "")
    qqq_1d      = mkt_ctx.get("qqq_1d_pct")
    spy_1d      = mkt_ctx.get("spy_1d_pct")
    qqq_5d      = mkt_ctx.get("qqq_5d_pct")
    yield_10y   = mkt_ctx.get("yield_10y")
    yield_chg   = mkt_ctx.get("yield_1d_chg")
    es_1d       = mkt_ctx.get("es_1d_chg")
    nq_1d       = mkt_ctx.get("nq_1d_chg")

    # ── Sentiment ─────────────────────────────────────────────────────────────
    if regime in ("RISK_ON",):
        sentiment = "bullish"
    elif regime in ("RISK_OFF", "NO_TRADE"):
        sentiment = "bearish"
    elif regime == "CAUTION":
        sentiment = "cautious"
    else:
        sentiment = "neutral"

    # ── Headline ──────────────────────────────────────────────────────────────
    if regime == "NO_TRADE":
        headline = f"Extreme volatility — VIX {vix or '?'} — stand aside"
    elif regime == "RISK_OFF":
        if weak:
            w_name = SECTOR_ETFS.get(weak[0], weak[0])
            headline = f"Risk-Off — {w_name} leading decline — defensive posture required"
        else:
            headline = "Risk-Off — institutions rotating to defense"
    elif regime == "RISK_ON":
        if leading:
            l_name = SECTOR_ETFS.get(leading[0], leading[0])
            headline = f"{l_name} leading — risk appetite expanding"
        elif qqq_5d and qqq_5d > 3:
            headline = f"Momentum environment — QQQ up {qqq_5d:.1f}% this week"
        else:
            headline = "Risk-On environment — indices trending bullish"
    elif regime == "CAUTION":
        if vix and vix > 22:
            headline = f"Choppy conditions — VIX {vix} elevated — reduce size"
        else:
            headline = "Choppy conditions — mixed signals, be selective"
    else:
        if qqq_1d and qqq_1d > 0.5:
            headline = "Neutral bias with upward drift — selective long opportunities"
        elif qqq_1d and qqq_1d < -0.5:
            headline = "Neutral bias with downside pressure — wait for confirmation"
        else:
            headline = "Mixed market signals — patience and selectivity required"

    # ── Supporting bullets ────────────────────────────────────────────────────
    bullets = []

    # Before the open, futures are the only live direction there is — lead
    # with them. Yesterday's daily moves are history, not a morning read.
    if market_session() == "pre" and (es_1d is not None or nq_1d is not None):
        _parts = []
        if es_1d is not None:
            _parts.append(f"ES {es_1d:+.2f}%")
        if nq_1d is not None:
            _parts.append(f"NQ {nq_1d:+.2f}%")
        bullets.append(
            "Premarket futures: " + " · ".join(_parts)
            + " — ahead of the 9:30 open")

    # Index trends
    if "Bullish" in qqq_trend and "Bullish" in spy_trend:
        bullets.append(
            "QQQ & SPY both trending bullish above 20 EMA — "
            "continuation setups favored over reversals"
        )
    elif "Bearish" in qqq_trend:
        bullets.append(
            f"QQQ breaking below key EMAs — "
            "avoid chasing longs, wait for structure to rebuild"
        )
    elif "Above" in qqq_trend and "Above" in spy_trend:
        bullets.append(
            "Indices holding above 20 EMA — "
            "dip-buy structure intact, watch for high-RVOL entries"
        )
    elif qqq_1d is not None:
        dir_str = f"up {qqq_1d:.1f}%" if qqq_1d > 0 else f"down {abs(qqq_1d):.1f}%"
        bullets.append(f"QQQ {dir_str} {_day_label()} — {qqq_trend.lower()}")

    # VIX context — the read must agree with the regime it sits under. A
    # calm-VIX "trade away" bullet under a RISK OFF headline is the page
    # arguing with itself, which is what the reader actually saw.
    defensive = regime in ("RISK_OFF", "NO_TRADE")
    if vix is not None:
        if vix > 28:
            bullets.append(
                f"VIX at {vix} (danger zone) — cut size in half, "
                "use limit orders only, widen stops"
            )
        elif vix > 20:
            bullets.append(
                f"VIX elevated at {vix} — "
                "trade smaller, expect gaps and whipsaws"
            )
        elif vix < 14:
            bullets.append(
                f"VIX compressed at {vix} — "
                "complacency risk; tighten stops on open winners"
            )
        elif defensive:
            bullets.append(
                f"VIX at {vix} — volatility contained, but the trend "
                "says wait; no new longs until structure rebuilds"
            )
        else:
            bullets.append(
                f"VIX calm at {vix} — "
                "execution conditions favorable for planned setups"
            )

    # Sector rotation
    if leading:
        l_names = [SECTOR_ETFS.get(s, s) for s in leading[:2]]
        bullets.append(
            f"Institutional inflows: {', '.join(l_names)} — "
            "focus setups in leading sectors for highest win rate"
        )
    if weak:
        w_names = [SECTOR_ETFS.get(s, s) for s in weak[:2]]
        bullets.append(
            f"Sector weakness: {', '.join(w_names)} — "
            "avoid setups in lagging sectors regardless of individual chart"
        )

    # Yield context
    if yield_10y is not None:
        if yield_chg and yield_chg < -0.05:
            bullets.append(
                f"10Y yield falling to {yield_10y:.2f}% — "
                "tailwind for growth/tech names"
            )
        elif yield_chg and yield_chg > 0.05:
            bullets.append(
                f"10Y yield rising to {yield_10y:.2f}% — "
                "headwind for high-multiple tech; watch banks"
            )

    # Liquidity context
    if liq_score is not None:
        if liq_score >= 65:
            bullets.append(
                f"Fed liquidity score {liq_score}/100 — "
                "favorable macro backdrop, risk assets supported"
            )
        elif liq_score <= 35:
            bullets.append(
                f"Fed liquidity tight ({liq_score}/100) — "
                "headwind for high-multiple names; prefer profitable companies"
            )

    # Weekly momentum
    if qqq_5d is not None and len(bullets) < 4:
        if qqq_5d > 4:
            bullets.append(
                f"QQQ up {qqq_5d:.1f}% this week — "
                "momentum environment; continuation > reversal"
            )
        elif qqq_5d < -4:
            bullets.append(
                f"QQQ down {abs(qqq_5d):.1f}% this week — "
                "wait for a stabilization candle before adding exposure"
            )

    # ── Permissions ───────────────────────────────────────────────────────────
    perms = []
    if longs_ok:
        perms.append("Longs ✓")
    else:
        perms.append("Longs ✗")
    if shorts_ok:
        perms.append("Shorts ✓")
    if mkt_ctx.get("reduce_size"):
        perms.append("Reduce size")
    if mkt_ctx.get("no_trade"):
        perms.append("Stand aside")

    return {
        "headline":    headline,
        "body":        signal,
        "sentiment":   sentiment,
        "bullets":     bullets[:4],
        "permissions": perms,
        "regime":      regime,
    }


# ── Market temperature dict (compatible with existing _get_market_temperature) ─

def market_temperature_from_context(ctx: dict) -> dict:
    """
    Return a market temperature dict in the same shape used by the existing
    compute_trade_coach() / compute_no_trade_assessment() functions.
    Pass the result of get_market_context() as `ctx`.
    """
    regime = ctx.get("regime", "NEUTRAL")
    signal = ctx.get("signal", "")
    vix    = ctx.get("vix_level")

    _regime_map = {
        "RISK_ON":  "RISK_ON",
        "NEUTRAL":  "NEUTRAL",
        "CAUTION":  "CAUTION",
        "RISK_OFF": "RISK_OFF",
        "NO_TRADE": "NO_TRADE",
    }

    _decision_map = {
        "RISK_ON":  "Buy — Market Bullish",
        "NEUTRAL":  "Selective — Be Choosy",
        "CAUTION":  "Reduce Size — Choppy",
        "RISK_OFF": "Avoid Longs — Risk Off",
        "NO_TRADE": "No Trade — VIX Extreme",
    }

    return {
        "regime":        _regime_map.get(regime, "NEUTRAL"),
        "longs_ok":      ctx.get("longs_ok", True),
        "shorts_ok":     ctx.get("shorts_ok", True),
        "reduce_size":   ctx.get("reduce_size", False),
        "decision_cmd":  _decision_map.get(regime, "Monitor Market"),
        "vix":           vix,
        "signal":        signal,
    }


# ── Market tape: index banner for every page ────────────────────────────────
_TAPE_CACHE: dict = {"at": 0.0, "items": []}
_TAPE_TTL_S = 60


_TAPE_REFRESHING = False

def _refresh_tape_bg():
    """Refresh the tape cache in a background thread — never blocks a request."""
    global _TAPE_REFRESHING
    import time as _time
    import threading as _th
    if _TAPE_REFRESHING:
        return
    _TAPE_REFRESHING = True
    def _work():
        global _TAPE_REFRESHING
        try:
            _build_tape_items()
        finally:
            _TAPE_REFRESHING = False
    _th.Thread(target=_work, daemon=True, name="tape_refresh").start()

def _build_tape_items() -> list[dict]:
    """Fetch and cache tape items. Runs in background — may do network I/O."""
    import time as _time
    items: list[dict] = []
    try:
        ctx = get_market_context() or {}

        def _pct(prices: list[float]) -> float | None:
            if len(prices) >= 2 and prices[-2]:
                return round((prices[-1] / prices[-2] - 1) * 100, 2)
            return None

        # DIA + IWM: short dedicated fetch (SPY/QQQ/VIX already in ctx)
        extra = _fetch_prices_chart(["DIA", "IWM"], period="5d")
        dia, iwm = extra.get("DIA", []), extra.get("IWM", [])

        qqq_px = ctx.get("qqq_price")
        spy_px = ctx.get("spy_price")
        vix = ctx.get("vix_level")
        # VIX change: derive from its own series when available
        vix_chg = None
        try:
            vix_series = _fetch_prices_chart(["^VIX"], period="5d").get("^VIX", [])
            vix_chg = _pct(vix_series)
            if vix_series:
                vix = round(vix_series[-1], 2)
        except Exception:
            pass

        raw = [
            ("SPY", spy_px, ctx.get("spy_1d_pct")),
            ("QQQ", qqq_px, ctx.get("qqq_1d_pct")),
            ("ES", ctx.get("es_futures"), ctx.get("es_1d_chg")),
            ("NQ", ctx.get("nq_futures"), ctx.get("nq_1d_chg")),
            ("DIA", round(dia[-1], 2) if dia else None, _pct(dia)),
            ("IWM", round(iwm[-1], 2) if iwm else None, _pct(iwm)),
            ("VIX", vix, vix_chg),
        ]
        for sym, px, chg in raw:
            items.append({"symbol": sym,
                          "logo": logo_url(sym) if sym in _LOGO_OK else "",
                          "price": px, "change_pct": chg,
                          "sector": "FUT" if sym in ("ES", "NQ") else "INDEX"})
        # In extended hours the ETFs' last close is not their price —
        # override with the latest pre/post print where one exists.
        _ext = extended_quotes(["SPY", "QQQ", "DIA", "IWM"])
        _ext_session = market_session() if _ext else ""
        for _item in items:
            _q = _ext.get(_item["symbol"])
            if _q:
                _item["price"] = _q["price"]
                _item["change_pct"] = _q["pct"]
                # Which extended session the print belongs to ("pre"/"post"),
                # so the Today pulse can label it instead of guessing.
                _item["ext_session"] = _ext_session
        _TAPE_CACHE.update(at=_time.time(), items=items)
    except Exception as exc:
        logger.debug("_build_tape_items failed: %s", exc)
    return _TAPE_CACHE["items"]

_LOGO_BASE = "https://assets.parqet.com/logos/symbol/"
# Futures and the VIX have no company mark — Eversource Energy owns the
# "ES" ticker, and a wrong logo is worse than none.
_LOGO_OK = {"SPY", "QQQ", "DIA", "IWM"}


def logo_url(symbol: str) -> str:
    """Company logo for a tape item, or '' when the symbol has no mark."""
    if not symbol:
        return ""
    return f"{_LOGO_BASE}{symbol}?format=png"


def extended_quotes(symbols: list[str]) -> dict[str, dict]:
    """Latest extended-hours quote per symbol, from Yahoo pre/post bars.

    Only genuine extended prints count: the last bar must be from today
    and outside regular hours. Premarket % is measured against the prior
    regular close (meta.regularMarketPrice before the open); post-market
    % against today's close. Returns {} outside pre/post sessions, and
    omits symbols with no extended trading yet — callers fall back to
    the regular close for those.
    """
    session = market_session()
    if session not in ("pre", "post") or not symbols:
        return {}
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    today = datetime.now(et).date()
    try:
        import requests as _req
        from concurrent.futures import ThreadPoolExecutor
    except ImportError:
        return {}
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

    def _one(sym):
        for base in ("https://query1.finance.yahoo.com/v8/finance/chart",
                     "https://query2.finance.yahoo.com/v8/finance/chart"):
            try:
                r = _req.get(f"{base}/{_yahoo_sym(sym)}",
                             params={"range": "1d", "interval": "5m",
                                     "includePrePost": "true"},
                             headers=headers, timeout=8)
                res = (r.json().get("chart", {}).get("result") or [None])[0]
                if not res:
                    continue
                meta = res.get("meta", {})
                base_px = meta.get("regularMarketPrice")
                stamps = res.get("timestamp") or []
                closes = ((res.get("indicators", {}).get("quote") or [{}])[0]
                          .get("close") or [])
                pairs = [(t, c) for t, c in zip(stamps, closes) if c is not None]
                if not pairs or not base_px:
                    return sym, None
                last_t, last_px = pairs[-1]
                last_et = datetime.fromtimestamp(last_t, et)
                if last_et.date() != today:
                    return sym, None
                mins = last_et.hour * 60 + last_et.minute
                if session == "pre" and mins >= 570:
                    return sym, None
                if session == "post" and mins < 960:
                    return sym, None
                return sym, {"price": round(float(last_px), 2),
                             "pct": round((float(last_px) / float(base_px) - 1) * 100, 2)}
            except Exception:
                continue
        return sym, None

    out: dict[str, dict] = {}
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for sym, quote in ex.map(_one, symbols):
                if quote:
                    out[sym] = quote
    except Exception:
        pass
    return out


# ── Fast pulse quotes ───────────────────────────────────────────────────────
# The Today pulse polls every few seconds. The market context refreshes on a
# 2-minute cycle and the tape on 60s, so a fast poll against those would just
# re-read the same numbers. This is one small, shared feed for the five
# readings that actually move tick to tick: SPY, QQQ, ES, NQ and VIX. One
# background fetch serves every open page; requests never wait on it.
_FAST_SYMBOLS = {"SPY": "SPY", "QQQ": "QQQ", "ES": "ES=F", "NQ": "NQ=F", "VIX": "^VIX"}
_FAST_TTL_S = 8          # ~5 Yahoo requests per 8s, shared by all readers
_FAST_MAX_AGE_S = 120    # older than this and the fast feed says nothing
_FAST_CACHE: dict = {"at": 0.0, "quotes": {}}
# Shared by both gunicorn workers on the instance. Each worker kept its own
# cache, so when one worker's fetch failed (Yahoo rate limits) its polls fell
# back to the slow snapshot while the other worker's polls had the live print
# — and the Today strip flipped between the two numbers every few seconds.
_FAST_SHARED_PATH = "/tmp/tradestaar-fast-pulse.json"


def _fast_share_write() -> None:
    import json as _json
    import os as _os
    try:
        tmp = _FAST_SHARED_PATH + f".{_os.getpid()}"
        with open(tmp, "w") as fh:
            _json.dump({"at": _FAST_CACHE["at"], "quotes": _FAST_CACHE["quotes"]}, fh)
        _os.replace(tmp, _FAST_SHARED_PATH)
    except Exception:
        pass


def _fast_share_read() -> None:
    """Adopt the other worker's reading when it is newer than ours."""
    import json as _json
    try:
        with open(_FAST_SHARED_PATH) as fh:
            data = _json.load(fh)
        if float(data.get("at") or 0) > _FAST_CACHE["at"] and data.get("quotes"):
            _FAST_CACHE.update(at=float(data["at"]), quotes=data["quotes"])
    except Exception:
        pass
_FAST_REFRESHING = False


def _fast_quote_from_chart(res: dict, key: str, session: str, today) -> dict | None:
    """One pulse reading from a Yahoo v8 chart result (range=1d, 1m, pre/post).

    Pure so it can be tested without a network. Returns
    {"price", "pct", "ext", "at"}, or None when this symbol has no reading
    that fits the session — the caller then keeps the slower value.

    - ES / NQ / VIX trade nearly around the clock: last print vs the
      previous close (futures settle).
    - SPY / QQQ in regular hours: last print vs the prior close.
    - Pre-market: the latest genuine pre print vs the prior close; after
      hours: the latest post print vs today's close. No extended print yet
      means None, so the tile keeps its honest "SPY FRI" close label.
    - Closed: None — the daily-close numbers already describe it.
    """
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    meta = res.get("meta") or {}
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    reg = meta.get("regularMarketPrice")
    stamps = res.get("timestamp") or []
    closes = ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
    pairs = [(t, c) for t, c in zip(stamps, closes) if c is not None]
    last_t, last_px = pairs[-1] if pairs else (meta.get("regularMarketTime"), reg)
    if last_px is None:
        return None
    last_px = float(last_px)
    when = datetime.fromtimestamp(last_t, et) if last_t else None

    def _out(price, base, ext=None):
        if not base:
            return None
        return {"price": round(price, 2),
                "pct": round((price / float(base) - 1) * 100, 2),
                "ext": ext,
                "at": when.strftime("%-I:%M:%S %p ET") if when else ""}

    if key in ("ES", "NQ", "VIX"):
        return _out(last_px, prev)
    if session == "regular":
        return _out(last_px, prev)
    if session in ("pre", "post") and when and when.date() == today:
        mins = when.hour * 60 + when.minute
        if session == "pre" and mins < 570:
            return _out(last_px, reg, "pre")      # reg = prior close before the open
        if session == "post" and mins >= 960:
            return _out(last_px, reg, "post")     # reg = today's close
    return None


def _overnight_quote(key: str, res: dict, window_start) -> dict | None:
    """SPY/QQQ in the 8 PM-4 AM session: latest Alpaca overnight print
    against the last regular close (Yahoo's regularMarketPrice)."""
    base = (res.get("meta") or {}).get("regularMarketPrice")
    try:
        from overnight_data import latest_overnight_bar
        bar = latest_overnight_bar(key)
    except Exception:
        bar = None
    return _overnight_quote_from_bar(bar, base, window_start)


def _overnight_quote_from_bar(bar: dict | None, base, window_start) -> dict | None:
    """Pure: an overnight print only counts if it is from this session."""
    from zoneinfo import ZoneInfo
    if not bar or not base or window_start is None:
        return None
    when = datetime.fromtimestamp(bar["time"], ZoneInfo("America/New_York"))
    if when < window_start:
        return None   # last night's print, not tonight's
    price = float(bar["close"])
    return {"price": round(price, 2),
            "pct": round((price / float(base) - 1) * 100, 2),
            "ext": "overnight",
            "at": when.strftime("%-I:%M %p ET")}


def _fetch_fast_quotes() -> None:
    import time as _time
    from zoneinfo import ZoneInfo
    try:
        import requests as _req
        from concurrent.futures import ThreadPoolExecutor
    except ImportError:
        return
    session = pulse_session()
    today = datetime.now(ZoneInfo("America/New_York")).date()
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    window_start = overnight_window_start() if session == "overnight" else None

    def _one(item):
        key, sym = item
        for base in ("https://query1.finance.yahoo.com/v8/finance/chart",
                     "https://query2.finance.yahoo.com/v8/finance/chart"):
            try:
                r = _req.get(f"{base}/{_yahoo_sym(sym)}",
                             params={"range": "1d", "interval": "1m",
                                     "includePrePost": "true"},
                             headers=headers, timeout=5)
                res = (r.json().get("chart", {}).get("result") or [None])[0]
                if res:
                    if session == "overnight" and key in ("SPY", "QQQ"):
                        return key, _overnight_quote(key, res, window_start)
                    return key, _fast_quote_from_chart(res, key, session, today)
            except Exception:
                continue
        return key, None

    quotes: dict = {}
    try:
        with ThreadPoolExecutor(max_workers=5) as ex:
            for key, q in ex.map(_one, _FAST_SYMBOLS.items()):
                if q:
                    quotes[key] = q
    except Exception as exc:
        logger.debug("_fetch_fast_quotes failed: %s", exc)
    if quotes:
        # A partial fetch (one symbol rate-limited) keeps the others' last
        # reading from this same session rather than dropping them, which
        # would hand those tiles back to the slow snapshot for a poll.
        prior = _FAST_CACHE.get("quotes") or {}
        if prior.get("_session") == session and _time.time() - _FAST_CACHE["at"] < 60:
            quotes = {**prior, **quotes}
        quotes["_session"] = session
        _FAST_CACHE.update(at=_time.time(), quotes=quotes)
        _fast_share_write()


def fast_pulse_quotes() -> dict:
    """Latest fast readings keyed SPY/QQQ/ES/NQ/VIX — never blocks.

    Returns {} when the feed has nothing recent; callers then keep the
    slower market-context values. Disabled under TRADESTAAR_NO_BACKGROUND so
    a test suite never reads the live market.
    """
    global _FAST_REFRESHING
    import os as _os
    import time as _time
    import threading as _th
    if _os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() in ("1", "true", "yes"):
        return {}
    now = _time.time()
    if now - _FAST_CACHE["at"] >= _FAST_TTL_S:
        _fast_share_read()
    age = now - _FAST_CACHE["at"]
    if age >= _FAST_TTL_S and not _FAST_REFRESHING:
        _FAST_REFRESHING = True

        def _work():
            global _FAST_REFRESHING
            try:
                _fetch_fast_quotes()
            finally:
                _FAST_REFRESHING = False
        _th.Thread(target=_work, daemon=True, name="fast_pulse").start()
    if not _FAST_CACHE["quotes"] or age > _FAST_MAX_AGE_S:
        return {}
    # A cached quote from the previous session must not be relabelled as this one.
    if _FAST_CACHE["quotes"].get("_session") != pulse_session():
        return {}
    return dict(_FAST_CACHE["quotes"])


# ── Live ticker quotes (Terminal chart) ────────────────────────────────────
# The Terminal chart's active candle ticks from this. One background fetch per
# symbol per few seconds, shared by every reader of that symbol; requests read
# the cache and never wait on Yahoo or Alpaca.
_LIVE_TTL_S = 8          # Yahoo fallback only; the shared feed is the 3 s path
_LIVE_MAX_AGE_S = 60
_LIVE_MAX_SYMBOLS = 200
_LIVE_CACHE: dict = {}          # sym -> {"at": float, "quote": dict | None}
_LIVE_REFRESHING: set = set()


def _live_quote_from_chart(res: dict, session: str) -> dict | None:
    """Pure: the latest print from a Yahoo 1m pre/post chart.

    Returns {"price", "epoch", "prev_close", "regular_close", "ext"} where
    `ext` names the extended session the print belongs to (or None for a
    regular-hours print), judged by the print's own ET clock time.
    """
    from zoneinfo import ZoneInfo
    meta = res.get("meta") or {}
    stamps = res.get("timestamp") or []
    closes = ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
    pairs = [(t, c) for t, c in zip(stamps, closes) if c is not None]
    if pairs:
        epoch, price = pairs[-1]
    else:
        epoch, price = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
    if not epoch or price is None:
        return None
    when = datetime.fromtimestamp(int(epoch), ZoneInfo("America/New_York"))
    mins = when.hour * 60 + when.minute
    ext = "pre" if mins < 570 else ("post" if mins >= 960 else None)
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    reg = meta.get("regularMarketPrice")
    reg_t = meta.get("regularMarketTime")
    # Pre-market: the last regular session is yesterday's, and Yahoo's
    # previousClose is the close BEFORE it — so NVDA read -1.65% against the
    # day before yesterday instead of its move since last night's close.
    if ext == "pre" and reg and reg_t:
        reg_day = datetime.fromtimestamp(int(reg_t), ZoneInfo("America/New_York")).date()
        if reg_day < when.date():
            prev = reg
    out = {"price": round(float(price), 4), "epoch": int(epoch), "prev_close": prev,
           "regular_close": reg, "ext": ext}
    if ext == "post" and reg:
        out["day_close"] = reg          # after hours is measured from today's close
    return out


def _chart_has_no_bars(res: dict) -> bool:
    """Pure: True when a Yahoo chart carries no priced bars at all."""
    closes = ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
    return not any(c is not None for c in closes)


def _last_session_quote(req, base: str, sym: str, headers: dict, session: str,
                        fallback: dict | None) -> dict | None:
    """The latest print of the last session that traded, from a 5-day chart.

    Keeps the 1-day chart's closes (a 5-day chart's previous close is the one
    before the whole window), so only the print and its session change.
    """
    try:
        r = req.get(f"{base}/{_yahoo_sym(sym)}",
                    params={"range": "5d", "interval": "1m", "includePrePost": "true"},
                    headers=headers, timeout=5)
        res = (r.json().get("chart", {}).get("result") or [None])[0]
    except Exception:
        return None
    if not res:
        return None
    q = _live_quote_from_chart(res, session)
    if not q:
        return None
    reg = (fallback or {}).get("regular_close") or q.get("regular_close")
    q["regular_close"] = reg
    q["prev_close"] = reg if q.get("ext") in ("post", "pre") else (fallback or {}).get("prev_close")
    if q.get("ext") == "post" and reg:
        q["day_close"] = reg
    return q


def _fetch_live_quote(sym: str) -> None:
    import time as _time
    session = pulse_session()
    quote = None
    try:
        import requests as _req
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
        for base in ("https://query1.finance.yahoo.com/v8/finance/chart",
                     "https://query2.finance.yahoo.com/v8/finance/chart"):
            try:
                r = _req.get(f"{base}/{_yahoo_sym(sym)}",
                             params={"range": "1d", "interval": "1m", "includePrePost": "true"},
                             headers=headers, timeout=5)
                res = (r.json().get("chart", {}).get("result") or [None])[0]
                if res:
                    quote = _live_quote_from_chart(res, session)
                    if session != "regular" and _chart_has_no_bars(res):
                        # Sunday night (and holidays) Yahoo's 1-day chart is
                        # already the next, empty session, so the latest print
                        # fell back to the regular close and Friday's after-
                        # hours move vanished. Five days still has those bars.
                        quote = _last_session_quote(_req, base, sym, headers, session, quote) or quote
                    break
            except Exception:
                continue
        # 8 PM-4 AM: Yahoo has no prints; the overnight ATS feed does.
        if session == "overnight":
            start = overnight_window_start()
            try:
                from overnight_data import latest_overnight_bar
                bar = latest_overnight_bar(sym)
            except Exception:
                bar = None
            if bar and start is not None and bar["time"] >= start.timestamp():
                base_close = (quote or {}).get("regular_close")
                quote = {"price": round(float(bar["close"]), 4), "epoch": int(bar["time"]),
                         "prev_close": base_close, "regular_close": base_close,
                         "ext": "overnight"}
    except Exception as exc:
        logger.debug("_fetch_live_quote %s failed: %s", sym, exc)
    if quote:
        quote["session"] = session
        _LIVE_CACHE[sym] = {"at": _time.time(), "quote": quote}
        if len(_LIVE_CACHE) > _LIVE_MAX_SYMBOLS:
            oldest = sorted(list(_LIVE_CACHE.items()), key=lambda kv: kv[1]["at"])
            for k, _ in oldest[: len(_LIVE_CACHE) - _LIVE_MAX_SYMBOLS]:
                _LIVE_CACHE.pop(k, None)


def live_ticker_quote(sym: str) -> dict | None:
    """Latest cached print for one symbol, a few seconds old — never blocks.

    The first call for a symbol returns None and starts the fetch; the next
    poll has it. Off under TRADESTAAR_NO_BACKGROUND.
    """
    import os as _os
    import time as _time
    import threading as _th
    sym = (sym or "").upper().strip()
    if not sym or _os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() in ("1", "true", "yes"):
        return None
    entry = _LIVE_CACHE.get(sym)
    age = _time.time() - entry["at"] if entry else None
    if (age is None or age >= _LIVE_TTL_S) and sym not in _LIVE_REFRESHING and len(_LIVE_REFRESHING) < 8:
        _LIVE_REFRESHING.add(sym)

        def _work():
            try:
                _fetch_live_quote(sym)
            finally:
                _LIVE_REFRESHING.discard(sym)
        _th.Thread(target=_work, daemon=True, name=f"live_{sym}").start()
    if not entry or age > _LIVE_MAX_AGE_S:
        return None
    return dict(entry["quote"], age_seconds=round(age, 1))


# ── Live quotes for every ticker on screen ────────────────────────────────
# The tape, the Terminal rows and anything else that shows a ticker poll
# every 3 s. Pages ask for symbols; one background refresher fetches every
# symbol asked for in the last minute in a single batched request (Alpaca
# snapshots) and every reader shares the result, so traffic to the provider
# does not grow with the number of open tabs. Without Alpaca credentials it
# falls back to Yahoo per-symbol charts at a slower, capped pace.
_LQ_TTL_S = 3            # batched Alpaca refresh
_LQ_YAHOO_TTL_S = 10     # per-symbol Yahoo fallback
_LQ_YAHOO_MAX = 12       # maximum fallback requests per batch
_LQ_WANT_S = 60          # a symbol stays wanted this long after a request
_LQ_MAX_AGE_S = 90       # older quotes are not served as live
_LQ_CACHE: dict = {}     # sym -> {"at": float, "quote": dict}
_LQ_WANTED: dict = {}    # sym -> last requested (time.time())
_LQ_YAHOO_ATTEMPTED: dict = {}  # sym -> last fallback attempt, including failures
# Request threads add symbols while the refresher reads them. Iterating the
# dict while another thread inserts raised "dictionary changed size during
# iteration" inside the background thread, which died silently every cycle —
# so the feed never filled under real traffic. Every access goes through this.
_LQ_LOCK = threading.Lock()
_LQ_STATE: dict = {"at": 0.0, "refreshing": False, "feed": None, "started_at": 0.0, "gen": 0, "stage": ""}
# One refresh normally takes a second or two. If the thread has not finished after this long it is stuck inside a provider
# call, and a new one must be allowed to start, or the whole feed stays empty until the web service restarts.
_LQ_STUCK_S = 30


def _alpaca_ts(value) -> int | None:
    """RFC 3339 with up to nanoseconds → epoch seconds."""
    import re as _re
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    text = _re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return None


def _quote_from_alpaca_snapshot(snap: dict, today) -> dict | None:
    """Pure: one live quote from an Alpaca v2 snapshot.

    Before today's session opens, `dailyBar` is still the previous session,
    so its close is the prior close; once today's bar exists, the prior
    close is `prevDailyBar`. `ext` names the session of the trade's own ET
    clock time ("pre", "post", "overnight") or None in regular hours.
    """
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    trade = (snap or {}).get("latestTrade") or {}
    price, epoch = trade.get("p"), _alpaca_ts(trade.get("t"))
    if price is None or not epoch:
        return None
    daily = snap.get("dailyBar") or {}
    prev_bar = snap.get("prevDailyBar") or {}
    daily_epoch = _alpaca_ts(daily.get("t"))
    daily_day = datetime.fromtimestamp(daily_epoch, et).date() if daily_epoch else None
    prev_close = daily.get("c") if (daily_day and daily_day < today) else prev_bar.get("c")
    when = datetime.fromtimestamp(epoch, et)
    mins = when.hour * 60 + when.minute
    ext = None
    if mins < 240 or mins >= 1200:
        ext = "overnight"
    elif mins < 570:
        ext = "pre"
    elif mins >= 960:
        ext = "post"
    pct = round((float(price) / float(prev_close) - 1) * 100, 2) if prev_close else None
    out = {"price": round(float(price), 4), "epoch": epoch, "prev_close": prev_close,
           "change_pct": pct, "ext": ext}
    lq = (snap or {}).get("latestQuote") or {}
    try:
        b, a = float(lq.get("bp") or 0), float(lq.get("ap") or 0)
        if b > 0 and a >= b:
            out.update(bid=round(b, 4), ask=round(a, 4), bid_size=lq.get("bs"), ask_size=lq.get("as"))
    except (TypeError, ValueError):
        pass
    if daily_day == today:
        # Today's session so far, for drawing today's daily candle.
        out.update(day_open=daily.get("o"), day_high=daily.get("h"),
                   day_low=daily.get("l"), day_volume=daily.get("v"),
                   # The regular session's own close and date, so the daily
                   # chart can draw today's candle after the bell too.
                   day_close=daily.get("c"), day_epoch=daily_epoch)
    return out


def _alpaca_snapshots(symbols: list[str]) -> dict:
    """One batched snapshot call per 100 symbols. {} without credentials."""
    import os as _os
    key = (_os.environ.get("ALPACA_API_KEY") or _os.environ.get("APCA_API_KEY_ID") or "").strip()
    secret = (_os.environ.get("ALPACA_SECRET_KEY") or _os.environ.get("APCA_API_SECRET_KEY") or "").strip()
    if not (key and secret) or not symbols:
        return {}
    import requests as _req
    from zoneinfo import ZoneInfo
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    configured = (_os.environ.get("ALPACA_MARKET_DATA_FEED") or "").strip().lower()
    feeds = [_LQ_STATE["feed"]] if _LQ_STATE["feed"] else (
        [configured] if configured in ("sip", "iex") else ["sip", "iex"])
    today = datetime.now(ZoneInfo("America/New_York")).date()
    out: dict = {}
    for i in range(0, len(symbols), 100):
        chunk = symbols[i:i + 100]
        for feed in feeds:
            try:
                r = _req.get("https://data.alpaca.markets/v2/stocks/snapshots",
                             params={"symbols": ",".join(chunk), "feed": feed},
                             headers=headers, timeout=6)
            except Exception:
                continue
            if r.status_code in (401, 403, 422) and feed != feeds[-1]:
                continue   # real-time SIP not on this plan → IEX
            if r.status_code != 200:
                break
            _LQ_STATE["feed"] = feed
            payload = r.json() or {}
            snaps = payload.get("snapshots", payload) if isinstance(payload, dict) else {}
            for sym, snap in (snaps or {}).items():
                q = _quote_from_alpaca_snapshot(snap or {}, today)
                if q:
                    q["source"] = "Alpaca " + feed.upper()
                    out[sym.upper()] = q
            break
    return out


def _lq_is_fresh(q: dict, session: str, now: float) -> bool:
    """A trade is live if it is recent for the session that is trading.

    While nothing trades (weekend, holiday) the last print is the right one
    to show however old it is.
    """
    if session not in ("pre", "regular", "post", "overnight"):
        return True
    # 8 PM-4 AM: most names never trade overnight, so their latest print is
    # the after-hours close (or the bell). That is still the right print to
    # show - dropping it left those tickers with no extended move at all once
    # the post-session quotes aged out. A real overnight trade (Blue Ocean
    # bars, below) replaces it whenever one is newer.
    if session == "overnight":
        return bool(q.get("epoch"))
    limit = 120
    return bool(q.get("epoch")) and now - q["epoch"] <= limit


def _schwab_live(symbols: list[str]) -> dict:
    """Schwab real-time quotes in the live-quote shape, or {}."""
    import schwab as _schwab
    from zoneinfo import ZoneInfo
    entries = _schwab.fetch_quotes(symbols)
    out = {}
    et = ZoneInfo("America/New_York")
    for sym, entry in entries.items():
        q = _schwab.parse_quote_entry(entry)
        if not q:
            continue
        when = datetime.fromtimestamp(q["epoch"], et)
        mins = when.hour * 60 + when.minute
        q["ext"] = ("overnight" if (mins < 240 or mins >= 1200) else
                    "pre" if mins < 570 else "post" if mins >= 960 else None)
        q["source"] = "Schwab real-time"
        out[sym] = q
    return out


# Both gunicorn workers keep a live-quote cache. Sharing the newest print per
# symbol through one file means every poll — whichever worker answers it —
# shows the same, newest price instead of alternating between two feeds.
_LQ_SHARED_PATH = "/tmp/tradestaar-live-quotes.json"
_LQ_SHARE_STATE: dict = {"read_at": 0.0}


def _lq_newer(a: dict | None, b: dict | None) -> bool:
    """True when quote a is a later print than quote b."""
    return (a or {}).get("epoch") is not None and ((a or {}).get("epoch") or 0) > ((b or {}).get("epoch") or 0)


def _lq_share_write() -> None:
    import json as _json
    import os as _os
    import time as _time
    now = _time.time()
    try:
        try:
            with open(_LQ_SHARED_PATH) as fh:
                shared = _json.load(fh) or {}
        except Exception:
            shared = {}
        for sym, entry in list(_LQ_CACHE.items()):
            if now - entry["at"] > _LQ_MAX_AGE_S:
                continue
            other = shared.get(sym)
            if not other or not _lq_newer(other.get("quote"), entry["quote"]):
                shared[sym] = {"at": entry["at"], "quote": entry["quote"]}
        shared = {k: v for k, v in shared.items() if now - float(v.get("at") or 0) <= _LQ_MAX_AGE_S}
        tmp = _LQ_SHARED_PATH + f".{_os.getpid()}"
        with open(tmp, "w") as fh:
            _json.dump(shared, fh)
        _os.replace(tmp, _LQ_SHARED_PATH)
    except Exception:
        pass


def _lq_share_read(now: float) -> None:
    """Adopt the other worker's newer prints (at most once a second)."""
    import json as _json
    if now - _LQ_SHARE_STATE["read_at"] < 1.0:
        return
    _LQ_SHARE_STATE["read_at"] = now
    try:
        with open(_LQ_SHARED_PATH) as fh:
            shared = _json.load(fh) or {}
    except Exception:
        return
    for sym, entry in shared.items():
        try:
            if now - float(entry.get("at") or 0) > _LQ_MAX_AGE_S:
                continue
            mine = _LQ_CACHE.get(sym)
            if not mine or now - mine["at"] > _LQ_MAX_AGE_S or _lq_newer(entry.get("quote"), mine["quote"]):
                _LQ_CACHE[sym] = {"at": float(entry["at"]), "quote": entry["quote"]}
        except Exception:
            continue


def _refresh_live_quotes() -> bool:
    import time as _time
    now = _time.time()
    with _LQ_LOCK:
        for s in [s for s, t in _LQ_WANTED.items() if now - t > _LQ_WANT_S]:
            _LQ_WANTED.pop(s, None)
            _LQ_YAHOO_ATTEMPTED.pop(s, None)
        snapshot = dict(_LQ_WANTED)
    wanted = sorted(snapshot, key=lambda s: -snapshot[s])
    if not wanted:
        return False
    quotes = {}
    _LQ_STATE["stage"] = "schwab"
    # 1. Schwab: real-time, every exchange, pre/post included. Needs the
    #    owner's Schwab connection with Market Data access.
    try:
        quotes.update(_schwab_live(wanted[:400]))
    except Exception as exc:
        logger.debug("live quotes (schwab) failed: %s", exc)
    # 2. Alpaca snapshots for anything Schwab did not answer. The free IEX
    #    feed sees one exchange: before the open its "latest trade" can be an
    #    hour old, which is a stale print, not a live one — drop those.
    rest = [s for s in wanted if s not in quotes]
    _LQ_STATE["stage"] = "alpaca"
    if rest:
        try:
            session = pulse_session()
            for sym, q in _alpaca_snapshots(rest[:300]).items():
                if _lq_is_fresh(q, session, now):
                    quotes[sym] = q
        except Exception as exc:
            logger.debug("live quotes (alpaca) failed: %s", exc)
    # Outside the bell a quote with no extended print (the regular close) is
    # the fallback, not the answer: set it aside so the overnight bars and
    # Yahoo can still supply the after-hours / 24H print, and use it only if
    # neither has one.
    plain = {}
    if pulse_session() != "regular":
        # Only names we hold no extended print for: once one is held, the
        # never-step-back rule below keeps it, and Yahoo is left alone.
        plain = {s: q for s, q in quotes.items() if not q.get("ext") and
                 not ((_LQ_CACHE.get(s) or {}).get("quote") or {}).get("ext")}
        for s in plain:
            quotes.pop(s, None)
    # 8 PM-4 AM: Schwab's last print is the 8 PM after-hours close. The
    # overnight (24H) session trades on Blue Ocean; use its latest bar for
    # every symbol when it is newer, so the tape, watchlists and Terminal all
    # show the same latest trade instead of each its own fallback.
    try:
        if pulse_session() == "overnight":
            from overnight_data import latest_overnight_bars
            if now - _LQ_STATE.get("overnight_at", 0) >= 10:     # minute bars: 10 s is plenty
                _LQ_STATE["overnight_at"] = now
                _LQ_STATE["overnight_bars"] = latest_overnight_bars(wanted[:200])
            for sym, bar in (_LQ_STATE.get("overnight_bars") or {}).items():
                held = quotes.get(sym) or plain.get(sym) or {}
                if bar.get("close") and int(bar.get("time") or 0) > int(held.get("epoch") or 0):
                    # The close to measure against: this quote's, else the last
                    # one we held for the symbol (an overnight bar has none).
                    base = held.get("day_close") or held.get("prev_close") or \
                        ((_LQ_CACHE.get(sym) or {}).get("quote") or {}).get("day_close") or \
                        ((_LQ_CACHE.get(sym) or {}).get("quote") or {}).get("prev_close")
                    quotes[sym] = dict(held, price=round(float(bar["close"]), 4), epoch=int(bar["time"]),
                                       ext="overnight", prev_close=base,
                                       change_pct=round((float(bar["close"]) / float(base) - 1) * 100, 2) if base else None,
                                       source="Blue Ocean 24H via Alpaca" + (" (may lag)" if bar.get("source") == "alpaca_overnight" else ""))
    except Exception as exc:
        logger.debug("live quotes (overnight) failed: %s", exc)
    # Before and after the bell Alpaca's free feed is thin, so more symbols
    # fall through to Yahoo; cover a full watchlist screen then.
    yahoo_max = _LQ_YAHOO_MAX * 4 if pulse_session() in ("pre", "post", "overnight") else _LQ_YAHOO_MAX
    missing = [s for s in wanted if s not in quotes]
    _LQ_STATE["stage"] = "yahoo"
    if missing:
        # Apply per-symbol cadence before the batch cap. Oldest attempts go
        # first, even when another screen continually requests its symbols.
        # Keep unsuccessful attempts too, so an unavailable ticker cannot
        # monopolize every Yahoo batch.
        stale = [s for s in missing
                 if now - max(_LQ_YAHOO_ATTEMPTED.get(s, 0),
                              (_LIVE_CACHE.get(s) or {}).get("at", 0))
                 >= (300 if s in plain else _LQ_YAHOO_TTL_S)]
        stale.sort(key=lambda s: _LQ_YAHOO_ATTEMPTED.get(s, 0))
        batch = stale[:yahoo_max]
        for s in batch:
            _LQ_YAHOO_ATTEMPTED[s] = now
        try:
            from concurrent.futures import ThreadPoolExecutor
            if batch:
                # Not `with`: leaving a with-block waits for every call, so one hung request would hold the whole
                # refresh forever. Wait a bounded time, then carry on with what has answered.
                from concurrent.futures import wait as _wait
                ex = ThreadPoolExecutor(max_workers=6)
                try:
                    _wait([ex.submit(_fetch_live_quote, sym) for sym in batch], timeout=20)
                finally:
                    ex.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            logger.debug("live quotes (yahoo) failed: %s", exc)
        # A successful per-symbol cache can serve names outside this batch;
        # do not re-date it as live after the underlying quote expires.
        for s in missing:
            entry = _LIVE_CACHE.get(s) or {}
            lq = entry.get("quote") if _time.time() - entry.get("at", 0) <= _LQ_MAX_AGE_S else None
            if lq and (pulse_session() != "regular" or _lq_is_fresh(lq, "regular", _time.time())):
                base = lq.get("prev_close")
                quotes[s] = {"price": lq["price"], "epoch": lq["epoch"], "prev_close": base,
                             "change_pct": round((lq["price"] / float(base) - 1) * 100, 2) if base else None,
                             "ext": lq.get("ext"), "source": "Yahoo",
                             "day_close": lq.get("day_close")}
    for s, q in plain.items():
        y = quotes.get(s)
        if not y or (not y.get("ext") and (y.get("epoch") or 0) < (q.get("epoch") or 0)):
            quotes[s] = q
    _LQ_STATE["stage"] = "merge"
    stamp = _time.time()
    session_now = pulse_session()
    for s, q in quotes.items():
        # Never step back to an older print: a slower fallback (Yahoo) can
        # answer with a trade older than the one already shown.
        held = _LQ_CACHE.get(s)
        if held and (held["quote"].get("epoch") or 0) > (q.get("epoch") or 0):
            if stamp - held["at"] <= _LQ_MAX_AGE_S:
                continue
            if session_now != "regular" and stamp - (held["quote"].get("epoch") or 0) <= 4 * 86400:
                # Outside the bell nothing new trades for most names, so a
                # source that only knows the regular close must not replace the
                # after-hours print we already have (that hid the 24H move).
                held["at"] = stamp
                continue
        quote_at = (_LIVE_CACHE.get(s) or {}).get("at", stamp) if q.get("source") == "Yahoo" else stamp
        _LQ_CACHE[s] = {"at": quote_at, "quote": q}
    _lq_share_write()
    counts: dict = {}
    for q in quotes.values():
        counts[q.get("source") or "?"] = counts.get(q.get("source") or "?", 0) + 1
    _LQ_STATE["sources"] = counts
    _LQ_STATE["wanted"] = len(wanted)
    _LQ_STATE["unanswered"] = len(set(wanted) - set(quotes))
    return bool(quotes)


def live_quotes(symbols) -> dict:
    """Latest shared quotes for these symbols — never blocks.

    Marks the symbols as wanted and starts one background refresh when the
    batch is older than its TTL. Returns {SYM: quote} for symbols with a
    quote younger than _LQ_MAX_AGE_S; anything else is simply absent and the
    caller keeps its slower value. Off under TRADESTAAR_NO_BACKGROUND.
    """
    import os as _os
    import time as _time
    import threading as _th
    if _os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() in ("1", "true", "yes"):
        return {}
    now = _time.time()
    syms = []
    for s in symbols or []:
        s = (s or "").upper().strip()
        if s and len(s) <= 12 and s not in ("ES", "NQ", "VIX"):
            syms.append(s)
    with _LQ_LOCK:
        for s in syms:
            _LQ_WANTED[s] = now
    stuck = _LQ_STATE["refreshing"] and now - (_LQ_STATE.get("started_at") or 0) > _LQ_STUCK_S
    if now - _LQ_STATE["at"] >= _LQ_TTL_S and (not _LQ_STATE["refreshing"] or stuck):
        if stuck:
            logger.warning("live quotes refresh stuck %.0fs in stage %r; starting a new one",
                           now - _LQ_STATE["started_at"], _LQ_STATE.get("stage"))
        _LQ_STATE["gen"] = gen = (_LQ_STATE.get("gen") or 0) + 1
        _LQ_STATE["refreshing"] = True
        _LQ_STATE["started_at"] = now
        _LQ_STATE["at"] = now

        def _work():
            try:
                if _refresh_live_quotes():
                    _LQ_STATE["last_ok"] = _time.time()
                    _LQ_STATE["last_error"] = ""
                else:
                    _LQ_STATE["last_error"] = "No quotes returned by configured providers"
            except Exception as exc:
                # Never die silently again: record it for /api/live/status.
                _LQ_STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
                logger.warning("live quotes refresh failed: %s", exc, exc_info=True)
            finally:
                if _LQ_STATE.get("gen") == gen:       # a replaced (stuck) thread must not clear its successor's flag
                    _LQ_STATE["refreshing"] = False
        _th.Thread(target=_work, daemon=True, name="live_quotes").start()
    _lq_share_read(now)
    out = {}
    for s in syms:
        entry = _LQ_CACHE.get(s)
        if entry and now - entry["at"] <= _LQ_MAX_AGE_S:
            out[s] = dict(entry["quote"])
    return out


def live_quotes_status() -> dict:
    """What the shared live feed is doing — for /api/live/status."""
    import time as _time
    now = _time.time()
    last_ok = _LQ_STATE.get("last_ok") or 0
    try:
        import schwab as _schwab
        schwab_md = _schwab.market_data_status()
    except Exception as exc:
        schwab_md = {"error": type(exc).__name__}
    return {
        "last_refresh_ok_s_ago": round(now - last_ok, 1) if last_ok else None,
        "last_error": _LQ_STATE.get("last_error") or "",
        "refreshing": bool(_LQ_STATE.get("refreshing")),
        "refreshing_for_s": round(now - _LQ_STATE["started_at"], 1) if _LQ_STATE.get("refreshing") and _LQ_STATE.get("started_at") else 0,
        "refresh_stage": _LQ_STATE.get("stage") or "",
        "symbols_wanted": _LQ_STATE.get("wanted", 0),
        "symbols_unanswered": _LQ_STATE.get("unanswered", 0),
        "quotes_by_source": _LQ_STATE.get("sources") or {},
        "alpaca_feed": _LQ_STATE.get("feed"),
        "schwab_market_data": schwab_md,
        "session": pulse_session(),
    }


def overlay_live_tape(items: list[dict]) -> list[dict]:
    """Copy of tape items with the freshest prices laid over them.

    Stocks and ETFs from live_quotes(); ES, NQ and VIX from the fast pulse
    feed. Items without a fresh quote keep the slower cached value.
    """
    items = [dict(i) for i in (items or [])]
    live = live_quotes([i.get("symbol") for i in items])
    fast = fast_pulse_quotes()
    try:
        overnight = pulse_session() == "overnight"
    except Exception:
        overnight = False
    for item in items:
        sym = item.get("symbol")
        q = live.get(sym)
        if q and q.get("price") is not None:
            ext = q.get("ext")
            if overnight and sym not in ("ES", "NQ", "VIX"):
                # 8 PM-4 AM every ticker reads as one 24H move from the last
                # regular close: an after-hours close (or the bell itself, for
                # a name that has not traded since) is where it stands now.
                if not ext:
                    q = dict(q, day_close=q.get("day_close") or q["price"])
                ext = "overnight"
            # Pre-market / after-hours / overnight prints ride alongside the
            # regular session instead of replacing it: a +1.1% after-hours
            # bounce must not read as the day's move on a -3.7% day.
            if ext in ("pre", "post", "overnight"):
                # Measure the extended move from the regular close: the quote's
                # own, else the tape item's regular-session price.
                base = q.get("day_close") or q.get("regular_close") or q.get("prev_close") or \
                    (item.get("price") if item.get("change_pct") is not None else None)
                item["ext"] = ext
                item["ext_price"] = round(float(q["price"]), 2)
                item["ext_pct"] = (round((float(q["price"]) / float(base) - 1) * 100, 2)
                                   if base else q.get("change_pct"))
                item["live"] = True
                if item.get("price") is None or item.get("change_pct") is None:
                    # No regular-session numbers from the slower feed: take
                    # the session close for the price, and the day's move only
                    # when the quote knows both closes. Never let an
                    # extended-hours move pose as the day's change.
                    dc, pc = q.get("day_close"), q.get("prev_close")
                    if item.get("price") is None:
                        item["price"] = round(float(base), 2) if base else item["ext_price"]
                    if item.get("change_pct") is None and dc and pc:
                        item["change_pct"] = round((float(dc) / float(pc) - 1) * 100, 2)
                continue
            item["price"] = round(float(q["price"]), 2)
            if q.get("change_pct") is not None:
                item["change_pct"] = q["change_pct"]
            if ext:
                item["ext"] = ext
            item["live"] = True
            continue
        f = fast.get(sym) if sym in ("ES", "NQ", "VIX") else None
        if f:
            item["price"] = f["price"]
            item["change_pct"] = f["pct"]
            item["live"] = True
    return items


def get_market_tape() -> list[dict]:
    """SPY/QQQ/DIA/IWM/VIX for the global tape — NEVER blocks the request.

    Returns the cached snapshot immediately. If the cache is stale, kicks
    off a background refresh and returns the stale data; the 45s JS poll
    picks up the fresh numbers without a page reload.
    """
    import time as _time
    now = _time.time()
    items = _TAPE_CACHE["items"]
    if items and now - _TAPE_CACHE["at"] < _TAPE_TTL_S:
        return items
    # Stale or cold: kick off background refresh, return what we have
    # (possibly empty). The 45s JS poll fills it in — never block the page.
    _refresh_tape_bg()
    return items


def tape_age_seconds() -> float | None:
    """How old the cached tape is, or None if it has never been filled.

    get_market_tape hands back stale items rather than blocking, which is the
    right call for a page load and the wrong one for a reader who cannot tell
    a scrolling tape from a frozen one.
    """
    import time as _time
    if not _TAPE_CACHE["items"] or not _TAPE_CACHE["at"]:
        return None
    return round(_time.time() - _TAPE_CACHE["at"], 1)
