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
    assert [bt.zone_for(p, 100, s) for p in (111, 110, 90, 89.99, 75, 74.99, 60, 59.99)] == \
        ["pricey", "fair", "fair", "accumulate", "accumulate", "strong", "strong", "load"]
    rows = {r["key"]: r for r in bt.bands(100.0, s)}
    assert rows["fair"]["range_fmt"] == "$90.00 – $110.00" and rows["load"]["range_fmt"] == "Under $60.00"
    assert rows["pricey"]["pct_of_fair"] == "above 110% of fair value"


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
    assert out["zone"] == "accumulate" and out["status"] == "Accumulate — research the business first"


def test_settings_are_customizable_and_validated():
    s, notes = bt.clean_settings({"pricey": 115, "fair_low": 92, "accumulate_low": 0.8, "strong_low": 65})
    assert s == {"pricey": 1.15, "fair_low": 0.92, "accumulate_low": 0.8, "strong_low": 0.65} and not notes
    bad, notes = bt.clean_settings({"fair_low": 0.5, "accumulate_low": 0.7})
    assert bad == bt.DEFAULTS and notes
    out = _build(88.0, settings={"fair_low": 0.85})
    assert out["zone"] == "fair"


def test_pricey_says_where_research_entry_starts():
    out = _build(150.0)
    assert out["zone"] == "pricey" and "First research entry under $90.00" in out["text"]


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
    assert d["ok"] and "Buy targets · fundamental" in d["html"] and "Strong buy zone" in d["html"]
    assert "$75.00 – $90.00" in d["html"] and "Load the boat · " in d["html"]
    r = c.post("/api/wealth/buy-targets/settings", json={"fair_low": 0.85, "accumulate_low": 0.70}).get_json()
    assert r["ok"] and r["settings"]["fair_low"] == 0.85
    assert "$70.00 – $85.00" in c.get("/api/wealth/buy-targets/ABCD").get_json()["html"]
    bad = c.post("/api/wealth/buy-targets/settings", json={"fair_low": 0.5}).get_json()
    assert not bad["ok"] and bad["notes"]
    c.post("/api/wealth/buy-targets/settings", json={"reset": True})
    assert "$75.00 – $90.00" in c.get("/api/wealth/buy-targets/ABCD").get_json()["html"]
