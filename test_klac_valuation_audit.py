"""KLA 10-K 0000319201-26-000027 and 10-Q 0000319201-26-000034.
Amounts below are statement line items, never valuation targets.
"""
from datetime import date
from unittest.mock import patch

import pytest

import annual_filings
import fundamentals_engine as fe
import intel_hub as hub
import intrinsic_research as ir
import intrinsic_value as iv
import mcff_peer_evidence
import thesis_change
import valuation_blend
from test_valuation_filing_regression import FIXTURES

CIK = "0000319201"
END = "2026-09-30"
TODAY = date(2026, 12, 18)


def annual():
    # 10-K consolidated operations, USD thousands, latest year first.
    lines = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": [13579476, 12156162, 9812247],
        "CostOfRevenue": [5255060, 4751867, 3928073],
        "ResearchAndDevelopmentExpense": [1532118, 1360334, 1278981],
        "SellingGeneralAndAdministrativeExpense": [1131518, 1029734, 969509],
        "GoodwillAndIntangibleAssetImpairment": [0, 239100, 289474],
        "InterestExpenseNonoperating": [284440, 302166, 311253],
        "OtherNonoperatingIncomeExpense": [229585, 171487, 155075],
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            [5605925, 4644448, 3190032],
        # Note disclosures, already expensed.
        "AmortizationOfIntangibleAssets": [190800, 220400, 239300],
        "RestructuringCharges": [1200, 7700, 21600],
    }
    return {"us-gaap": {tag: {"units": {"USD": [
        dict(start=f"{2025-i}-07-01", end=f"{2026-i}-06-30", val=v*1000, filed="2026-08-06",
             accn="0000319201-26-000027", form="10-K", fp="FY", fy=2026)
        for i, v in enumerate(values)]}} for tag, values in lines.items()}}


def test_klac_operating_margin_and_three_matched_annual_periods():
    with patch.object(fe, "_edgar_cik", return_value=(CIK, "KLA")), patch.object(fe._req_module, "get") as get, \
            patch("kla_filing_mix.fetch", return_value={}):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"cik": 319201, "facts": annual()}
        raw = fe._fetch_fundamentals_edgar("KLAC")
    expected = [5660780000, 4775127000, 3346210000]
    assert raw["operating_income"][:3] == expected
    assert [y["operating_income"] for y in raw["business_history"]][:3] == expected
    result = mcff_peer_evidence.observations(raw["annual_statement"], "KLAC", CIK, "operating_margin", TODAY)
    assert [y["numerator"] for y in result["periods"]] == expected
    assert result["periods"][0]["pct"] == pytest.approx(100 * 5660780 / 13579476)


@pytest.mark.parametrize("change", [{"start": "2025-07-03"}, {"val": 10}, {"accn": "0000319201-26-000028"}])
def test_inconsistent_period_amount_or_filing_cannot_supply_peer_evidence(change):
    ns = annual()
    ns["us-gaap"]["CostOfRevenue"]["units"]["USD"][0].update(change)
    statement = annual_filings.from_companyfacts(ns, "USD")
    assert "operating_margin" not in statement["comparable_metrics"]
    assert statement["years"][0]["operating_income"] is None


def instance():
    lines = {"CashAndCashEquivalentsAtCarryingValue": 1531950000,
             "AccountsReceivableNetCurrent": 3072087000, "InventoryNet": 4090426000,
             "OtherAssetsCurrent": 669711000, "AssetsCurrent": 12573415000}
    facts = "".join(f'<g:{k} contextRef="c" unitRef="usd">{v}</g:{k}>' for k,v in lines.items())
    return f'''<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:g="http://fasb.org/us-gaap/2026"
        xmlns:dei="http://xbrl.sec.gov/dei/2026" xmlns:klac="http://www.kla-tencor.com/20260930">
        <context id="c"><entity><identifier>{CIK}</identifier></entity><period><instant>{END}</instant></period></context>
        <unit id="usd"><measure>iso4217:USD</measure></unit>
        <dei:DocumentPeriodEndDate contextRef="c">{END}</dei:DocumentPeriodEndDate>
        <dei:DocumentType contextRef="c">10-Q</dei:DocumentType>{facts}
        <klac:DebtSecuritiesAvailableForSaleAndEquitySecuritiesFairValue contextRef="c" unitRef="usd">3209241000</klac:DebtSecuritiesAvailableForSaleAndEquitySecuritiesFairValue>
        </xbrl>'''.encode()


def inputs(body):
    fixture = FIXTURES["KLAC"]
    with patch.object(fe, "_edgar_cik", return_value=(CIK, "KLA")), \
            patch.object(hub, "_statement_tags", return_value=fixture), patch.object(fe._req_module, "get") as get:
        resp = get.return_value.__enter__.return_value
        resp.status_code = 200
        resp.iter_content.return_value = [body]
        rows = hub._fetch_quarters("KLAC")[0]
    return ir.inputs("KLAC", {"currency": "USD"}, {"quarters": rows, "schema": hub.QUARTERS_SCHEMA},
                     None, today=TODAY, bars=fixture["bars"])


@pytest.mark.parametrize("old,new", [(b"319201", b"319202"), (b"12573415000", b"12573415001"),
                                    (b"10-Q", b"10-K"), (b"iso4217:USD", b"iso4217:EUR"),
                                    (b"2026-09-30", b"2026-06-30"), (b"3209241000", b"-3209241000")])
