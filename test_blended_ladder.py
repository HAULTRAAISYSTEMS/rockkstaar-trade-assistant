"""Ladder = middle of the cash-flow model and the stock's own multiple history;
own history reaches back past the valuation table; peers compared like for like."""
import math
from datetime import datetime, timezone

import pytest

import thesis as th


def _daily(n_years=5, start=2021, pe_path=None, eps=4.0):
    """Daily closes whose P/E follows pe_path(i) on constant yearly EPS."""
    n = 252 * n_years
    t0 = datetime(start, 7, 1, tzinfo=timezone.utc).timestamp()
    ts = [int(t0 + i * 86400 * 365 / 252) for i in range(n)]
    closes = [eps * pe_path(i) for i in range(n)]
    return {"timestamps": ts, "closes": closes, "highs": closes, "lows": closes, "opens": closes, "volumes": [1] * n}


def _data(pe_today, vh_years, bh_years, eps=4.0, shares=1.3e9):
    vh = {"rows": [{"period_end": f"{y}-06-30", "price": eps * 40, "pe": 40.0} for y in vh_years]}
    bh = [{"period_end": f"{y}-06-30", "revenue": 1e10, "net_income": eps * shares, "cfo": None, "capex": None,
           "diluted_shares": shares} for y in bh_years][::-1]
    return {"valuation": {"price": eps * pe_today, "pe": pe_today}, "valuation_history": vh, "business_history": bh}


def test_own_history_reaches_back_with_the_sec_history():
    bars = _daily(pe_path=lambda i: 20 + 25 * (i / 1260))      # P/E rose 20x -> 45x over 5 years
    short = th.multiple_history(_data(36.0, [2024, 2025, 2026], []), bars)
    full = th.multiple_history(_data(36.0, [2024, 2025, 2026], range(2019, 2027)), bars)
    assert short["years"] < 2.6 and full["years"] >= 4.5
    assert full["median"] < short["median"]          # the cheaper early years now count


def test_sources_that_disagree_by_a_split_are_rescaled_and_otherwise_not_spliced():
    vh = [("2024-06-30", 4.0), ("2025-06-30", 4.0)]
    d = {"business_history": [{"period_end": f"{y}-06-30", "net_income": 40.0 * 1.3e8, "diluted_shares": 1.3e8}
                              for y in range(2020, 2026)]}
    out = dict(th._extend_per_share(vh, d, "pe"))
    assert out["2021-06-30"] == pytest.approx(4.0)        # 40/share on the old basis, /10 to match
    d_bad = {"business_history": [{"period_end": f"{y}-06-30", "net_income": 7.0 * 1.3e8, "diluted_shares": 1.3e8}
                                  for y in range(2020, 2026)]}
    assert th._extend_per_share(vh, d_bad, "pe") == vh   # 1.75x apart: leave the old years out


def _targets(base=88.0, bull=125.0):
    return {"available": True, "base": base, "bull": bull, "basis": "net income", "basis_key": "earnings",
            "shares": 1.3e9, "ticker": "KLAC"}


def _hist(series, today=35.8, years=5.0):
    return {"available": True, "label": "P/E", "series": sorted(series), "today": today, "years": years}


def test_blend_is_the_middle_of_model_and_history(monkeypatch):
    import buy_price
    monkeypatch.setattr(buy_price, "scorecard", lambda *a, **k: {"available": False})
    series = [30 + (i % 20) for i in range(1000)]           # P/E 30x-49x
    h = _hist(series)
    lv = th.ladder_levels(_targets(), h, {"low": 116.94, "high": 307.37}, 144.5, {}, None)
    hist_accum = 144.5 * th._quantile(h["series"], .5) / 35.8
    hist_load = 144.5 * th._quantile(h["series"], .15) / 35.8
    assert lv["method"] == "blend" and lv["used"] == ["model", "history"]
    assert lv["accum_top"] == pytest.approx((88.0 + hist_accum) / 2)
    assert lv["load_top"] == pytest.approx((88.0 * 0.75 + hist_load) / 2)
    assert "middle of the cash-flow model" in lv["note"]


def test_a_method_that_failed_for_the_stock_sits_out(monkeypatch):
    import buy_price
    monkeypatch.setattr(buy_price, "scorecard", lambda *a, **k: {"methods": [
        {"key": "model", "available": True, "grade": "failed"}, {"key": "history", "available": True, "grade": "worked"}]})
    h = _hist([30 + (i % 20) for i in range(1000)])
    lv = th.ladder_levels(_targets(), h, {"low": 116.94, "high": 307.37}, 144.5, {}, None)
    assert lv["used"] == ["history"] and lv["accum_top"] == pytest.approx(144.5 * th._quantile(h["series"], .5) / 35.8)
    assert "sits out" in lv["note"]


def test_growth_stock_keeps_the_history_anchor():
    h = _hist([200 + (i % 100) for i in range(1000)], today=445.0)
    lv = th.ladder_levels(_targets(base=40.0, bull=55.0), h, {"low": 300.0, "high": 480.0}, 405.0, {}, None)
    assert lv["method"] == "history"                         # TSLA case unchanged


def test_without_two_years_of_history_the_model_stands():
    assert th.ladder_levels(_targets(), _hist([30] * 300, years=1.2), {"low": 116.94, "high": 307.37}, 144.5) is None


def test_peer_growth_compares_multi_year_with_multi_year():
    metrics = {"AMAT": {"peTTM": 30.0, "revenueGrowthTTMYoy": 33, "revenueGrowth5Y": 12},
               "LRCX": {"peTTM": 34.0, "revenueGrowthTTMYoy": 35, "revenueGrowth5Y": 14},
               "ASML": {"peTTM": 36.0, "revenueGrowthTTMYoy": 30, "revenueGrowth5Y": 15}}
    out = th.peer_comparison("KLAC", 144.5, 35.8, 0.13, peers=list(metrics), metrics_fn=lambda t: metrics.get(t, {}))
    assert out["median_growth"] == pytest.approx(0.33) and out["median_growth5"] == pytest.approx(0.14)
    import buy_price
    m = buy_price.peers_method(out, 144.5, 0.13)
    assert m["fair"] == pytest.approx(144.5 * 34.0 * (1 + 1.5 * (0.13 - 0.14)) / 35.8, rel=1e-6)
