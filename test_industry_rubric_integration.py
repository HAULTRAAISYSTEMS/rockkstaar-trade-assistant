"""Shared industry classification, score, and incomplete evidence regressions."""
from datetime import date, timedelta
import pytest
import industry_rubric as ir
import business_type as bt
import report_card as rc
import fundamentals_engine as fe
import wealth_mcff as mc
import mcff_drafts as drafts
import financial_evidence as ev
import valuation_router as vr
import wealth_intelligence_3 as wi
from test_fundamentals_units import _raw, _row


@pytest.mark.parametrize("description, expected, method", [
    ("National commercial banks", "bank", "residual_income"),
    ("Security brokers, dealers", "capital_markets", "residual_income"),
    ("Real Estate Investment Trusts", "reit", "ddm"),
    ("Electric services", "utility", "fcff"),
    ("Semiconductors and related devices", "semis", "fcff"),
    ("Prepackaged software", "software", "fcff"),
    ("Medical devices", "healthcare", "fcff"),
    ("Retail grocery stores", "retail", "fcff"),
    ("Industrial machinery", "cyclical", "fcff"),
    ("Blank checks", "unsupported", "unsupported"),
])
def test_classification_across_surfaces(description, expected, method):
    fund = {"ticker": "SYNTH", "issuer_profile": {"sic_description": description}}
    assert ir.classify(fund) == expected
    assert bt.valuation_method("SYNTH", fund) == method
    if expected != "unsupported":
        assert vr.profile("SYNTH", fund)["industry_rubric"]["kind"] == expected


@pytest.mark.parametrize("key, values, expected", [
    ("capital_cushion", {"total_equity": [10], "total_assets": [100]}, .10),
    ("bank_efficiency", {"noninterest_expense": [60], "revenue": [100]}, .60),
    ("credit_cost", {"credit_provision": [5], "revenue": [100]}, .05),
    ("interest_cover", {"operating_income": [30], "interest_expense": [10]}, 3),
    ("cash_margin", {"operating_cash_flow": [12], "revenue": [100]}, .12),
    ("growth_profit", {"revenue": [120,100], "operating_income": [24]}, .40),
    ("sbc_burden", {"stock_comp": [10], "revenue": [100]}, .10),
    ("midcycle_profit", {"operating_income": [30,20,10]}, 3),
    ("inventory_growth", {"inventory": [110,100], "revenue": [120,100]}, -.10),
    ("cash_runway", {"cash": [150], "operating_cash_flow": [-50]}, 3),
    ("claims_ratio", {"insurance_claims": [60], "insurance_premiums": [100]}, .60),
])
def test_metrics(key, values, expected):
    raw = dict(values, fiscal_period_ends=["2026-06-30","2025-06-30","2024-06-30"])
    metric = ir.evaluate(key, raw)
    assert metric["metadata"]["raw_value"] == pytest.approx(expected)
    assert metric["condition"] is True
    for field in values:
        assert ir.evaluate(key, dict(raw, **{field: [None]}))["condition"] is None


def test_period_gaps_and_ffo_not_inferred():
    raw = {"fiscal_period_ends":["2026-06-30","2024-06-30","2023-06-30"],
           "operating_income":[20,20,20], "ffo_common":[99]}
    assert ir.evaluate("midcycle_profit", raw)["condition"] is None
    assert ir.evaluate("reported_ffo", raw)["condition"] is None
    assert ir.evaluate("reported_ffo", dict(raw, ffo_common_verified=True))["condition"] is True


def test_required_evidence_withholds_all_grades():
    raw = _raw(industry="Semiconductors", fiscal_period_ends=["2026-06-30","2025-06-30","2024-06-30"],
               operating_income=[120,100,90])
    fund = fe.score_fundamentals(raw)
    rubric = fund["industry_rubric"]
    assert rubric["kind"] == "semis"
    assert not rubric["eligible"] and "midcycle_profit" in rubric["unverified_required"]
    assert _row(fund, "capex_ratio")["not_used"]
    assert rubric["earned"] == sum(r["earned"] for s in fund["sections"] for r in s["rows"])
    assert not rc.grade(rc.quality(fund, {}), rubric)["available"]
    assert mc.financials_gate(fund)["passed"] is not True


def test_utility_capex_not_generic_risk_but_filing_is():
    fund = fe.score_fundamentals(_raw(sector="Utilities", fiscal_period_ends=["2026-06-30"],
                                      free_cash_flow=[-100], _filing_signals={"signals":[{"item":"4.02","date":"2026-08-01"}]}))
    assert _row(fund, "fcf_positive")["not_used"]
    flags = {f["key"] for f in fund["red_flags"]}
    assert "income_positive_fcf_negative" not in flags
    assert "restated_financials" in flags
    assert mc.financials_gate(fund)["passed"] is False


