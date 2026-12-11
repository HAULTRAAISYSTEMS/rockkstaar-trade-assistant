from datetime import date, datetime, timedelta

import pytest

import trading_lab
from wealth_portfolio_intelligence import split_options


def sample_bars():
    day = date(2026, 9, 1)
    timestamps = [datetime.combine(day + timedelta(days=i), datetime.min.time(), trading_lab.ET).timestamp()
                  for i in range(25)]
    return {"timestamps": timestamps, "opens": [100] * 22 + [125, 120, 80],
            "closes": [100] * 21 + [120, 121, 90, 83]}


def test_breakout_executes_next_open_and_charges_both_fills():
    bars = sample_bars()
    result = trading_lab.simulate(bars, "breakout", 10000, 25, date(2026, 10, 1), 63)
    assert [(fill["side"], fill["price"]) for fill in result["fills"]] == [("Buy", 125), ("Sell", 80)]
    shares = 10000 / (125 * 1.0025)
    assert result["costs"] == pytest.approx(shares * (125 + 80) * .0025)
    assert result["curve"][-1]["value"] == round(shares * 80 * .9975, 2)
    assert result["drawdown"] < 0 and not result["in_market"]
    without_costs = trading_lab.simulate(bars, "breakout", 10000, 0, date(2026, 10, 1), 63)
    assert result["return_pct"] < without_costs["return_pct"]
    assert result["hold_pct"] < without_costs["hold_pct"]


def test_backtest_ignores_current_session_and_needs_warmup():
    result = trading_lab.simulate(sample_bars(), "breakout", 10000, 0, date(2026, 9, 25), 63)
    assert result["curve"][-1]["date"] == "2026-09-24" and result["in_market"]
    with pytest.raises(ValueError, match="too few"):
        trading_lab.simulate(sample_bars(), "trend", 10000, 0, date(2026, 9, 25), 63)


def test_split_plans_use_one_cash_and_sector_budget():
    rows = [
        {"ticker": ticker, "sector": sector, "eligible": True, "score": score, "max_allocation": 800}
        for ticker, sector, score in (("A", "Tech", 95), ("B", "Tech", 93), ("C", "Health", 90))
    ]
    plans = split_options(1500, rows, budget=1000, sector_room={"Tech": 900, "Health": 300})
    assert plans[0]["cash_remaining"] == 1500
    assert plans[-1]["allocations"] == {"A": 800, "B": 100, "C": 100}
    assert plans[-1]["deployed"] == 1000
    assert plans[-1]["cash_remaining"] == 500


def test_earnings_center_respects_watchlist_and_distinguishes_estimate(monkeypatch):
    import app as legacy
    from web_app import app

    monkeypatch.setattr(legacy, "_command_watchlist", lambda: (["NVDA"], "Core"))
    monkeypatch.setattr(legacy, "_all_watch_tickers", lambda: ["NVDA"])     # every list the reader keeps
    monkeypatch.setattr(legacy, "_add_watchlist_earnings", lambda rows, tickers: rows)
    monkeypatch.setattr(legacy, "_et_now", lambda: datetime(2026, 11, 30, 17))
    monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {"earnings": {"today": [
        {"ticker": "NVDA", "date": "2026-11-30", "time_label": "amc", "eps_est": 1, "eps_actual": 1.09, "eps_provider_pair": True},
        {"ticker": "AMD", "date": "2026-11-30", "eps_est": 1.25},
    ]}})
    client = app.test_client()
    with client.session_transaction() as state:
        state["user_id"] = 1
    watch = client.get("/earnings")
    assert watch.status_code == 200
    html = watch.get_data(as_text=True)
    assert "$1.09" in html and ">Beat</span>" in html and "Reported EPS" in html
    market = client.get("/earnings?scope=all").get_data(as_text=True)
    assert "$1.25" in market and "Estimated date" in market
    assert "$1.25" not in html



def test_macro_times_render_eastern_once():
    from flask import render_template_string
    from web_app import app

    with app.test_request_context("/macro"):
        html = render_template_string(
            "{% import '_apex_ui.html' as ui with context %}"
            "{{ ui.eastern_time('8:30 AM ET') }}|{{ ui.eastern_time('10:00 AM') }}|{{ ui.eastern_time('TBD') }}"
        )
    assert html == "8:30 AM ET|10:00 AM ET|Time TBD"
