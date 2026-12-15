"""Sum of the parts (sotp.py): reported segments from the filing plus the
user's probability-weighted options; nothing pre-filled with a number."""
import pytest

import sotp

SEG = {"available": True, "form": "10-K", "filed": "2026-01-29", "source": "https://www.sec.gov/x",
       "note": "From the 10-K filed 2026-01-29; each breakdown adds up to reported revenue.",
       "axes": [{"axis": "Segments", "years": [{"period_end": "2025-12-31", "total": 100e9, "members": [
           {"name": "Automotive", "value": 75e9, "share": .75, "yoy": -.05},
           {"name": "Energy generation and storage", "value": 15e9, "share": .15, "yoy": .4},
           {"name": "Services and other", "value": 10e9, "share": .10, "yoy": .1}]}]}]}
ARGS = dict(ticker="TSLA", segments=SEG, price=400.0, shares=3.5e9, cash=40e9, debt=10e9)


def test_unedited_parts_equal_the_market_value():
    r = sotp.build(**ARGS)
    ev = 400 * 3.5e9 + 10e9 - 40e9          # 1.37T
    assert r["ev"] == pytest.approx(ev) and r["reported"] == pytest.approx(ev)
    assert r["per_share"] == pytest.approx(400.0) and r["implied_options"] == pytest.approx(0, abs=1)
    assert [o for o in r["options"]] == [] and r["suggested"] == ["Full Self-Driving (FSD)", "Robotaxi", "Optimus"]


def test_user_multiples_reveal_the_premium_for_options():
    r = sotp.build(**ARGS, settings={"multiples": {"Automotive": 2, "Energy generation and storage": 4,
                                                   "Services and other": 1}})
    reported = 75e9 * 2 + 15e9 * 4 + 10e9 * 1      # 220B
    assert r["reported"] == pytest.approx(reported)
    assert r["implied_options"] == pytest.approx(1.37e12 - reported)
    assert r["per_share"] == pytest.approx((reported - 10e9 + 40e9) / 3.5e9)


def test_probability_weighted_option_by_hand():
    s = {"options": [{"name": "Robotaxi", "value_b": 1000, "probability": 25, "years": 5}], "discount": 10}
    r = sotp.build(**ARGS, settings=s)
    pv = 1000e9 * 0.25 / 1.1 ** 5
    assert r["options"][0]["pv"] == pytest.approx(pv)
    assert r["per_share"] == pytest.approx(sotp.build(**ARGS)["per_share"])


def test_incomplete_option_is_not_counted():
    r = sotp.build(**ARGS, settings={"options": [{"name": "Optimus", "value_b": None, "probability": None}]})
    assert r["options"][0]["pv"] is None and r["spec"] == 0


def test_settings_are_validated():
    s, notes = sotp.clean_settings({"multiples": {"A": 500}, "discount": 90,
                                    "options": [{"name": "X", "value_b": -5, "probability": 150, "years": 99}]})
    assert "A" not in s["multiples"] and s["discount"] == 0.10 and len(notes) == 5
    assert s["options"][0]["value_b"] is None and s["options"][0]["probability"] is None


def test_no_segments_means_no_sotp():
    r = sotp.build(**{**ARGS, "segments": {"available": False, "note": "No breakdown."}})
    assert not r["available"] and any("segment breakdown" in m for m in r["missing"])


def test_endpoint_renders_and_saves(monkeypatch, tmp_path):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "s.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    from flask import Flask, render_template
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    r = sotp.build(**ARGS, settings={"options": [{"name": "Robotaxi", "value_b": 500, "probability": 20, "years": 4}]})
    with app.test_request_context():
        html = render_template("_sotp.html", s=r, ticker="TSLA")
    assert "Automotive" in html and "Robotaxi" in html and "Optimus" in html and html.count("data-inspect=") >= 6
    database.set_user_setting(1, "sotp:TSLA", sotp.dumps(r["settings"]))
    assert "Robotaxi" in database.get_user_setting(1, "sotp:TSLA")


def test_api_round_trip(monkeypatch, tmp_path):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "s2.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    from flask import Flask, session
    import intel_hub
    import wealth_routes
    monkeypatch.setattr(intel_hub, "segments", lambda t, **kw: SEG)
    fund = {"shares_outstanding": {"value": 3.5e9}, "capital": {"cash": 40e9, "debt": 10e9}}
    app = Flask(__name__)
    app.secret_key = "test-sotp"
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: (fund, None), price_lookup=lambda ts: {t: {"price": 400.0} for t in ts}))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/wealth/sotp/tsla").get_json()
    assert d["ok"] and "Automotive" in d["html"] and "$400.00" in d["html"]
    r = c.post("/api/wealth/sotp/TSLA", json={"multiples": {"Automotive": 2}, "discount": 10,
                                               "options": [{"name": "Robotaxi", "value_b": 1000, "probability": 25, "years": 5}]}).get_json()
    assert r["ok"] and "$155.2B" in r["html"]           # 1000B × 25% ÷ 1.1^5
    bad = c.post("/api/wealth/sotp/TSLA", json={"multiples": {"Automotive": 500}})
    assert bad.status_code == 400
    assert c.post("/api/wealth/sotp/TSLA", json={"reset": True}).get_json()["ok"]
    assert not database.get_user_setting(1, "sotp:TSLA")


def test_tesla_cannot_be_credited_with_other_companies_or_unconfirmed_businesses():
    raw = {"options": [{"name": "SpaceX stake", "value_b": 500, "probability": 90, "years": 3},
                       {"name": "xAI", "value_b": 200, "probability": 50, "years": 3},
                       {"name": "TERAFAB chip fab", "value_b": 100, "probability": 50, "years": 5},
                       {"name": "Optimus", "value_b": 100, "probability": 20, "years": 8}]}
    s, notes = sotp.clean_settings(raw, "TSLA")
    assert [o["name"] for o in s["options"]] == ["Optimus"]
    assert len(notes) == 3 and any("separate company" in n for n in notes) and any("no confirmed economics" in n for n in notes)
    # The same words are not blocked for a company they do not apply to.
    other, _ = sotp.clean_settings({"options": [{"name": "xAI partnership", "value_b": 5, "probability": 10, "years": 2}]}, "MSFT")
    assert len(other["options"]) == 1
