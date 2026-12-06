"""The Research page's 20-year track record: split-adjusted per-share figures,
old cash-flow lines that were renamed, and the year in progress (TTM)."""
from unittest.mock import patch

import pytest

import business_overview
import fundamentals_engine as fe
import history_extras as hx
from test_edgar_pipeline import _Resp
from test_edgar_stale_concepts import kla_shaped


def _ann(accn, filed, rows):
    return [{"accn": accn, "filed": filed, "form": "10-K", "start": f"{y}-01-01",
             "end": f"{y}-12-31", "val": v} for y, v in rows]


def tesla_like_share_facts():
    """Each 10-K restates its own three years after a split; older reports
    keep pre-split counts. 5-for-1 in Aug 2020, 3-for-1 in Aug 2022."""
    f = []
    f += _ann("k2026", "2026-01-29", [(2025, 3500), (2024, 3480), (2023, 3490)])
    f += _ann("k2025", "2025-01-29", [(2024, 3480), (2023, 3490), (2022, 3475)])
    f += _ann("k2024", "2024-01-29", [(2023, 3490), (2022, 3475), (2021, 3386)])
    f += _ann("k2023", "2023-01-31", [(2022, 3475), (2021, 3386), (2020, 3249)])     # after the 3:1
    f += _ann("k2022", "2022-02-07", [(2021, 1129), (2020, 1083), (2019, 887)])      # pre 3:1
    f += _ann("k2021", "2021-02-08", [(2020, 1083), (2019, 887), (2018, 853)])       # after the 5:1
    f += _ann("k2020", "2020-02-13", [(2019, 177.4), (2018, 170.5), (2017, 165.3)])  # pre 5:1
    return f


def test_share_counts_chain_across_both_splits():
    out = hx.split_normalize(tesla_like_share_facts())
    assert out["2025-12-31"] == 3500
    assert out["2021-12-31"] == 3386                       # newest report wins
    assert out["2019-12-31"] == pytest.approx(887 * 3)     # 3:1 applied
    assert out["2017-12-31"] == pytest.approx(165.3 * 15)  # 5:1 then 3:1
    assert len(out) == 9


def test_a_report_with_no_overlap_is_left_out_not_guessed():
    f = _ann("new", "2026-01-01", [(2025, 100), (2024, 100)]) + _ann("old", "2010-01-01", [(2009, 7)])
    assert "2009-12-31" not in hx.split_normalize(f)


def test_snap_keeps_small_drift_and_rounds_real_splits():
    assert hx._snap(1.02) == 1.0
    assert hx._snap(3.05) == 3
    assert hx._snap(0.1003) == pytest.approx(0.1)
    assert hx._snap(1.23) == 1.23


def _q(accn, start, end, val):
    return {"accn": accn, "filed": "2026-10-23", "form": "10-Q", "start": start, "end": end, "val": val}


def test_ttm_is_last_year_plus_ytd_minus_last_years_ytd():
    facts = [_q("q3", "2026-01-01", "2026-09-30", 70.0),    # 9 months this year
             _q("q3", "2026-07-01", "2026-09-30", 25.0),    # the quarter alone: ignored
             _q("q3", "2025-01-01", "2025-09-30", 66.0)]    # same 9 months last year
    t = hx.ttm(facts, "2025-12-31", 94.8)
    assert t == {"end": "2026-09-30", "val": pytest.approx(98.8), "months": 9}
    assert hx.ttm(facts, "2026-12-31", 100.0) is None      # no quarter after the year
    assert hx.ttm([], "2025-12-31", 94.8) is None


def _engine_facts():
    facts = kla_shaped()
    g = facts["facts"]["us-gaap"]
    # Capex under a line retired years ago (KLA's fixtures end in June).
    g["PaymentsToAcquireProductiveAssets"] = {"units": {"USD": [
        {"start": f"{y - 1}-07-01", "end": f"{y}-06-30", "val": 100e6 + y, "form": "10-K", "accn": "old"}
        for y in range(2011, 2016)]}}
    g["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"] += [
        {"start": f"{y - 1}-07-01", "end": f"{y}-06-30", "val": 900e6, "form": "10-K", "accn": "old"}
        for y in range(2011, 2016)]
    g["Revenues"]["units"]["USD"] += [
        {"start": f"{y - 1}-07-01", "end": f"{y}-06-30", "val": 3000e6, "form": "10-K", "accn": "old"}
        for y in range(2011, 2016)]
    # The year in progress: one 10-Q, six months to 2026-12-31.
    g["Revenues"]["units"]["USD"] += [
        {"start": "2026-07-01", "end": "2026-12-31", "val": 7000e6, "form": "10-Q", "accn": "q2", "filed": "2027-01-28"},
        {"start": "2025-07-01", "end": "2025-12-31", "val": 6000e6, "form": "10-Q", "accn": "q2", "filed": "2027-01-28"}]
    g["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"] += [
        {"start": "2026-07-01", "end": "2026-12-31", "val": 2200e6, "form": "10-Q", "accn": "q2"},
        {"start": "2025-07-01", "end": "2025-12-31", "val": 2000e6, "form": "10-Q", "accn": "q2"}]
    g["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"] += [
        {"start": "2026-07-01", "end": "2026-12-31", "val": 200e6, "form": "10-Q", "accn": "q2"},
        {"start": "2025-07-01", "end": "2025-12-31", "val": 180e6, "form": "10-Q", "accn": "q2"}]
    g["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"].append(
        {"start": "2026-07-01", "end": "2026-12-31", "val": 131.0e6, "form": "10-Q", "accn": "q2"})
    return facts


def _fetched(facts):
    with patch.object(fe, "_edgar_cik", return_value=("0000319201", "KLA")), \
         patch.object(fe._req_module, "get", return_value=_Resp(facts)):
        return fe.fetch_fundamentals_edgar("KLAC")


def test_old_years_keep_their_cash_flow_after_a_line_was_renamed():
    raw = _fetched(_engine_facts())
    rows = {r["period_end"]: r for r in raw["business_history"]}
    assert rows["2013-06-30"]["capex"] == 100e6 + 2013
    assert rows["2013-06-30"]["cfo"] == 900e6
    # The five-year scorecard still ignores the retired line.
    assert 100e6 + 2015 not in [x for x in raw["capex"] if x is not None]


def test_the_year_in_progress_appears_as_ttm():
    raw = _fetched(_engine_facts())
    t = raw["business_ttm"]
    assert t["period_end"] == "2026-12-31" and t["months"] == 6
    assert t["revenue"] == pytest.approx(13579e6 + 7000e6 - 6000e6)
    assert t["cfo"] == pytest.approx(4146e6 + 200e6)
    assert t["capex"] == pytest.approx(376e6 + 20e6)
    assert t["diluted_shares"] == 131.0e6
    hist = business_overview.annual(raw)
    top = hist["rows"][0]
    assert top["ttm"] and top["label"] == "TTM · Dec 2026"
    assert top["margin"] == pytest.approx((4346e6 - 396e6) / 14579e6)
    assert not any(r.get("ttm") for r in hist["rows"][1:])
    assert hist["earliest"] == "2011"


def test_no_ttm_row_without_a_newer_quarter():
    raw = _fetched(kla_shaped())
    assert raw.get("business_ttm") is None
    assert not any(r.get("ttm") for r in business_overview.annual(raw)["rows"])
