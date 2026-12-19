import pytest

import auto_mcff as am
import buy_decision as bd
from test_buy_decision import point, full_for, INPUTS


def year(i, revenue, op=.30, cfo=None, capex=0, shares=100.0):
    return {"period_end": f"{2026 - i}-12-31", "revenue": revenue, "operating_income": revenue * op,
            "cfo": revenue * .3 if cfo is None else cfo, "capex": capex, "diluted_shares": shares}


def fund(growth=.12, op=.30, shares_cagr=0.0, n=6, **kw):
    rows = []
    for i in range(n):
        rows.append(year(i, 1000 * (1 + growth) ** (n - 1 - i), op=op, shares=100 * (1 + shares_cagr) ** (n - 1 - i), **kw))
    return {"business_history": rows}


PASS = {"passed": True, "score": 8.0}


def test_a_steady_high_margin_grower_passes_all_four_provisionally():
    out = am.screen(fund(), PASS)
    assert out["status"] == "all_pass" and out["failed"] == [] and all(g["passed"] for g in out["gates"].values())


def test_each_rule_can_fail_on_its_own():
    assert am.screen(fund(op=.10), PASS)["gates"]["moat"]["passed"] is False           # thin margin
    assert am.screen(fund(shares_cagr=.05), PASS)["gates"]["ceo"]["passed"] is False    # heavy dilution
    assert am.screen(fund(growth=.01), PASS)["gates"]["future"]["passed"] is False       # no growth
    assert am.screen(fund(), {"passed": False, "score": 3})["gates"]["financials"]["passed"] is False
    assert am.screen(fund(cfo=-5), PASS)["gates"]["moat"]["passed"] is False             # negative cash flow


def test_too_little_history_is_undecided_never_passed():
    out = am.screen(fund(n=3), PASS)
    assert out["status"] == "undecided" and out["gates"]["moat"]["passed"] is None and "Moat" in out["undecided"]
    assert am.screen({}, PASS)["status"] == "undecided"
    assert am.screen(fund(), {})["gates"]["financials"]["passed"] is None


def test_a_missing_share_count_leaves_the_ceo_proxy_undecided():
    f = fund()
    f["business_history"][2]["diluted_shares"] = None
    assert am.screen(f, PASS)["gates"]["ceo"]["passed"] is None


def test_provisional_passes_show_direction_but_never_strong_load_or_buy_permission():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    d = bd.decide(point=point(value=oe * 1.5, price=oe * .5, quality="Auto-screened"), full=full_for(oe))
    assert d["verdict"] not in ("load", "strong") and d["buy_allowed"] is False and d["live"] is False
    assert d["verdict_label"].startswith("Provisional") and "Confirm your own M.C.F.F." in d["verdict_text"]


def test_unscreened_companies_stay_withheld_as_before():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    d = bd.decide(point=point(value=oe * 1.5, price=oe * .5, quality="Insufficient evidence"), full=full_for(oe))
    assert d["verdict"] == "withheld"


def test_apply_quality_marks_a_clean_screen_provisional_and_leaves_failures_unqualified():
    import json
    import sqlite3
    import intrinsic_research as ir
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE fundamentals_cache (ticker TEXT, data_json TEXT, fetched_at TEXT)")
    conn.execute("CREATE TABLE user_settings (user_id INT, key TEXT, value TEXT)")
    conn.execute("CREATE TABLE wa_research (user_id INT, ticker TEXT, data_json TEXT)")
    for t, f in (("GOOD", fund()), ("THIN", fund(op=.05))):
        conn.execute("INSERT INTO fundamentals_cache VALUES (?,?,?)", (t, json.dumps(f), "2026-12-18"))
    import wealth_mcff
    orig = wealth_mcff.financials_gate
    wealth_mcff.financials_gate = lambda fund, **kw: {"passed": True, "score": 8.0}
    try:
        assert ir.auto_screen(conn, "GOOD")["status"] == "all_pass"
        assert ir.auto_screen(conn, "THIN")["status"] == "concerns"
        assert ir.auto_screen(conn, "NONE") is None
    finally:
        wealth_mcff.financials_gate = orig


