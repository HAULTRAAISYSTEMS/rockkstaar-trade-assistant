"""Industry-specific valuation models (industry_models.py): the right model
for the business, hand-checked arithmetic, and no value when inputs are missing."""
import math
from datetime import datetime, timedelta, timezone

import pytest

import industry_models as im


def _bars(price, years=6, end=datetime(2026, 11, 30, tzinfo=timezone.utc)):
    ts, cl = [], []
    for i in range(years * 12):
        d = end - timedelta(days=30.4 * (years * 12 - 1 - i))
        ts.append(int(d.timestamp())); cl.append(price)
    return {"timestamps": ts, "closes": cl}


def _hist(rows):
    return [{"period_end": f"{y}-12-31", **r} for y, r in rows]


# How the named brief tickers are described by the data providers (sector, industry).
NAMED = {
    "TSLA": ("Consumer Cyclical", "Auto Manufacturers", "cyclical"),
    "NVDA": ("Technology", "Semiconductors", "semis"),
    "KLAC": ("Technology", "Semiconductor Equipment & Materials", "semis"),
    "SKHY": ("Technology", "Semiconductors", "semis"),
    "GOOG": ("Communication Services", "Internet Content & Information", "standard"),
    "CRWD": ("Technology", "Software - Infrastructure", "saas"),
    "V": ("Financial Services", "Credit Services", "standard"),
    "ADSK": ("Technology", "Software - Application", "saas"),
    "ANET": ("Technology", "Computer Hardware", "standard"),
    "JPM": ("Financial Services", "Banks - Diversified", "bank"),
    "EQIX": ("Real Estate", "REIT - Specialty", "reit"),
}


@pytest.mark.parametrize("ticker", sorted(NAMED))
def test_named_tickers_get_the_model_that_fits(ticker):
    sector, industry, kind = NAMED[ticker]
    rows = _hist([(2025, {"revenue": 50e9, "net_income": 5e9, "cfo": 8e9, "gross_profit": 40e9})])
    assert im.classify(ticker, {"sector": sector, "industry": industry, "business_history": rows})[0] == kind


def test_pre_revenue_company_is_early_stage_with_no_fair_value():
    # SPCX-style: tiny revenue, losses, cash burn — no value invented.
    d = {"sector": "Industrials", "industry": "Aerospace & Defense",
         "business_history": _hist([(2025, {"revenue": 20e6, "net_income": -150e6, "cfo": -120e6, "capex": 30e6,
                                            "cash": 600e6, "diluted_shares": 110e6}),
                                    (2024, {"revenue": 10e6, "net_income": -100e6, "cfo": -90e6, "capex": 20e6,
                                            "cash": 700e6, "diluted_shares": 100e6})])}
    r = im.build(d, "SPCX", 12.0)
    assert r["kind"] == "early_stage" and not r["available"] and r["fair"] is None and r["insufficient"]
    by = {m["label"]: m["value_fmt"] for m in r["metrics"]}
    assert by["Yearly cash burn"] == "$150M" and by["Runway"] == "4.0 years" and by["Share dilution (1 yr)"] == "10.0%"


def test_bank_justified_price_to_book_by_hand():
    # ROE 15%, book $100/share, r 10%, g 3% → P/B (0.15−0.03)/(0.10−0.03) = 1.7142857 → $171.43
    d = {"business_type": "bank", "capital": {"equity": 100e9},
         "business_history": _hist([(2025, {"revenue": 60e9, "net_income": 15e9})])}
    r = im.build(d, "JPM", 200.0, shares=1e9)
    assert r["kind"] == "bank" and r["available"]
    assert r["fair"] == pytest.approx(100 * 0.12 / 0.07)
    assert r["vs_price_fmt"] == "-14%"
    assert any("cost of equity 10%" in a for a in r["assumptions"])


def test_bank_earning_below_growth_gets_no_value():
    d = {"business_type": "bank", "capital": {"equity": 100e9},
         "business_history": _hist([(2025, {"revenue": 60e9, "net_income": 2e9})])}
    r = im.build(d, "XBNK", 50.0, shares=1e9)
    assert not r["available"] and r["fair"] is None and "not earning its cost of capital" in r["limitations"][0]


