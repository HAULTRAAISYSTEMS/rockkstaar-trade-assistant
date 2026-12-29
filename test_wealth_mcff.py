"""M.C.F.F. gates, Next Dollar ranking, Seasonal Planner."""
from datetime import date

import pytest

import mcff_policy
import wealth_mcff as mc
import wealth_nextdollar as nd
import wealth_planner as wp

FUND = {"ticker": "KLAC", "company_name": "KLA Corp", "sector": "Technology", "score_percent": 82.0,
        "scored_metrics": 18, "total_metrics": 20, "verdict": "Strong", "red_flags": [],
        "fiscal_period_ends": ["2026-06-30"],
        "sections": [{"name": "Profitability", "rows": [{"label": "Operating margin > 20%", "value": "41%", "passed": True},
                                                        {"label": "Not scored", "value": "N/A", "passed": None}]}],
        "valuation": {"pe": 30.0},
        "history": [{"year_offset": 0, "revenue_num": 12.0, "net_income_num": 4.0, "fcf_num": 4.0},
                    {"year_offset": 4, "revenue_num": 6.0, "net_income_num": 2.0, "fcf_num": 2.0}]}


def research(score=8, buy_high=None, *, fin=None, **kw):
    basis = (fin or mc.financials_gate(FUND))["basis"]
    entry = {"score": score, "verified_on": date.today().isoformat(),
             "evidence": "Customers face costly switching decisions.",
             "sources": [{"url": "https://www.sec.gov/Archives/edgar/data/319201/filing.htm"}]}
    return {**{g: mcff_policy.confirm(g, entry, basis) for g in mcff_policy.JUDGED},
            "buy_high": buy_high, **kw}


def test_financials_gate_is_verified_and_scored_from_the_scorecard():
    f = mc.financials_gate(FUND, fetched_at="2026-11-18T10:00:00")
    assert f["origin"] == "verified" and f["score"] == 8.2 and f["passed"]
    assert f["confidence"] == "high" and f["verified_on"] == "2026-11-18"
    assert [e["label"] for e in f["evidence"]] == ["Operating margin > 20%"]      # unscored rows dropped
    flagged = mc.financials_gate(dict(FUND, red_flags=["Going-concern language"]))
    assert flagged["passed"] is False and flagged["risks"] == ["Going-concern language"]
    assert mc.financials_gate(None)["passed"] is None


def test_buy_zone_needs_all_gates_and_the_price_inside_the_zone():
    fin = mc.financials_gate(FUND, fetched_at=date.today().isoformat())
    # A personal limit alone cannot authorize an entry without a current model.
    assert mc.evaluate(research(buy_high=150), fin, price=140, value_zone=None)["status"] == "HOLD"
    hold = mc.evaluate(research(buy_high=150), fin, price=160, value_zone=None)
    assert hold["status"] == "HOLD" and "do not chase" in hold["reasons"][0]
    fail = mc.evaluate(research(score=5, buy_high=150), fin, price=100, value_zone=None)
    assert fail["status"] == "DO NOT BUY" and "Moat" in fail["reasons"][0]


def test_a_low_price_never_overrides_a_failed_or_missing_gate():
    fin = mc.financials_gate(FUND, fetched_at=date.today().isoformat())
    r = research(buy_high=150)
    r["ceo"] = {}
    ev = mc.evaluate(r, fin, price=10, value_zone={"zone": "load"})
    assert ev["status"] == "INSUFFICIENT EVIDENCE" and "Research incomplete" in ev["reasons"][0]
    # A failed pillar still wins over missing research.
    r["moat"] = research(score=2)["moat"]
    assert mc.evaluate(r, fin, price=10, value_zone={"zone": "load"})["status"] == "DO NOT BUY"


def test_ai_draft_scores_do_not_count():
    fin = mc.financials_gate(FUND, fetched_at=date.today().isoformat())
    r = research(buy_high=150)
    r["moat"]["origin"] = "ai_draft"
    ev = mc.evaluate(r, fin, price=140, value_zone=None)
    assert ev["gates"]["moat"]["counted"] is False and ev["status"] == "INSUFFICIENT EVIDENCE"


