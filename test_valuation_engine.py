"""Valuation Intelligence Engine — models, zones, scenarios, change log, route."""
import os
import tempfile
from datetime import date

import pytest

import fair_price as fp
import valuation_engine as ve


def make_fair(price=600.0, quality=8, sector="Technology", industry="Semiconductor Equipment", ni=3.5e9, fcf=3.4e9):
    f = fp.build(price=price, shares=1.3e8, growth=0.12, net_income=ni, fcf=fcf, revenue=11e9, cash_ps=5,
                 own_history_price=520, sector=sector, industry=industry, quality=quality, trailing_pe=24)
    if f.get("available"):
        f["anchors"] = {"implied_growth": 0.15, "delivered_growth": 0.14,
                        "pe_hist": {"low": 14, "median": 19, "high": 28}}
    return f


FUND = {"valuation": {"pe": 24, "pfcf": 23}, "roic": 38.0, "capital": {"cash": 3e9, "debt": 6e9},
        "history": [{"revenue_num": 11e9, "operating_margin_num": 38.0}],
        "valuation_history": {"rows": [{"pe": 15, "pfcf": 16}, {"pe": 22, "pfcf": 20}, {"pe": 30, "pfcf": 28},
                                       {"is_today": True, "pe": 24}]}}


def test_default_dcf_reproduces_fair_price_and_base_matches():
    assert ve.dcf(10, 0.12, cash_ps=5) == pytest.approx(fp.dcf_value(10, 0.12, 5))
    f = make_fair()
    r = ve.analyze(f, FUND, 600, quality=8)
    assert r["available"] and r["fair"] == pytest.approx(f["fair"])
    assert r["edited"] == []


def test_reverse_dcf_solves_for_the_price():
    g = ve.reverse_dcf(300, 10, cash_ps=5)
    assert ve.dcf(10, g, cash_ps=5) == pytest.approx(300, rel=1e-6)
    assert ve.reverse_dcf(1e6, 10) == ve.LIMITS["growth"][1]       # capped, not invented
    assert ve.reverse_dcf(300, -1) is None


def test_editing_assumptions_reprices_and_is_clamped():
    f = make_fair()
    base = ve.analyze(f, FUND, 600, quality=8)
    harder = ve.analyze(f, FUND, 600, quality=8, assumptions={"discount": 0.12, "growth": 0.08})
    assert set(harder["edited"]) == {"discount", "growth"}
    prev = {"zone": "fair", "price": 500, "fair": 520, "date": "2026-10-01"}
    assert ve.analyze(f, FUND, 600, assumptions={"discount": 0.12}, previous=prev)["change"] is None
    assert ve.analyze(f, FUND, 600, previous=prev)["change"]["changed"] is True
    assert harder["fair"] < base["fair"]
    wild = ve.analyze(f, FUND, 600, assumptions={"discount": 0.5, "growth": 9, "terminal": 0.2, "years": 99})
    a = wild["assumptions"]
    assert a["discount"] == 0.16 and a["growth"] == 0.40 and a["years"] == 15 and a["terminal"] <= a["discount"] - 0.02


def test_five_zones_ordered_and_price_is_placed():
    f = make_fair()
    r = ve.analyze(f, FUND, 600, quality=8)
    assert [b["key"] for b in r["bands"]] == [k for k, _ in ve.ZONES]
    assert sum(b["current"] for b in r["bands"]) == 1
    fair, start, load = r["fair"], r["ladder"]["start"], r["ladder"]["load"]
    assert ve.zone_for(load * 0.99, fair, start, load) == "deep"
    assert ve.zone_for(start * 0.99, fair, start, load) == "attractive"
    assert ve.zone_for(fair * 1.05, fair, start, load) == "fair"
    assert ve.zone_for(fair * 1.3, fair, start, load) == "expensive"
    assert ve.zone_for(fair * 1.5, fair, start, load) == "extreme"


def test_quality_moves_margin_not_fair_value():
    f_hi, f_lo = make_fair(quality=9), make_fair(quality=4)
    hi = ve.analyze(f_hi, FUND, 600, quality=9)
    lo = ve.analyze(f_lo, FUND, 600, quality=4)
    # PEG target follows quality inside fair_price; the engine itself never adds quality to value.
    same = ve.analyze(f_hi, FUND, 600, quality=4)
    assert same["fair"] == pytest.approx(hi["fair"])
    assert same["margin_of_safety"] > hi["margin_of_safety"]
    assert lo["ladder"]["start"] < lo["fair"]


def test_scenarios_order_and_return_range():
    r = ve.analyze(make_fair(), FUND, 600, quality=8)
    v = {s["key"]: s for s in r["scenarios"]}
    assert v["bear"]["value"] < v["base"]["value"] < v["bull"]["value"]
    assert v["bear"]["annual_return"] < v["base"]["annual_return"] < v["bull"]["annual_return"]
    assert r["return_range"]["low"] == v["bear"]["annual_return"]
    # 5-yr return: value equal to price → you earn the required return
    assert ve.annualized(100, 100, 0.10) == pytest.approx(0.10)


def test_multiples_use_history_ranges_and_show_missing_as_dash():
    r = ve.analyze(make_fair(), FUND, 600)
    m = {x["key"]: x for x in r["multiples"]}
    assert m["pe"]["range"] == {"low": 14, "median": 19, "high": 28}
    assert m["pfcf"]["range"]["low"] == 16 and m["roic"]["fmt"] == "38.0%"
    assert m["ev_ebit"]["value"] == pytest.approx((600 * 1.3e8 + 6e9 - 3e9) / (11e9 * 0.38))
    bare = ve.analyze(make_fair(), {}, 600)
    mb = {x["key"]: x for x in bare["multiples"]}
    assert mb["ev_ebit"]["fmt"] == "—" and mb["roic"]["fmt"] == "—"


