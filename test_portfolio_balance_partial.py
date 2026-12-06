"""Command Center balance: a missing account never blanks the whole portfolio."""
from datetime import date

import wealth_service as ws


def acct(last4, cash, holdings, total=None, live=True):
    return {"account_last_four": last4, "cash": cash, "total_value": total, "live": live, "unsupported_positions": 0,
            "holdings": [{"ticker": t, "shares": 1, "market_value": mv, "cost_basis_snapshot": mv * 1.1} for t, mv in holdings]}


def test_live_account_without_total_is_cash_plus_positions():
    out = ws.performance_balance({}, [acct("1234", 100.0, [("NVDA", 900.0)])], {}, date(2026, 12, 5))
    assert out["value"] == 1000.0 and out["value_missing"] == []


def test_account_without_cash_gives_a_labelled_partial():
    out = ws.performance_balance({}, [acct("1234", 100.0, [("NVDA", 900.0)], total=1000.0),
                                      acct("9876", None, [("KLAC", 4000.0)], live=False)], {}, date(2026, 12, 5))
    assert out["value"] is None
    assert out["value_partial"] == 5000.0
    assert out["value_missing"] == ["Schwab ••9876: Schwab sent no cash balance"]
    assert out["cash"] is None and out["cash_partial"] == 100.0


def test_complete_accounts_unchanged():
    out = ws.performance_balance({}, [acct("1234", 100.0, [("NVDA", 900.0)], total=1000.0)], {}, date(2026, 12, 5))
    assert out["value"] == 1000.0 and out["value_partial"] is None and out["cash_partial"] is None


def test_command_center_script_shows_partial_and_reconnect():
    js = open("static/js/command_center_picture.js").read()
    assert "function showValue" in js and "value_partial" in js and "schwab_reconnect_url" in js
    assert "setTile('value', cents(d.value), null, null);" not in js
