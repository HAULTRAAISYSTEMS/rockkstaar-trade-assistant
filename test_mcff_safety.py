"""Safety regressions at the decision boundary, HTTP API and saved-quality reader."""
from datetime import date, timedelta

import pytest

import database
import intel_hub
import intrinsic_research as ir
import valuation_view
import wealth_mcff as mc
import wealth_store
from test_wealth_mcff import FUND
from test_wealth_routes import client, env  # noqa: F401

URL = "/api/wealth/mcff/KLAC"
TODAY = date.today().isoformat()


def point(price=250, top=270):
    from test_valuation_policy import certify
    return certify({"price": price, "price_as_of": TODAY, "as_of": TODAY, "class": "Undervalued",
            "value": 300, "ranges": [{"label": "Accumulation zone", "to": top}],
            "confidence": {"level": "medium"}, "decision_current": True}, top)


def decision(p, low=200, high=220):
    evaluation = {"status": "HOLD", "valuation": {"buy_low": low, "buy_high": high, "price": p["price"]},
                  "gates": {g: {"passed": True} for g in mc.GATES}}
    return valuation_view.decision_zone(p, evaluation)


def test_model_cannot_raise_personal_ceiling():
    result = decision(point())
    assert result["status"] == "HOLD"
    v = result["valuation"]
    assert v["in_zone"] is False and v["buy_high"] == v["investor_high"] == 220
    assert v["model_high"] == 270
    assert decision(point(215, 210))["status"] == "HOLD"
    for price in (200, 210, 220):
        assert decision(point(price))["status"] == "BUY ZONE"


@pytest.mark.parametrize("price", [199, None, 0, -1, float("inf"), float("nan")])
def test_floor_or_invalid_price_requires_review(price):
    assert decision(point(price))["status"] == "HOLD"


def test_require_current_quote_model_and_both_ceilings():
    assert decision(point(210), high=None, low=None)["status"] == "HOLD"
    assert decision(point(210, None))["status"] == "HOLD"
    for bad in ({"price_as_of": "2000-01-01"}, {"as_of": "2000-01-01"}, {"decision_current": False},
                {"price_as_of": None}, {"value": None}, {"value": "inf"}, {"decision_current": "no"},
                {"price_as_of": TODAY + "junk"}, {"confidence": {"level": "low"}}, {"class": "Fair value"}):
        assert decision({**point(210), **bad})["status"] == "HOLD"


def test_known_blocker_survives_missing_or_partial_metrics():
    for patch in ({"scored_metrics": 2}, {"score_percent": None}, {"sections": []}):
        gate = mc.financials_gate(dict(FUND, red_flags=[{"key": "restated_financials",
                                                         "label": "Restated"}], **patch))
        assert gate["passed"] is False and gate["blocking_flags"] == ["Restated"]
        assert mc.evaluate({}, gate, price=1, value_zone=None)["status"] == "DO NOT BUY"


def test_no_implicit_approval_or_verification_date():
    for origin in (None, "other", "investor", "ai_draft"):
        e = mc.clean_research({"moat": {"score": 9, "origin": origin}})["moat"]
        assert e["origin"] != "investor" and not e["verified_on"]


def test_stale_placeholder_evidence_cannot_authorize_a_purchase():
    r = {g: {"origin": "investor", "score": 9, "verified_on": "2000-01-01",
             "sources": [{"label": "placeholder"}]} for g in ("moat", "ceo", "future")}
    ev = mc.evaluate(dict(r, buy_high=220), mc.financials_gate(FUND, fetched_at=TODAY),
                     price=210, value_zone=None)
    assert ev["status"] == mc.INSUFFICIENT
    assert not ev["gates"]["moat"]["counted"]


def draft(**kw):
    return {"score": 8, "evidence": "Customers face significant switching costs.",
            "sources": [{"label": "Annual filing", "url": "https://www.sec.gov/Archives/edgar/data/319201/filing.htm"}],
            "verified_on": TODAY, "drafted_by_ai": True, "origin": "investor", **kw}


def confirm(a, data, gate):
    return a.post(URL + "/confirm", json={"gate": gate, "draft_id": data["draft_ids"][gate]})


def test_only_requested_saved_gate_is_confirmed_and_edits_revoke_it(env):
    a = client(env[0], 1)
    d = a.post(URL, json={g: draft() for g in ("moat", "ceo", "future")}).get_json()
    assert not any(d["evaluation"]["gates"][g]["counted"] for g in ("moat", "ceo", "future"))
    assert confirm(a, d, "moat").get_json()["ok"]
    saved = a.post(URL, json={"buy_high": 210}).get_json()
    assert saved["evaluation"]["gates"]["moat"]["counted"]
    for g in ("ceo", "future"):
        assert not saved["evaluation"]["gates"][g]["counted"]
        assert saved["research"][g]["drafted_by_ai"]
    assert a.post(URL + "/confirm", json={"gate": "ceo", "draft_id": d["draft_ids"]["moat"]}).status_code == 409
    change = a.post(URL, json={"moat": dict(saved["research"]["moat"], score=6)}).get_json()
    assert not change["evaluation"]["gates"]["moat"]["counted"]
    assert confirm(a, d, "moat").status_code == 409
    assert client(env[0], 2).get(URL).get_json()["research"] == {}


