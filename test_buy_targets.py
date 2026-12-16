"""Institutional buy targets: zones relative to fair value and the seven
load-the-boat qualifications (buy_targets.py)."""
import pytest

import buy_targets as bt


@pytest.fixture
def db(monkeypatch, tmp_path):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "bt.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    yield

GOOD_MCFF = {"gates": {g: {"passed": True} for g in ("moat", "ceo", "financials", "future")}}
METHODS = [{"key": "history", "label": "Own history", "fair": 100.0, "usable": True},
           {"key": "forward", "label": "Forward earnings", "fair": 95.0, "usable": True},
           {"key": "peers", "label": "Vs. peers", "fair": 105.0, "usable": True}]
HIGH = {"level": "high", "reasons": []}


def _build(price, **kw):
    args = dict(price=price, fair=100.0, bear=70.0, methods=METHODS, confidence=HIGH, mcff=GOOD_MCFF,
                data_issues=[], thesis={"status": "ok", "detail": "All 2 thesis checks hold"},
                position={"weight_pct": 4.0, "limit_pct": 10.0})
    args.update(kw)
    return bt.build(**args)


def test_default_zone_boundaries_relative_to_fair_value():
    s = bt.DEFAULTS
    assert [bt.zone_for(p, 100, s) for p in (131, 130, 111, 110, 90, 89.99, 80, 79.99, 70, 69.99)] == \
        ["significant", "pricey", "pricey", "fair", "fair", "accumulate", "accumulate", "strong", "strong", "load"]
    rows = {r["key"]: r for r in bt.bands(100.0, s)}
    assert rows["fair"]["range_fmt"] == "$90.00 – $110.00" and rows["load"]["range_fmt"] == "Under $70.00"
    assert rows["pricey"]["pct_of_fair"] == "110%–130% of fair value"
    assert [r["label"] for r in bt.bands(100.0, s)] == ["Significantly overvalued", "Overvalued", "Fair value",
                                                        "Gradual accumulation", "Strong buy", "Aggressive accumulation"]


def test_load_the_boat_needs_all_seven():
    out = _build(55.0)
    assert out["zone"] == "load" and out["qualified"] and out["met"] == 7
    assert out["status"].startswith("Load the boat")


def test_a_deep_discount_alone_is_not_load_the_boat():
    out = _build(55.0, mcff={"gates": {"moat": {"passed": True}, "ceo": {"passed": False},
                                       "financials": {"passed": True}, "future": {"passed": True}}},
                 position={"weight_pct": 22.0, "limit_pct": 10.0})
    assert out["zone"] == "load" and not out["qualified"]
    assert out["status"] == "Strong buy zone — load the boat not qualified"
    failing = {c["key"] for c in out["checks"] if c["ok"] is not True}
    assert failing == {"mcff", "position"} and "fails CEO" in out["checks"][0]["detail"]


def test_correlated_methods_dont_count_twice_for_the_discount():
    only_today = [m for m in METHODS if m["key"] != "forward"]
    out = _build(55.0, methods=only_today)
    ind = next(c for c in out["checks"] if c["key"] == "independent")
    assert ind["ok"] is False and "1 independent kind" in ind["detail"]


def test_unknown_inputs_never_qualify():
    out = _build(55.0, mcff={}, thesis={"status": "unknown"}, position=None, bear=None)
    unknown = {c["key"] for c in out["checks"] if c["ok"] is None}
    assert unknown == {"mcff", "thesis", "position", "bear"} and not out["qualified"]


def test_low_confidence_makes_zones_research_only():
    out = _build(55.0, confidence={"level": "low", "reasons": ["earnings are at 41% of their usual level"]})
    assert out["research_only"] and not out["qualified"]
    assert out["status"].startswith("Watchlist — confidence too low")


def test_insufficient_data_shows_no_targets():
    out = _build(55.0, fair=None, confidence={"level": "low", "reasons": ["no valuation method could be used"]})
    assert not out["available"] and out["status"] == "Insufficient data" and "no valuation method" in out["text"]


def test_a_weak_business_in_range_is_research_first():
    out = _build(80.0, mcff={"gates": {"moat": {"passed": None}}})
    assert out["zone"] == "accumulate" and out["status"] == "Gradual accumulation — research the business first"


def test_settings_are_customizable_and_validated():
    s, notes = bt.clean_settings({"pricey": 115, "fair_low": 92, "accumulate_low": 0.8, "strong_low": 65})
    assert s == {"pricey": 1.15, "fair_low": 0.92, "accumulate_low": 0.8, "strong_low": 0.65, "significant": 1.3} and not notes
    bad, notes = bt.clean_settings({"fair_low": 0.5, "accumulate_low": 0.7})
    assert bad == bt.DEFAULTS and notes
    out = _build(88.0, settings={"fair_low": 0.85})
    assert out["zone"] == "fair"


