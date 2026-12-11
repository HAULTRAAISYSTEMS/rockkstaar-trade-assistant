"""Original SEC Company Facts captured 2026-12-11, plus split metadata and 10-Q text."""
from datetime import date
import json
from pathlib import Path

import pytest

import dollar_value
import intel_hub
import intrinsic_research as research
import intrinsic_value as iv
from valuation_filing import zero_debt_disclosure

TODAY = date(2026, 12, 11)
FIXTURES = json.loads((Path(__file__).parent / "tests/fixtures/sec_valuation_2026_q4.json").read_text())
REFERENCE = {
    # Revenue, expensed SBC, and operating income, in millions of USD. Each
    # reference is the four consolidated quarters on the dated filings.
    "PLTR": (7288.260, 982.095, 3326.241, 2_573_926_000),
    "TSLA": (103570, 4300, 3466, 3_952_757_946),
    "NVDA": (361807, 7676, 239089, 24_186_000_000),
    "GOOG": (471098, 30522, 156976, 12_368_000_000),
    "KLAC": (14505.795, 324.062, 6185.273, 1_311_064_000),
    "CRWD": (5745.320, 1319.349, -71.488, 1_052_189_000),
}


def filed_data(ticker):
    fixture = FIXTURES[ticker]
    rows = intel_hub.build_quarters(fixture, fixture["cik"])
    latest = rows[-1]
    assert latest["period_end"] == fixture["period"] and latest["url"] == fixture["filing"]
    latest["cover_shares"] = intel_hub.cover_shares(fixture)
    if ticker == "PLTR":
        assert latest["debt"] is None
        statement = zero_debt_disclosure(fixture["debt_statement"], latest["period_end"])
        assert statement == fixture["debt_statement"]
        latest.update(debt=0, debt_basis="Explicit zero debt in filing",
                      debt_disclosure={"text": statement, "url": fixture["filing"] + "pltr-20260930.htm"})
    data = research.inputs(ticker, {"company_name": fixture["entity"], "currency": "USD"},
                           {"quarters": rows, "schema": intel_hub.QUARTERS_SCHEMA}, None,
                           today=TODAY, bars=fixture["bars"])
    return fixture, data


@pytest.mark.parametrize("ticker", REFERENCE)
def test_filed_inputs_and_cash_flow_equations(ticker):
    _, data = filed_data(ticker)
    assert data["missing"] == [] and data["share_basis_verified"]
    expected_revenue, expected_sbc, expected_ebit, expected_shares = REFERENCE[ticker]
    assert (data["revenue"] / 1e6, data["sbc"] / 1e6, data["operating_income"] / 1e6) == pytest.approx(
        (expected_revenue, expected_sbc, expected_ebit))
    assert data["shares"] == expected_shares
    model = iv.calculate(data, 180.08)
    base = model["scenarios"]["base"]
    assert len(base["forecast"]) == 10
    if ticker == "CRWD":
        assert data["software_capex"] == 92_279_000
        assert base["value"] is None and "Terminal owner cash flow" in base["reason"]
        return
    assumptions = base["assumptions"]
    annual_cash_flows = base["forecast"]
    assert annual_cash_flows[-1]["growth"] == pytest.approx(assumptions["terminal"])
    for row in annual_cash_flows:
        assert row["cash_flow"] == pytest.approx(row["revenue"] * row["margin"] * (1 - assumptions["operating_tax_rate"]) - row["reinvestment"])
    terminal_cash = annual_cash_flows[-1]["cash_flow"] * (1 + assumptions["terminal"])
    enterprise = sum(row["cash_flow"] / (1 + assumptions["discount"])**i for i, row in enumerate(annual_cash_flows, 1))
    enterprise += terminal_cash / (assumptions["discount"] - assumptions["terminal"]) / (1 + assumptions["discount"])**10
    equity = (enterprise + data["cash"] + (data["bridge_investments"] or 0) - data["debt"]
              - (data["finance_lease_debt"] or 0) - (data["minority_claims"] or 0))
    assert base["value"] == pytest.approx(equity / expected_shares)
    assert iv.calculate(data, 89.0)["scenarios"]["base"]["value"] == base["value"]
    assert iv.reverse(base["value"], data, assumptions) == pytest.approx(assumptions["growth"], abs=1e-9)
    if ticker == "PLTR":
        assert data["bridge_investments"] == 6_942_117_000
        assert data["revenue_growth"] == pytest.approx(7_288_260_000 / 3_896_163_000 - 1)
        assert model["reverse_growth"] is None and model["reverse_bound"]["starting_growth"] == .65


def test_pltr_before_and_after_confidence_gate_never_exposes_an_entry():
    _, data = filed_data("PLTR")
    model = research.result(data, {"price": 180.08, "current": True})
    assert model["confidence"]["level"] == "low"
    assert model["scenarios"]["base"]["market_comparison"]["class"] is None
    point = dollar_value.describe({
        "value": model["scenarios"]["base"]["value"], "price": 180.08, "quote_current": True,
        "decision_current": True, "confidence": model["confidence"], "quality": "Qualifies", "actionable": True,
    })
    assert point["value"] > 0 and not point["measures"] and not point["ladder"] and not point["can_alert"]


def test_debt_note_cannot_promote_a_single_undrawn_facility_to_zero_total_debt():
    text = "As of September 30, 2026, the Company had no outstanding debt balances under the revolving facility."
    assert zero_debt_disclosure(text, "2026-09-30") is None
    assert zero_debt_disclosure(FIXTURES["PLTR"]["debt_statement"], "2026-06-30") is None


def test_abnormal_and_stale_relative_multiples_are_withheld():
    fixture, data = filed_data("GOOG")
    assert data["abnormal_earnings"]
    quote = {"price": 200, "current": True}
    forward = {"eps": 5, "as_of": "2026-12-10", "currency": "USD", "symbol": "GOOG"}
    old = research.relative_checks("GOOG", data, fixture["bars"], quote, {**forward, "as_of": "2026-11-01"}, TODAY)
    assert all(row["multiple"] is None for row in old)
    assert research.relative_checks("GOOG", data, fixture["bars"], quote, forward, TODAY)[1]["multiple"] == 40
