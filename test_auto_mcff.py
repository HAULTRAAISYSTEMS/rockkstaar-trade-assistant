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