def test_pricey_says_where_research_entry_starts():
    out = _build(120.0)
    assert out["zone"] == "pricey" and "First research entry under $90.00" in out["text"]
    assert _build(150.0)["zone"] == "significant"


def test_endpoint_renders_card_and_saves_zone_settings(db, monkeypatch):
    from flask import Flask, session
    import buy_price
    import wealth_routes
    monkeypatch.setattr(buy_price, "cached_methods", lambda t: METHODS)
    zone = {"available": True, "price": 72.0, "accum_top": 100.0, "bear": 65.0, "basis": "own P/E history (5.0 yrs)",
            "zone": "accumulate", "model_base": 100.0, "history_base": 100.0, "methods_used": ["history"]}
    app = Flask(__name__)
    app.secret_key = "test-bt"
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: ({}, None), price_lookup=lambda ts: {t: {"price": 72.0} for t in ts},
        zone_lookup=lambda t, p: dict(zone)))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/wealth/buy-targets/abcd").get_json()
    assert d["ok"] and "Intrinsic valuation &amp; entry" in d["html"]
    assert "No filed intrinsic model" in d["html"] and "Valuation reconciliation" in d["html"]
    assert not d["actionable"] and d["maximum_entry"] is None and "data-alert-price" not in d["html"]


def test_scenarios_ladder_and_entry_are_consistent():
    r = _build(120.0, bull=160.0)
    assert [s["key"] for s in r["scenarios"]] == ["bear", "base", "bull"]
    assert r["scenarios"][0]["move_fmt"] == "-42%" and r["scenarios"][2]["move_fmt"] == "+33%"
    assert r["entry"] == pytest.approx(90.0) and r["entry_move_fmt"] == "-25%"
    lad = r["ladder"]
    ats = [m["at"] for m in lad["marks"]]
    assert ats == sorted(ats) and all(0 <= a <= 100 for a in ats)
    price_mark = next(m for m in lad["marks"] if m["key"] == "price")
    bear_mark = next(m for m in lad["marks"] if m["key"] == "bear")
    assert bear_mark["at"] < price_mark["at"]
    assert all(0 <= s["left"] and s["left"] + s["width"] <= 100.01 for s in lad["segments"])


def test_missing_bull_or_bear_is_left_out_not_invented():
    r = _build(100.0, bear=None, bull=None)
    assert [s["key"] for s in r["scenarios"]] == ["base"]
    assert "bear" not in r["inspect"] and "bull" not in r["inspect"]


def test_every_tappable_number_has_formula_inputs_and_limits():
    r = _build(80.0, bull=140.0, facts={"price_source": "Schwab quote", "source": "SEC 10-K"})
    for key in ("price", "fair", "mos", "entry", "bear", "base", "bull"):
        ins = r["inspect"][key]
        assert ins["title"] and ins["formula"] and ins["inputs"] and ins["limits"]
    assert r["inspect"]["mos"]["inputs"][-1] == "= 20.0%"
    assert r["inspect"]["price"]["source"] == "Schwab quote"
    assert any("not counted" not in i for i in r["inspect"]["fair"]["inputs"])


def test_study_mode_explains_each_method_and_correlation():
    r = _build(100.0)
    titles = [x["title"] for x in r["study"]]
    assert titles[0].startswith("Where the base-case")
    assert "Its own history" in titles and "Forward earnings" in titles and "Peers" in titles
    assert titles[-1] == "Why some methods count once"


def test_card_template_renders_inspect_buttons_ladder_and_study():
    from flask import Flask, render_template
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    r = _build(85.0, bull=150.0, facts={"last_update": "2026-10-23", "verification": "SEC reconciled"})
    with app.test_request_context():
        html = render_template("_buy_targets.html", bt=r, ticker="TEST")
        zones = render_template("_buy_targets.html", bt=r, ticker="TEST", zones_only=True)
    assert "Entry safeguards" in zones and "data-bt-form" in zones
    assert "bt-scen" not in zones and "bt-facts" not in zones and "bt-head" not in zones
    assert html.count("data-inspect=") >= 7
    assert "bt-bar__mark--price" in html and "Study mode" in html and "2026-10-23" in html


