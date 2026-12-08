"""Relative valuation against a company's own history (historical_multiples)."""
from datetime import date, datetime, timezone

import historical_multiples as hm


def _bars(prices_by_month: list[tuple[int, int, float]]):
    ts = [int(datetime(y, m, 25, tzinfo=timezone.utc).timestamp()) for y, m, _ in prices_by_month]
    return {"timestamps": ts, "closes": [p for _, _, p in prices_by_month]}


def _fy(year, ni, shares=1e9, revenue=10e9, cfo=None, capex=None, oi=None, da=None, debt=2e9, cash=1e9):
    return {"period_end": f"{year}-12-31", "revenue": revenue, "net_income": ni, "cfo": cfo, "capex": capex,
            "operating_income": oi, "da": da, "diluted_shares": shares, "debt": debt, "cash": cash}


def test_multiples_at_one_price_by_hand():
    fy = hm.annual_rows({"business_history": [_fy(2024, 1e9, cfo=1.5e9, capex=0.5e9, oi=1.4e9, da=0.6e9)]})[0]
    m = hm.multiples_at(20.0, fy)          # cap $20B; EV = 20 + 2 − 1 = $21B
    assert m["pe"] == 20.0 and m["pfcf"] == 20.0 and m["fcf_yield"] == 0.05
    assert m["ev_sales"] == 2.1 and m["ev_ebit"] == 15.0 and m["ev_ebitda"] == 10.5


def test_meaningless_multiples_are_left_out_not_forced():
    fy = hm.annual_rows({"business_history": [_fy(2024, -1e9, cfo=0.2e9, capex=0.5e9, oi=-0.5e9, da=0.3e9)]})[0]
    m = hm.multiples_at(20.0, fy)
    assert m["pe"] is None and m["pfcf"] is None and m["ev_ebit"] is None and m["ev_ebitda"] is None
    assert m["fcf_yield"] == -0.3e9 / 20e9          # a negative yield is still a real number
    no_bal = hm.annual_rows({"business_history": [_fy(2024, 1e9, debt=None)]})[0]
    assert hm.multiples_at(20.0, no_bal)["ev_sales"] is None


def test_no_look_ahead_a_year_counts_only_after_it_was_filed():
    """FY2020 earnings ($2B) become public 90 days after Dec 31, 2020. A
    February 2021 month must still be priced on FY2019 ($1B)."""
    data = {"business_history": [_fy(2019, 1e9), _fy(2020, 2e9)]}
    months = [(2020, m, 30.0) for m in range(1, 13)] + [(2021, m, 30.0) for m in range(1, 13)] + \
             [(2022, m, 30.0) for m in range(1, 13)]
    out = hm.build(data, _bars(months), price=30.0, today=date(2022, 12, 31))
    pe = next(r for r in out["rows"] if r["key"] == "pe")
    # 2020-04 … 2021-03 on FY2019 (30x); 2021-04 onward on FY2020 (15x).
    series = []
    for y, m, p in months:
        d = date(y, m, 25)
        fy = None
        for r in hm.annual_rows(data):
            if r["public"] <= d:
                fy = r
        if fy:
            series.append(p * 1e9 / fy["net_income"])
    assert series.count(30.0) == 12 and series.count(15.0) == 21
    w3 = pe["windows"][0]
    assert w3["available"] and w3["n"] == 33 and w3["median_fmt"] == "15.0x"
    assert pe["today_fmt"] == "15.0x" and "FY2020" in out["today_basis"] and "+ 90 days" in out["basis"]


def test_windows_need_real_coverage_and_ranks_read_the_right_way():
    years = [_fy(y, 1e9 * (1.1 ** i), cfo=1.2e9, capex=0.2e9) for i, y in enumerate(range(2014, 2026))]
    months = [(y, m, 20.0 + (m % 6)) for y in range(2019, 2027) for m in range(1, 13) if (y, m) <= (2026, 11)]
    out = hm.build({"business_history": years}, _bars(months), price=40.0, today=date(2026, 12, 8))
    pe = next(r for r in out["rows"] if r["key"] == "pe")
    assert [w["available"] for w in pe["windows"]] == [True, True, False]     # 10 yrs needs 10 yrs of prices
    assert pe["windows"][1]["rank"] == 1.0 and pe["windows"][1]["word"] == "dear by its own standards"
    fy = next(r for r in out["rows"] if r["key"] == "fcf_yield")
    assert fy["windows"][1]["rank"] == 1.0          # high price = low yield = dear, ranked like the multiples
    assert out["label"].startswith("Relative valuation")


def test_not_enough_history_says_so():
    out = hm.build({"business_history": [_fy(2024, 1e9)]}, _bars([(2025, m, 10.0) for m in range(1, 7)]))
    assert not out["available"] and "two years" in out["reason"]


def test_thesis_page_shows_the_relative_valuation_table(monkeypatch):
    import test_value_zones as tvz
    import thesis as th
    from unittest.mock import patch
    monkeypatch.setattr(th, "_shares_outstanding", lambda t, p: 860e6)
    monkeypatch.setattr(th, "_ttm_values", lambda t: {})
    legacy, client = tvz._client()
    data = dict(tvz._data(), company_name="Marvell",
                business_history=[_fy(y, 1e9, cfo=1.2e9, capex=0.2e9, oi=1.3e9, da=0.4e9) for y in range(2016, 2026)])
    with (patch.object(legacy, "_auth_required", return_value=False),
          patch.object(legacy, "get_user_tracked_tickers", return_value=[]),
          patch("fundamentals_engine.get_fundamentals", return_value=data),
          patch.object(legacy, "_thesis_daily_bars", return_value=tvz._bars()),
          patch.object(legacy, "_thesis_ath_bars", return_value=None),
          patch.object(legacy, "_thesis_live_price", return_value=None)):
        html = client.get("/thesis?ticker=MRVL").get_data(as_text=True)
    assert 'id="hm"' in html and "Against its own history" in html and "EV / EBITDA" in html
    assert "Relative valuation — cheap or dear by its own history" in html


def test_rank_ordinals():
    assert [hm._ordinal(n) for n in (1, 2, 3, 11, 12, 13, 21, 59, 61, 81, 100)] == \
        ["1st", "2nd", "3rd", "11th", "12th", "13th", "21st", "59th", "61st", "81st", "100th"]
