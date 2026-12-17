"""Phase 2. Reproducible statements, without quotes, credentials or live providers."""
from copy import deepcopy
from datetime import date, timedelta
from unittest.mock import patch

import pytest

import financial_evidence as ev
import finnhub_annual as fh
from finnhub_ttm import compute_ttm
import fundamentals_engine as fe
import mcff_drafts as drafts
import mcff_history
import wealth_mcff as mc
from test_edgar_pipeline import _Resp, facts
from test_fmp_foreign_filer import _fmp, _fake, BS, CF
from test_fundamentals_units import _raw, _row
from test_ttm_periods import four_quarters
from wealth_advanced_financials import derive_metrics
from wealth_financial_contract import normalize_financial_contract
from wealth_sec_dashboard import build_dashboard
from wealth_sec_evidence import normalize_facts, issuer_cik
from wealth_sec_explanations import compare_periods

AS_OF = date(2026, 10, 15)
CONTEXT = {"ticker": "EX", "cik": "42", "retrieved_at": "2026-10-01T01:00:00Z"}
ITEM = {"value": 100, "unit": "USD", "period_end": "2026-06-30", "start": "2025-07-01",
        "filed": "2026-08-31", "form": "10-K", "tag": "Revenues", "accession": "A",
        "accounting_basis": "US-GAAP", "adjustment": "reported"}


def obs(source="SEC", **kw):
    return ev.fact(CONTEXT, "revenue", dict(ITEM, **kw), source)


@pytest.mark.parametrize("value", [0.0, -0.8, 0.8, 1.5, 75, 125])
def test_point_units_independent_of_magnitude(value):
    fund = dict(roe=value, roic=value, insider_pct=value)
    assert drafts._roe(fund) == pytest.approx(value / 100)
    assert mcff_history.metrics(fund)["values"]["roic"] == pytest.approx(value / 100)
    assert mcff_history.metrics({"history": [{"ratio_unit": "ratio", "roic_num": value}]})["values"]["roic"] == value
    assert drafts._roe(dict(fund, metric_units={"roe": "ratio"})) == value
    assert drafts._roe(dict(fund, metric_units={"roe": "USD"})) is None


def test_small_ownership_and_returns_do_not_earn_full_draft_points():
    fund = {"insider_pct": 0.8, "roic": 1.2, "history": [
        {"year_offset": i, "revenue_num": 100 - i, "gross_margin_num": .65} for i in range(3)]}
    for gate, word in ((drafts.ceo, "Insiders own 0.8%"), (drafts.moat, "capital 1.2%")):
        assert any(word in s["text"] and s["pts"] == 0 for s in gate(fund)["signals"])


def test_no_gap_compression_or_shifted_labels():
    fund = {"history": [
        {"year_offset": 0, "period_end": "2026-06-30", "revenue_num": 121},
        {"year_offset": 2, "period_end": "2024-06-30", "revenue_num": 100}]}
    assert mc.latest_growth(fund) == {}
    assert mcff_history.metrics(fund)["values"]["revenue_growth"] is None
    assert drafts._series(fund, "revenue_num") == [121]
    assert mc.history_growth(fund)["revenue"]["cagr"] == pytest.approx(.10)
    fund["history"].insert(1, {"year_offset": 1, "period_end": "2025-06-30", "revenue_num": None})
    assert mc.latest_growth(fund) == {}
    fund["history"][1]["period_end"] = "2024-06-30"
    assert mc.history_growth(fund) == {}


def test_53_weeks_and_missing_latest():
    fund = {"history": [{"period_end": "2026-01-03", "revenue_num": 120},
                        {"period_end": "2024-12-28", "revenue_num": 100}]}
    assert mc.latest_growth(fund)["revenue"] == pytest.approx(.20)
    fund["history"][0]["revenue_num"] = None
    assert drafts._series(fund, "revenue_num") == []


def test_missing_goodwill_and_revenue_gaps_are_not_passes():
    raw = _raw(goodwill=[None], intangible_assets=[0], revenue=[5, 4, 3, 2],
               fiscal_period_ends=["2026-06-30", "2024-06-30", "2023-06-30", "2022-06-30"])
    card = fe.score_fundamentals(raw)
    assert _row(card, "goodwill_ratio")["passed"] is None
    assert _row(card, "revenue_growth")["passed"] is None
    assert _row(fe.score_fundamentals(dict(raw, goodwill=[0])), "goodwill_ratio")["passed"] is True


