"""Tests for the Thesis view engine (thesis.py)."""
import pytest

import thesis


def _data(history, price=100.0, sections=None):
    return {
        "ticker": "TEST",
        "company_name": "Test Corp",
        "sector": "Technology",
        "industry": "Semiconductors",
        "normalized_score": 32.0,
        "verdict": "Good",
        "verdict_class": "good",
        "valuation": {"price": price, "change_pct": 1.5},
        "history": [
            {"revenue_num": r, "net_income_num": ni, "fcf_num": fcf}
            for r, ni, fcf in history
        ],
        "sections": sections or [],
        "red_flags": [],
    }


@pytest.fixture(autouse=True)
def _shares(monkeypatch):
    # 1B shares outstanding; keep Finnhub out of unit tests.
    monkeypatch.setattr(thesis, "_shares_outstanding", lambda ticker, price: 1e9)


def test_targets_order_bear_base_bull():
    d = _data([(100e9, 20e9, 18e9), (90e9, 18e9, 16e9), (80e9, 15e9, 14e9),
               (70e9, 12e9, 11e9), (60e9, 10e9, 9e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["available"] is True
    assert t["bear"] < t["base"] < t["bull"]
    assert t["basis"] == "net income"
    assert t["upside"] == pytest.approx(t["base"] / 100.0 - 1)


def test_target_math_is_transparent():
    # Flat history: growth 0 -> run-rate power, 12x base multiple.
    d = _data([(100e9, 10e9, 9e9)] * 3)
    t = thesis.build_targets(d, "TEST")
    assert t["base"] == pytest.approx(10e9 * 12 / 1e9)
    assert t["bear"] == pytest.approx(10e9 * 0.95 * 7.2 / 1e9)
    assert t["bull"] == pytest.approx(10e9 * 1.05 * 16.2 / 1e9)
    assert t["growth"] == pytest.approx(0.0)


def test_grower_valued_on_run_rate_not_median():
    # Fast grower: the 5-yr median would understate a business earning 72.9B now.
    d = _data([(130e9, 72.9e9, 60e9), (97e9, 55.3e9, 45e9), (61e9, 29.8e9, 26e9),
               (27e9, 4.4e9, 5e9), (17e9, 4.3e9, 3.8e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["power"] == pytest.approx(72.9e9)
    # 67% CAGR clamps to 30% -> 30x base multiple.
    assert t["base"] == pytest.approx(72.9e9 * 1.30 * 30 / 1e9)


def test_decliner_valued_on_cycle_median():
    # Shrinking revenue: peak earnings don't flatter a fading business.
    d = _data([(80e9, 18e9, 16e9), (90e9, 15e9, 14e9), (100e9, 20e9, 18e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["power"] == pytest.approx(18e9)  # median of [18, 15, 20]


def test_negative_recent_earnings_use_run_rate_when_growing():
    # Turnaround case: latest year a loss, revenue still growing -> most
    # recent profitable year, not the loss.
    d = _data([(100e9, -2e9, -1e9), (95e9, 8e9, 7e9), (90e9, 9e9, 8e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["available"] is True
    assert t["basis"] == "net income"
    assert t["power"] == pytest.approx(8e9)


def test_fcf_fallback_when_no_positive_earnings():
    d = _data([(100e9, -5e9, 4e9), (90e9, -3e9, 3e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["available"] is True
    assert t["basis"] == "free cash flow"
    assert t["power"] == pytest.approx(4e9)


def test_sales_fallback_when_no_profits():
    d = _data([(100e9, -5e9, -2e9), (90e9, -3e9, -1e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["available"] is True
    assert t["sales_based"] is True
    # 90B -> 100B revenue growth, growth-scaled base P/S.
    g = 100 / 90 - 1
    assert t["base"] == pytest.approx(100e9 * (1 + g) * (2 + g * 10) / 1e9)


def test_no_history_means_no_targets():
    d = _data([])
    t = thesis.build_targets(d, "TEST")
    assert t["available"] is False
    assert "note" in t


def test_no_shares_means_no_targets(monkeypatch):
    monkeypatch.setattr(thesis, "_shares_outstanding", lambda ticker, price: None)
    d = _data([(100e9, 20e9, 18e9)])
    t = thesis.build_targets(d, "TEST")
    assert t["available"] is False


def test_flags_map_pass_fail_na():
    sections = [{
        "name": "Balance Sheet",
        "rows": [
            {"key": "a", "label": "Good thing", "value": "1.5", "passed": True},
            {"key": "b", "label": "Bad thing", "value": "0.2", "passed": False},
            {"key": "c", "label": "Unknown", "value": "—", "passed": None},
        ],
    }]
    flags = thesis.build_flags(_data([(1, 1, 1)]))
    assert flags == []
    flags = thesis.build_flags(_data([(1, 1, 1)], sections=sections))
    assert [r["status"] for r in flags[0]["rows"]] == ["pass", "fail", "na"]


def test_build_thesis_never_raises():
    out = thesis.build_thesis({"ticker": "X"}, "X")
    assert out["ticker"] == "X"
    assert out["targets"]["available"] is False
    out = thesis.build_thesis(None, "X")
    assert out["ticker"] == "X"


def test_range_bar_geometry():
    d = _data([(100e9, 10e9, 9e9)] * 3)
    t = thesis.build_targets(d, "TEST")
    bar = t["bar"]
    assert bar["bear_pct"] < bar["base_pct"] < bar["bull_pct"]
    assert 0 <= bar["bear_pct"] and bar["bull_pct"] <= 100
    assert bar["price_pct"] is not None


def test_range_labels_sit_under_their_marks_and_read_explains_price():
    # The labels used to be spread evenly, so "Base" sat under the bull mark
    # and "Bull" under today's price. Each label now carries its mark's
    # position, today's price is labeled, and one line says what it means.
    d = _data([(100e9, 10e9, 9e9)] * 3)
    t = thesis.build_targets(d, "TEST")
    labels = {l["key"]: l for l in t["bar"]["labels"]}
    for key in ("bear", "base", "bull"):
        assert labels[key]["pct"] == t["bar"][key + "_pct"]
    assert labels["base"]["text"].startswith("Base $")
    tg = {"bear": 36.0, "base": 74.0, "bull": 104.0}
    assert "above even the bull case" in thesis._price_read(156.93, tg)["text"]
    assert thesis._price_read(156.93, tg)["tone"] == "neg"
    assert "between the base and bull" in thesis._price_read(90.0, tg)["text"]
    assert "below the base case" in thesis._price_read(60.0, tg)["text"]
    assert "below even the bear case" in thesis._price_read(30.0, tg)["text"]
    assert thesis._price_read(None, tg) is None


# --- Route-level tests: the /thesis page renders end to end ---------------

def _route_synthetic():
    return {
        "ticker": "NVDA", "company_name": "NVIDIA Corporation",
        "sector": "Technology", "industry": "Semiconductors",
        "normalized_score": 37.5, "verdict": "Great Company",
        "verdict_class": "great",
        "valuation": {"price": 228.86, "change_pct": 1.68},
        "history": [
            {"revenue_num": 130.5e9, "net_income_num": 72.9e9, "fcf_num": 60.9e9},
            {"revenue_num": 96.9e9, "net_income_num": 55.3e9, "fcf_num": 45.0e9},
            {"revenue_num": 60.9e9, "net_income_num": 29.8e9, "fcf_num": 26.0e9},
        ],
        "sections": [{
            "name": "Income Statement",
            "rows": [{"key": "rg", "label": "Revenue growing 3+ years",
                      "value": "$130.5B", "passed": True}],
        }],
        "red_flags": [],
    }


def _thesis_client():
    pytest.importorskip("flask")
    import web_app  # noqa: F401  (registers blueprints as in production)
    import app as legacy
    legacy.app.config["TESTING"] = True
    return legacy, legacy.app.test_client()


def test_thesis_route_renders_targets_and_flags():
    from unittest.mock import patch
    app_module, client = _thesis_client()
    with (
        patch.object(app_module, "_auth_required", return_value=False),
        patch.object(app_module, "get_user_tracked_tickers", return_value=["NVDA"]),
        patch("fundamentals_engine.get_fundamentals", return_value=_route_synthetic()),
        patch.object(thesis, "_shares_outstanding", return_value=24.6e9),
        patch.object(app_module, "_thesis_daily_bars", return_value=None),
        patch.object(app_module, "_thesis_live_price", return_value=None),
    ):
        resp = client.get("/thesis?ticker=NVDA")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Historical valuation assumptions" in html and "Historical price and multiple research" in html
    assert "Bear" in html and "Base" in html and "Bull" in html
    assert "Revenue growing 3+ years" in html
    assert "NVIDIA Corporation" in html
    assert "Open Company Research" in html


def test_thesis_route_start_state_without_ticker():
    from unittest.mock import patch
    app_module, client = _thesis_client()
    with (
        patch.object(app_module, "_auth_required", return_value=False),
        patch.object(app_module, "get_user_tracked_tickers", return_value=[]),
    ):
        resp = client.get("/thesis")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Should I" in html and "own this?" in html
    assert "elite-hero" in html


def test_thesis_route_rejects_bad_ticker():
    from unittest.mock import patch
    app_module, client = _thesis_client()
    with (
        patch.object(app_module, "_auth_required", return_value=False),
        patch.object(app_module, "get_user_tracked_tickers", return_value=[]),
    ):
        resp = client.get("/thesis?ticker=<script>")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Should I" in html and "own this?" in html


def test_shares_outstanding_treats_finnhub_millions_as_millions():
    """Finnhub reports shareOutstanding in MILLIONS — the model must scale it.
    Regression: raw millions used as units inflated every target 1,000,000x."""
    from unittest.mock import patch
    import importlib
    import thesis
    import finnhub_ttm
    # The autouse fixture replaces thesis._shares_outstanding with a stub;
    # reload to get the real function back for this test.
    importlib.reload(thesis)
    with patch.object(finnhub_ttm, "fetch_finnhub_metrics",
                      return_value={"_raw_metric": {"shareOutstanding": 24000.0}}):
        shares = thesis._shares_outstanding("NVDA", 200.0)
    assert shares == 24_000.0 * 1e6  # 24,000 million = 24B shares


def test_earnings_trough_flags_a_low_point_not_a_normal_dip():
    """Audit, Dec 8 2026 (TSLA): earnings far under their usual level make
    every earnings-based value unreliable; say so instead of a 1,450% number."""
    hist = [{"net_income": v} for v in (3.8e9, 7.1e9, 15.0e9, 12.6e9, 5.5e9)]     # newest first
    t = thesis.earnings_trough(hist, 2.9e9, "earnings")
    assert t and round(t["ratio"], 2) == 0.41 and t["usual"] == 7.1e9 and "41% of its usual level" in t["text"]
    assert thesis.earnings_trough(hist, 6.0e9, "earnings") is None          # 85% of usual: a dip
    assert thesis.earnings_trough(hist[:2], 1e9, "earnings") is None        # too little history
    assert thesis.earnings_trough(hist, 2.9e9, "sales") is None


def test_required_earnings_replaces_a_meaningless_growth_rate():
    t = {"power": 2.9e9, "shares": 3.95e9, "net_cash_ps": 9.0, "basis_key": "earnings", "sales_based": False}
    r = thesis.required_earnings(356.45, t)
    top = thesis._base_multiple(thesis._GROWTH_MAX)
    assert r["multiple"] == top == 30.0
    assert round(r["per_share"], 2) == round((356.45 - 9.0) / 30.0, 2) == 11.58
    assert round(r["now"], 3) == round(2.9e9 / 3.95e9, 3) and round(r["times"], 1) == 15.8
    assert "isn't meaningful" in r["text"] and thesis.required_earnings(356.45, dict(t, sales_based=True)) is None


def test_per_share_math_uses_the_sec_cover_count_when_fresh():
    """Audit: per-share values used Finnhub's count while the page's market cap
    used the SEC cover page — two market caps on one page."""
    from datetime import date, timedelta
    fresh = (date.today() - timedelta(days=50)).isoformat()
    old = (date.today() - timedelta(days=400)).isoformat()
    assert thesis._cover_shares({"shares_outstanding": {"value": 3.95e9, "as_of": fresh}})[0] == 3.95e9
    assert thesis._cover_shares({"shares_outstanding": {"value": 3.95e9, "as_of": old}}) is None
    assert thesis._cover_shares({"currency": "KRW", "shares_outstanding": {"value": 7e8, "as_of": fresh}}) is None


def _tsla_quarters():
    # Net income attributable to common stockholders, $M, per Tesla's 10-Q/10-K
    # filings: Q4'25 840, Q1'26 477, Q2'26 1,114, Q3'26 787.
    return {"quarterly": {"net_income": [
        {"end": "2026-09-30", "val": 787e6, "derived": False},
        {"end": "2026-06-30", "val": 1114e6, "derived": False},
        {"end": "2026-03-31", "val": 477e6, "derived": False},
        {"end": "2025-12-31", "val": 840e6, "derived": True}]},
        "business_ttm": {"diluted_shares": 3.80e9}, "currency": "USD"}


def test_sec_ttm_sums_four_filed_quarters():
    from datetime import date
    t = thesis.sec_ttm(_tsla_quarters(), today=date(2026, 12, 8))
    assert t["net_income"] == 3218e6 and round(t["eps"], 3) == 0.847 and t["derived_q4"]
    assert "4 quarters to 2026-09-30" in t["source"]
    assert thesis.sec_ttm(_tsla_quarters(), today=date(2027, 3, 1)) is None            # stale: wait for the 10-K
    gap = _tsla_quarters()
    gap["quarterly"]["net_income"].pop(1)
    assert thesis.sec_ttm(gap, today=date(2026, 12, 8)) is None                        # a missing quarter


def test_market_data_pe_is_replaced_by_the_filings(monkeypatch):
    from datetime import date
    monkeypatch.setattr(thesis, "sec_ttm", lambda d, today=None: {"net_income": 3218e6, "eps": 0.847, "shares": 3.8e9,
                                                                    "period_end": "2026-09-30", "derived_q4": True,
                                                                    "source": "SEC filings: 4 quarters to 2026-09-30"})
    v = thesis.apply_sec_ttm({"price": 356.45, "pe": 488.3}, _tsla_quarters())
    assert round(v["pe"], 1) == 420.8 and v["pe_market_data"] == 488.3 and v["pe_source"].startswith("SEC")
    monkeypatch.setattr(thesis, "sec_ttm", lambda d, today=None: {"net_income": -1e9, "eps": -0.25, "shares": 4e9,
                                                                    "period_end": "2026-09-30", "derived_q4": False,
                                                                    "source": "SEC"})
    assert thesis.apply_sec_ttm({"price": 10.0, "pe": 40.0}, {"currency": "USD"})["pe"] is None