def test_invalid_securities_not_added(old, new):
    data = inputs(instance().replace(old, new))
    assert data["bridge_investments"] is None
    model = ir.result(data, {"current": True, "price": 149.21})
    assert model["confidence"]["level"] == "low"
    assert any("marketable securities" in reason for reason in model["confidence"]["reasons"])


def test_klac_securities_are_incremental_only_to_operating_dcf():
    data = inputs(instance())
    assert data["fcf"] == 4037620000
    assert data["cash"] == 1531950000 and data["debt"] == 5723289000
    assert data["shares"] == 1311064000
    assert data["bridge_investments"] == 3209241000
    assert data["after_tax_investment_interest"] is None
    before = dict(data, short_term_investments=None, bridge_investments=None)
    model = ir.result(data, {"current": True, "price": 149.21})
    base = model["defaults"]["base"]
    old = valuation_blend.snapshot(before, base)
    current = valuation_blend.snapshot(data, base)
    delta = data["bridge_investments"] / data["shares"]
    primary, owner = current["components"]
    assert primary["value"] - old["components"][0]["value"] == pytest.approx(delta)
    assert owner["value"] == pytest.approx(old["components"][1]["value"])
    assert current["value"] - old["value"] == pytest.approx(delta * primary["weight"])
    with patch.object(ir, "latest", return_value=None), patch.object(ir, "_insert", return_value=True):
        saved = ir.record(None, "KLAC", model)
        changed_quote = ir.record(None, "KLAC", ir.result(data, {"current": True, "price": 123}))
        changed_rate = ir.record(None, "KLAC", ir.result(dict(data, risk_free={"rate": .05}), model["quote"]))
    assert saved["overview"] == current and saved["id"] == changed_quote["id"] != changed_rate["id"]
    assert thesis_change.series([saved])[0]["assumptions"]["terminal"] == base["terminal"]
    prior = dict(saved, version=iv.VERSION-1)
    prior.pop("overview")
    with patch.object(ir, "history", return_value=[dict(prior, period_end="2026-06-30"), prior, saved]):
        history = thesis_change.view(None, "KLAC")
    assert history["previous"]["period_end"] == END and history["previous"]["overview"] is None
    assert history["change"]["kind"] == "incomparable" and history["chart"] is None


def test_prior_kla_statements_exclude_financing_losses_and_embedded_charges():
    # 10-Ks 0000319201-23-000031 and 0000319201-22-000023, in thousands.
    # In 2023 the loss on extinguishment was below operating profit.
    # In 2020 the goodwill impairment was presented as a separate expense.
    labels = ["RevenueFromContractWithCustomerExcludingAssessedTax", "CostOfRevenue",
              "ResearchAndDevelopmentExpense", "SellingGeneralAndAdministrativeExpense",
              "InterestExpense", "OtherNonoperatingIncomeExpense", "GainsLossesOnExtinguishmentOfDebt",
              "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"]
    ns = annual()
    for year, values in {
        2023: [10496056, 4218307, 1296727, 986326, 296940, 104720, -13286, 3789190],
        2022: [9211883, 3592441, 1105254, 860007, 160339, -4605, 0, 3489237],
        2021: [6918734, 2772165, 928487, 729602, 157328, 29302, 0, 2360454],
        2020: [5806424, 2449561, 863864, 734149, 160274, -2678, -22538, 1316711],
    }.items():
        lines = dict(zip(labels, values))
        if year == 2020:
            lines["GoodwillImpairmentLoss"] = 256649
        for name, amount in lines.items():
            ns["us-gaap"].setdefault(name, {"units": {"USD": []}})["units"]["USD"].append({
                "start": f"{year-1}-07-01", "end": f"{year}-06-30", "val": amount*1000,
                "accn": "0000319201-23-000031" if year >= 2021 else "0000319201-22-000023",
                "filed": "2023-08-04" if year >= 2021 else "2022-08-05", "form": "10-K"})
    statement = annual_filings.from_companyfacts(ns, "USD")
    operations = statement["reconciled_operations"]
    assert [operations[k]["operating_income"] for k in sorted(operations)] == [
        1502201000, 2488480000, 3654181000, 3994696000, 3346210000, 4775127000, 5660780000]
    assert operations["2020-06-30"]["separate_impairment"] == 256649000
    assert len(statement["comparable_metrics"]["operating_margin"]) == 3


def test_saved_revisions_do_not_link_a_split_or_call_a_repair_business_growth():
    data = inputs(instance())
    quote = {"price": 149.21, "current": True, "as_of": TODAY.isoformat()}
    with patch.object(ir, "_insert", return_value=True), patch.object(ir, "latest", return_value=None):
        old = ir.record(None, "KLAC", ir.result(dict(data, short_term_investments=None, bridge_investments=None), quote))
        current = ir.record(None, "KLAC", ir.result(data, quote))
    change = thesis_change.classify(old, current)
    assert change["kind"] == "revision" and change["fundamental"] == "unknown"
    split = dict(current, inputs=dict(data, shares=data["shares"]/10))
    assert thesis_change.classify(split, current)["kind"] == "incomparable"
    old["inputs"].pop("securities_checked")
    cached = ir.cached(None, ["KLAC"], today=TODAY, snapshots={"KLAC": old})["KLAC"]
    assert not cached["decision_current"] and cached["confidence"]["level"] == "low"
