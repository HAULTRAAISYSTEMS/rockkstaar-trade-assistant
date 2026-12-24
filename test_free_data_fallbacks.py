"""When Yahoo and the paid Alpaca feeds refuse a free account, charts and index
closes must come from the free sources already on the account, and volume
profiles must never be built from partial IEX volume."""
import io
import json
from datetime import datetime, timezone

import pytest

import market_data
import market_engine
import schwab


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def _bars(n=3, start=1_700_000_000):
    rows = []
    for i in range(n):
        t = datetime.fromtimestamp(start + i * 86400, timezone.utc).isoformat().replace("+00:00", "Z")
        rows.append({"t": t, "o": 100 + i, "h": 101 + i, "l": 99 + i, "c": 100.5 + i, "v": 1000})
    return rows


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    monkeypatch.delenv("ALPACA_MARKET_DATA_FEED", raising=False)
    market_data._REJECT_LOGGED.clear()


def _feed_router(allowed, calls):
    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params["feed"])
        if params["feed"] in allowed:
            return _Resp(200, {"bars": _bars()})
        return _Resp(403)
    return fake_get


def test_chart_falls_back_to_free_iex_when_both_sip_feeds_refuse(monkeypatch):
    calls = []
    monkeypatch.setattr(market_data.requests, "get", _feed_router({"iex"}, calls))
    data, meta = market_data.fetch_chart_bars("NVDA", "1d", "5d")
    assert calls == ["sip", "delayed_sip", "iex"]
    assert data and meta["feed"] == "iex" and meta["provider"] == "Alpaca"
    assert meta["comprehensive"] is False and "IEX" in meta["coverage"]


def test_chart_prefers_the_consolidated_tape_when_the_plan_allows_it(monkeypatch):
    calls = []
    monkeypatch.setattr(market_data.requests, "get", _feed_router({"sip", "iex"}, calls))
    _data, meta = market_data.fetch_chart_bars("NVDA", "1d", "5d")
    assert calls == ["sip"] and meta["feed"] == "sip"


def test_volume_profile_never_uses_partial_iex_volume(monkeypatch):
    calls = []
    monkeypatch.setattr(market_data.requests, "get", _feed_router({"iex"}, calls))
    data, meta = market_data._alpaca_bars("NVDA", "5m", "1mo", True)   # what radar_data calls
    assert data is None and meta is None
    assert "iex" not in calls


def test_daily_fallback_only_for_liquid_etfs(monkeypatch):
    calls = []
    monkeypatch.setattr(market_data.requests, "get", _feed_router({"iex"}, calls))
    assert market_data.daily_closes_fallback("TINYCO", 60) == []
    assert calls == []                                   # no request for an illiquid stock
    closes = market_data.daily_closes_fallback("SPY", 60)
    assert closes and all(c > 0 for c in closes)


def test_period_days():
    assert market_engine._period_days("60d") == 60
    assert market_engine._period_days("1mo") == 32
    assert market_engine._period_days("2y") == 740
    assert market_engine._period_days("weird") == 90


def test_index_closes_filled_from_backup_when_yahoo_is_refused(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(429))
    monkeypatch.setattr(market_data, "daily_closes_fallback",
                        lambda s, d: [500.0, 501.0, 502.0] if s == "SPY" else [])
    seen = {}
    monkeypatch.setattr(schwab, "fetch_daily_closes",
                        lambda s, d, user_id=None: seen.setdefault("sym", s) and [17.0, 16.5, 16.0])
    out = market_engine._fetch_prices_chart(["SPY", "^VIX", "AAPL"], period="90d")
    assert out["SPY"] == [500.0, 501.0, 502.0]
    assert out["^VIX"] == [17.0, 16.5, 16.0] and seen["sym"] == "$VIX"
    assert out["AAPL"] == []                            # never guessed from a thin source


def test_yahoo_result_is_not_overwritten_by_backup(monkeypatch):
    monkeypatch.setattr(market_engine, "_daily_closes", lambda node: [10.0, 11.0])
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(200, {"chart": {"result": [{}]}}))
    called = []
    monkeypatch.setattr(market_engine, "_backup_daily_closes", lambda t, d: called.append(t) or [1.0])
    out = market_engine._fetch_prices_chart(["SPY"], period="60d")
    assert out["SPY"] == [10.0, 11.0] and called == []


def test_schwab_price_history_parses_candles_and_survives_failures(monkeypatch):
    schwab._PH_STATE.update(blocked_until=0.0, last_error="")
    monkeypatch.setattr(schwab, "load_tokens", lambda uid: {"access_token": "t"})
    body = json.dumps({"candles": [{"close": 18.0}, {"close": 17.5}, {"close": 0}, {"nope": 1}, {"close": 17.0}]})

    class _Ok(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=None: _Ok(body.encode()))
    assert schwab.fetch_daily_closes("$VIX", 2) == [17.5, 17.0]

    def boom(req, timeout=None):
        import urllib.error
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b""))
    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert schwab.fetch_daily_closes("$VIX", 2) == []
    assert schwab._PH_STATE["blocked_until"] > 0      # backed off, did not raise
    schwab._PH_STATE.update(blocked_until=0.0, last_error="")


def test_schwab_price_history_makes_no_request_without_a_connection(monkeypatch):
    schwab._PH_STATE.update(blocked_until=0.0, last_error="")
    monkeypatch.setattr(schwab, "load_tokens", lambda uid: None)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("must not call out"))
    assert schwab.fetch_daily_closes("$VIX", 30) == []


def test_vix_quote_falls_back_to_schwab_when_yahoo_is_refused(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(429))
    monkeypatch.setattr(schwab, "fetch_quotes", lambda syms, user_id=None, fields="": {
        "$VIX": {"quote": {"lastPrice": 16.4, "closePrice": 16.9, "tradeTime": 1_766_530_000_000}}})
    q = market_engine._fetch_vix_quote()
    assert q["level"] == 16.4 and q["source"] == "Schwab VIX quote" and q["as_of_label"].endswith("ET")


def test_vix_quote_is_empty_not_invented_when_every_source_fails(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(429))
    monkeypatch.setattr(schwab, "fetch_quotes", lambda *a, **k: {})
    assert market_engine._fetch_vix_quote() == {}