def test_legacy_zone_is_research_only_and_floor_requires_review():
    fin = mc.financials_gate(FUND, fetched_at=date.today().isoformat())
    assert mc.evaluate(research(), fin, price=140, value_zone={"zone": "accumulate", "accum_top": 150})["status"] == "HOLD"
    assert mc.evaluate(research(), fin, price=140, value_zone={"zone": "pricey"})["status"] == "HOLD"
    # The investor's zone wins even when the app's zone is favourable.
    assert mc.evaluate(research(buy_high=120), fin, price=140, value_zone={"zone": "load"})["status"] == "HOLD"
    below = mc.evaluate(research(buy_high=150, buy_low=130), fin, price=120, value_zone=None)
    assert below["status"] == "HOLD" and "Review" in below["reasons"][0]


def test_scenarios_and_defaults():
    d = mc.default_assumptions(FUND, 30.0)
    pace = d["pace"]
    assert pace is not None and -0.10 <= pace <= 0.45
    # Starting points fade with the horizon: a longer horizon averages less
    # growth and moves the exit P/E toward a mature multiple, never above today's.
    g = {n: d["by_years"][n]["growth"]["base"] for n in (3, 5, 10, 15)}
    assert g[3] > g[5] > g[10] > g[15] and d["growth"]["base"] == g[5]
    for n in (3, 5, 10):
        pe = d["by_years"][n]["exit_pe"]
        assert pe["conservative"] < pe["base"] < pe["optimistic"] <= 33.0
    assert d["by_years"][10]["exit_pe"]["base"] < d["by_years"][3]["exit_pe"]["base"] <= 30.0
    sc = {s["case"]: s for s in mc.scenarios(150.0, 30.0, {"years": 5, "growth": {"base": 0.10}, "exit_pe": {"base": 30.0}})}
    assert sc["base"]["annual_return_pct"] == pytest.approx(10.0)              # no multiple change → growth
    assert "growth" in sc["conservative"]["missing"]
    loss = dict(FUND, history=[{"year_offset": 0, "net_income_num": -1.0, "revenue_num": 5.0},
                               {"year_offset": 2, "net_income_num": 2.0, "revenue_num": 4.0}])
    assert mc.history_growth(loss)["net_income"]["cagr"] is None


def test_starting_points_follow_where_the_company_is():
    fast = mc.assumptions_for(0.30, 46.5, 10)
    assert 0.15 < fast["growth"]["base"] < 0.19 and 20 <= fast["exit_pe"]["base"] <= 26   # ~30% now → ~17%/yr avg, ~23x
    assert mc.assumptions_for(0.30, 46.5, 3)["growth"]["base"] > 0.24                      # short horizon ≈ today's pace
    shrinking = mc.assumptions_for(-0.05, 12.0, 5)["growth"]
    assert shrinking["conservative"] < shrinking["base"] < shrinking["optimistic"]
    cheap = mc.assumptions_for(0.08, 11.0, 10)["exit_pe"]
    assert cheap["base"] <= 11.0                                                        # never pays more than today
    assert mc.assumptions_for(None, None, 10) == {"growth": {"conservative": None, "base": None, "optimistic": None},
                                                  "exit_pe": {"conservative": None, "base": None, "optimistic": None}}


def test_clean_research_rejects_invalid_score_and_strips():
    c = mc.clean_research({"moat": {"score": 14, "sources": ["javascript:alert(1)", {"label": "10-K", "url": "https://sec.gov/x"}]},
                           "buy_high": -5, "assumptions": {"years": 99}})
    assert c["moat"]["score"] is None and c["moat"]["sources"][0]["url"] is None
    assert c["moat"]["sources"][1]["url"] == "https://sec.gov/x" and c["buy_high"] is None
    assert c["assumptions"]["years"] == 20 and c["ceo"]["score"] is None


