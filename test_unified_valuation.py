"""One valuation answer across the app; M.C.F.F. gate red flags; resolved filings."""
import os
from datetime import date

import pytest

os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")

import buy_decision as bd
import test_buy_decision as tb
import wealth_mcff as mc
from test_wealth_mcff import FUND


# ── M.C.F.F. financial gate ───────────────────────────────────────────────
def test_balance_sheet_warnings_do_not_fail_the_gate():
    flags = [{"key": "current_ratio_below_1", "label": "Current ratio is below 1.0"},
             {"key": "goodwill_over_30pct", "label": "Goodwill + intangibles exceed 30%"}]
    g = mc.financials_gate(dict(FUND, red_flags=flags))
    assert g["passed"] is True and g["warnings"] == [f["label"] for f in flags]
    assert "do not fail the gate" in g["note"]


@pytest.mark.parametrize("key", sorted(mc.GATE_FAIL_FLAGS))
def test_live_filed_red_flags_still_fail(key):
    g = mc.financials_gate(dict(FUND, red_flags=[{"key": key, "label": "x"}]))
    assert g["passed"] is False and g["risks"][0] == "x" and "fails this gate" in g["note"]


def test_resolved_events_are_carried_for_display():
    g = mc.financials_gate(dict(FUND, red_flags=[], resolved_events=["Late filing; resolved"]))
    assert g["passed"] is True and g["resolved_events"] == ["Late filing; resolved"]


# ── Filing signals: resolution ─────────────────────────────────────────────
def _subs(rows):
    keys = ("form", "filingDate", "items", "accessionNumber", "primaryDocument", "reportDate")
    return {"filings": {"recent": {k: [r.get(k, "") for r in rows] for k in keys}}}


def test_late_filing_and_listing_notice_resolved_when_the_company_caught_up():
    import filing_signals as fs
    rows = [
        {"form": "NT 10-K", "filingDate": "2024-04-01"},
        {"form": "8-K", "filingDate": "2024-04-25", "items": "3.01"},
        {"form": "10-K", "filingDate": "2024-06-04"},
        {"form": "10-Q", "filingDate": "2024-08-29"},
        {"form": "10-Q", "filingDate": "2024-11-26"},
        {"form": "8-K", "filingDate": "2026-10-01", "items": "3.01"},     # fresh notice: still live
        {"form": "8-K", "filingDate": "2024-05-01", "items": "4.02"},     # restatement: never auto-resolved
    ]
    out = fs.extract_signals(_subs(rows), today=date(2026, 12, 12))
    by = {(s["form"], s["item"], s["date"]): s for s in out["signals"]}
    assert by[("NT 10-K", "", "2024-04-01")]["resolved"]["on"] == "2024-06-04"
    assert by[("8-K", "3.01", "2024-04-25")]["resolved"]["on"] == "2024-08-29"
    assert "resolved" not in by[("8-K", "3.01", "2026-10-01")]
    assert "resolved" not in by[("8-K", "4.02", "2024-05-01")]


# ── One valuation answer ───────────────────────────────────────────────────
def test_unify_overlays_the_buy_decision_on_the_point(monkeypatch):
    import intrinsic_research as ir
    oe = bd.owner_earnings_value(tb.INPUTS, .09, .10)["value"]
    point = tb.point(value=oe * 2.0, price=oe * 1.4)          # DCF far from owner earnings
    full = tb.full_for(oe)
    monkeypatch.setattr(ir, "latest", lambda conn, t: full)
    monkeypatch.setattr("database.get_user_setting", lambda u, k, d=None: d)
    d = bd.decide(point=dict(point), full=full)
    ir.unify(None, 1, "ACME", point)
    assert point["model_value"] == pytest.approx(oe * 2.0) and point["value"] == pytest.approx(d["central"])
    assert point["confidence"]["level"] == d["confidence"]["level"] == "low"
    assert point["decision"]["cents_central"] is d["cents_central"] is None
    assert point["class"] is None and point["margin_of_safety"] is None and not point["ranges"]
    # The Dollar Value card now reads the same value and confidence.
    import dollar_value
    view = dollar_value.describe({**point, "quote_current": True})
    assert view["value"] == pytest.approx(d["central"]) and view["confidence"] == "low" and view["research_only"]
    # Re-deciding on the unified point gives the same answer (no double counting).
    again = bd.decide(point=point, full=full)
    assert again["central"] == pytest.approx(d["central"]) and again["confidence"]["level"] == "low"
    assert sum("disagree" in r for r in again["confidence"]["reasons"]) == 1
    # Idempotent.
    ir.unify(None, 1, "ACME", point)
    assert point["model_value"] == pytest.approx(oe * 2.0)


def test_unify_leaves_points_without_a_saved_model(monkeypatch):
    import intrinsic_research as ir
    monkeypatch.setattr(ir, "latest", lambda conn, t: None)
    p = {"value": 100.0, "price": 90.0}
    ir.unify(None, 1, "ACME", p)
    assert "model_value" not in p and p["value"] == 100.0


