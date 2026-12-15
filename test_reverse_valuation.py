import pytest

import future_projection as fp
import intrinsic_value as iv
import reverse_valuation as rv
from test_valuation_filing_regression import filed_data
import intrinsic_research as research

FILED = ("NVDA", "KLAC", "GOOG", "PLTR")


def model_for(ticker):
    _, data = filed_data(ticker)
    m = research.result(data, {"price": 100.0, "current": True})
    return data, m["defaults"]["base"], m["scenarios"]["base"]["value"]


@pytest.mark.parametrize("ticker", FILED)
def test_solved_growth_and_margin_reproduce_the_price(ticker):
    data, s, value = model_for(ticker)
    price = value * 1.3
    out = rv.analyse(data, s, price)
    assert out["available"]
    g = out["growth"]["required"]
    if g is not None:
        assert iv.project(data, {**s, "growth": g})["value"] == pytest.approx(price, rel=1e-6)
    m = out["margin"]["required"]
    if m is not None:
        assert iv.project(data, {**s, "margin": m})["value"] == pytest.approx(price, rel=1e-6)


@pytest.mark.parametrize("ticker", FILED)
def test_the_required_eps_equals_the_model_eps_at_the_price_that_earns_exactly_the_target(ticker):
    data, s, _ = model_for(ticker)
    proj = fp.build(data, s)
    price = fp.price_for_return(proj, rv.TARGET, 5, lens="fair")
    out = rv.analyse(data, s, price)["target_return"]
    assert out["exit_price"] == pytest.approx(out["model_exit_price"], rel=1e-9)
    assert out["eps_vs_model"] == pytest.approx(1.0, rel=1e-9)
    # Pay twice as much and the business must earn more than the model says.
    dear = rv.analyse(data, s, price * 2)["target_return"]
    assert dear["eps_vs_model"] > 1.5 and dear["market_cap"] > out["market_cap"]


def test_classification_is_relative_to_the_company_own_history():
    assert rv.classify(0.05, 0.12)["label"] == "Conservative"
    assert rv.classify(0.12, 0.12)["label"] == "Reasonable"
    assert rv.classify(0.20, 0.12)["label"] == "Aggressive"
    assert rv.classify(0.35, 0.12)["label"] == "Extremely optimistic"
    assert rv.classify(0.20, None)["label"] is None and rv.classify(None, 0.1) is None


def test_a_price_far_above_any_growth_is_extremely_optimistic_with_the_reason():
    data, s, value = model_for("NVDA")
    out = rv.analyse(data, s, value * 40)
    assert out["classification"]["label"] == "Extremely optimistic" and out["growth"]["required"] is None


def test_unavailable_models_and_analyst_data_are_reported_not_invented():
    data, s, value = model_for("NVDA")
    assert rv.analyse({**data, "missing": ["debt"]}, s, 100.0)["available"] is False
    assert rv.analyse(data, s, None)["available"] is False
    assert rv.analyse(data, s, value)["analyst"] is None
    got = rv.analyse(data, s, value, analyst={"eps": 4.1, "as_of": "2026-12-10"})["analyst"]
    assert got["eps_forward"] == 4.1 and got["model_eps_year1"] is not None