def test_annual_cash_conversion_and_red_flag_ignore_opposite_ttm_result():
    raw = _raw(currency="USD", fiscal_period_ends=["2026-06-30"], _ttm_metrics={
        "fcf_ttm_usd": -100, "sources": {"fcf": "finnhub_metric"}, "period_end": "2026-09-30"})
    card = fe.score_fundamentals(raw)
    assert _row(card, "fcf_positive")["passed"] is False
    row = _row(card, "fcf_vs_net_income")
    assert row["passed"] is True and row["metadata"]["period_end"] == "2026-06-30"
    assert row["metadata"]["raw_value"] == {"fcf": 350, "net_income": 300}
    assert "income_positive_fcf_negative" not in {f["key"] for f in card["red_flags"]}


def test_liquidity_has_its_own_period_and_scorecard_points_survive():
    card = fe.score_fundamentals(_raw(revenue=[100, 90], short_term_debt=[None, 10],
                                     cash=[12, 15], balance_period_ends=["2026-06-30", "2025-06-30"]))
    gate = mc.financials_gate(card)
    rows = {r["key"]: r for r in gate["evidence"]}
    assert rows["cash_covers_debt"]["metadata"]["period_end"] == "2025-06-30"
    assert rows["revenue_growth"]["passed"] == "partial"
    assert 0 < rows["revenue_growth"]["earned"] < rows["revenue_growth"]["avail"]
    assert gate["unscored"][0]["status"] == "MISSING"


def test_fmp_exact_currency_dates_and_missing_cash_year():
    def fake(endpoint, params=None, ticker=""):
        if ticker == "000660.KS":
            if endpoint == "balance-sheet-statement":
                return [dict(BS[1], totalAssets=7), dict(BS[0], reportedCurrency="USD")]
            if endpoint == "cash-flow-statement":
                return [CF[2], dict(CF[0], operatingCashFlow=0)]
        return _fake(endpoint, params, ticker)
    raw = _fmp(fake)
    assert raw["total_assets"] == [None, 7, None, None]
    assert raw["operating_cash_flow"] == [0, None, 60e12, None]
    assert raw["_observations"][0]["statement_symbol"] == "000660.KS"


def test_undated_or_duplicate_vendor_rows_cannot_fill_years():
    row = {"date": "2025-06-30", "revenue": 5}
    assert ev.statement_index([{}, row, dict(row, revenue=7)], "EX") == {"2025-06-30": {}}
    assert ev.statement_index([dict(row, period="Q4"), dict(row, symbol="ZZ")], "EX") == {}


def test_yahoo_reindexes_by_fiscal_close():
    import pandas as pd
    frame = pd.DataFrame([[2, 1]], columns=["2023-06-30", "2025-06-30"])
    aligned = ev.align_frame(frame, ["2025-06-30", "2024-06-30", "2023-06-30"])
    assert aligned.iloc[0, 0] == 1 and pd.isna(aligned.iloc[0, 1]) and aligned.iloc[0, 2] == 2


@pytest.mark.parametrize("change", [dict(unit="TWD"), dict(cik="88"), dict(start="2026-04-01"),
                                    dict(accounting_basis="IFRS"), dict(adjustment="adjusted")])
def test_incompatible_observations_cannot_vote(change):
    check = ev.reconcile([obs("FMP", value=10, **change), obs()], today=AS_OF)
    assert check["status"] == "VERIFIED" and check["comparisons"][0]["excluded"]


def test_priority_scaling_zero_drift_amendments_and_staleness():
    rows = [obs("Yahoo", value=.1, multiplier=1000), obs("FMP", value=99), obs("Finnhub", value=98), obs()]
    check = ev.reconcile(rows, today=AS_OF)
    assert check["selected"]["source"] == "SEC" and all(r["agrees"] for r in check["comparisons"])
    assert ev.reconcile([obs(), obs("Finnhub", value=0)], today=AS_OF)["status"] == "CONFLICTING"
    assert ev.reconcile([obs()], today=date(2028, 1, 1))["status"] == "STALE"
    assert ev.reconcile([obs(filed=None)], today=AS_OF)["status"] == "ESTIMATED"
    assert ev.reconcile([obs(value=float("nan"))], today=AS_OF)["status"] == "MISSING"
    assert ev.reconcile([], applicable=False)["status"] == "N/A"


def test_adr_and_split_basis_must_be_explicit():
    context = dict(CONTEXT, security_type="ADR", statement_symbol="EX.HOME")
    r = ev.fact(context, "diluted_eps", dict(ITEM, unit="USD/shares", tag="EarningsPerShareDiluted"), "SEC")
    assert not ev.reconcile([r], today=AS_OF)["eligible"]
    r.update(share_basis="ordinary", adr_ratio=2, split_basis="2026-01-01")
    assert ev.reconcile([r], today=AS_OF)["eligible"]
    assert ev.mismatch(r, dict(r, split_basis="2025-01-01")) == "split_basis"
    assert not ev.reconcile([dict(r, security_type="ETF")], today=AS_OF)["eligible"]