@pytest.mark.parametrize("patch", [{"verified_on": None}, {"verified_on": "2000-01-01"},
                                    {"verified_on": (date.today() + timedelta(days=1)).isoformat()},
                                    {"sources": [{"label": "SEC"}]}, {"sources": ["javascript:void(0)"]},
                                    {"evidence": " "}, {"evidence": "placeholder"}])
def test_support_required_for_explicit_confirmation(env, patch):
    a = client(env[0], 1)
    d = a.post(URL, json={"ceo": draft(**patch)})
    if d.status_code == 200:
        assert confirm(a, d.get_json(), "ceo").status_code == 400
    else:
        assert d.status_code == 400
    assert not a.get(URL).get_json()["evaluation"]["gates"]["ceo"]["counted"]


def test_invalid_values_do_not_erase_an_existing_limit(env):
    a = client(env[0], 1)
    a.post(URL, json={"buy_high": 220})
    for body in ({"buy_high": "NaN"}, {"buy_low": 221}, {"buy_high": -1}, {"buy_high": "inf"},
                 {"ceo": draft(score=True)}, {"moat": draft(score=11)}, {"future": draft(score="NaN")}):
        assert a.post(URL, json=body).status_code == 400
    assert a.get(URL).get_json()["research"]["buy_high"] == 220


def test_undated_legacy_history_is_never_current(env):
    c = database.get_db()
    try:
        wealth_store.save_mcff_history(1, "KLAC", [{"passed": dict.fromkeys(mc.GATES, True), "status": "BUY ZONE"}])
        assert ir.saved_quality(c, 1, ["KLAC"]).get("KLAC") != "Qualifies"
    finally:
        c.close()


def test_confirmed_quality_expires_after_revision_event_or_delete(env):
    from test_wealth_routes import confirmed_research
    a = client(env[0], 1)
    d = confirmed_research(a, buy_high=220)
    # Seed the cache with the same scorecard as the injected route fixture.
    fund = dict(ticker="KLAC", score_percent=80, scored_metrics=10, total_metrics=10,
                sections=[{"name": "Profitability", "rows": [
                    {"label": "Operating margin", "value": "25%", "passed": True}]}])
    database.save_fundamentals_cache("KLAC", fund)
    c = database.get_db()
    try:
        def quality():
            return ir.saved_quality(c, 1, ["KLAC"], include_scores=True).get("KLAC")

        assert quality() == ("Qualifies", 32)
        assert ir.saved_quality(c, 2, ["KLAC"]) == {}
        history = wealth_store.mcff_history(1, "KLAC")
        wealth_store.save_mcff_history(1, "KLAC", [{**history[-1], "date": "2000-01-01"}])
        assert quality() == ("Insufficient evidence", None)
        wealth_store.save_mcff_history(1, "KLAC", history)
        database.save_fundamentals_cache("KLAC", dict(fund, fiscal_period_ends=[TODAY]))
        assert quality() == ("Insufficient evidence", None)
        database.save_fundamentals_cache("KLAC", fund)
        assert quality() == ("Qualifies", 32)
        intel_hub.publish(c, "earnings.verified", "KLAC", "KLAC|new", {"source": "8-K"})
        assert quality() == ("Insufficient evidence", None)
        assert confirm(a, d, "moat").status_code == 409
        updated = a.get(URL).get_json()
        assert updated["evaluation"]["status"] == mc.INSUFFICIENT
        assert updated["v2"]["review"]["due"] == 3
        assert updated["research"]["moat"]["score"] == 8
        assert a.delete(URL).status_code == 200 and quality() is None
    finally:
        c.close()


def test_ordinary_save_preserves_legacy_record_but_requires_review(env):
    a = client(env[0], 1)
    legacy = draft()
    wealth_store.save_research(1, "KLAC", {"moat": legacy, "buy_high": 210}, previous={})
    old = wealth_store.get_research(1, "KLAC")
    response = a.post(URL, json={"thesis": "edited"}).get_json()
    assert response["research"]["moat"] == legacy
    assert not response["evaluation"]["gates"]["moat"]["counted"]
    assert not wealth_store.save_research(1, "KLAC", {"buy_high": 100}, previous=old)
    assert a.get(URL).get_json()["research"]["buy_high"] == 210


def test_confirmed_gate_expires_without_modifying_historical_grade():
    import mcff_policy as policy
    basis = "original filing"
    entry = policy.confirm("moat", draft(), basis)
    assert policy.review_issue("moat", entry, basis, today=date.today() + timedelta(days=92)) is None
    assert policy.review_issue("moat", entry, basis, today=date.today() + timedelta(days=93))
    assert policy.review_issue("moat", entry, "new filing")
    assert policy.review_issue("moat", dict(entry, score=10), basis)
    assert entry["score"] == 8
