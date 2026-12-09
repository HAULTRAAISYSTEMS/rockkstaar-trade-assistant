"""What $1 buys: cents per $1 of fair value, yields vs Treasury, scanner, alerts."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
import pytest

import buy_price
import dollar_value as dv


def test_cents_per_dollar_and_bands():
    d = dv.per_dollar(75.0, 100.0)
    assert d["cents_fmt"] == "75¢" and d["band_label"] == "Deep discount" and d["discount_fmt"] == "25% discount"
    assert dv.per_dollar(405.32, 362.57)["cents_fmt"] == "$1.12"
    assert dv.per_dollar(405.32, 362.57)["discount_fmt"] == "12% premium"
    assert dv.per_dollar(88, 100)["band_label"] == "Discount"
    assert dv.per_dollar(100, 100)["band_label"] == "Near fair value" and dv.per_dollar(100, 100)["gauge"] == 50
    assert dv.per_dollar(10, 100)["gauge"] == 0 and dv.per_dollar(300, 100)["gauge"] == 100
    assert dv.per_dollar(None, 100) is None and dv.per_dollar(10, 0) is None


def test_yields_flip_pe_and_compare_with_treasury():
    y = dv.yields({"pe": 20.0, "pfcf": 25.0}, 4.2)
    assert y["earnings"]["fmt"] == "5.0¢" and y["fcf"]["fmt"] == "4.0¢" and y["treasury"]["fmt"] == "4.2¢"
    assert "more than a 10-year Treasury" in y["vs_treasury"]
    tsla = dv.yields({"pe": 445.4, "pfcf": 377.0}, 4.2)
    assert tsla["earnings"]["fmt"] == "0.2¢" and "less than a 10-year Treasury" in tsla["vs_treasury"]
    loss = dv.yields({"pe": -12.0}, None)
    assert loss["earnings"]["cents"] is None and loss["earnings"]["why"] == "losing money" and loss["vs_treasury"] is None


def test_card_lists_each_method():
    c = dv.card(80.0, 100.0, [{"label": "Own history", "fair": 100.0, "usable": True},
                              {"label": "Forward earnings", "pending": True},
                              {"label": "Cash-flow value", "fair": 40.0, "usable": False}], {"pe": 20}, 4.0)
    assert c["available"] and c["head"]["cents_fmt"] == "80¢"
    assert [m["cents_fmt"] for m in c["methods"]] == ["80¢", "—", "$2.00"]
    assert c["methods"][1]["pending"] and not c["methods"][2]["counted"]


def test_scan_rows_rank_cheapest_first_and_mark_unbuilt():
    zones = {"AAA": {"available": True, "price": 90.0, "accum_top": 100.0, "zone_label": "Accumulate"},
             "BBB": {"available": True, "price": 60.0, "accum_top": 100.0, "zone_label": "Load the boat"},
             "CCC": None}
    rows = dv.scan_rows(["AAA", "BBB", "CCC"], zones.get, lambda t: {"company_name": t + " Co", "valuation": {"pe": 25}},
                        lambda t, d: {"AAA": "A", "BBB": "D"}.get(t))
    assert [r["ticker"] for r in rows] == ["BBB", "AAA", "CCC"]
    assert rows[0]["cents_fmt"] == "60¢" and not rows[0]["quality"] and rows[1]["quality"]
    assert rows[2]["band"] == "Building…" and not rows[2]["ready"] and rows[0]["earn_fmt"] == "4.0¢"


def test_alerts_fire_once_on_crossing_for_quality_only():
    z = {"MSFT": {"available": True, "price": 78.0, "accum_top": 100.0},
         "JUNK": {"available": True, "price": 50.0, "accum_top": 100.0},
         "PRCY": {"available": True, "price": 130.0, "accum_top": 100.0}}
    grades = {"MSFT": "A", "JUNK": "F", "PRCY": "A"}
    lines, state = dv.alert_hits("80", z, grades, {})
    assert len(lines) == 1 and lines[0].startswith("💲 MSFT at 78¢") and "grade A" in lines[0]
    assert state == {"MSFT": "in", "JUNK": "out", "PRCY": "out"}
    assert dv.alert_hits("80", z, grades, state)[0] == []          # still cheap: no repeat
    assert dv.alert_hits("75", z, grades, {})[0] == []             # stricter line
    assert dv.alert_hits("off", z, grades, {}) == ([], {})


def test_gate_reads_the_ten_year_yield():
    up = [100 + i for i in range(120)]
    g = buy_price.market_gate({"SPY": up, "QQQ": up, "^VIX": [15.0], "DX-Y.NYB": [100.0] * 120, "^TNX": [4.1, 4.23]})
    assert g["treasury_10y"] == 4.23 and "^TNX" in buy_price.GATE_SYMBOLS


def test_buy_price_card_carries_what_a_dollar_buys():
    from test_buy_price import _th_out, _bars, _hist
    import math
    closes = [100 + 10 * math.sin(i / 12) for i in range(400)]
    out = buy_price.build(_th_out(price=100.0, accum=120.0), {"history": _hist(range(2016, 2025), 1e9),
                          "valuation": {"pe": 25.0, "pfcf": 20.0}}, _bars(closes),
                          estimates={"reason": "x"}, peers={"available": False},
                          gate={"available": True, "env": "caution", "label": "Caution", "text": "", "treasury_10y": 4.0})
    d = out["dollar"]
    assert d["head"]["cents_fmt"] == "83¢" and d["yields"]["earnings"]["fmt"] == "4.0¢"
    assert d["yields"]["treasury"]["fmt"] == "4.0¢"


def test_daily_scan_adds_quality_discount_alerts(monkeypatch):
    import value_zone_scan as vzs
    store = {}
    monkeypatch.setattr(vzs, "get_user_setting", lambda u, k, d=None: store.get((u, k), d))
    monkeypatch.setattr(vzs, "set_user_setting", lambda u, k, v: store.__setitem__((u, k), v))
    monkeypatch.setattr(vzs, "_watch_by_user", lambda conn: {7: {"MSFT", "JUNK"}})

    class _C:
        def close(self): pass
    monkeypatch.setattr(vzs, "get_db", lambda: _C())
    zones = {"MSFT": {"available": True, "ticker": "MSFT", "zone": "fair", "zone_label": "Fair", "price": 78.0,
                      "accum_top": 100.0, "load_top": 75.0, "signal": {"key": "wait"}},
             "JUNK": {"available": True, "ticker": "JUNK", "zone": "fair", "zone_label": "Fair", "price": 40.0,
                      "accum_top": 100.0, "load_top": 75.0, "signal": {"key": "wait"}}}
    sent = []
    day = datetime(2026, 11, 13, 16, 30, tzinfo=ZoneInfo("America/New_York"))
    vzs.run(day, zone_fn=lambda t: zones[t], send_fn=lambda u, t, b: sent.append((t, b)),
            grade_fn=lambda t: {"MSFT": "A", "JUNK": "F"}[t])
    assert len(sent) == 1 and "1 quality stock at a discount" in sent[0][0]
    assert "MSFT at 78¢" in sent[0][1] and "JUNK" not in sent[0][1]
    assert store[(7, "discount_last:MSFT")] == "in"
    store[(7, "discount_alert_cents")] = "off"
    store.pop((7, vzs.DAY_KEY))
    sent.clear()
    vzs.run(day, zone_fn=lambda t: zones[t], send_fn=lambda u, t, b: sent.append((t, b)), grade_fn=lambda t: "A")
    assert sent == []


def test_scanner_page_and_alert_setting(monkeypatch):
    import app as legacy, database, report_card
    from test_report_card import _great
    monkeypatch.setattr(database, "get_user_tracked_tickers", lambda u: ["GRT", "NEW"])
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: dict(_great(), company_name="Great Co", valuation={"pe": 20}) if t == "GRT" else None)
    monkeypatch.setattr(legacy, "_value_zones_cached", lambda t, start=True: {"available": True, "price": 70.0, "accum_top": 100.0,
                        "zone_label": "Accumulate", "basis": "net income"} if t == "GRT" else None)
    saved = {}
    monkeypatch.setattr(database, "set_user_setting", lambda u, k, v: saved.__setitem__(k, v))
    monkeypatch.setattr(database, "get_user_setting", lambda u, k, d=None: saved.get(k, d))
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    html = c.get("/discounts").get_data(as_text=True)
    assert "GRT" in html and "70¢" in html and "Great Co" in html and "NEW" not in html   # quality only
    assert "NEW" in c.get("/discounts?show=all").get_data(as_text=True)
    was = web_app.app.config.get("WTF_CSRF_ENABLED")
    web_app.app.config["WTF_CSRF_ENABLED"] = False
    try:
        c.post("/discounts", data={"alert": "75", "show": "quality"})
    finally:
        web_app.app.config["WTF_CSRF_ENABLED"] = was
    assert saved.get("discount_alert_cents") == "75"


def test_report_card_quadrant_shows_cents_per_dollar():
    import report_card as rc
    q = rc.quadrant({"available": True, "tier": "great"},
                    {"available": True, "zone": "accumulate", "zone_label": "Accumulate", "price": 80.0, "accum_top": 100.0})
    assert q["cents_fmt"] == "80¢" and q["discount_fmt"] == "20% discount"


def test_buy_price_card_template_has_reading_guide():
    html = open("templates/_buy_price.html").read()
    assert "What $1 buys" in html and "75¢ or less" in html and "10-year Treasury" in html


def _institutional_point(**overrides):
    return {"value": 100, "price": 75, "bear": 60, "bull": 125, "current": True,
            "decision_current": True, "confidence": {"level": "medium"}, "actionable": True,
            "quality": "Qualifies", "quality_score": 36, **overrides}


def test_institutional_dollar_math_and_exact_ladder():
    view = dv.describe(_institutional_point())
    assert view["measures"] == pytest.approx({"cents_paid": 75, "value_received": 4 / 3,
                                             "margin_of_safety": .25, "upside": 1 / 3})
    assert [row["price"] for row in view["ladder"]] == [100, 90, 80, 75, 70, 60, 50, 40]
    assert view["scenarios"][0]["margin_of_safety"] == pytest.approx(-.25)
    assert view["scenarios"][2]["cents_paid"] == pytest.approx(60)
    assert dv.target(95.99, 2500) == 71.99
    assert dv.target(100, 1234) == 87.66
    assert dv.target(0.01, 4000) is None
    for bad in (None, False, 2000.0, -1, 10000, "2000"):
        assert dv.target(100, bad) is None


@pytest.mark.parametrize("changes", [{"confidence": {"level": "low"}}, {"decision_current": False}])
def test_low_confidence_or_stale_inputs_show_research_numbers_but_never_alerts(changes):
    """Tim wants to see what a dollar buys even for a research estimate; it is
    labelled research-only and can never arm an alert or an entry price."""
    view = dv.describe(_institutional_point(**changes))
    assert view["research_only"] and not view["can_alert"]
    assert view["measures"]["cents_paid"] == 75 and view["ladder"][0]["price"] == 100
    assert view["entry_reasons"]


def test_estimate_from_the_value_ladder_is_labelled_and_never_actionable():
    view = dv.describe(_institutional_point(estimate_source="the value ladder (own P/E history)"))
    assert view["research_only"] and not view["can_alert"] and view["measures"]["cents_paid"] == 75
    assert any("value ladder" in r for r in view["entry_reasons"])


def test_watch_list_ranks_every_valued_stock_cheapest_first():
    points = {"A": _institutional_point(price=90), "B": _institutional_point(price=60, confidence={"level": "low"}),
              "C": _institutional_point(value=None)}
    rows = dv.watch(points)
    assert [r["ticker"] for r in rows] == ["B", "A"]
    assert rows[0]["research_only"] and not rows[0]["qualified"] and rows[1]["qualified"]


@pytest.mark.parametrize("changes", [
    {"value": float("nan")}, {"value": -100}, {"current": False, "decision_current": False},
])
def test_uncertain_snapshot_displays_research_scenarios_without_targets(changes):
    view = dv.describe(_institutional_point(**changes))
    assert view["research_only"] and not view["can_alert"]
    assert view["ladder"] == [] and view["measures"] == {}
    assert view["scenarios"][0]["value"] == 60
    assert not dv.describe(_institutional_point(**changes), hypothetical=True)["ladder"]


def test_hypothetical_assumptions_preview_but_cannot_arm_alerts():
    view = dv.describe(_institutional_point(value=120), hypothetical=True)
    assert view["research_only"] and not view["can_alert"]
    assert view["ladder"][2]["price"] == 96


def test_ranking_quality_precedes_cheapness_and_concentration_breaks_ties():
    points = {
        "CHEAP": _institutional_point(price=40, quality_score=30),
        "STRONG": _institutional_point(price=70),
        "TIED": _institutional_point(price=70),
        "LIMIT": _institutional_point(price=30, quality_score=40),
        "UNK": _institutional_point(price=30, quality_score=40),
        "GATE": _institutional_point(price=30, quality_score=40, actionable=False),
    }
    for p in points.values():
        p["dollar_value"] = dv.describe(p)
    weights = {"CHEAP": 5, "STRONG": 5, "TIED": 12, "LIMIT": 15, "GATE": 0}
    assert [r["ticker"] for r in dv.rank(points, weights, 15)] == ["STRONG", "TIED", "CHEAP"]


def test_market_price_changes_dollar_measure_but_not_the_filing_target():
    first = dv.describe(_institutional_point())
    later = dv.describe(_institutional_point(price=92))
    assert first["measures"]["cents_paid"] == 75
    assert later["measures"]["cents_paid"] == 92
    assert later["ladder"] == first["ladder"]


def test_withheld_comparisons_explain_confidence_and_qualification():
    view = dv.describe(_institutional_point(
        value=12.02, price=360.82, confidence={"level": "low", "reasons": ["Scenario spread is wide"]},
        quality="Does not qualify", actionable=False,
    ))
    assert view["value"] == 12.02 and view["research_only"]
    assert view["measures"]["cents_paid"] == pytest.approx(36082 / 12.02)     # shown, labelled
    assert any("research estimate" in r for r in view["entry_reasons"])
    assert "Scenario spread is wide" in view["entry_reasons"]
    assert "All four M.C.F.F. gates must pass." in view["entry_reasons"]
    assert not view["can_alert"]


def test_supported_comparisons_still_withhold_entry_when_quality_fails():
    view = dv.describe(_institutional_point(quality="Does not qualify", actionable=False))
    assert view["measures"]["cents_paid"] == 75 and view["comparison_reason"] is None
    assert view["entry_reasons"] == ["All four M.C.F.F. gates must pass."]
    assert view["ladder"] and not view["can_alert"]


def test_dollar_value_endpoint_falls_back_to_the_value_ladder(monkeypatch, tmp_path):
    """ANET/DELL case: no usable cash-flow model, yet the page must still show
    what a dollar buys — from the value ladder, labelled, never actionable."""
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "dv.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    from datetime import datetime, timezone
    from flask import Flask, session
    import wealth_routes
    now = datetime.now(timezone.utc).isoformat()
    zone = {"available": True, "price": 120.0, "accum_top": 150.0, "bear": 90.0, "bull": 210.0,
            "basis": "own P/E history (5.0 yrs)"}
    app = Flask(__name__)
    app.secret_key = "test-dv"
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: ({}, None),
        price_lookup=lambda ts: {t: {"price": 120.0, "source": "Schwab", "as_of": now, "live": True} for t in ts},
        zone_lookup=lambda t, p: dict(zone)))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/wealth/intrinsic/ANET/dollar-value").get_json()
    assert d["ok"] and d["value"] == 150.0 and d["measures"]["cents_paid"] == pytest.approx(80)
    assert d["research_only"] and not d["can_alert"] and "value ladder" in d["estimate_source"]
    assert d["ladder"][3]["price"] == 112.5                        # 75¢ on the dollar
    r = c.get("/api/wealth/dollar-value/ranking?symbols=ANET").get_json()
    assert r["ranking"] == [], r
    assert r["watch"] and r["watch"][0]["ticker"] == "ANET" and r["watch"][0]["research_only"]
