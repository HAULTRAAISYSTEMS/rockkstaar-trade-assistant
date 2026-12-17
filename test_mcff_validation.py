"""Release validation: synthetic fixtures only, no live prices or paid research."""
from copy import deepcopy
from datetime import date, timedelta
import pytest
import financial_evidence as evidence
import industry_rubric as rubric
import intrinsic_value as iv
import mcff_policy as policy
import mcff_validation as validation
import valuation_policy as vp
import valuation_view as vv
import wealth_mcff as mc
import wealth_nextdollar as nd
import wealth_capital as wc
from test_wealth_routes import env, client
from test_valuation_policy import certify

AS_OF = date(2024, 10, 15)
AS = AS_OF.isoformat()
PERIOD = "2024-06-30"
FILED = "2024-08-10"
DATES = [AS, "2025-01-15", "2025-10-15"]


def observation(ticker="SYNTH", **kw):
    return evidence.fact({"ticker": ticker, "cik":"42", "retrieved_at":AS},
                         "revenue", {"value":100,"unit":"USD","period_end":PERIOD,
                         "start":"2023-07-01","filed":FILED,"form":"10-K",
                         "accession":"0000000042-24-000001","tag":"Revenues",
                         "accounting_basis":"US-GAAP",**kw}, "SEC")


def snapshot(ticker="SYNTH"):
    o = observation(ticker)
    check = evidence.reconcile([o], today=AS_OF)
    fund = {"ticker":ticker,"score_percent":80,"scored_metrics":1,"total_metrics":1,
            "fiscal_period_ends":[PERIOD], "sections":[{"name":"Synthetic fixture",
             "rows":[{"key":"operating_margin","label":"Operating margin","value":"25%",
             "passed":True,"metadata":{"evidence_status":"DERIVED","period_end":PERIOD}}]}],
            "reconciliation":{"version":2,"security":ticker,"latest_filed_at":FILED,
                              "metrics":{"revenue@"+PERIOD:check}}}
    fin = mc.financials_gate(fund, fetched_at=AS, evidence_mode="strict", today=AS_OF)
    r = {"buy_high":110}
    for gate in policy.JUDGED:
        entry = {"score":8,"evidence":"Synthetic archived review evidence.",
                 "sources":[{"url":"https://www.sec.gov/Archives/edgar/data/42/000000004224000001/"}],
                 "origin":"investor","verified_on":AS}
        r[gate] = {**entry,"approval":policy.revision(gate,entry,fin["basis"])}
    # Build the historical contract using the historical clock.
    p = {"ticker":ticker,"model_id":777,"model_version":iv.VERSION,"financial_current":True,
         "method":"fcff","as_of":FILED,"price_as_of":AS,"price":90,
         "decision_current":True,"confidence":{"level":"medium"},"class":"Undervalued","value":150}
    full = {"id":777,"inputs":{"filed_basis":True,"share_basis_verified":True,"currency":"USD","method":"fcff","missing":[]}}
    d = {"fair_value":150,"discounted_buy":120,"buy_below":115,"entry_20":100,
         "expected":.25,"hurdle":.20,"projection":{"available":True},"return_basis":"projection",
         "confidence":p["confidence"],"methods":[{"key":"dcf"},{"key":"owner"}],"spread":.1}
    p["entry_policy"] = vp.model_contract(p,full,d,today=AS_OF)
    return {"fund":fund,"point":p,"research":r,"fetched_at":AS,"captured_at":AS}


def path(*values):
    return [{"date":d,"total_return_index":v} for d,v in zip(DATES,values)]


def test_no_look_ahead_and_future_amendment_not_a_conflict():
    old = observation()
    later = observation(value=200, filed="2024-10-16", retrieved_at="2024-10-17")
    result = validation.reconcile_as_of([later,old], AS_OF)
    assert result["status"] == "VERIFIED" and result["selected"]["value"] == 100
    assert result["comparisons"] == []
    assert validation.reconcile_as_of([later], AS_OF)["status"] == "MISSING"


def test_replay_retains_delisted_member_and_reports_unknown_outcome():
    cohort = {"as_of":AS,"universe":["GROW","DELIST","MISSING"],"outcome_dates":DATES,
              "benchmark":path(100,90,110),"cases":{
                "GROW":{"snapshot":snapshot("GROW"),"review_eligible":True,"outcome":path(100,80,150)},
                "DELIST":{"snapshot":snapshot("DELIST"),"review_eligible":False,"outcome":path(100,50,0)}}}
    report = validation.replay(cohort)
    assert report["universe_count"] == 3 and report["evaluated_count"] == 2
    assert report["buy_count"] == 2 and report["known_outcomes"] == 2
    assert report["false_favorable_rate"] == .5
    assert report["performance"]["total_return"] == pytest.approx(-.25)
    assert report["performance"]["max_drawdown"] == pytest.approx(-.35)
    assert report["performance"]["benchmark_total_return"] == pytest.approx(.10)
    del cohort["cases"]["DELIST"]["outcome"]
    assert validation.replay(cohort)["performance"] is None


@pytest.mark.parametrize("patch", ["snapshot","retrieval","filing","quote","review","issuer","event"])
def test_future_or_wrong_issuer_snapshot_not_evaluated(patch):
    s = snapshot()
    if patch == "snapshot": s["captured_at"] = "2025-01-01"
    if patch == "retrieval": s["fetched_at"] = "2025-01-01"
    if patch == "filing": s["fund"]["reconciliation"]["metrics"]["revenue@"+PERIOD]["selected"]["filed_at"] = "2025-01-01"
    if patch == "quote": s["point"]["price_as_of"] = "2025-01-01"
    if patch == "review": s["research"]["moat"]["verified_on"] = "2025-01-01"
    if patch == "issuer": s["fund"]["ticker"] = "OTHER"
    if patch == "event": s["event"] = {"date":"2025-01-01","revision":"x"}
    r = validation.replay({"as_of":AS,"universe":["SYNTH"],"outcome_dates":DATES,"cases":{"SYNTH":{"snapshot":s}}})
    assert r["rows"][0]["status"] == "NOT EVALUATED" and r["buy_count"] == 0


