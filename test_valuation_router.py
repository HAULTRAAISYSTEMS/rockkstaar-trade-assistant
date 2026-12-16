"""Valuation method selection (valuation_router.py): the model that fits the
business, never a corporate DCF on a bank, an ETF or a loss-maker."""
import pytest

import valuation_router as vr


def _hist(**latest):
    base = {"revenue": 50e9, "net_income": 8e9, "cfo": 12e9, "capex": 2e9, "gross_profit": 30e9}
    prev = {"revenue": 45e9, "net_income": 7e9, "cfo": 10e9, "capex": 2e9}
    return [{"period_end": "2025-12-31", **{**base, **latest}}, {"period_end": "2024-12-31", **prev}]


# (sector, industry) as the data providers describe the brief's tickers.
CASES = {
    "NVDA": ("Technology", "Semiconductors", "semis"),
    "KLAC": ("Technology", "Semiconductor Equipment & Materials", "semis"),
    "GOOG": ("Communication Services", "Internet Content & Information", "standard"),
    "MS": ("Financial Services", "Capital Markets", "financial"),
    "AXP": ("Financial Services", "Credit Services", "financial"),
    "DE": ("Industrials", "Farm & Heavy Construction Machinery", "cyclical"),
    "ADSK": ("Technology", "Software - Application", "saas"),
    "PLTR": ("Technology", "Software - Infrastructure", "saas"),
    "TSLA": ("Consumer Cyclical", "Auto Manufacturers", "cyclical"),
}


@pytest.mark.parametrize("ticker", sorted(CASES))
def test_brief_tickers_get_the_methods_that_fit(ticker):
    sector, industry, kind = CASES[ticker]
    fund = {"sector": sector, "industry": industry, "business_history": _hist()}
    p = vr.profile(ticker, fund)
    assert p["kind"] == kind or (kind == "financial" and p["kind"] == "bank")   # graded from filings when known
    roles = vr.roles(p)
    if ticker == "DE":
        # Deere is cyclical, but customer lending debt belongs to operations.
        assert p["captive"] and roles["residual_income"][0] == "primary"
        assert roles["dcf"][0] == roles["ptbv"][0] == "na"
    elif kind == "financial":
        assert roles["dcf"][0] == "na" and roles["residual_income"][0] == "primary"
        assert roles["ev_fcf"][0] == "na" and roles["ptbv"][0] in ("primary", "cross")
    else:
        assert roles["dcf"][0] == "primary" and roles["residual_income"][0] == "na"
    assert roles["etf"][0] == "na"
    # Historical multiples are never a primary or cross-check intrinsic method.
    assert roles["normalized"][0] in ("comparative", "na") and roles["ev_fcf"][0] in ("comparative", "na")


def test_hack_is_valued_through_its_holdings_not_a_dcf():
    snap = {"ticker": "HACK", "as_of": "2026-12-01", "source": "Amplify ETFs holdings file",
            "constituents": [{"ticker": "CRWD", "weight_pct": 40.0}, {"ticker": "PANW", "weight_pct": 30.0},
                             {"ticker": "ZS", "weight_pct": 30.0}]}
    p = vr.profile("HACK", {"industry": "Exchange Traded Fund"}, snap)
    roles = vr.roles(p)
    assert p["kind"] == "etf" and roles["etf"][0] == "primary"
    assert all(roles[k][0] == "na" for k in ("dcf", "reverse_dcf", "residual_income", "scenarios"))
    pts = {"CRWD": {"value": 400.0, "price": 320.0, "confidence": {"level": "medium"}},     # 80¢
           "PANW": {"value": 200.0, "price": 200.0, "confidence": {"level": "high"}},      # 100¢
           "ZS": {"value": 300.0, "price": 90.0, "confidence": {"level": "low"}}}          # not counted
    out = vr.build("HACK", {"industry": "Exchange Traded Fund"}, price=60.0, etf_snapshot=snap, holdings_points=pts)
    row = next(r for r in out["rows"] if r["key"] == "etf")
    # (40×0.80 + 30×1.00) ÷ 70 = 88.6¢ on 70% coverage; ZS excluded for low confidence.
    assert row["etf"]["coverage"] == 70.0 and row["etf"]["cents"] == pytest.approx((40 * .8 + 30) / 70 * 100)
    assert row["etf"]["valued"] == ["CRWD", "PANW"]
    thin = vr.build("HACK", {}, etf_snapshot=snap, holdings_points={"CRWD": pts["CRWD"]})
    assert next(r for r in thin["rows"] if r["key"] == "etf")["etf"].get("cents") is None