def cand(t, status, base, cons=None, sector="Technology", price=100.0):
    from test_valuation_policy import certify
    from valuation_policy import authorize
    point = certify({"value": price * 1.5, "price": price}, price * 1.2,
                    expected=base / 100, hurdle=.04)
    policy = authorize(point["entry_policy"], "Qualifies", high=price * 1.2)
    policy["scenario_returns"] = {"base": base / 100, "bear": cons / 100 if cons is not None else None}
    return {"ticker": t, "price": price, "sector": sector,
            "evaluation": {"status": status, "reasons": ["r"],
                           "valuation": {"zone_text": "zone", "entry_policy": policy}},
            "scenarios": [{"case": "base", "annual_return_pct": base, "years": 5, "growth": 0.1, "exit_pe": 20},
                          {"case": "conservative", "annual_return_pct": cons}, {"case": "optimistic", "annual_return_pct": None}]}


def test_next_dollar_ranks_eligible_by_base_return_then_cash():
    r = nd.rank(500, [cand("A", "BUY ZONE", 9, 4), cand("B", "BUY ZONE", 12, 2), cand("C", "HOLD", 30)],
                total_value=10000, holdings={"A": 1000}, sectors={"Technology": 3000})
    assert [x["ticker"] for x in r["rows"]] == ["B", "A", "CASH", "C"]
    assert r["rows"][0]["shares"] == 5 and r["rows"][1]["weight_after_pct"] == pytest.approx(15)
    assert "B ranks first" in r["verdict"]


def test_next_dollar_holds_cash_when_nothing_qualifies():
    r = nd.rank(500, [cand("A", "HOLD", 20), cand("B", "BUY ZONE", 3)], total_value=10000, holdings={}, sectors={},
                hurdle_pct=8)
    assert r["rows"][0]["ticker"] == "CASH" and r["eligible_count"] == 0
    assert any("hurdle" in b for b in r["rows"][1]["blocks"] + r["rows"][2]["blocks"])


def test_next_dollar_respects_position_limit():
    r = nd.rank(1000, [cand("A", "BUY ZONE", 15)], total_value=10000, holdings={"A": 1800}, sectors={},
                max_position_pct=25)
    assert r["rows"][0]["ticker"] == "CASH" and "over your 25% limit" in r["rows"][1]["blocks"][0]


def test_planner_schedule_ira_limits_and_tax_years():
    pf = [{"id": 1, "name": "Roth IRA", "kind": "roth_ira"}, {"id": 2, "name": "Aggressive", "kind": "taxable"}]
    plan = wp.clean_plan({"entries": [
        {"portfolio_id": 1, "kind": "monthly", "months": [1, 2, 3], "amount": 2000},
        {"portfolio_id": 1, "kind": "one_time", "months": [3, 4], "amount": 1500, "label": "refund"},
        {"portfolio_id": 2, "kind": "monthly", "months": [4, 5], "amount": 500},
        {"portfolio_id": 9, "months": [1], "amount": 100}], "goals": {"1": 7500}}, 2027, {1, 2})
    assert len(plan["entries"]) == 3 and plan["entries"][1]["months"] == [3]
    actual = [{"portfolio_id": 1, "date": "2027-01-10", "amount": 2000, "tax_year": None},
              {"portfolio_id": 1, "date": "2027-02-10", "amount": 2000, "tax_year": 2026}]
    v = wp.schedule(plan, 2027, pf, actual, today=date(2027, 3, 5))
    roth = v["rows"][0]
    assert roth["planned"][:4] == [2000, 2000, 3500, 0] and roth["planned_total"] == 7500
    assert roth["due_to_date"] == 7500 and roth["behind_by"] == 3500 and roth["goal_pct"] == pytest.approx(4000 / 7500 * 100)
    ira = {r["tax_year"]: r for r in v["ira"]}
    assert ira[2027]["planned"] == 7500 and ira[2027]["actual"] == 2000 and ira[2027]["limit"]["limit"] == 7500
    assert ira[2026]["actual"] == 2000 and not ira[2027]["warnings"]
    assert v["seasons"]["Winter"] == 7500 and v["seasons"]["Spring"] == 1000 and v["prior_year_window_open"]


