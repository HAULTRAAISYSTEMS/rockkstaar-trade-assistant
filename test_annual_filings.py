"""Annual financial strength follows the filing index, even with a warm scorecard."""
from datetime import date
import json
from pathlib import Path

import pytest

import annual_filings as annual
import filing_signals
import fundamentals_engine as fe
import thesis_intel as ti

REPORT = {"cik": "0000000123", "period_end": "2025-09-27", "form": "10-K",
          "filed": "2025-11-01", "accession": "0000000123-25-000001",
          "url": "https://www.sec.gov/Archives/edgar/data/123/000000012325000001/abc.htm"}


@pytest.mark.parametrize("form", ["10-K", "20-F", "40-F"])
def test_index_uses_period_then_filed_even_outside_signals_window(form):
    recent = {"form": ["10-Q", form + "/A", form, form + "/A", form],
              "reportDate": ["2025-12-31", "2024-09-28", "2025-09-27", "2025-09-27", "2026-09-26"],
              "filingDate": ["2026-02-01", "2026-01-02", "2025-11-01", "2025-11-08", "2026-10-31"],
              "accessionNumber": ["q", "old", "current", "amend", "future"]}
    signals = filing_signals.extract_signals({"filings": {"recent": recent}},
                                              today=date(2026, 2, 4), lookback_days=10)
    assert [r["accession"] for r in signals["annual_reports"]] == ["amend", "current"]
    assert signals["latest_financial_report"]["form"] == "10-Q"


def _fact(val, **kwargs):
    return dict({"start": "2024-09-29", "end": REPORT["period_end"], "filed": REPORT["filed"],
                 "form": REPORT["form"], "accn": REPORT["accession"], "val": val}, **kwargs)


def _facts():
    return {"ifrs-full": {
        "RevenueFromContractsWithCustomers": {"units": {"USD": [_fact(123)],
            "TWD": [_fact(100), _fact(10, start="2025-07-01"),
                    _fact(80, start="2023-10-01", end="2024-09-28"),
                    _fact(900, form="10-Q", accn="q"), _fact(66, form="10-K/A", accn="old",
                        start="2023-10-01", end="2024-09-28", filed="2025-12-01")]}},
        "GrossProfit": {"units": {"TWD": [_fact(70), _fact(98, accn="unrelated", filed="2025-12-02")]}},
        "ProfitLoss": {"units": {"USD": [_fact(23)]}},
        "CashFlowsFromUsedInOperatingActivities": {"units": {"TWD": [_fact(40)]}},
        "PurchaseOfPropertyPlantAndEquipment": {"units": {"TWD": [_fact(10)]}}}}


def test_stale_cache_upgraded_without_mutating_it(monkeypatch):
    statement = annual.from_companyfacts(_facts(), "TWD")
    monkeypatch.setattr(filing_signals, "fetch_filing_signals", lambda _: {"annual_reports": [REPORT]})
    monkeypatch.setattr(fe, "fetch_fundamentals_edgar", lambda _: {"annual_statement": statement})
    old = {"business_history": [{"period_end": "2024-09-28", "revenue": 200}],
           "capital": {"equity": 15, "cash": 15, "debt": 1}}
    panel = ti.financial_strength(annual.for_thesis("EX", old))
    assert panel["period"] == REPORT["period_end"] and panel["report"]["url"] == REPORT["url"]
    assert not panel["warning"] and panel["metrics"]["fcf"] == 30
    assert panel["metrics"]["gross_margin"] == .7 and panel["metrics"]["revenue_growth"] == .25
    assert panel["rows"][3]["value"] == panel["rows"][5]["value"] == "—"
    assert old["business_history"][0]["revenue"] == 200