@pytest.mark.parametrize("description,kind", [
    ("Semiconductors","semis"),("Prepackaged software","software"),("National commercial banks","bank"),
    ("Security brokers, dealers","capital_markets"),("Real Estate Investment Trusts","reit"),
    ("Electric services","utility"),("Medical devices","healthcare"),("Industrial machinery","cyclical"),
    ("Retail grocery stores","retail"),("Blank checks","unsupported"),
    ("Insurance","insurer"),("Exchange traded fund","unsupported")
])
def test_industry_matrix_incomplete_snapshot_cannot_buy(description, kind):
    from fundamentals_engine import score_fundamentals
    from test_fundamentals_units import _raw
    s = snapshot()
    raw = _raw(ticker="SYNTH", industry=description, fiscal_period_ends=[PERIOD])
    s["fund"] = score_fundamentals(raw)
    assert rubric.classify(s["fund"]) == kind
    fin = mc.financials_gate(s["fund"], fetched_at=AS, evidence_mode="strict", today=AS_OF)
    ev = vv.decision_zone(s["point"], mc.evaluate({},fin,price=90,value_zone=None,today=AS_OF), today=AS_OF)
    assert ev["status"] != "BUY ZONE"


def test_ifrs_adr_and_split_mismatch():
    context = {"ticker":"ADR", "statement_symbol":"HOME", "security_type":"ADR", "cik":"42", "retrieved_at":AS}
    item = {"value":1.5,"unit":"TWD/shares","period_end":PERIOD,"start":"2023-07-01",
            "filed":FILED,"form":"20-F","tag":"EPS","accession":"0000000042-24-000001","accounting_basis":"IFRS",
            "share_basis":"ordinary","split_basis":"pre-split"}
    missing = evidence.fact(context,"diluted_eps",item,"SEC")
    assert validation.reconcile_as_of([missing],AS_OF)["status"] == "ESTIMATED"
    verified = evidence.fact(context,"diluted_eps",dict(item,adr_ratio=5),"SEC")
    split = evidence.fact(context,"diluted_eps",dict(item,adr_ratio=5,split_basis="post-split",value=.75),"SEC")
    result = validation.reconcile_as_of([verified,split],AS_OF)
    assert result["status"] == "VERIFIED" and result["comparisons"][0]["excluded"] == "split_basis"


def test_shadow_does_not_modify_active_or_approve_drafts(env, monkeypatch):
    app,*_ = env
    c = client(app,1)
    url = "/api/wealth/mcff/KLAC"
    baseline = c.get(url).get_json()
    assert baseline.get("validation_shadow") is None
    monkeypatch.setenv("MCFF_VALIDATION_SHADOW","1")
    result = c.get(url).get_json()
    assert result["validation_shadow"]["research_only"]
    assert result["evaluation"] == baseline["evaluation"]
    assert result["research"] == baseline["research"] == {}


def test_stale_authorization_withheld_across_shared_consumers():
    today = date.today()
    p = certify({"price":90,"value":150,"class":"Undervalued"},115)
    p["entry_policy"] = vp.authorize(p["entry_policy"],"Qualifies",high=110)
    assert vp.verified_entry(p["entry_policy"],90)
    assert vv.from_intrinsic("SYNTH",p)["actionable"]
    stale = deepcopy(p)
    stale["entry_policy"]["price_as_of"] = (today-timedelta(days=4)).isoformat()
    assert not vp.verified_entry(stale["entry_policy"],90)
    assert not vv.from_intrinsic("SYNTH",stale)["actionable"]
    assert vp.alert_target(stale["entry_policy"]) is None
    import valuation_alerts as va
    assert va.state({"price":90,"entry_20":100,"verdict":"load","entry_policy":stale["entry_policy"]})["zone"] == "withheld"
    c = {"ticker":"SYNTH","price":90,"sector":"Technology","sector_verified":True,
         "valuation_verified":True,"intrinsic":stale,
         "evaluation":{"status":"BUY ZONE","valuation":{"entry_policy":stale["entry_policy"]}}}
    r = nd.rank(50,[c],total_value=1000,holdings={},sectors={},cash_available=1000)
    assert not next(x for x in r["rows"] if x["ticker"]=="SYNTH")["eligible"]
    result = wc.balanced_rank(50,[c],{"holdings":{},"cash":1000,"total_value":1000,"unknown_market_values":[]})
    assert not next(x for x in result["rows"] if x["ticker"]=="SYNTH")["eligible"]


def test_score_stability_series_keeps_missing_cohorts_explicit():
    one = {"as_of":AS,"universe":["SYNTH","MISSING"],"outcome_dates":DATES,
           "cases":{"SYNTH":{"snapshot":snapshot()}}}
    later = {**one,"as_of":"2024-10-16","outcome_dates":["2024-10-16",*DATES[1:]]}
    result = validation.replay_series([one,later])
    assert result["comparable_security_periods"] == 1
    assert result["mean_absolute_financial_score_change"] == 0
    assert result["status_change_rate"] == 0
    assert all(c["missing_or_invalid_count"] == 1 for c in result["cohorts"])
    with pytest.raises(ValueError):
        validation.replay_series([later,one])
