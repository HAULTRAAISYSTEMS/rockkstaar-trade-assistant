"""Capex renamed mid-history must still reach the newest year.

Arista-shaped: PaymentsToAcquirePropertyPlantAndEquipment for older years,
PaymentsToAcquireProductiveAssets for the newest ones. Taking only the first
concept found left the newest year with no capex, so FCF-positive, FCF vs net
income and capex-to-revenue all read N/A on the M.C.F.F. card.
"""
from unittest.mock import patch

import pytest

import fundamentals_engine as fe
from test_edgar_pipeline import _Resp

YEARS = ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31", "2021-12-31"]
STARTS = ["2025-01-01", "2024-01-01", "2023-01-01", "2022-01-01", "2021-01-01"]


def dur(vals, years=YEARS, starts=STARTS):
    return {"units": {"USD": [
        {"start": s, "end": e, "val": v, "form": "10-K", "filed": "2026-02-15",
         "accn": "0001596532-26-000010"} for s, e, v in zip(starts, years, vals)]}}


def inst(vals):
    return {"units": {"USD": [
        {"end": e, "val": v, "form": "10-K", "filed": "2026-02-15",
         "accn": "0001596532-26-000010"} for e, v in zip(YEARS, vals)]}}


def facts(**over):
    g = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": dur([9.0e9, 7.0e9, 5.86e9, 4.38e9, 2.95e9]),
        "NetIncomeLoss": dur([3.51e9, 2.85e9, 2.09e9, 1.35e9, 0.84e9]),
        "GrossProfit": dur([5.66e9, 4.5e9, 3.6e9, 2.67e9, 1.88e9]),
        "OperatingIncomeLoss": dur([3.94e9, 3.0e9, 2.3e9, 1.6e9, 0.92e9]),
        "Assets": inst([20e9, 14e9, 10e9, 8e9, 6e9]),
        "StockholdersEquity": inst([12.37e9, 9.9e9, 7.2e9, 5.5e9, 4.5e9]),
        "NetCashProvidedByUsedInOperatingActivities": dur([4.37e9, 3.71e9, 2.03e9, 0.493e9, 1.02e9]),
        # Renamed: old name covers 2021-2023, new name 2024-2025.
        "PaymentsToAcquirePropertyPlantAndEquipment":
            dur([34e6, 47e6, 21e6], YEARS[2:], STARTS[2:]),
        "PaymentsToAcquireProductiveAssets":
            dur([60e6, 45e6], YEARS[:2], STARTS[:2]),
    }
    g.update(over)
    return {"facts": {"us-gaap": g}}


def fetched(data=None):
    with patch.object(fe, "_edgar_cik", return_value=("0001596532", "Arista Networks")), \
         patch.object(fe._req_module, "get", return_value=_Resp(data or facts())):
        return fe.fetch_fundamentals_edgar("ANET")


def row(card, key):
    return next(r for s in card["sections"] for r in s["rows"] if r["key"] == key)


def test_newest_capex_comes_from_the_renamed_concept():
    raw = fetched()
    assert raw["capex"][0] == pytest.approx(60e6)
    assert raw["free_cash_flow"][0] == pytest.approx(4.37e9 - 60e6)


def test_older_years_keep_the_old_name():
    raw = fetched()
    assert raw["capex"][2] == pytest.approx(34e6)


def test_the_three_cash_flow_rows_resolve():
    card = fe.score_fundamentals(fetched())
    for key in ("fcf_positive", "fcf_vs_net_income", "capex_ratio"):
        r = row(card, key)
        assert r["passed"] is not None, key
        assert r["value"] != "N/A", key


def test_the_accrual_never_fills_a_gap_in_real_capex():
    data = facts(CapitalExpendituresIncurredButNotYetPaid=dur([1e6] * 5))
    raw = fetched(data)
    assert raw["capex"][0] == pytest.approx(60e6)
    assert raw["capex"][2] == pytest.approx(34e6)
