"""Projection-based expected return: checked against cases with a known answer."""
import math

import pytest

import future_projection as fp
import intrinsic_value as iv

FLAT = {"method": "fcff", "missing": [], "revenue": 1000.0, "equity": 500.0, "earnings": 150.0,
        "dividends": 200.0, "initial_margin": 0.20, "shares": 100.0, "cash": 0.0, "debt": 0.0, "dilution": 0.0}
S_FLAT = {"years": 10, "discount": 0.10, "terminal": 0.0, "growth": 0.0, "margin": 0.20}

GROW = {**FLAT, "dividends": 40.0, "cash": 300.0, "debt": 100.0, "fcff": 150.0, "dilution": 0.02}
S_GROW = {"years": 10, "discount": 0.09, "terminal": 0.025, "growth": 0.12, "margin": 0.24}

BANK = {"method": "residual_income", "missing": [], "revenue": 900.0, "equity": 1000.0, "earnings": 120.0,
        "dividends": 60.0, "roe": 0.12, "shares": 100.0, "cash": 0.0, "debt": 0.0}
S_BANK = {"years": 10, "discount": 0.10, "terminal": 0.025, "growth": 0.05, "margin": None}


def test_model_value_matches_the_saved_model_exactly():
    p = fp.build(FLAT, S_FLAT)
    assert p["available"]
    assert p["fair"][0] == pytest.approx(iv.project(FLAT, S_FLAT)["value"])
    g = fp.build(GROW, S_GROW)
    assert g["fair"][0] == pytest.approx(iv.project(GROW, S_GROW)["value"])
    b = fp.build(BANK, S_BANK)
    assert b["fair"][0] == pytest.approx(iv.project(BANK, S_BANK)["value"])


def test_paying_fair_value_for_a_full_payout_business_returns_exactly_the_required_return():
    p = fp.build(FLAT, S_FLAT)
    for n in (5, 10):
        assert fp.return_at(p, p["fair"][0], n) == pytest.approx(0.10, abs=1e-9)


def test_a_financial_company_at_fair_value_returns_the_cost_of_equity_under_clean_surplus():
    p = fp.build(BANK, S_BANK)
    for n in (5, 10):
        assert fp.return_at(p, p["fair"][0], n) == pytest.approx(0.10, abs=1e-9)


def test_retained_cash_earns_nothing_so_a_non_payer_returns_less_than_the_required_return():
    p = fp.build({**FLAT, "dividends": 0.0}, S_FLAT)
    r = fp.return_at(p, p["fair"][0], 5)
    # value 20 -> 30 after five years of kept cash: 1.5 ** (1/5) - 1
    assert r == pytest.approx(1.5 ** 0.2 - 1, abs=1e-9) and r < 0.10


def test_price_for_a_target_return_round_trips_through_the_return_solver():
    p = fp.build(GROW, S_GROW)
    for lens in fp.LENSES:
        for target in (0.10, 0.15, 0.20):
            price = fp.price_for_return(p, target, 5, lens=lens)
            if price == math.inf:
                # Cash flows outgrow the target, so even a very high price clears it.
                assert fp.return_at(p, 1_000.0, 5, lens=lens) > target
            elif price == 0.0:
                assert fp.return_at(p, 0.01, 5, lens=lens) < target       # no positive price gets there
            else:
                assert fp.return_at(p, price, 5, lens=lens) == pytest.approx(target, abs=1e-8)


def test_a_higher_target_lowers_the_entry_price_and_never_changes_fair_value():
    low, high = fp.build(GROW, S_GROW, target=0.10), fp.build(GROW, S_GROW, target=0.25)
    assert low["fair"] == high["fair"]
    assert fp.price_for_return(high, 0.25, 5) < fp.price_for_return(low, 0.10, 5)


def test_growth_dividends_dilution_and_terminal_value_all_move_the_return():
    base = fp.build(GROW, S_GROW)
    price = base["fair"][0] * 0.8
    r0 = fp.return_at(base, price, 5)
    assert fp.return_at(fp.build(GROW, {**S_GROW, "growth": 0.04}), price, 5) < r0          # growth
    assert fp.return_at(fp.build(GROW, S_GROW, terminal_multiple=8.0), price, 10) < \
        fp.return_at(base, price, 10)                                                         # terminal value
    assert fp.return_at(fp.build({**GROW, "dividends": 100.0}, S_GROW), price, 5) > \
        fp.return_at(fp.build({**GROW, "dividends": 0.0}, S_GROW), price, 5)                 # cash paid out beats cash kept at 0%
    assert fp.build(GROW, S_GROW)["rows"][5]["shares"] == pytest.approx(100.0 * 1.02 ** 5)  # dilution shown
    assert fp.build(GROW, S_GROW, dilution=0.0)["rows"][5]["shares"] == 100.0


def test_the_lower_of_the_two_lenses_decides_and_overpriced_stocks_return_less_than_the_required_rate():
    p = fp.build(GROW, S_GROW)
    out = fp.expected_returns(p, p["fair"][0] * 3)
    assert out[5]["expected"] == min(v for v in (out[5]["fair"], out[5]["multiple"]) if v is not None)
    assert out[5]["fair"] < 0.09 < fp.expected_returns(p, p["fair"][0] * 0.5)[5]["fair"]


def test_table_has_every_requested_column_and_entry_prices_for_each_year():
    p = fp.build(GROW, S_GROW, margin_of_safety=0.25)
    assert [r["year"] for r in p["rows"]] == list(range(0, 11))
    row = p["rows"][3]
    for key in ("revenue", "earnings", "fcf", "eps", "shares", "dividend", "fair_value", "discounted_buy", "entry_target"):
        assert row[key] is not None, key
    assert row["discounted_buy"] == pytest.approx(row["fair_value"] * 0.75)
    assert all(r["entry_target"] and r["entry_target"] < r["fair_value"] for r in p["rows"][:6])


def test_unprojectable_models_say_why_instead_of_inventing_numbers():
    p = fp.build({**FLAT, "missing": ["debt"]}, S_FLAT)
    assert p["available"] is False and p["reason"]
    assert fp.return_at(p, 10.0, 5) is None and fp.price_for_return(p, 0.2, 5) is None


def test_irr_edge_cases():
    assert fp.irr([-100, 0, 121]) == pytest.approx(0.10)
    assert fp.irr([-100, 0, 0]) == -1.0
    assert fp.irr([100, 5]) is None
