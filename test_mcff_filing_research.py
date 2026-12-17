from datetime import date, timedelta
from unittest.mock import patch
from types import SimpleNamespace as NS

import mcff_filing_research as f
import mcff_research as mr
import mcff_intelligence as mi
import wealth_mcff as wm
from test_mcff_research import Seq

DAY = (date.today()-timedelta(days=25)).isoformat()
URL = "https://www.sec.gov/Archives/edgar/data/42/000000004226000001/annual.htm"
PROXY = URL.replace("000001/annual", "000002/proxy")
QUOTE = "The chief executive officer is responsible for capital allocation and strategic execution."
BODY = ("<html><body><script>fake ownership text</script><p>Company annual report.</p><p>" +
        QUOTE + "</p><p>Our executive compensation includes performance incentives and equity awards. "
        "The board oversees succession and beneficial ownership disclosures.</p></body></html>").encode()
DOC = dict(url=URL, label="Annual", form="10-K", filed=DAY)
CTX = {"issuer_cik":"42", "documents":[DOC, dict(DOC,url=PROXY, label="Proxy",form="DEF 14A")]}
M = {"evaluation":{"gates":{"financials":{"research_context":CTX}}}}

def grade(url=URL, quote=QUOTE, day=DAY):
    return {"ceo":{"score":8,"evidence":"Executive leadership disclosures.", "risks":"Execution risk.",
            "confidence":"medium", "criteria":[{"key":k,"points":2,"claim":"Leadership responsibilities documented by issuer.",
            "source_date":day,"source_urls":[url],"source_quote":quote} for k in mi.CRITERIA["ceo"]]}}


def test_actual_issuer_retrieval_selects_annual_proxy_and_rejects_other_issuers():
    ctx = {"issuer_cik":"42", "documents":[*CTX["documents"],dict(DOC,url=URL.replace("/42/","/99/")),
            dict(DOC,url="https://evil.example/annual.htm"),dict(DOC,url=URL.replace("annual.htm","annual-index.htm"))]}
    seen=[]
    docs=f.collect(ctx,["ceo"],download=lambda url:(seen.append(url) or BODY))
    assert seen==[URL,PROXY] and len(docs)==2
    assert QUOTE in docs[0]["text"] and "fake ownership text" not in docs[0]["text"]
    assert len(docs[0]["text"])<=f.MAX_EXCERPT


def test_exact_quotes_only_from_correct_url_and_filing_date():
    docs=[dict(DOC,text=QUOTE)]
    for raw in (grade(quote="This invented sentence about ownership contains enough words to look plausible."),
                grade(url=PROXY),grade(day="2020-01-01")):
        result=f.validate_quotes(raw,docs,["ceo"])
        assert all(c["points"] is None and not c["source_urls"] for c in result["ceo"]["criteria"])
    assert all(c["points"]==2 for c in f.validate_quotes(grade(),docs,["ceo"])["ceo"]["criteria"])


def test_filing_path_completes_without_any_web_search():
    c=Seq(NS(content=[NS(type="tool_use",input=grade())]))
    with patch.object(f,"collect",return_value=[dict(DOC,text=QUOTE)]):
        out=mr.run(c,"claude-haiku-5-5","EX",M,wm.GATE_LABELS,wm.GATE_PROMPTS,gates=["ceo"])
    assert len(c.calls)==1 and c.calls[0]["tools"][0]["name"]=="submit_grades"
    d=out["drafts"]["ceo"]
    assert d["criteria_covered"]==4 and d["criteria_score"]==8
    assert d["criteria"][0]["source_quote"]==QUOTE
    assert d["confidence"]=="medium"


def test_partial_direct_filing_survives_search_exhaustion():
    raw=grade(); raw["ceo"]["criteria"]=raw["ceo"]["criteria"][:1]
    c=Seq(NS(content=[NS(type="tool_use",input=raw)]),
          NS(content=[NS(type="server_tool_use")],stop_reason="max_tokens"))
    with patch.object(f,"collect",return_value=[dict(DOC,text=QUOTE)]):
        out=mr.run(c,"claude-haiku-5-5","EX",M,wm.GATE_LABELS,wm.GATE_PROMPTS,gates=["ceo"])
    assert out["drafts"]["ceo"]["criteria_covered"]==1
    assert out["drafts"]["ceo"]["confidence"]=="low"
    assert len(c.calls)==2 and c.calls[1]["tools"][0]["type"].startswith("web_search")


def test_archive_failure_falls_back_without_false_citations():
    def fail(url):
        raise ValueError("403")
    assert not f.collect(CTX,["ceo"],download=fail)
    c=Seq(NS(content=[NS(type="server_tool_use")],stop_reason="max_tokens"))
    with patch.object(f,"collect",return_value=[]):
        out=mr.run(c,"claude-haiku-5-5","EX",M,wm.GATE_LABELS,wm.GATE_PROMPTS,gates=["ceo"])
    assert not out["ok"] and not out["sources"]