def test_matching_accession_reuses_cache_but_amendment_replaces_it(monkeypatch):
    facts = _facts()
    old = annual.from_companyfacts(facts, "TWD")
    reports = [REPORT]
    monkeypatch.setattr(filing_signals, "fetch_filing_signals", lambda _: {"annual_reports": reports})
    monkeypatch.setattr(fe, "fetch_fundamentals_edgar", lambda _: pytest.fail("already current"))
    assert not annual.for_thesis("EX", {"annual_statement": old}).get("annual_warning")
    reports.insert(0, dict(REPORT, form="10-K/A", accession="amend", filed="2025-11-05"))
    facts["ifrs-full"]["RevenueFromContractsWithCustomers"]["units"]["TWD"].append(
        _fact(110, form="10-K/A", accn="amend", filed="2025-11-05"))
    new = annual.from_companyfacts(facts, "TWD")
    monkeypatch.setattr(fe, "fetch_fundamentals_edgar", lambda _: {"annual_statement": new})
    result = annual.for_thesis("EX", {"annual_statement": old})
    assert result["annual_report"]["form"] == "10-K/A"
    assert result["business_history"][0]["revenue"] == 110
    assert result["business_history"][0]["gross_profit"] is None


def test_gap_visible_no_unverified_tripwires(monkeypatch):
    reports = [REPORT]
    monkeypatch.setattr(filing_signals, "fetch_filing_signals", lambda _: {"annual_reports": reports})
    monkeypatch.setattr(fe, "fetch_fundamentals_edgar", lambda _: None)
    monkeypatch.setattr(annual, "_direct", lambda *args: None)
    old = {"business_history": [{"period_end": "2024-09-28", "revenue": 10, "gross_profit": 4},
                                {"period_end": "2022-09-28", "revenue": 8}]}
    panel = ti.financial_strength(annual.for_thesis("EX", old))
    assert panel["period"] == "2024-09-28" and "2025-09-27" in panel["warning"]
    assert panel["metrics"]["revenue_growth"] is None
    assert ti.tripwires(panel)[0]["status"] == "unchecked"
    reports.clear()
    assert "Could not verify" in annual.for_thesis("EX", old)["annual_warning"]


def test_tsm_dated_evidence_only_current_for_matching_report(monkeypatch):
    saved = json.loads(Path(annual.__file__).with_name("tsm_annual_facts.json").read_text())
    reports = [saved["report"]]
    monkeypatch.setattr(filing_signals, "fetch_filing_signals", lambda _: {"annual_reports": reports})
    monkeypatch.setattr(fe, "fetch_fundamentals_edgar", lambda _: None)
    monkeypatch.setattr(annual, "_direct", lambda *args: None)
    panel = ti.financial_strength(annual.for_thesis("TSM", {}))
    assert panel["rows"][0]["value"] == "NT$3,809.1B" and not panel["warning"]
    assert panel["metrics"]["fcf"] == 1002565100000
    assert panel["period"] == "2025-12-31" and panel["report"]["form"] == "20-F"
    reports[0] = dict(reports[0], period_end="2026-12-31", accession="new")
    assert "2026-12-31" in annual.for_thesis("TSM", {})["annual_warning"]


def test_direct_xbrl_requires_matching_issuer_cover_currency_and_consolidated_context():
    body = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:d="http://xbrl.sec.gov/dei/2025"
        xmlns:g="http://fasb.org/us-gaap/2025">
        <context id="a"><entity><identifier>123</identifier></entity>
        <period><startDate>2024-09-29</startDate><endDate>2025-09-27</endDate></period></context>
        <context id="b"><entity><identifier>123</identifier><segment/></entity>
        <period><startDate>2024-09-29</startDate><endDate>2025-09-27</endDate></period></context>
        <unit id="u"><measure>iso4217:USD</measure></unit>
        <d:DocumentType contextRef="a">10-K</d:DocumentType>
        <d:DocumentPeriodEndDate contextRef="a">2025-09-27</d:DocumentPeriodEndDate>
        <g:Revenues contextRef="a" unitRef="u">100</g:Revenues>
        <g:Revenues contextRef="b" unitRef="u">65</g:Revenues></xbrl>"""
    assert annual.read_instance(body, REPORT, "USD")["years"][0]["revenue"] == 100
    assert not annual.read_instance(body, REPORT, "CAD")
    assert not annual.read_instance(body, dict(REPORT, cik="321"), "USD")
    assert not annual.read_instance(body, dict(REPORT, period_end="2025-09-28"), "USD")
    assert not annual.read_instance(body, dict(REPORT, form="20-F"), "USD")
