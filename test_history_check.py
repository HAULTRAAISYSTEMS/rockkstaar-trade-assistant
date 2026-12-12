"""History check: point-in-time cheapness and 5-year forward returns."""
from datetime import date, datetime, timezone

import pytest

import history_check as hc


def bars(closes, start_year=2010):
    ts, cl = [], []
    y, m = start_year, 1
    for c in closes:
        ts.append(int(datetime(y, m, 25, tzinfo=timezone.utc).timestamp()))
        cl.append(c)
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return {"timestamps": ts, "closes": cl}


def data(fcf=10.0):
    return {"business_history": [{"period_end": f"{y}-12-31", "revenue": 100.0, "net_income": fcf, "cfo": fcf + 2,
                                  "capex": 2.0, "diluted_shares": 1.0, "debt": 0.0, "cash": 0.0}
                                 for y in range(2008, 2027)]}


def test_cheap_months_and_their_five_year_returns_by_hand():
    # Price 100 for 3 years (10% FCF yield), 200 for 3 years (5%), back to 100, then rising 1%/month.
    closes = [100.0] * 36 + [200.0] * 36 + [100.0] * 36 + [100.0 * 1.01 ** i for i in range(60)]
    out = hc.check(data(), bars(closes), price=100.0, hurdle=.10, today=date(2026, 6, 1))
    assert out["metric"] == "free cash flow yield" and out["today_yield"] == pytest.approx(.10)
    assert out["available"] and out["episodes"] == 2
    # Month 0 (price 100) -> month 60 (price 100, in the second cheap stretch): 0% a year.
    assert out["worst"] <= 0.0 + 1e-9 and out["best"] > 0
    assert 0 <= out["hit_rate"] <= 1 and out["compared"] >= out["months"]


def test_falls_back_to_earnings_yield_and_reports_thin_history():
    neg = data(fcf=-5.0)
    for r in neg["business_history"]:
        r["net_income"] = 8.0
    out = hc.check(neg, bars([100.0] * 120), price=100.0, hurdle=.10, today=date(2026, 6, 1))
    assert out["metric"] == "earnings yield"
    short = hc.check(data(), bars([100.0] * 40), price=100.0, hurdle=.10, today=date(2026, 6, 1))
    assert not short["available"] and "seven years" in short["reason"]
    both_neg = data(fcf=-5.0)
    for r in both_neg["business_history"]:
        r["net_income"] = -1.0
    assert "both negative" in hc.check(both_neg, bars([100.0] * 120), 100.0, .1, today=date(2026, 6, 1))["reason"]


def test_one_cheap_stretch_is_not_enough():
    closes = [100.0] * 12 + [300.0] * 150
    out = hc.check(data(), bars(closes), price=100.0, hurdle=.10, today=date(2026, 6, 1))
    assert not out["available"] and out["episodes"] == 1 and "one short stretch" in out["reason"]


def test_one_long_cheap_stretch_is_shown_with_a_warning():
    closes = [100.0] * 30 + [300.0] * 130
    out = hc.check(data(), bars(closes), price=100.0, hurdle=.10, today=date(2026, 6, 1))
    assert out["available"] and out["episodes"] == 1 and out["limits"].startswith("All from one stretch")
