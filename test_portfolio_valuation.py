"""Holdings vs. valuation (portfolio_valuation.py) and valuation snapshots at
each earnings report (valuation_snapshots.py)."""
import pytest

import buy_targets as bt
import portfolio_valuation as pv
import valuation_snapshots as vs

GOOD_MCFF = {"gates": {g: {"passed": True} for g in ("moat", "ceo", "financials", "future")}}
METHODS = [{"key": "history", "label": "Own history", "fair": 100.0, "usable": True},
           {"key": "forward", "label": "Forward earnings", "fair": 95.0, "usable": True}]


def _bt(price, **kw):
    args = dict(price=price, fair=100.0, bear=70.0, bull=140.0, methods=METHODS,
                confidence={"level": "high", "reasons": []}, mcff=GOOD_MCFF, data_issues=[],
                thesis={"status": "ok", "detail": "ok"}, position={"weight_pct": 4.0, "limit_pct": 10.0})
    args.update(kw)
    return bt.build(**args)


def _h(price, cost=1000.0, shares=10.0, weight=4.0, dividends=0.0):
    return {"ticker": "ABC", "shares": shares, "cost_basis": cost, "price": price, "weight_pct": weight, "dividends": dividends}


def test_accumulate_zone_with_gates_is_eligible_and_says_why_not_cost():
    r = pv.row(_h(80.0, cost=1200.0), _bt(80.0), 10.0)        # avg cost $120, price $80, fair $100
    assert r["action"] == "add" and r["mos_fmt"] == "20%" and r["entry_fmt"] == "$90.00"
    assert "not to lower your average" in r["cost_note"]


def test_below_cost_but_pricey_is_never_a_buy():
    r = pv.row(_h(130.0, cost=1500.0), _bt(130.0), 10.0)      # avg $150 > price, but above fair value
    assert r["action"] == "hold" and "not a reason to buy" in r["cost_note"]


def test_position_limit_beats_a_cheap_price():
    r = pv.row(_h(70.0, weight=12.0), _bt(70.0, position={"weight_pct": 12.0, "limit_pct": 10.0}), 10.0)
    assert r["action"] == "limit" and r["over_limit"]


def test_broken_thesis_means_review():
    r = pv.row(_h(70.0), _bt(70.0, thesis={"status": "deteriorated", "detail": "margin rule failing"}), 10.0)
    assert r["action"] == "review"


def test_low_confidence_means_research_and_no_targets_means_no_value():
    assert pv.row(_h(80.0), _bt(80.0, confidence={"level": "low", "reasons": ["x"]}), 10.0)["action"] == "research"
    r = pv.row(_h(80.0), _bt(80.0, fair=None), 10.0)
    assert r["fair"] is None and r["mos_fmt"] == "—" and r["action"] == "research"


def test_unqualified_gates_are_research_first():
    r = pv.row(_h(80.0), _bt(80.0, mcff={"gates": {"moat": {"passed": False}}}), 10.0)
    assert r["action"] == "research" and "not qualified" in r["action_text"]


def test_adjusted_cost_subtracts_dividends():
    r = pv.row(_h(110.0, cost=1000.0, dividends=50.0), _bt(110.0), 10.0)
    assert r["avg_cost_fmt"] == "$100.00" and r["adj_cost_fmt"] == "$95.00"


def test_weighted_margin_of_safety():
    out = pv.build({"holdings": [dict(_h(80.0, weight=30.0), ticker="A"), dict(_h(120.0, weight=10.0), ticker="B")]},
                   {"A": _bt(80.0), "B": _bt(120.0)}, 50.0)
    assert out["weighted_mos"] == pytest.approx((0.2 * 30 - 0.2 * 10) / 40)
    assert out["eligible"] == ["A"] and "never places orders" in out["note"]


# ── valuation snapshots ─────────────────────────────────────────────────
def test_fair_value_change_splits_into_earnings_and_multiple():
    a = vs.snapshot(period_end="2026-06-30", price=100, fair=120, eps=4.0, zone_label="Fair value")
    b = vs.snapshot(period_end="2026-09-30", price=130, fair=105.6, eps=3.2, zone_label="Pricey")
    e = vs.explain(a, b)
    # 120 = 4 × 30x ; 105.6 = 3.2 × 33x → EPS −20%, multiple +10%, fair −12%
    assert e["fair_change"] == pytest.approx(-0.12) and e["eps_change"] == pytest.approx(-0.20)
    assert e["multiple_change"] == pytest.approx(0.10) and e["price_change"] == pytest.approx(0.30)
    assert e["verdict"] == "Price ran ahead of value" and "zone Fair value → Pricey" in e["text"]
    assert (1 + e["eps_change"]) * (1 + e["multiple_change"]) - 1 == pytest.approx(e["fair_change"])


def test_missing_or_negative_earnings_never_get_a_split():
    a = vs.snapshot(period_end="2026-06-30", price=100, fair=120, eps=None)
    b = vs.snapshot(period_end="2026-09-30", price=100, fair=110, eps=3.0)
    assert "eps_change" not in vs.explain(a, b) and "isn't shown" in vs.explain(a, b)["text"]
    c = vs.snapshot(period_end="2026-06-30", price=100, fair=120, eps=-1.0)
    assert "loss" in vs.explain(c, b)["text"]