def test_non_operating_security_withholds_score_and_drafts():
    fund = fe.score_fundamentals(_raw(is_etf=True))
    assert not fund["industry_rubric"]["eligible"]
    assert fund["industry_rubric"]["available_points"] == 0
    assert not drafts.drafts(fund)["moat"]["available"]


def test_sec_archive_link_only_if_valid_identifiers():
    item = {"accession":"0000000042-26-000001"}
    obs = ev.fact({"ticker":"EX","cik":"42"}, "revenue", item, "SEC")
    assert obs["filing_url"] == "https://www.sec.gov/Archives/edgar/data/42/000000004226000001/"
    assert ev.fact({"cik":"42"}, "revenue", {"accession":"A"}, "SEC")["filing_url"] is None


def test_supplemental_industry_checks_never_authorize():
    rubric = ir.profile({"issuer_profile":{"sic_description":"Real Estate Investment Trusts"}})
    result = wi.assess({"ok":True, "industry_rubric":rubric})
    assert result["industry_rubric"]["kind"] == "reit"
    assert not result["scoring_eligible"]
    assert any("ffo_common" in x for x in result["issues"])
    assert not any("free_cash_flow" in x for x in result["issues"])

def test_verified_industry_metrics_have_same_points_and_grade():
    from test_mcff_evidence_v2 import CONTEXT
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date()
    end = today - timedelta(days=100)
    ends = [end.replace(year=end.year-i).isoformat() for i in range(3)]
    raw = _raw(ticker="EX", cik="42", currency="USD", industry="Semiconductors",
               fiscal_period_ends=ends, revenue=[1000,900,800],
               operating_income=[400,350,300], operating_cash_flow=[400,350,300])
    observations = []
    for key in ("revenue","operating_income","operating_cash_flow"):
        for e,v in zip(ends,raw[key]):
            fiscal_end = date.fromisoformat(e)
            start = fiscal_end.replace(year=fiscal_end.year-1) + timedelta(days=1)
            observations.append(ev.fact(dict(CONTEXT, retrieved_at=today.isoformat()), key, {
                "value":v,"unit":"USD","period_end":e,"start":start.isoformat(),
                "filed":(fiscal_end+timedelta(days=45)).isoformat(),
                "accession":"0000000042-26-000001","form":"10-K","tag":key,
                "accounting_basis":"US-GAAP"}, "SEC"))
    fund = fe.score_fundamentals(dict(raw,_observations=observations))
    rubric = fund["industry_rubric"]
    for key in rubric["required"]:
        assert _row(fund,key)["metadata"]["evidence_status"] == "DERIVED"
    assert not rubric["missing_required"] and not rubric["unverified_required"]
    assert rubric["eligible"]
    grade = rc.grade(rc.quality(fund, {}), rubric)
    assert grade["available"]
    assert grade["score"] == pytest.approx(rubric["score_percent"]/100)
    gate = mc.financials_gate(fund)
    assert gate["score"] == pytest.approx(rubric["score_percent"]/10,abs=.05)

def test_spac_not_presented_as_etf():
    p = vr.profile("SYNTH", {"issuer_profile":{"sic_description":"Blank checks"}})
    assert p["kind"] == "unsupported"
    assert all(role == "na" for role, reason in vr.roles(p).values())


def test_pre_industry_cached_scorecard_cannot_pass():
    fund = fe.score_fundamentals(_raw())
    fund.pop("industry_rubric")
    fund["scorecard_version"] = "2026-12-17.2"
    assert mc.financials_gate(fund)["passed"] is not True


def test_interest_expense_tags_match_between_the_engine_and_the_evidence_check():
    """A filer that tags gross interest as InterestExpenseDebt must not lose its grade to a tag-list mismatch."""
    import industry_rubric as rubric
    import wealth_sec_evidence as evidence
    engine = set(rubric.EXTRA_TAGS["interest_expense"])
    verifier = set(evidence.FACT_TAGS["interest_expense"])
    for tag in ("InterestExpenseDebt", "InterestAndDebtExpense", "InterestExpenseLongTermDebt"):
        assert tag in engine
    assert "InterestIncomeExpenseNet" not in engine and "InterestIncomeExpenseNonoperatingNet" not in engine
    if verifier is not None:
        assert {"InterestExpenseDebt", "InterestAndDebtExpense"} <= verifier