def test_reit_ffo_times_own_median_by_hand():
    # NI 1B + D&A 2B = FFO 3B on 1B shares = $3.00. Price flat at $60 → P/FFO 20x every month → fair $60.
    rows = [(y, {"revenue": 8e9, "net_income": 1e9, "da": 2e9, "diluted_shares": 1e9, "debt": 10e9, "cash": 1e9})
            for y in range(2019, 2026)]
    d = {"sector": "Real Estate", "industry": "REIT - Specialty", "business_history": _hist(rows)}
    r = im.build(d, "EQIX", 60.0, _bars(60.0))
    assert r["kind"] == "reit" and r["available"]
    assert r["fair"] == pytest.approx(60.0)
    assert any("Simplified FFO" in l for l in r["limitations"])


def test_cyclical_normalises_margins_and_flags_peak():
    # Margins 5,6,7,8,20% (median 7%). Latest sales 100B on 1B shares → normalised EPS $7.
    # Price $140 on peak NI 20B: P/E 7x every month → fair 7 × 7 = $49.
    margins = {2021: .05, 2022: .06, 2023: .07, 2024: .08, 2025: .20}
    rows = [(y, {"revenue": 100e9, "net_income": 100e9 * m, "diluted_shares": 1e9}) for y, m in margins.items()]
    d = {"sector": "Basic Materials", "industry": "Steel", "business_history": _hist(rows)}
    r = im.build(d, "XSTL", 140.0, _bars(140.0))
    assert r["kind"] == "cyclical" and r["cycle"] == "above"
    by = {m["label"]: m["value_fmt"] for m in r["metrics"]}
    assert by["Normalised EPS"] == "$7.00"
    # Month-end P/E uses whichever year was public: a mix of 140/5 … 140/20; fair = 7 × median.
    assert r["available"] and r["fair"] == pytest.approx(7.0 * float(r["metrics"][-1]["value_fmt"][:-1]), rel=0.02)
    assert "overstate" in r["limitations"][0]


def test_cyclical_needs_five_years():
    rows = [(y, {"revenue": 10e9, "net_income": 1e9, "diluted_shares": 1e9}) for y in (2024, 2025)]
    r = im.build({"industry": "Semiconductors", "business_history": _hist(rows)}, "NVDA", 100.0, _bars(100.0))
    assert not r["available"] and "5+ years" in r["missing"][0]


def test_saas_rule_of_40_subtracts_stock_pay():
    # Growth 25%; FCF 3B − SBC 1B = 2B on 10B sales = 20% → Rule of 40 = 45%.
    rows = [(2024, {"revenue": 8e9, "gross_profit": 6e9, "diluted_shares": 1e9, "debt": 1e9, "cash": 2e9}),
            (2025, {"revenue": 10e9, "gross_profit": 8e9, "cfo": 3.5e9, "capex": 0.5e9, "sbc": 1e9,
                    "diluted_shares": 1e9, "debt": 1e9, "cash": 2e9})]
    r = im.build({"industry": "Software - Application", "business_history": _hist(rows)}, "ADSK", 100.0)
    assert r["kind"] == "saas" and r["rule_of_40"] == pytest.approx(0.45)
    assert any("stock" in m["label"] for m in r["metrics"])


def test_standard_company_defers_to_dcf_and_never_raises():
    r = im.build({"industry": "Internet Content & Information",
                  "business_history": _hist([(2025, {"revenue": 300e9, "net_income": 90e9})])}, "GOOG", 180.0)
    assert r["kind"] == "standard" and r.get("standard")
    assert im.build(None, "", None)["available"] is False


def test_loss_years_in_the_cycle_window_are_flagged():
    margins = {2019: -.05, 2020: .02, 2021: .05, 2022: .08, 2023: .07, 2024: .06, 2025: .04}
    rows = [(y, {"revenue": 100e9, "net_income": 100e9 * m, "diluted_shares": 1e9}) for y, m in margins.items()]
    r = im.build({"industry": "Auto Manufacturers", "business_history": _hist(rows)}, "TSLA", 100.0, _bars(100.0))
    assert r["available"] and any("1 loss year" in l for l in r["limitations"])