def test_apply_quality_sets_the_provisional_label_and_keeps_the_screen_details():
    import json
    import sqlite3
    import intrinsic_research as ir
    import wealth_mcff
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE fundamentals_cache (ticker TEXT, data_json TEXT, fetched_at TEXT)")
    conn.execute("CREATE TABLE user_settings (user_id INT, key TEXT, value TEXT)")
    conn.execute("CREATE TABLE wa_research (user_id INT, ticker TEXT, data_json TEXT)")
    conn.execute("INSERT INTO fundamentals_cache VALUES ('GOOD', ?, '2026-12-18')", (json.dumps(fund()),))
    orig = wealth_mcff.financials_gate
    wealth_mcff.financials_gate = lambda f, **kw: {"passed": True, "score": 8.0}
    try:
        pts = ir.apply_quality(conn, 1, {"GOOD": {"value": None, "price": 10.0}, "NONE": {"value": None}})
    finally:
        wealth_mcff.financials_gate = orig
    assert pts["GOOD"]["quality"] == "Auto-screened" and pts["GOOD"]["auto_mcff"]["status"] == "all_pass"
    assert pts["NONE"]["quality"] == "Insufficient evidence" and not pts["NONE"].get("auto_mcff")


def _kind(f, industry, **extra):
    return dict(f, sector="x", industry=industry, **extra)


def test_a_thin_margin_retailer_passes_under_retail_rules_but_not_general_rules():
    thin = fund(growth=.05, op=.045)
    assert am.screen(thin, PASS)["gates"]["moat"]["passed"] is False                       # general rules
    out = am.screen(_kind(thin, "Grocery Stores"), PASS)
    assert out["profile"]["kind"] == "retail" and out["gates"]["moat"]["passed"] is True
    assert am.screen(_kind(fund(growth=.05, op=.01), "Grocery Stores"), PASS)["gates"]["moat"]["passed"] is False   # still fails when too thin


def test_a_cyclical_can_have_a_down_year_but_not_a_loss_making_one():
    dip = fund(growth=.06, op=.12)
    dip["business_history"][2]["revenue"] *= .80            # a 20% down year inside the cycle
    dip["business_history"][2]["operating_income"] = dip["business_history"][2]["revenue"] * .03
    assert am.screen(dip, PASS)["gates"]["moat"]["passed"] is False                        # general rules reject it
    assert am.screen(_kind(dip, "Steel"), PASS)["gates"]["moat"]["passed"] is True
    loss = fund(growth=.06, op=.12)
    loss["business_history"][2]["operating_income"] = -50
    assert am.screen(_kind(loss, "Steel"), PASS)["gates"]["moat"]["passed"] is False


def test_a_utility_with_heavy_capex_is_not_failed_for_negative_free_cash_flow():
    f = fund(growth=.04, op=.18, cfo=300, capex=-600)
    assert am.screen(f, PASS)["gates"]["moat"]["passed"] is False
    out = am.screen(_kind(f, "Utilities - Regulated Electric"), PASS)
    assert out["profile"]["kind"] == "utility" and out["gates"]["moat"]["passed"] is True


def bank_fund(roe=.12, n=6, equity_growth=.05, with_equity=True):
    rows = []
    for i in range(n):
        eq = 1000 * (1 + equity_growth) ** (n - 1 - i)
        row = {"period_end": f"{2026 - i}-12-31", "net_income": eq * roe, "diluted_shares": 100.0}
        if with_equity:
            row["equity"] = eq
        rows.append(row)
    return {"business_history": rows, "industry": "Banks - Regional", "sector": "Financial Services"}


def test_banks_are_judged_on_return_on_equity_not_operating_margin():
    good = am.screen(bank_fund(), PASS)
    assert good["profile"]["kind"] == "bank" and good["status"] == "all_pass"
    weak = am.screen(bank_fund(roe=.04), PASS)
    assert weak["gates"]["moat"]["passed"] is False and weak["status"] == "concerns"


def test_a_bank_without_equity_history_is_undecided_not_passed():
    out = am.screen(bank_fund(with_equity=False), PASS)
    assert out["status"] == "undecided" and out["gates"]["moat"]["passed"] is None


def test_kinds_with_no_rules_are_undecided_instead_of_judged_by_the_wrong_yardstick():
    out = am.screen(_kind(fund(), "REIT - Industrial"), PASS)
    assert out["profile"]["kind"] == "reit" and out["status"] == "undecided"
    assert any("funds from operations" in r for r in out["gates"]["moat"]["reasons"])