def test_buy_targets_keeps_the_models_own_base_case_in_scenarios():
    import buy_targets
    out = buy_targets.build(price=230.0, fair=199.03, bear=72.07, bull=189.79, scenario_base=124.75,
                            fair_source="Combined estimate · Multi-stage DCF $124.75 · Owner earnings $273.32",
                            confidence={"level": "low", "reasons": ["x"]}, intrinsic=True,
                            settings={"pricey": 1.10, "fair_low": .90, "accumulate_low": .80, "strong_low": .70, "significant": 1.30,
                                      "zones6": {"aggressive": .30, "strong": .20, "gradual": .10, "premium": .10,
                                                 "significant": .30}})
    base = next(s for s in out["scenarios"] if s["key"] == "base" or s.get("name") == "Base")
    assert base["value"] == pytest.approx(124.75)
    assert out["fair"] == pytest.approx(199.03) and out["fair_source"].startswith("Combined estimate")


def test_thesis_decision_refreshes_mcff(monkeypatch):
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    seen = []
    ctx = {"point": {}, "full": None, "methods": {"rows": []}, "price": 230.0, "live": {}}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_ensure_thesis_model", lambda t: None), \
            patch.object(legacy, "_refresh_thesis_mcff", side_effect=lambda u, t: seen.append(t)), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx):
        client.get("/api/thesis/decision/ADSK?attempt=9")
    assert seen == ["ADSK"]


# ── Aligning the methods ──────────────────────────────────────────────────
def _klac():
    import intrinsic_research as research
    from test_valuation_filing_regression import filed_data
    _, data = filed_data("KLAC")
    return research, data


def test_dcf_credits_cash_conversion_above_operating_profit_but_not_forever():
    research, data = _klac()
    nopat = data["operating_income"] * (1 - data["tax_rate"])
    base = research.result({**data, "fcff": nopat}, {"price": 100.0, "current": True})
    rich = research.result({**data, "fcff": nopat * 1.5}, {"price": 100.0, "current": True})
    huge = research.result({**data, "fcff": nopat * 5}, {"price": 100.0, "current": True})
    v0, v1, v2 = (m["scenarios"]["base"]["value"] for m in (base, rich, huge))
    assert v1 > v0                                   # the extra cash is credited
    assert v2 < v0 * 1.6                             # capped at 15% of revenue, fading out
    last0 = base["scenarios"]["base"]["forecast"][-1]["cash_flow"]
    last1 = rich["scenarios"]["base"]["forecast"][-1]["cash_flow"]
    assert last1 == pytest.approx(last0)             # gone by the final year: terminal unaffected


def test_owner_earnings_use_the_median_margin_across_years():
    inputs = {**tb.INPUTS, "revenue": 4000.0, "fcf_margin": .30,
              "historical": [{"fcf_margin": .20}, {"fcf_margin": .22}, {"fcf_margin": .21}]}
    oe = bd.owner_earnings_value(inputs, .09, .10)
    assert oe["normalized_margin"] == pytest.approx(.215) and oe["margins_used"] == 4
    assert oe["owner_per_share"] == pytest.approx((4000 * .215 - 200) / 100)
    plain = bd.owner_earnings_value({**tb.INPUTS, "historical": [{"fcf_margin": .2}]}, .09, .10)
    assert plain["normalized_margin"] is None and plain["owner_per_share"] == pytest.approx(10.0)


def test_gap_reason_explains_cash_above_profit():
    inputs = {**tb.INPUTS, "revenue": 1000.0, "operating_income": 200.0, "tax_rate": .2}
    oe = bd.owner_earnings_value(inputs, .09, .10)
    r = bd.gap_reason(inputs, {"margin": .22}, oe["value"] / 2, oe)
    assert "Owner earnings start from cash: 100% of revenue" in r and "16% after-tax operating margin" in r
    r2 = bd.gap_reason(inputs, {"margin": .40}, oe["value"] * 2, oe)
    assert r2.startswith("The DCF expects margins to reach 40%")


def test_old_compliance_notices_on_a_cached_scorecard_are_history():
    fund = dict(FUND, fiscal_period_ends=["2026-01-31"], red_flags=[
        {"key": "late_filing", "label": "The company told the SEC it could not file a periodic report on time. Filed 2024-04-01."},
        {"key": "delisting_notice", "label": "Listing-standard notice (8-K item 3.01). Filed 2024-04-25."},
        {"key": "current_ratio_below_1", "label": "Current ratio is below 1.0"}])
    g = mc.financials_gate(fund)
    assert g["passed"] is True and len(g["resolved_events"]) == 2 and g["warnings"] == ["Current ratio is below 1.0"]
    fresh = dict(fund, red_flags=[{"key": "late_filing", "label": "Late filing. Filed 2025-12-01."}])
    assert mc.financials_gate(fresh)["passed"] is False          # no later period filed yet
    restated = dict(fund, red_flags=[{"key": "restated_financials", "label": "Non-reliance. Filed 2024-04-01."}])
    assert mc.financials_gate(restated)["passed"] is False       # never auto-resolved


def test_thesis_intel_summarises_the_financials_gate():
    import thesis_intel
    fin = mc.financials_gate(dict(FUND, red_flags=[{"key": "restated_financials", "label": "Non-reliance filed."}]))
    s = thesis_intel.mcff_summary({"gates": {"financials": fin}})
    row = next(r for r in s["rows"] if r["gate"].lower().startswith("financ"))
    assert "checks pass" in row["evidence"] and "{'section'" not in row["evidence"]
    assert row["risks"] == "Non-reliance filed." and row["passed"] is False