def test_planner_warns_over_the_limit_and_for_unknown_years():
    pf = [{"id": 1, "name": "Roth", "kind": "roth_ira"}]
    plan = wp.clean_plan({"entries": [{"portfolio_id": 1, "months": list(range(1, 13)), "amount": 700}]}, 2027, {1})
    v = wp.schedule(plan, 2027, pf, [])
    assert "over the $7,500 IRA limit" in v["ira"][-1]["warnings"][0]
    assert wp.ira_limit(2027, True)["limit"] == 8600 and wp.ira_limit(2031) is None
    assert wp.prior_year_window(date(2027, 4, 15)) and not wp.prior_year_window(date(2027, 4, 16))


def test_custom_financial_threshold_changes_gate_result():
    fin = mc.financials_gate(FUND, fetched_at=date.today().isoformat())
    strict = mc.evaluate(research(buy_high=150, thresholds={"financials": 9}), fin, price=140, value_zone=None)
    assert strict["gates"]["financials"]["threshold"] == 9
    assert strict["gates"]["financials"]["passed"] is False
    assert strict["status"] == "DO NOT BUY"
    permissive = mc.evaluate(research(buy_high=150, thresholds={"financials": 8}), fin, price=140, value_zone=None)
    assert permissive["gates"]["financials"]["passed"] is True
    assert permissive["status"] == "HOLD"  # still needs a model
    flagged = mc.financials_gate(dict(FUND, red_flags=["Material risk"]))
    assert mc.evaluate(research(thresholds={"financials": 1}), flagged, price=140, value_zone=None)["gates"]["financials"]["passed"] is False


def test_scenario_years_are_bounded_even_without_clean_research():
    assumptions = {"years": 0, "growth": {"base": 0.1}, "exit_pe": {"base": 30}}
    assert mc.scenarios(150, 30, assumptions)[1]["years"] == 5
    assumptions["years"] = 999
    assert mc.scenarios(150, 30, assumptions)[1]["years"] == 20


def _fin():
    return mc.financials_gate(FUND)


def test_unconfirmed_drafts_get_a_plain_what_if_but_never_count():
    fin = _fin()
    drafts = {"moat": {"available": True, "score": 5.5}, "ceo": {"available": True, "score": 6.0},
              "future": {"available": True, "score": 6.5}}
    ev = mc.evaluate({}, fin, price=10, value_zone=None, drafts=drafts)
    assert ev["status"] == mc.INSUFFICIENT                       # unchanged: unverified drafts never decide
    assert all(ev["gates"][g]["passed"] is None for g in ("moat", "ceo", "future"))
    text = ev["provisional"]["text"]
    assert "Moat 5.5 would fail (needs 7.0)" in text and "CEO 6.0 would pass (needs 6.0)" in text
    assert "Future 6.5 would fail (needs 7.0)" in text and "Not counted yet" in text and "would still fail" in text
    assert ev["provisional"]["would_fail"] is True
    assert ev["gates"]["moat"]["preview"] == {"score": 5.5, "threshold": 7.0, "would_pass": False}
    assert ev["gates"]["moat"]["next_step"].startswith("To count it:")


def test_what_if_says_so_when_nothing_would_fail_and_when_scores_are_missing():
    fin = _fin()
    good = {g: {"available": True, "score": 8.0} for g in ("moat", "ceo", "future")}
    ev = mc.evaluate({}, fin, price=10, value_zone=None, drafts=good)
    assert ev["provisional"]["would_fail"] is False and "must be confirmed first" in ev["provisional"]["text"]
    none = mc.evaluate({}, fin, price=10, value_zone=None, drafts={})
    assert none["provisional"]["unknown"] is True and "no score yet" in none["provisional"]["text"]


def test_no_what_if_when_everything_is_confirmed_or_financials_already_fail():
    fin = _fin()
    assert "provisional" not in mc.evaluate(research(8, buy_high=150), fin, price=140, value_zone=None)
    bad = dict(fin, passed=False, blocking_flags=["x"])
    assert "provisional" not in mc.evaluate({}, bad, price=10, value_zone=None, drafts={})
