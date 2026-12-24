"""Source-labelled market bars for the Tradestaar Terminal.

Alpaca is the preferred provider because it exposes an explicit exchange feed.
The caller always receives provenance metadata; a fallback is never described
as consolidated real-time data.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from typing import Any
from zoneinfo import ZoneInfo

import requests


_BASE_URL = "https://data.alpaca.markets/v2/stocks"
_TIMEFRAMES = {
    "1m": "1Min",
    "5m": "5Min",
    "15m": "15Min",
    "1h": "1Hour",
    "1d": "1Day",
    "1wk": "1Week",
    "1mo": "1Month",
}
# Daily-and-longer candles have no trading session to filter on.
_SESSIONLESS = {"1d", "1wk", "1mo"}
_RANGE_DAYS = {
    "1d": 2,
    "5d": 7,
    "1mo": 32,
    "3mo": 95,
    "6mo": 190,
    "1y": 370,
    "2y": 740,
    "5y": 1830,
    "10y": 3660,
    # Everything the provider has. Alpaca's history starts in 2016; Yahoo's
    # goes back to each listing, so "max" asks Yahoo first.
    "max": 365 * 60,
}
_FEED_META = {
    "sip": {
        "label": "SIP LIVE",
        "coverage": "All US exchanges",
        "delay_seconds": 0,
        "realtime": True,
        "comprehensive": True,
    },
    "delayed_sip": {
        "label": "SIP DELAYED",
        "coverage": "All US exchanges",
        "delay_seconds": 900,
        "realtime": False,
        "comprehensive": True,
    },
    "iex": {
        "label": "IEX LIVE",
        "coverage": "IEX exchange only",
        "delay_seconds": 0,
        "realtime": True,
        "comprehensive": False,
    },
}


def _credentials() -> tuple[str, str]:
    return (
        (os.environ.get("ALPACA_API_KEY") or os.environ.get("APCA_API_KEY_ID") or "").strip(),
        (os.environ.get("ALPACA_SECRET_KEY") or os.environ.get("APCA_API_SECRET_KEY") or "").strip(),
    )


def _feed_candidates() -> list[str]:
    configured = os.environ.get("ALPACA_MARKET_DATA_FEED", "auto").strip().lower()
    if configured in _FEED_META:
        return [configured]
    # Prefer the complete consolidated tape. Basic accounts are rejected for
    # recent SIP data, then fall back to the complete 15-minute delayed tape.
    return ["sip", "delayed_sip"]


def chart_feed_candidates() -> list[str]:
    """Feeds for PRICE charts: the consolidated tapes first, then free IEX.

    A free Alpaca account is refused both SIP feeds, which left every chart
    blank (the Radar panel showed the bars feed as "never succeeded"). IEX is
    free and real-time but is one exchange, so its prices can differ a little
    and its volume is only a slice of the market; the chart says so through
    the provider metadata. Volume-comparison code must NOT use this list
    (IEX volume against a consolidated figure would be wrong by tens of times).
    """
    feeds = list(_feed_candidates())
    if "iex" not in feeds:
        feeds.append("iex")
    return feeds


_REJECT_LOGGED: dict[str, float] = {}


def _log_feed_rejection(feed: str, status: int) -> None:
    """One log line per feed per 10 minutes so Render shows why bars are empty."""
    import time as _t
    now = _t.time()
    if now - _REJECT_LOGGED.get(feed, 0.0) < 600:
        return
    _REJECT_LOGGED[feed] = now
    import logging
    logging.getLogger(__name__).warning(
        "alpaca bars: feed %s refused with HTTP %s (plan does not include it)", feed, status)


def _regular_session(timestamp: int) -> bool:
    local = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(
        ZoneInfo("America/New_York")
    )
    minutes = local.hour * 60 + local.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


def _parse_bars(rows: list[dict[str, Any]], include_extended: bool, interval: str) -> dict | None:
    parsed = []
    for row in rows:
        try:
            timestamp = int(datetime.fromisoformat(str(row["t"]).replace("Z", "+00:00")).timestamp())
            values = (
                float(row["o"]), float(row["c"]), float(row["h"]), float(row["l"]),
                int(row.get("v") or 0),
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if min(values[:4]) <= 0:
            continue
        if interval not in _SESSIONLESS and not include_extended and not _regular_session(timestamp):
            continue
        parsed.append((timestamp, *values))
    if not parsed:
        return None
    parsed.sort(key=lambda item: item[0])
    deduped = {row[0]: row for row in parsed}
    ordered = [deduped[key] for key in sorted(deduped)]
    return {
        "timestamps": [row[0] for row in ordered],
        "opens": [row[1] for row in ordered],
        "closes": [row[2] for row in ordered],
        "highs": [row[3] for row in ordered],
        "lows": [row[4] for row in ordered],
        "volumes": [row[5] for row in ordered],
        "data_granularity": interval,
        "exchange_timezone": "America/New_York",
        "currency": "USD",
    }


def _alpaca_bars(ticker: str, interval: str, range_str: str,
                 include_extended: bool,
                 feeds: list[str] | None = None) -> tuple[dict | None, dict | None]:
    key, secret = _credentials()
    timeframe = _TIMEFRAMES.get(interval)
    days = _RANGE_DAYS.get(range_str)
    if not key or not secret or not timeframe or not days:
        return None, None
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    end = datetime.now(timezone.utc)
    # Alpaca's history starts in 2016; asking for earlier can be refused.
    start = max(end - timedelta(days=days), datetime(2015, 1, 1, tzinfo=timezone.utc))
    for feed in (feeds or _feed_candidates()):
        params = {
            "timeframe": timeframe,
            "start": start.isoformat().replace("+00:00", "Z"),
            "end": end.isoformat().replace("+00:00", "Z"),
            "limit": 10000,
            "adjustment": "split",
            "feed": feed,
            "sort": "asc",
        }
        try:
            response = requests.get(
                f"{_BASE_URL}/{ticker}/bars", params=params, headers=headers, timeout=10
            )
            if response.status_code in {401, 403, 422}:
                _log_feed_rejection(feed, response.status_code)
                continue
            response.raise_for_status()
            data = _parse_bars(response.json().get("bars") or [], include_extended, interval)
            if not data:
                continue
            feed_meta = _FEED_META[feed]
            meta = {
                "provider": "Alpaca",
                "feed": feed,
                "feed_label": feed_meta["label"],
                "coverage": feed_meta["coverage"],
                "delay_seconds": feed_meta["delay_seconds"],
                "realtime": feed_meta["realtime"],
                "comprehensive": feed_meta["comprehensive"],
                "official": True,
                "fallback": False,
                "as_of": datetime.fromtimestamp(data["timestamps"][-1], timezone.utc).isoformat(),
                "message": (
                    "Consolidated real-time US market data."
                    if feed == "sip"
                    else "Consolidated US market data delayed by approximately 15 minutes."
                    if feed == "delayed_sip"
                    else "Real-time IEX data; prices and volume may differ from the consolidated market."
                ),
            }
            return data, meta
        except (requests.RequestException, ValueError, TypeError):
            continue
    return None, None



def _enforce_security_history(ticker: str, bars: dict | None, meta: dict | None):
    """Reject reused-ticker candles; keep OHLCV arrays aligned."""
    if str(ticker).upper() != "SPCX" or not bars:
        return bars, meta
    from datetime import date
    from wealth_security_identity import SPACEX
    threshold = date.fromisoformat(SPACEX["first_trade_date"])
    timestamps = bars.get("timestamps") or []
    keys = ("timestamps", "opens", "closes", "highs", "lows", "volumes")
    if any(len(bars.get(key) or []) != len(timestamps) for key in keys):
        return None, {**(meta or {}), "identity_warning": "Inconsistent price arrays; SPCX history withheld"}
    indices = [i for i, ts in enumerate(timestamps)
               if datetime.fromtimestamp(ts, timezone.utc).date() >= threshold]
    if not indices:
        return None, {**(meta or {}), "identity_warning": "No SpaceX-era price bars; recycled ticker history withheld"}
    filtered = {**bars, **{key: [bars[key][i] for i in indices] for key in keys}}
    updated = {**(meta or {}), "history_start": datetime.fromtimestamp(filtered["timestamps"][0], timezone.utc).date().isoformat(),
               "identity_warning": "SPCX ticker was previously used by another instrument; pre-IPO bars excluded"}
    updated["as_of"] = datetime.fromtimestamp(filtered["timestamps"][-1], timezone.utc).isoformat()
    return filtered, updated


def fetch_chart_bars(ticker: str, interval: str, range_str: str,
                     include_extended: bool = False) -> tuple[dict | None, dict]:
    """Return chart bars and a truthful provider/freshness contract."""
    from data_fetcher import _fetch_ohlcv_via_chart_api

    if range_str == "max":
        # Full history (decades) only exists at Yahoo; use it when it returns
        # the candle size asked for, otherwise take what Alpaca has.
        full = _fetch_ohlcv_via_chart_api(
            ticker, interval=interval, range_str="max", include_prepost=False
        )
        if full and (full.get("timestamps") or []) and full.get("data_granularity") in (None, interval):
            full["data_granularity"] = interval
            first = datetime.fromtimestamp(full["timestamps"][0], timezone.utc).date().isoformat()
            meta = {
                "provider": "Yahoo",
                "feed": "yahoo_chart",
                "feed_label": "FULL HISTORY",
                "coverage": "Full listing history · split-adjusted",
                "delay_seconds": None,
                "delay_label": "end of day",
                "realtime": False,
                "comprehensive": True,
                "official": False,
                "fallback": False,
                "as_of": datetime.fromtimestamp(full["timestamps"][-1], timezone.utc).isoformat(),
                "history_start": first,
                "message": "Full price history since " + first + ".",
            }
            return _enforce_security_history(ticker, full, meta)

    data, meta = _alpaca_bars(ticker, interval, range_str, include_extended,
                              feeds=chart_feed_candidates())
    if data and meta:
        return _enforce_security_history(ticker, data, meta)

    fallback = _fetch_ohlcv_via_chart_api(
        ticker, interval=interval, range_str=range_str, include_prepost=include_extended
    )
    timestamps = (fallback or {}).get("timestamps") or []
    credentials_configured = all(_credentials())
    meta = {
        "provider": "Yahoo",
        "feed": "yahoo_chart",
        "feed_label": "YAHOO BACKUP",
        "coverage": "US equities · delayed/unofficial",
        "delay_seconds": None,
        "delay_label": "freshness varies",
        "realtime": False,
        "comprehensive": False,
        "official": False,
        "fallback": True,
        "as_of": (
            datetime.fromtimestamp(timestamps[-1], timezone.utc).isoformat()
            if timestamps else None
        ),
        "message": (
            "The primary Alpaca feed did not return bars, so the chart is using Yahoo backup data. "
            "Yahoo backup bars are not labelled as real-time."
            if credentials_configured else
            "Alpaca market-data credentials are not configured on this server, so the chart is "
            "using Yahoo backup data. Yahoo backup bars are not labelled as real-time."
        ),
    }
    return _enforce_security_history(ticker, fallback, meta)


# Liquid index-tracking funds whose IEX daily close is a sound stand-in for the
# consolidated close. Anything outside this set is NOT filled from IEX: an
# illiquid stock's IEX last trade can sit well away from its official close.
LIQUID_ETFS = frozenset({
    "SPY", "QQQ", "DIA", "IWM", "VTI", "TLT", "IEF", "SHY", "HYG", "LQD", "GLD", "SLV", "USO", "UUP",
    "XLC", "XLY", "XLP", "XLE", "XLF", "XLV", "XLI", "XLB", "XLRE", "XLK", "XLU", "SMH", "SOXX",
})


def daily_closes_fallback(symbol: str, days: int) -> list[float]:
    """Daily closes for a liquid ETF from Alpaca (any feed the plan allows).

    Used only when the primary daily feed returned nothing. [] when the symbol
    is not a liquid ETF, no credentials are set, or every feed refuses.
    """
    sym = (symbol or "").upper()
    if sym not in LIQUID_ETFS or days <= 0:
        return []
    wanted = next((k for k, d in sorted(_RANGE_DAYS.items(), key=lambda kv: kv[1])
                   if k != "max" and d >= days + 5), "2y")
    data, _meta = _alpaca_bars(sym, "1d", wanted, False, feeds=chart_feed_candidates())
    closes = [float(c) for c in ((data or {}).get("closes") or []) if c and c > 0]
    return closes[-days:] if len(closes) > days else closes
