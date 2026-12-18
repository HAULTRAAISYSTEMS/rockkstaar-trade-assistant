"""Shared valuation eligibility and return-contract regressions (no network)."""
from datetime import date, timedelta
import pytest
import buy_decision as bd
import intrinsic_value as iv
import intrinsic_research as ir
import valuation_policy as vp
import valuation_view as vv
import valuation_alerts as va
import wealth_capital as wc
import wealth_nextdollar as nd
from test_future_projection import GROW, S_GROW

TODAY = date.today().isoformat()
FOUR = {k: {"passed": True, "score": 8} for k in ("moat", "ceo", "financials", "future")}


def certify(point, ceiling, *, expected=.25, hurdle=.10):
    """Fixture for downstream boundaries; actual model integration is below."""
    p = {"model_id": 777, "model_version": iv.VERSION, "financial_current": True,
         "method": "fcff", "as_of": TODAY, "price_as_of": TODAY,
         "decision_current": True, "confidence": {"level": "medium"}, **point}
    f = {"id":777, "inputs":{"filed_basis":True,"share_basis_verified":True,"currency":"USD","method":"fcff","missing":[]}}
    d = {"fair_value":p.get("value"),"discounted_buy":ceiling,"buy_below":ceiling,
         "entry_20":ceiling * .8 if ceiling else None,"expected":expected,"hurdle":hurdle,
         "projection":{"available":True},"return_basis":"projection","confidence":p["confidence"],
         "methods":[{"key":"dcf"},{"key":"owner"}],"spread":.1,
         "scenario_returns":{"base":expected,"bear":.08,"bull":.32}}
    p["entry_policy"] = vp.model_contract(p, f, d)
    return p


def real_model(**overrides):
    inp = dict(GROW, filed_basis=True, share_basis_verified=True, currency="USD",
               fcf=200., sbc=0., after_tax_interest=0., short_term_investments=0.,
               operating_income=200., tax_rate=.2, historical=[])
    assumptions = {"base":S_GROW, "bear":dict(S_GROW,growth=.04), "bull":dict(S_GROW,growth=.15)}
    values = {k:iv.project(inp,s)["value"] for k,s in assumptions.items()}
    p = dict(model_id=99, model_version=iv.VERSION, value=values["base"], price=values["base"]*.35,
             method="fcff", assumptions=assumptions, confidence={"level":"medium","reasons":[]},
             quality="Qualifies", decision_current=True, financial_current=True, current=True,
             quote_current=True,price_as_of=TODAY,as_of=TODAY,bear=values["bear"],bull=values["bull"],
             investor_zone={"high":100,"low":1},class_="Gradual accumulation")
    p["class"] = "Gradual accumulation"
    p.update(overrides)
    full = dict(id=99, inputs=inp, assumptions=assumptions, terminal_share=.5)
    return p, full


def test_filed_model_entry_prices_share_one_calculation():
    p, full = real_model()
    d = bd.decide(point=p, full=full)
    c = d["entry_policy"]
    assert c["model_ready"] and c["buy_allowed"] and d["buy_allowed"]
    assert d["fair_value"] * .8 == pytest.approx(d["discounted_buy"])
    assert c["entry_ceiling"] == min(d["discounted_buy"], c["hurdle_price"], 100)
    math = d["target_math"]
    assert math["entry"] == pytest.approx(math["pv_exit"] + math["pv_div"])
    assert math["pv_exit"] == pytest.approx(math["exit"] / 1.2**5)
    assert c["expected_return"] == d["expected"]
    assert set(c["scenario_returns"]) == {"base","bear","bull"}
    assert d["buy_below"] == vp.alert_target(c)


@pytest.mark.parametrize("changes,reason", [
    ({"model_version":0},"MODEL_REVISION_UNVERIFIED"),
    ({"financial_current":False},"FILING_OR_SHARE_BASIS_UNVERIFIED"),
    ({"price_as_of":"2000-01-01"},"QUOTE_NOT_CURRENT"),
    ({"hypothetical":True},"EDITED_SCENARIO_RESEARCH_ONLY"),
    ({"investor_zone":{}},"PERSONAL_ZONE_MISSING_OR_INVALID"),
    ({"investor_zone":{"low":1,"high":5}},"ABOVE_PERSONAL_OR_MODEL_CEILING"),
    ({"investor_zone":{"low":25,"high":100}},"BELOW_PERSONAL_FLOOR"),
    ({"quality":"Insufficient evidence"},"MCFF_NOT_QUALIFIED"),
])
def test_each_safety_constraint_withholds_buy(changes, reason):
    p, full = real_model(**changes)
    d = bd.decide(point=p, full=full)
    assert not d["buy_allowed"] and reason in d["entry_policy"]["reason_codes"]


