"""Source matching, period identification, and independent-gate regression tests."""
from datetime import date, timedelta
from types import SimpleNamespace as NS
import json

import mcff_intelligence as mi
import mcff_research as mr
import research_monitor as rm
import wealth_mcff

TODAY = date.today()
FILED = (TODAY - timedelta(days=30)).isoformat()
END = (TODAY - timedelta(days=60)).isoformat()
URL = "https://www.sec.gov/Archives/edgar/data/42/000000004226000001/proxy.htm"
OTHER = "https://www.sec.gov/Archives/edgar/data/42/000000004226000002/annual.htm"


def source(url=URL):
    return {"url": url, "label": "Filing"}


def criteria(gate):
    return [{"key": k, "claim": "Named management disclosed a specific outcome in the report.",
             "points": 2, "source_date": FILED, "source_urls": [URL]} for k in mi.CRITERIA[gate]]


def draft(c=None):
    return {"score": 9.5, "evidence": "Independent research notes.", "risks": "Risk remains.",
            "confidence": "high", "criteria": c or []}


def test_complete_criteria_score_is_deterministic_not_model_overall_score():
    d = draft(criteria("ceo"))
    r = mi.attach("ceo", d, d, [source(), source(OTHER)])
    assert r["criteria_covered"] == 4 and r["criteria_score"] == r["score"] == 8
    assert r["sources"] == [source()] and r["confidence"] == "medium"
    assert not wealth_mcff.judged_gate("ceo", dict(r, origin="ai_draft"))["counted"]


def test_partial_duplicate_future_date_and_invented_sources_are_not_grades():
    c = criteria("future")
    c[0]["source_urls"] = ["https://example.org/invented"]
    c[1]["source_date"] = (TODAY + timedelta(days=1)).isoformat()
    c.append(c[2].copy())
    c[3]["points"] = 0  # valid researched weakness, not missing
    r = mi.attach("future", draft(c), draft(c), [source()])
    assert r["criteria_covered"] == 1 and r["criteria_score"] is None
    assert r["criteria"][-1]["points"] == 0
    assert r["confidence"] == "low"


def test_search_inventory_is_not_reused_as_other_gate_sources():
    d = draft(criteria("ceo"))
    result = mr.parse([NS(type="web_search_tool_result", content=[NS(url=URL,title="Proxy"),
                     NS(url=OTHER,title="Annual"), NS(url="javascript:alert(1)",title="Bad")]),
                     NS(type="text", text=json.dumps({"ceo": d, "moat": draft()}))])
    assert result["drafts"]["ceo"]["criteria_score"] == 8
    assert len(result["sources"]) == 2
    assert len(result["drafts"]["ceo"]["sources"]) == 1
    assert not result["drafts"]["moat"]["sources"]


def test_period_comparison_requires_dates_and_matching_period_kind():
    fund = {"history":[{"period_end":END,"gross_margin_num": .51}],
            "sections":[{"rows":[{"key":"gross_margin","value":"52.5%",
            "metadata":{"period_end":FILED,"period_kind":"TTM","evidence_status":"ESTIMATED"}}]}]}
    assert mi.metric_context(fund)[0]["relation"] == "different_periods"
    row = fund["sections"][0]["rows"][0]
    row["metadata"].update(period_kind="FY", period_end=END)
    assert mi.metric_context(fund)[0]["relation"] == "same_period_difference_review"
    row["value"] = "51.0%"
    assert mi.metric_context(fund)[0]["relation"] == "consistent_display"
    row["metadata"]["period_end"] = None
    assert mi.metric_context(fund)[0]["relation"] == "period_unresolved"
    fund["history"][0]["margins_are_ttm"] = True
    assert not mi.metric_context(fund)


def test_issuer_filing_and_proxy_refs_are_not_claim_citations():
    fund = {"issuer_profile":{"cik":"42"},"filing_signals":{
        "issuer_profile":{"cik":"0000000042","source":"SEC submissions"},
        "governance_reports":[{"form":"DEF 14A","filed":FILED,"url":URL},
                              {"form":"DEF 14A","filed":FILED,"url":URL.replace("/42/","/43/")}],
        "annual_reports":[{"form":"10-K","filed":FILED,"period_end":END,"url":OTHER}]}}
    ctx = mi.context(fund)
    assert len(ctx["documents"]) == 2 and mi.suggested("ceo",ctx)[0]["url"] == URL
    d = mi.attach("ceo",draft(),{},[],ctx)
    assert not d["sources"] and d["review_documents"][0]["status"] == "issuer_filing_index"
    assert d["source_status"] == "unverified_draft" and d["confidence"] == "low"
    fund["issuer_profile"]["cik"] = "43"
    assert not mi.documents(fund)


def test_research_contract_invalidates_cached_drafts():
    fin = {"basis":"same","research_context":{"version":"old"}}
    old = rm.draft_basis(fin,"quick")
    fin["research_context"]["version"] = mi.VERSION
    assert rm.draft_basis(fin,"quick") != old


def test_bad_scores_cannot_be_clamped_into_passing_draft():
    for val in (float("nan"),float("inf"),-1,11,True):
        assert mr._gate(dict(draft(), score=val), ("low","medium","high")) is None


def test_cross_issuer_sec_source_cannot_support_criteria():
    d = draft(criteria("ceo"))
    assert mi.attach("ceo", d, d, [source()], {"issuer_cik":"99"})["criteria_covered"] == 0
    assert mi.attach("ceo", d, d, [source()], {"issuer_cik":"0000000042"})["criteria_covered"] == 4


def test_known_issuer_filing_date_must_match_claim_date():
    d = draft(criteria("ceo"))
    ctx = {"issuer_cik":"42","documents":[dict(source(), filed=FILED, form="DEF 14A")]}
    assert mi.attach("ceo", d, d, [source()], ctx)["criteria"][0]["date_status"] == "matches_issuer_filing_date"
    d["criteria"][0]["source_date"] = END
    r = mi.attach("ceo", d, d, [source()], ctx)
    assert r["criteria"][0]["points"] is None and r["criteria"][0]["date_status"] == "date_mismatch"
    assert r["criteria_covered"] == 3


def test_proxy_documents_are_discovered_from_sec_index():
    from filing_signals import extract_signals
    recent = {"form":["DEF 14A", "10-K"], "filingDate":[FILED, FILED],
              "accessionNumber":["0000000042-26-000001", "0000000042-26-000002"],
              "primaryDocument":["proxy.htm","annual.htm"], "reportDate":["", END], "items":["",""]}
    idx = extract_signals({"filings":{"recent":recent}},cik="0000000042",today=TODAY)
    assert idx["governance_reports"][0]["url"] == URL
    assert mi.documents({"filing_signals":idx})[0]["form"] in ("DEF 14A","10-K")
