"""ADSK's 'Four ways to value it' showed Forward earnings unavailable (FMP plan)
and Vs. peers 'not enough comparable peers'. Yahoo now fills both gaps."""
from datetime import datetime, timezone

import pandas as pd

import buy_price as bp
import thesis as th


class _YT:
    def __init__(self, info):
        self.earnings_estimate = pd.DataFrame(
            {"avg": [2.6, 10.9, 12.4], "numberOfAnalysts": [24, 27, 25]}, index=["0q", "0y", "+1y"])
        self.revenue_estimate = pd.DataFrame(
            {"avg": [1.8e9, 7.0e9, 7.9e9]}, index=["0q", "0y", "+1y"])
        self.info = info


def _ts(y, m, d):
    return datetime(y, m, d, tzinfo=timezone.utc).timestamp()


def test_yahoo_estimates_shape_feeds_forward_method():
    est = bp.yahoo_estimates("ADSK", yt=_YT({"nextFiscalYearEnd": _ts(2027, 1, 31)}))
    assert [r["date"] for r in est["rows"]] == ["2027-01-31", "2028-01-31"]
    m = bp.forward_method(est, 300.0, now=datetime(2026, 12, 6, tzinfo=timezone.utc))
    assert m["usable"] and m["fair"] > 0 and "Yahoo" in m["note"] and "$12.40" in m["note"]


def test_yahoo_estimates_from_last_fiscal_year_end():
    est = bp.yahoo_estimates("X", yt=_YT({"lastFiscalYearEnd": _ts(2026, 1, 31)}))
    assert est["rows"][0]["date"] == "2027-01-31"


def test_fmp_failure_falls_back_to_yahoo(monkeypatch):
    import quarter_fmp
    bp._EST.clear()
    monkeypatch.setattr(quarter_fmp, "_get_detail", lambda *a: (None, "your FMP plan does not include this data"))
    # Never the network in a test: CI can reach Nasdaq, the sandbox can't.
    monkeypatch.setattr(bp, "nasdaq_estimates", lambda t: {"reason": "HTTP 403"})
    monkeypatch.setattr(bp, "_store_put", lambda k, v: None)
    monkeypatch.setitem(bp._SKIP, "yahoo", 0.0)
    monkeypatch.setattr(bp, "yahoo_estimates", lambda t, fy_end=None: {"rows": [{"date": "2027-01-31", "epsAvg": 1.0}], "source": "Yahoo consensus"})
    assert bp.fetch_estimates("ADSK")["source"] == "Yahoo consensus"
    bp._EST.clear()
    monkeypatch.setattr(bp, "yahoo_estimates", lambda t, fy_end=None: {"reason": "no estimates"})
    monkeypatch.setattr(bp, "nasdaq_estimates", lambda t: {"reason": "HTTP 403"})
    monkeypatch.setattr(bp, "_store_get", lambda k, a: None)
    monkeypatch.setattr(bp, "_store_put", lambda k, v: None)
    assert "FMP" in bp.fetch_estimates("ADSK")["reason"]
    bp._EST.clear()


def test_yahoo_peer_metrics_in_finnhub_field_names():
    th._YAHOO_PEER.clear()
    m = th.yahoo_peer_metrics("CRM", info_fn=lambda s: {
        "trailingPE": 40.0, "priceToSalesTrailing12Months": 7.0,
        "marketCap": 250e9, "freeCashflow": 12.5e9, "revenueGrowth": 0.09})
    assert m == {"peTTM": 40.0, "psTTM": 7.0, "pfcfShareTTM": 20.0, "revenueGrowthTTMYoy": 9.0}


def test_peers_with_no_finnhub_multiple_are_filled_from_yahoo(monkeypatch):
    import finnhub_ttm
    th._YAHOO_PEER.clear()
    monkeypatch.setattr(finnhub_ttm, "fetch_finnhub_metrics", lambda t: {"_raw_metric": {}})
    monkeypatch.setattr(th, "_fill_peer_metrics", lambda s: {"peTTM": {"CRM": 40.0, "INTU": 55.0, "ADBE": 22.0}[s]})
    out = th.peer_comparison("ADSK", 300.0, 50.0, 0.12, peers=["CRM", "INTU", "ADBE"])
    assert out["available"] and out["median_pe"] == 40.0


def test_yahoo_rate_limit_retries_once_then_reports_it():
    class YFRateLimitError(Exception):
        pass

    class Boom:
        calls = 0

        @property
        def earnings_estimate(self):
            Boom.calls += 1
            raise YFRateLimitError()
    out = bp.yahoo_estimates("AVGO", yt=Boom(), sleep=lambda s: None)
    assert out == {"reason": "rate-limited"} and Boom.calls == 2


def test_yahoo_uses_the_filings_fiscal_year_end_without_info():
    yt = _YT(None)
    type(yt).info = property(lambda self: (_ for _ in ()).throw(AssertionError("info called")))
    est = bp.yahoo_estimates("AVGO", yt=yt, fy_end="2025-11-02")
    assert [r["date"] for r in est["rows"]] == ["2026-11-02", "2027-11-02"]