def test_legacy_confident_price_and_owner_proxy_stays_research_only():
    p, full = real_model()
    del p["model_id"]
    d = bd.decide(point=p, full=full)
    assert d["fair_value"] > 0
    assert not d["live"] and not d["entry_policy"]["buy_allowed"]
    assert vp.alert_target(d["entry_policy"]) is None


def test_personal_zone_revision_is_immediate_and_cannot_reuse_stale_approval():
    p, full = real_model(investor_zone={"low":25,"high":100})
    d = bd.decide(point=p, full=full)
    p["entry_policy"] = d["entry_policy"]
    assert not d["buy_allowed"]
    ev = {"status":"HOLD","gates":FOUR,"valuation":{"buy_high":100,"buy_low":1}}
    current = vv.decision_zone(p,ev)
    assert current["status"] == "BUY ZONE"
    assert current["valuation"]["buy_high"] == d["entry_policy"]["model_ceiling"]
    assert vv.decision_zone(p,{**ev,"valuation":{"buy_high":5}})["status"] == "HOLD"
    assert vv.decision_zone(dict(p,price=p["price"]*.99),ev)["status"] == "HOLD"


def test_capital_next_dollar_and_alerts_use_the_same_actual_modeled_return():
    p,full=real_model()
    d=bd.decide(point=p,full=full)
    p["entry_policy"]=d["entry_policy"]
    p["margin_of_safety"]=d["mos"]
    ev=vv.decision_zone(p,{"status":"HOLD","gates":FOUR,"valuation":{"buy_high":100}})
    c={"ticker":"SYNTH","price":p["price"],"sector":"Technology","sector_verified":True,
       "valuation_verified":True,"evaluation":ev,"intrinsic":p,
       "scenarios":[{"case":"base","annual_return_pct":999}]}  # user-authored EPS scenario is not authority
    state={"holdings":{},"cash":10000,"total_value":10000,"sectors":{"Technology":0}}
    cap=wc.balanced_rank(100,[c],state,cash_is_existing=True,return_objective=.10)["rows"][0]
    nxt=nd.rank(100,[c],total_value=10000,holdings={},sectors=state["sectors"],hurdle_pct=10,cash_available=10000)["rows"][0]
    assert cap["eligible"] and nxt["eligible"]
    assert cap["expected_return"] == pytest.approx(nxt["base_pct"]/100) == pytest.approx(d["expected"])
    assert not wc.balanced_rank(100,[c],state,cash_is_existing=True,return_objective=.99)["rows"][0]["eligible"]
    assert nd.rank(100,[c],total_value=10000,holdings={},sectors={},cash_available=50)["rows"][0]["ticker"] == "CASH"
    assert not va.state({"verdict":"load","entry_20":99,"price":20})["entry_hit"]


def test_method_disagreement_is_not_remedied_by_a_cheap_quote():
    p,full=real_model()
    full["inputs"]["fcf"]=400.
    d=bd.decide(point=p,full=full)
    assert d["spread"] > .35 and not d["buy_allowed"]
    assert "VALUATION_CROSSCHECK_INSUFFICIENT" in d["entry_policy"]["reason_codes"]


def test_wide_scenario_warning_survives_agreement_and_blocks_old_permissions():
    p, full = real_model()
    original = bd.decide(point=p, full=full)
    assert original["buy_allowed"]
    previous = dict(original["entry_policy"], version="4.1.0")
    assert not vp.verified_entry(previous, p["price"])
    assert vp.alert_target(previous) is None
    p.update(bear=p["value"] * .25, bull=p["value"] * 2,
             confidence={"level": "low", "reasons": ["Scenario spread is wide or scenario order needs review"]})
    reviewed = bd.decide(point=p, full=full)
    assert reviewed["fair_value"] == original["fair_value"]
    assert reviewed["confidence"]["level"] == "low"
    assert not reviewed["buy_allowed"] and not reviewed["live"]
    assert vp.alert_target(reviewed["entry_policy"]) is None


@pytest.mark.parametrize("stale", [False, True])
def test_unified_dollar_comparison_uses_the_same_verified_snapshot(stale):
    import dollar_value as dv
    p, full = real_model(quality="Insufficient evidence")
    if stale:
        p["price_as_of"] = "2000-01-01"
    ir.unify(None, None, "SYNTH", p, full=full)
    view = dv.describe(p)
    assert view["value"] == p["decision"]["fair_value"]
    assert not view["can_alert"] and not view["buy_allowed"]
    if stale:
        assert p["decision"]["cents_fair"] is None and not view["measures"]
        assert p["margin_of_safety"] is None and p["class"] is None
        assert vv.from_intrinsic("SYNTH", p)["badge"] == "research"
    else:
        assert view["measures"]["cents_paid"] == pytest.approx(p["decision"]["cents_fair"])
        assert view["measures"]["value_received"] == pytest.approx(p["value"] / p["price"])
        assert view["measures"]["margin_of_safety"] == pytest.approx(p["margin_of_safety"])