def test_sec_dashboard_and_explanations_share_duration_as_of_and_revision():
    rows = [dict(ITEM, form="10-Q", start="2026-01-01"), dict(ITEM, form="10-Q", start="2026-04-01", value=40),
            dict(ITEM, form="10-Q/A", start="2026-04-01", value=42, filed="2026-09-30"),
            dict(ITEM, form="10-Q/A", start="2026-04-01", value=43, filed="2026-11-01"),
            dict(ITEM, form="10-Q", start="2026-01-01", period_end="2026-03-31", filed="2026-05-01", value=30)]
    f = {"revenue": rows}
    dashboard = build_dashboard({"facts": f}, today=AS_OF)["metrics"]["revenue"]
    explanation = compare_periods(f, today=AS_OF)["revenue"]
    assert dashboard["latest"] == explanation["latest"]
    assert dashboard["latest"]["value"] == 42 and explanation["change_pct"] == 40


def test_ytd_cash_subtraction_preserves_inputs_and_does_not_adjust_eps():
    q1 = dict(ITEM, form="10-Q", period_end="2026-03-31", start="2026-01-01", filed="2026-05-12", value=30)
    ytd = dict(ITEM, form="10-Q", start="2026-01-01", value=70, accession="B")
    view = build_dashboard({"facts": {"operating_cash_flow": [ytd, q1], "diluted_eps": [ytd, q1]}}, today=AS_OF)
    q = view["metrics"]["operating_cash_flow"]["latest"]
    assert q["value"] == 40 and q["start"] == "2026-04-01" and len(q["inputs"]) == 2
    assert view["metrics"]["diluted_eps"]["latest"]["value"] == 70
    contract = normalize_financial_contract(dict(CONTEXT, ok=True, dashboard=view), today=AS_OF)
    assert contract["metrics"]["operating_cash_flow"]["evidence_status"] == "DERIVED"


def test_ifrs_facts_and_cached_issuer_directory(monkeypatch):
    monkeypatch.setattr(fe, "_edgar_tickers_cache", {"x": {"ticker": "EX", "cik_str": 42}})
    assert issuer_cik("EX") == "0000000042" and issuer_cik("UNLISTED") is None
    x = {"form": "20-F", "filed": ITEM["filed"], "end": ITEM["period_end"],
         "start": ITEM["start"], "val": 80, "accn": "A"}
    rows = normalize_facts({"facts": {"ifrs-full": {"Revenue": {"units": {"TWD": [x]}}}}}, today=AS_OF)
    assert rows["revenue"][0]["accounting_basis"] == "IFRS"
    assert rows["revenue"][0]["unit"] == "TWD"
    inputs = {"revenue": dict(ITEM, status="reported", period_start=ITEM["start"]),
              "gross_profit": dict(ITEM, status="reported", period_start=ITEM["start"], unit="TWD")}
    assert derive_metrics({"metrics": inputs})["gross_margin_pct"]["value"] is None


def test_ttm_cannot_have_overlap_or_mixed_cash_currency():
    qs = four_quarters()
    qs[0]["startDate"] = "2025-12-30"
    assert compute_ttm(qs)["ttm_fcf"] is None
    qs = four_quarters()
    qs[1]["report"]["cf"][0]["unit"] = "KRW"
    assert compute_ttm(qs)["ttm_fcf"] is None


@pytest.fixture
def sec_raw(monkeypatch):
    class AsOf(date):
        @classmethod
        def today(cls):
            return AS_OF

    monkeypatch.setattr(ev, "date", AsOf)
    monkeypatch.setattr(ev, "now", lambda: CONTEXT["retrieved_at"])
    monkeypatch.setenv("MCFF_EVIDENCE_MODE", "shadow")
    payload = facts()
    payload["cik"] = 42
    for tag in payload["facts"]["us-gaap"].values():
        for entries in tag["units"].values():
            for item in entries:
                item["filed"] = (date.fromisoformat(item["end"]) + timedelta(days=60)).isoformat()
    with patch.object(fe, "_edgar_cik", return_value=("0000000042", "Example")), \
         patch.object(fe._req_module, "get", return_value=_Resp(payload)):
        return fe.fetch_fundamentals_edgar("EX")