def test_industry_profiles():
    bank = ve.analyze(make_fair(sector="Financial Services", industry="Banks—Regional"), FUND, 600)
    assert bank["profile"]["kind"] == "financial" and bank["confidence"] == "low"
    assert all(m["key"] != "dcf" for m in bank["methods"]) and bank["reverse"]["implied"] is None
    reit = ve.analyze(make_fair(sector="Real Estate", industry="REIT—Industrial"), FUND, 600)
    assert reit["profile"]["kind"] == "reit" and reit["confidence"] == "low"


def test_cost_basis_is_never_an_input():
    import inspect
    src = inspect.getsource(ve)
    code = src.split('"""', 2)[2]                                 # skip the module docstring
    assert "cost_basis" not in code and "avg_price" not in code


def test_explain_change_separates_price_from_fair_value():
    prev = {"zone": "fair", "price": 500, "fair": 520, "date": "2026-10-01"}
    by_price = ve.explain_change(prev, {"zone": "expensive", "price": 640, "fair": 525, "date": "2026-11-30"})
    assert by_price["changed"] and by_price["driver"] == "price" and "the market" in by_price["line"]
    by_fair = ve.explain_change(prev, {"zone": "expensive", "price": 500, "fair": 420, "date": "2026-11-30"})
    assert by_fair["driver"] == "fair value" and "fell 19%" in by_fair["line"]
    cheaper = ve.explain_change(prev, {"zone": "attractive", "price": 400, "fair": 520, "date": "2026-11-30"})
    assert "(cheaper)" in cheaper["line"]
    assert ve.explain_change(None, {"zone": "fair"}) is None
    assert ve.explain_change(prev, {"zone": "fair", "price": 505, "fair": 520})["changed"] is False


def test_unavailable_inputs_never_raise():
    assert ve.analyze(None, None, None)["available"] is False
    assert ve.analyze({"available": False, "note": "x"}, {}, 1)["note"] == "x"
    r = ve.analyze(make_fair(), FUND, None)
    assert r["available"] and r["zone"] is None and r["headline"] is None


# ── route ──────────────────────────────────────────────────────────────────
@pytest.fixture
def app(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    import database
    monkeypatch.setattr(database, "DB_PATH", path, raising=False)
    if hasattr(database, "_DB_PATH"):
        monkeypatch.setattr(database, "_DB_PATH", path)
    database.init_db()
    import wealth_routes
    from flask import Flask, session
    prices = {"v": 600.0}
    monkeypatch.setattr(fp, "from_fundamentals", lambda fund, t, price, **k: make_fair(price=price))
    a = Flask(__name__, template_folder="templates", static_folder="static")
    a.secret_key = "x" * 32
    bp = wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session.get("user_id")} if session.get("user_id") else None,
        price_lookup=lambda ts: {t: {"price": prices["v"], "source": "sample", "as_of": "2026-11-30"} for t in ts},
        bars_lookup=lambda t: None, fundamentals_lookup=lambda t: (dict(FUND, company_name="Sample Co"), "2026-11-30"))
    a.register_blueprint(bp)
    a.prices = prices
    yield a
    os.unlink(path)


def test_valuation_api_records_zone_changes_only_on_defaults(app):
    assert app.test_client().get("/api/wealth/valuation/KLAC").status_code == 401
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 11
    d = c.get("/api/wealth/valuation/KLAC").get_json()
    assert d["ok"] and d["available"] and d["ticker"] == "KLAC" and d["company"] == "Sample Co"
    first = d["zone"]
    # Experimenting with the lab does not touch the record.
    e = c.get("/api/wealth/valuation/KLAC?discount=15&growth=2").get_json()
    assert e["edited"] and e["zone"] == "extreme"
    import wealth_store
    assert wealth_store.valuation_zone(11, "KLAC")["current"]["zone"] == first
    # A real price move does, with the reason.
    app.prices["v"] = 380.0
    d2 = c.get("/api/wealth/valuation/KLAC").get_json()
    assert d2["zone"] != first and d2["change"]["changed"] and d2["change"]["driver"] == "price"
    rec = wealth_store.valuation_zone(11, "KLAC")
    assert rec["current"]["zone"] == d2["zone"] and rec["change"]["to"] == d2["zone"]
    # Next visit in the same zone still explains the last move.
    assert c.get("/api/wealth/valuation/KLAC").get_json()["change"]["recorded"] is True
    # Other users have their own record.
    assert wealth_store.valuation_zone(12, "KLAC") == {}
    assert c.get("/api/wealth/valuation/bad$$").status_code == 404


def test_page_renders_in_the_app_and_is_in_the_research_menu():
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    html = c.get("/wealth/valuation").get_data(as_text=True)
    assert 'id="valuation"' in html and "Pick a company" in html
    assert 'href="/wealth/valuation"' in html                  # Research → My Research menu
    html = c.get("/wealth/valuation?ticker=KLAC").get_data(as_text=True)
    assert 'data-ticker="KLAC"' in html and "Primary valuation" in html and "Relative valuation and model cross-checks" in html
    bad = c.get("/wealth/valuation?ticker=%3Cscript%3E").get_data(as_text=True)
    assert "<script>" not in bad.split('id="valuation"')[1][:400]