def test_card_uses_the_live_quote_and_latest_quarter(db, monkeypatch):
    """One price per page: the Terminal's live print, not the stored price;
    and the last update is the newest 10-Q quarter, not the last 10-K."""
    from flask import Flask, session
    import buy_price
    import wealth_routes
    monkeypatch.setattr(buy_price, "cached_methods", lambda t: METHODS)
    import intrinsic_research
    # The authored card consumes the quote and period on the same snapshot.
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda ts, u, quotes=None: {
        "TSLA": {"value": 100., "bear": 65., "bull": 140., "as_of": "2026-09-30",
                 "price": 356.45, "price_source": "Schwab", "price_as_of": "2026-12-08T15:00Z",
                 "confidence": {"level": "low", "reasons": ["Wide scenario range"]},
                 "method_label": "Enterprise DCF", "class": "Overvalued", "decision_current": True}})
    fund = {"history": [{"period_end": "2025-12-31"}],
            "quarterly": {"net_income": [{"end": "2026-09-30", "val": 1.0}, {"end": "2026-06-30", "val": 1.0},
                                         {"end": "2025-12-31", "val": 1.0, "derived": True}]}}
    app = Flask(__name__)
    app.secret_key = "test-bt2"
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: (fund, None),
        price_lookup=lambda ts: {t: {"price": 368.12, "source": "last stored price", "live": False} for t in ts},
        live_lookup=lambda t: {"price": 356.45, "source": "Schwab"}))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    html = c.get("/api/wealth/buy-targets/TSLA").get_json()["html"]
    assert "$356.45" in html and "$368.12" not in html and "Schwab" in html
    assert "2026-09-30" in html
    assert "Base-case research estimate" in html
    assert "Base-case fair value" not in html
    assert "Premium to fair value" not in html
    assert "Maximum entry" not in html and 'class="bt-ladder' not in html


def test_low_confidence_intrinsic_hides_discount_based_safeguards():
    out = _build(50.0, intrinsic=True, settings=bt.DEFAULTS,
                 confidence={"level": "low", "reasons": ["Scenario spread is wide"]})
    assert out["research_only"] and out["entry_target"] is None and out["margin_of_safety"] is None
    assert all(c["ok"] is None for c in out["checks"] if c["key"] in ("bear", "independent"))
    assert all(s["move_fmt"] is None for s in out["scenarios"])


SIX = {"pricey": 1.1, "fair_low": .9, "accumulate_low": .8, "strong_low": .7, "significant": 1.3}


def _six(price, level="medium", **kw):
    import intrinsic_value as iv
    return _build(price, intrinsic=True, settings={**SIX, "zones6": iv.zones()},
                  confidence={"level": level, "reasons": ["Scenario spread is wide"]}, **kw)


def test_six_strategic_zones_with_dollar_ranges_margin_and_position():
    out = _six(76.0)
    rows = out["rows"]
    assert [r["label"] for r in rows] == ["Aggressive accumulation", "Strong buy", "Gradual accumulation",
                                          "Fair value", "Overvalued", "Significantly overvalued"]
    assert [r["range_fmt"] for r in rows] == ["Under $70.00", "$70.00 – $80.00", "$80.00 – $90.00",
                                              "$90.00 – $110.00", "$110.00 – $130.00", "Above $130.00"]
    assert rows[0]["pct_of_fair"] == "30%+ margin of safety" and rows[1]["pct_of_fair"] == "20%–30% margin of safety"
    assert rows[-1]["pct_of_fair"] == "30%+ premium" and all(r["text"] for r in rows)
    assert [r["current"] for r in rows] == [False, True, False, False, False, False]
    assert out["zone_label"] == "Strong buy" and "24% below the estimated value of $100.00" in out["position_text"]


def test_low_confidence_withholds_the_accumulation_zones_and_says_why():
    out = _six(60.0, level="low")
    assert out["zones_withheld"] and out["research_only"] and out["margin_of_safety"] is None
    assert "withheld" in out["text"] and "Scenario spread is wide" in out["text"]
    from flask import Flask, render_template
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    with app.test_request_context():
        html = render_template("_buy_targets.html", bt=dict(out, intrinsic=True), ticker="TEST")
    assert "Accumulation zones withheld" in html and 'class="bt-ladder' not in html and "is-pos" not in html


def test_a_qualified_business_without_mcff_still_sees_zones_but_no_entry():
    out = _six(76.0, mcff={"gates": {"moat": {"passed": None}}})
    assert not out["zones_withheld"] and out["research_only"] and out["entry_target"] is None
    assert any(r["current"] for r in out["rows"])


def test_zone_customization_saves_to_the_one_store_every_view_reads(db):
    from flask import Flask, session
    import intrinsic_research
    import wealth_routes
    app = Flask(__name__)
    app.secret_key = "test-z6"
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: ({}, None), price_lookup=lambda ts: {}))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    r = c.post("/api/wealth/buy-targets/settings", json={"aggressive": 35, "strong": 25, "gradual": 12,
                                                         "premium": 8, "significant": 40}).get_json()
    assert r["ok"] and intrinsic_research.zone_settings(1) == {"aggressive": .35, "strong": .25, "gradual": .12,
                                                                "premium": .08, "significant": .40}
    bad = c.post("/api/wealth/buy-targets/settings", json={"aggressive": 10, "strong": 25})
    assert bad.status_code == 400
    assert c.post("/api/wealth/buy-targets/settings", json={"reset": True}).get_json()["settings"]["aggressive"] == .30