def test_live_provider_conflict_never_substitutes_or_authorizes(monkeypatch, sec_raw):
    raw = sec_raw
    report = {"form": "10-K", "cik": 42, "startDate": "2025-07-01", "endDate": "2026-06-30",
              "accessNumber": "a-0", "filedDate": "2026-08-29", "report": {"ic": [
                  {"concept": "us-gaap_Revenues", "value": 0, "unit": "USD"}]}}
    fh.cross_check(raw, [report])
    assert raw["revenue"][0] == 13579e6
    card = fe.score_fundamentals(raw)
    gate = mc.financials_gate(card, fetched_at=date.today().isoformat())
    assert gate["reconciliation"]["conflicts"] == ["revenue@2026-06-30"]
    assert "gross_margin" in gate["reconciliation"]["blocked_rows"]
    assert gate["passed"] is None and gate["confidence"] == "low"
    assert mc.evaluate({}, gate, price=1, value_zone=None)["gates"]["financials"]["passed"] is None
    assert mc.financials_gate(dict(card, red_flags=["Restatement"]))["passed"] is False
    monkeypatch.setenv("MCFF_EVIDENCE_MODE", "legacy")
    assert mc.financials_gate(card)["reconciliation"] is None


def test_fetch_time_is_neither_approval_basis_nor_filing_date(monkeypatch, sec_raw):
    card = fe.score_fundamentals(sec_raw)
    gate = mc.financials_gate(card, fetched_at="2026-12-12")
    assert gate["latest_filing"] == "2026-08-29" and gate["latest_period_end"] == "2026-06-30"
    changed = deepcopy(card)
    item = changed["reconciliation"]["metrics"]["revenue@2026-06-30"]["selected"]
    item["retrieved_at"] = "2026-12-14"
    assert mc.financials_gate(changed, fetched_at="2026-12-15")["basis"] == gate["basis"]
    item["accession"] = "new"
    assert mc.financials_gate(changed)["basis"] != gate["basis"]
    monkeypatch.setenv("MCFF_EVIDENCE_MODE", "strict")
    assert mc.financials_gate(card)["passed"] is None
    assert mc.financials_gate(dict(card, reconciliation=None))["passed"] is None


def test_foreign_issuer_mismatch_and_basic_eps_are_not_substitutes():
    with patch.object(fe, "_edgar_cik", return_value=("0000000042", "Example")), \
         patch.object(fe._req_module, "get", return_value=_Resp(dict(facts(), cik=43))):
        assert fe.fetch_fundamentals_edgar("EX") is None
    report = {"form": "10-K", "endDate": "2026-06-30", "report": {"ic": [
        {"concept": "EarningsPerShareBasic", "value": 10}]}}
    assert fh.parse_annual_reports([report]) == {}
    assert fh.parse_annual_reports([dict(report, form="10-Q")]) == {}


def test_predecessor_filer_number_counts_as_the_same_company():
    """Marvell moved from Bermuda to Delaware in 2021: older years sit under the old filer number."""
    old, new = "1058057", "1835632"
    assert ev.cik_id(old) == ev.cik_id(new) == "0001835632"
    assert ev.cik_id("42") == "0000000042"                         # everyone else is untouched
    ctx = dict(CONTEXT, cik=new)
    past = ev.fact(ctx, "revenue", dict(ITEM, cik=old), "FMP")
    now = ev.fact(ctx, "revenue", dict(ITEM, cik=new), "SEC")
    check = ev.reconcile([past, now], today=AS_OF)
    assert check["status"] == "VERIFIED" and not any(c.get("excluded") for c in check["comparisons"])


def test_a_different_company_is_still_rejected():
    ctx = dict(CONTEXT, cik="1835632")
    other = ev.fact(ctx, "revenue", dict(ITEM, cik="1058058"), "FMP")
    check = ev.reconcile([other, ev.fact(ctx, "revenue", dict(ITEM, cik="1835632"), "SEC")], today=AS_OF)
    assert check["comparisons"][0]["excluded"]


def test_blocked_rows_say_why_on_the_card():
    import report_card as rc
    rubric = {"version": 1, "eligible": False, "score_percent": 80, "coverage": .9, "missing_required": [],
              "unverified_required": [], "kind": "operating", "blocked_rows": ["retained_earnings_growth"],
              "blocked_reasons": {"retained_earnings_growth": "retained earnings for 2020-02-01: different issuer, listing or currency"}}
    out = rc.grade([{"key": "retained_earnings_growth", "label": "Retained earnings growing"}], rubric)
    assert out["letter"] == "—" and out["provisional_letter"] is None
    assert "Retained earnings growing (retained earnings for 2020-02-01: different issuer" in out["text"]