def test_record_once_per_report_and_history_newest_first(monkeypatch, tmp_path):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "v.sqlite"))
    database.init_db()
    conn = database.get_db()
    s1 = vs.snapshot(period_end="2026-06-30", price=100, fair=120, eps=4.0)
    assert vs.record(conn, "ABC", s1) is True
    assert vs.record(conn, "ABC", dict(s1, fair=999)) is False          # same report: kept as first valued
    vs.record(conn, "ABC", vs.snapshot(period_end="2026-09-30", price=90, fair=126, eps=4.2))
    assert vs.record(conn, "ABC", vs.snapshot(period_end="2026-12-31", price=90, fair=None)) is False
    h = vs.build(vs.load(conn, "ABC"))
    assert [r["period_end"] for r in h["rows"]] == ["2026-09-30", "2026-06-30"]
    assert h["rows"][0]["change"]["verdict"] == "Value grew faster than price" and h["rows"][1]["fair"] == 120
    conn.close()


def test_buy_targets_card_shows_history():
    from flask import Flask, render_template
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    b = _bt(80.0)
    b["history"] = vs.build([vs.snapshot(period_end="2026-06-30", price=100, fair=120, eps=4.0),
                             vs.snapshot(period_end="2026-09-30", price=130, fair=105.6, eps=3.2)])
    with app.test_request_context():
        html = render_template("_buy_targets.html", bt=b, ticker="ABC")
    assert "Valuation history · 2 earnings reports" in html and "Price ran ahead of value" in html


def test_portfolio_template_renders():
    from flask import Flask, render_template
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    out = pv.build({"holdings": [_h(80.0, cost=1200.0)]}, {"ABC": _bt(80.0)}, 10.0)
    with app.test_request_context():
        html = render_template("_portfolio_valuation.html", pv=out)
    assert "Eligible for new money" in html and "not to lower your average" in html and "$90.00" in html


def test_endpoint_values_each_holding_once(monkeypatch, tmp_path):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "pv.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    from flask import Flask, session
    import buy_price
    import wealth_routes
    monkeypatch.setattr(buy_price, "cached_methods", lambda t: METHODS)
    zone = {"available": True, "price": 80.0, "accum_top": 100.0, "bear": 70.0, "bull": 140.0,
            "basis": "own P/E history (5.0 yrs)", "zone": "accumulate"}
    app = Flask(__name__)
    app.secret_key = "test-pv"
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: ({}, None), price_lookup=lambda ts: {t: {"price": 80.0} for t in ts},
        zone_lookup=lambda t, p: dict(zone)))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/wealth/portfolio-valuation").get_json()
    assert d["ok"] and "No open holdings" in d["html"]
    import wealth_store
    pid = wealth_store.create_portfolio(1, "Test", max_position_pct=60)
    wealth_store.add_transactions(1, pid, [
        {"date": "2026-01-02", "type": "DEPOSIT", "amount": 2000},
        {"date": "2026-01-05", "type": "BUY", "ticker": "ABCD", "shares": 10, "price": 120},
        {"date": "2026-03-05", "type": "DIVIDEND", "ticker": "ABCD", "amount": 50}])
    html = c.get(f"/api/wealth/portfolio-valuation?p={pid}").get_json()["html"]
    assert "ABCD" in html and "$120.00" in html and "$115.00 after $50.00 dividends" in html
    # No M.C.F.F. research on file: in range, but not qualified — and cost is not a reason.
    assert "Research before adding" in html and "not researched" in html
    assert "None right now" in html


def test_price_above_fair_value_reads_as_a_premium_not_negative_margin():
    h = vs.build([vs.snapshot(period_end="2026-09-30", price=368.12, fair=130.17)])
    assert h["rows"][0]["mos_label"] == "premium" and h["rows"][0]["mos_fmt"] == "183%"
    assert pv.row(_h(150.0), _bt(150.0), 10.0)["mos_fmt"] == "50% premium"


def test_intrinsic_row_without_a_quote_shows_the_broker_position_price_not_a_blank():
    bt = {"intrinsic": True, "available": False, "price": None}
    r = pv.row(_h(140.87, cost=3475.5, shares=10.0), bt, None)
    assert r["price"] == 140.87 and r["price_fmt"] != "—" and r["gain_fmt"] != "—"
    assert r["fair"] is None and r["mos_fmt"] == "—"          # no fair value, so still no margin of safety


def test_intrinsic_valuation_quote_still_wins_so_margin_of_safety_uses_one_price():
    bt = {"intrinsic": True, "available": True, "fair": 200.0, "price": 150.0}
    assert pv.row(_h(140.0), bt, None)["price"] == 150.0


def test_panel_styles_ship_with_the_panel_on_every_page_that_shows_it():
    import pathlib
    slot = pathlib.Path("templates/_portfolio_valuation_slot.html").read_text()
    css = pathlib.Path("static/css/portfolio_valuation.css").read_text()
    assert "css/portfolio_valuation.css" in slot and ".pv-sum" in css and ".pv-table" in css
    assert ".pv-table" not in pathlib.Path("static/css/wealth.css").read_text()


def test_small_gains_show_a_decimal_instead_of_plus_or_minus_zero():
    assert pv._gain(348.11, 347.55) == "+0.2%" and pv._gain(181.48, 181.70) == "-0.1%"
    assert pv._gain(140.87, 165.28) == "-15%" and pv._gain(None, 10) == "—"


def test_the_last_column_wraps_so_the_cost_note_is_never_clipped():
    import pathlib
    css = pathlib.Path("static/css/portfolio_valuation.css").read_text()
    assert "td:last-child{white-space:normal" in css