def test_nasdaq_forecast_rows():
    payload = {"data": {"yearlyForecast": {"rows": [
        {"fiscalEnd": "Oct 2026", "consensusEPSForecast": 10.1, "noOfEstimates": 30},
        {"fiscalEnd": "Oct 2027", "consensusEPSForecast": "$12.75", "noOfEstimates": "28"}]}}}

    class R:
        status_code = 200

        def json(self):
            return payload
    est = bp.nasdaq_estimates("AVGO", get=lambda *a, **k: R())
    assert est["rows"][1] == {"date": "2027-10-31", "epsAvg": 12.75, "revenueAvg": None, "numAnalystsEps": 28}
    m = bp.forward_method(est, 300.0, now=datetime(2026, 12, 6, tzinfo=timezone.utc))
    assert m["usable"] and "Nasdaq" in m["note"]


def test_estimates_fall_back_to_the_saved_copy(monkeypatch):
    import quarter_fmp
    bp._EST.clear()
    store = {}
    monkeypatch.setattr(bp, "_store_put", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(bp, "_store_get", lambda k, age: store.get(k))
    monkeypatch.setattr(quarter_fmp, "_get_detail", lambda *a: (None, "plan"))
    good = {"rows": [{"date": "2027-10-31", "epsAvg": 1.0}], "source": "Nasdaq consensus"}
    monkeypatch.setattr(bp, "yahoo_estimates", lambda t, fy_end=None: {"reason": "rate-limited"})
    monkeypatch.setattr(bp, "nasdaq_estimates", lambda t: good)
    assert bp.fetch_estimates("AVGO") == good
    bp._EST.clear()
    monkeypatch.setattr(bp, "nasdaq_estimates", lambda t: {"reason": "HTTP 403"})
    assert bp.fetch_estimates("AVGO") == good
    bp._EST.clear()


def test_peer_list_survives_a_finnhub_rate_limit(monkeypatch):
    import intel_engine
    import database
    store = {"peers:AVGO": '{"t": 9999999999, "v": ["NVDA", "AMD", "QCOM"]}'}
    monkeypatch.setenv("FINNHUB_API_KEY", "k")
    monkeypatch.setattr(database, "get_setting", lambda k: store.get(k))
    monkeypatch.setattr(intel_engine, "_fh_is_rate_limited", lambda: True)
    assert th.fetch_peers("AVGO") == ["NVDA", "AMD", "QCOM"]


SCREEN = [
    {"symbol": "AVGO", "industry": "Semiconductors", "marketCap": "1,500,000,000,000", "country": "United States"},
    {"symbol": "NVDA", "industry": "Semiconductors", "marketCap": "4,000,000,000,000", "country": "United States"},
    {"symbol": "AMD", "industry": "Semiconductors", "marketCap": "300,000,000,000", "country": "United States"},
    {"symbol": "TSM", "industry": "Semiconductors", "marketCap": "1,200,000,000,000", "country": "Taiwan"},
    {"symbol": "QCOM", "industry": "Semiconductors", "marketCap": "180,000,000,000", "country": "United States"},
    {"symbol": "BRK/B", "industry": "Semiconductors", "marketCap": "9", "country": "United States"},
    {"symbol": "AAPL", "industry": "Computer Manufacturing", "marketCap": "4,000,000,000,000", "country": "United States"},
]


def test_nasdaq_peers_same_industry_largest_first():
    assert th.nasdaq_peers("AVGO", rows=SCREEN) == ["NVDA", "AMD", "QCOM"]
    assert th.nasdaq_peers("ZZZZ", rows=SCREEN) == []


def test_nasdaq_pe_from_summary():
    th._NASDAQ_PE.clear()

    class R:
        status_code = 200

        def json(self):
            return {"data": {"summaryData": {"PERatio": {"label": "P/E Ratio", "value": "45.12"}}}}
    assert th.nasdaq_peer_metrics("NVDA", get=lambda *a, **k: R()) == {"peTTM": 45.12}
    th._NASDAQ_PE.clear()


def test_peer_list_falls_back_to_nasdaq(monkeypatch):
    import intel_engine
    import database
    monkeypatch.setenv("FINNHUB_API_KEY", "k")
    monkeypatch.setattr(database, "get_setting", lambda k: None)
    monkeypatch.setattr(intel_engine, "_fh_is_rate_limited", lambda: True)
    monkeypatch.setattr(th, "nasdaq_peers", lambda t, limit=8: ["NVDA", "AMD", "QCOM"])
    assert th.fetch_peers("AVGO") == ["NVDA", "AMD", "QCOM"]


def test_unavailable_peers_say_why():
    out = th.peer_comparison("AVGO", 300.0, 40.0, 0.2, peers=["NVDA", "AMD"],
                             metrics_fn=lambda t: {"peTTM": 40.0})
    assert not out["available"] and "2 industry peers found, 2 with a usable P/E" in out["reason"]
    assert "2 industry peers" in bp.peers_method(out, 300.0, 0.2)["note"]
