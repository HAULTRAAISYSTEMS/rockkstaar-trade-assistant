from datetime import date
from decimal import Decimal
import pytest

import intel_hub
import intrinsic_research as research
import intrinsic_value as iv
import valuation_view as view


def test_filing_derived_cash_compensation_and_common_eps_basis():
    # Tesla 2025 10-K and 2026 Q3 10-Q figures, USD millions. A proxy
    # presents consolidated profit under the common-income tag, so it must
    # never replace the periodic filing's net income attributable to Tesla.
    periods = [
        ("2025-01-01", "2025-09-30", "10-Q", "2025-10-23"),
        ("2025-01-01", "2025-12-31", "10-K", "2026-01-29"),
        ("2026-01-01", "2026-09-30", "10-Q", "2026-10-22"),
    ]
    gaap = {}
    source = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": [69926, 94827, 78669],
        "NetIncomeLoss": [2954, 3794, 2378],
        "NetCashProvidedByUsedInOperatingActivities": [10934, 14747, 14897],
        "PaymentsToAcquirePropertyPlantAndEquipment": [6134, 8527, 13014],
        "ShareBasedCompensation": [1871, 2825, 3346],
    }
    for tag, values in source.items():
        filings = [dict(start=start, end=end, form=form, filed=filed, val=value, accn=str(i))
                   for i, ((start, end, form, filed), value) in enumerate(zip(periods, values))]
        if tag == "NetIncomeLoss":
            filings.append(dict(filings[1], form="DEF 14A", filed="2026-10-19", val=3855))
        facts = {"facts": {"us-gaap": {tag: {"units": {"USD": filings}}}}}
        gaap[tag] = filings
        quarter = intel_hub.quarterly(facts, [tag])["2025-12-31"]
        assert quarter["value"] == values[1] - values[0]
        assert quarter["components"] == ["0", "1"]
    trailing = {tag: group[1]["val"] + group[2]["val"] - group[0]["val"] for tag, group in gaap.items()
                if tag != "NetIncomeLoss"}
    assert tuple(trailing.values()) == (103570, 18710, 15407, 4300)
    assert 3794 + 2378 - 2954 == 3218


def test_tesla_enterprise_bridge_reconciles_against_decimal_reference():
    # Tesla TTM through September 30, 2026, dollars in millions. Reference
    # scenario uses explicit hypothetical assumptions, independent of quote.
    D = Decimal
    rate, terminal, g0, margin_target = map(D, ("0.125", "0.025", "0.08", "0.08"))
    revenue = D(103570)
    tax = D(1461) / D(6584)
    initial_margin = (D(3303) - D(4300) + (D(348) - D(1750)) * (1 - tax)) / revenue
    assumptions = {"years": 10, "growth": float(g0), "terminal": float(terminal),
                   "margin": float(margin_target), "discount": float(rate)}
    flows = []
    for year in range(1, 11):
        revenue *= 1 + g0 - (g0 - terminal) * D(year - 1) / 9
        flows.append(revenue * (initial_margin * (10 - year) + margin_target * year) / 10)
    enterprise = sum(flow / (1 + rate)**year for year, flow in enumerate(flows, 1))
    enterprise += flows[-1] * (1 + terminal) / ((rate - terminal) * (1 + rate)**10)
    reference = (enterprise + 17853 + 27594 - 9267 - 256 - 600) / D("3952.757946")
    data = {"method": "fcff", "missing": [], "revenue": 103570, "initial_margin": float(initial_margin),
            "cash": 17853, "bridge_investments": 27594, "debt": 9267, "finance_lease_debt": 256,
            "minority_claims": 600, "shares": 3952.757946}
    assert iv.project(data, assumptions)["value"] == pytest.approx(float(reference))
    assert float(reference) == pytest.approx(25.65, abs=.015)


def test_price_moves_market_weighted_wacc_and_reverse_dcf_but_not_intrinsic():
    from test_intrinsic_value import data
    report = data()
    a, b = iv.calculate(report, 15), iv.calculate(report, 25)
    assert a["capital_cost"]["wacc"] != b["capital_cost"]["wacc"]
    assert a["defaults"] == b["defaults"]
    assert [a["scenarios"][k]["value"] for k in iv.SCENARIOS] == [b["scenarios"][k]["value"] for k in iv.SCENARIOS]
    assert a["reverse_growth"] != b["reverse_growth"]


@pytest.mark.parametrize("changed", [
    {"confidence": {"level": "low"}}, {"decision_current": False}, {"class": None},
])
def test_unverified_intrinsic_cannot_authorize_research_or_portfolio_entries(changed):
    point = {"value": 100, "price": 60, "class": "Undervalued",
             "price_as_of": date.today().isoformat(), "as_of": date.today().isoformat(),
             "ranges": [{"label": "Accumulation zone", "to": 80}], "decision_current": True,
             "confidence": {"level": "medium"}, "quality": "Qualifies"}
    evaluation = {"status": "BUY ZONE", "valuation": {"buy_high": 70},
                  "gates": {g: {"passed": True} for g in ("moat", "ceo", "financials", "future")}}
    from test_valuation_policy import certify
    point = certify(point, 80)
    assert view.decision_zone(point, evaluation)["status"] == "BUY ZONE"
    altered = view.decision_zone({**point, **changed}, evaluation)
    assert altered["status"] == "HOLD"
    assert altered["valuation"]["buy_high"] is None


def test_dated_quote_can_be_recovered_but_cannot_be_fabricated():
    day = date(2026, 12, 8)
    assert research.market({"price": 40, "epoch": 1796745600}, day)["current"]
    assert not research.market({"price": 40}, day)["current"]
    assert not research.market({"price": 40, "as_of": "2026-11-01"}, day)["current"]
