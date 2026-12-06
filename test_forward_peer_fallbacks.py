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
    monkeypatch.setattr(bp, "yahoo_estimates", lambda t: {"rows": [{"date": "2027-01-31", "epsAvg": 1.0}], "source": "Yahoo consensus"})
    assert bp.fetch_estimates("ADSK")["source"] == "Yahoo consensus"
    bp._EST.clear()
    monkeypatch.setattr(bp, "yahoo_estimates", lambda t: {"reason": "no estimates"})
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
    monkeypatch.setattr(th, "yahoo_peer_metrics", lambda s: {"peTTM": {"CRM": 40.0, "INTU": 55.0, "ADBE": 22.0}[s]})
    out = th.peer_comparison("ADSK", 300.0, 50.0, 0.12, peers=["CRM", "INTU", "ADBE"])
    assert out["available"] and out["median_pe"] == 40.0