def test_unprofitable_company_uses_probability_weighted_scenarios():
    fund = {"industry": "Software - Application", "business_history": _hist(net_income=-2e9, cfo=-1e9)}
    p = vr.profile("XLOS", fund)
    r = vr.roles(p)
    assert p["profitable"] is False and r["scenarios"][0] == "primary" and r["dcf"][0] == "cross"
    out = vr.build("XLOS", fund, price=20.0, point={"value": 30.0, "bear": 10.0, "bull": 60.0, "method": "fcff",
                                                     "confidence": {"level": "low"}})
    sc = next(x for x in out["rows"] if x["key"] == "scenarios")
    assert sc["value"] == pytest.approx(.25 * 10 + .5 * 30 + .25 * 60)        # 32.50


def test_bank_price_to_tangible_book_by_hand():
    # Equity 100B − goodwill 15B − intangibles 5B = 80B tangible; NI 12B → ROTE 15%.
    # Justified P/TBV (0.15 − 0.03) ÷ (0.10 − 0.03) = 1.714x; TBV/share 80 → $137.14.
    fund = {"business_type": "bank", "industry": "Banks - Diversified",
            "capital": {"equity": 100e9, "goodwill": 15e9, "intangibles": 5e9},
            "business_history": [{"period_end": "2025-12-31", "revenue": 60e9, "net_income": 12e9}],
            "business_ttm": {"diluted_shares": 1e9}}
    out = vr.build("JPM", fund, price=150.0)
    row = next(r for r in out["rows"] if r["key"] == "ptbv")
    assert row["role"] == "primary" and row["value"] == pytest.approx(80 * .12 / .07)
    assert next(r for r in out["rows"] if r["key"] == "dcf")["role"] == "na"
    assert "stated assumption" in " ".join(row["inspect"]["inputs"])


def test_scenarios_are_not_independent_methods_and_missing_inputs_named():
    fund = {"industry": "Software - Application", "business_history": _hist(net_income=-2e9, cfo=-1e9)}
    out = vr.build("XLOS", fund, price=20.0, point={"value": 15.0, "bear": 5.0, "bull": 90.0, "method": "fcff"})
    assert not out["divergent"] and out["spread"] is None
    assert next(r for r in out["rows"] if r["key"] == "scenarios")["value"] == 31.25
    plain = vr.build("XNOM", {"industry": "Software - Application"}, price=10.0)
    dcf = next(r for r in plain["rows"] if r["key"] == "dcf")
    assert dcf["value"] is None and dcf["note"] and plain["available"]
    assert vr.build("BAD", None)["available"]                  # never raises


def test_methods_endpoint_and_page_slot(monkeypatch):
    import intrinsic_research
    import test_value_zones as tvz
    from unittest.mock import patch
    legacy, client = tvz._client()
    data = dict(tvz._data(), industry="Banks - Diversified", business_type="bank",
                capital={"equity": 100e9, "goodwill": 15e9, "intangibles": 5e9},
                business_history=[{"period_end": "2025-12-31", "revenue": 60e9, "net_income": 12e9}],
                business_ttm={"diluted_shares": 1e9})
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda ts, u, quotes=None: {})
    monkeypatch.setattr(intrinsic_research, "latest", lambda c, t: None)
    with (patch.object(legacy, "_auth_required", return_value=False),
          patch.object(legacy, "get_user_tracked_tickers", return_value=[]),
          patch("fundamentals_engine.get_fundamentals", return_value=data),
          patch.object(legacy, "_thesis_daily_bars", return_value=tvz._bars()),
          patch.object(legacy, "_thesis_ath_bars", return_value=None),
          patch.object(legacy, "_thesis_live_price", return_value={"price": 150.0, "source": "Schwab"}),
          patch("intel_hub.segments", return_value={"available": False})):
        d = client.get("/api/thesis/methods/JPM").get_json()
        page = client.get("/thesis?ticker=JPM").get_data(as_text=True)
    assert d["ok"] and "Price to tangible book" in d["html"] and "Not applicable" in d["html"]
    assert "$137.14" in d["html"] and "Primary" in d["html"]
    assert 'id="vm-slot"' in page and "buy_decision.js" in page
    assert "valuation_methods.js" not in page  # one response supplies both views
