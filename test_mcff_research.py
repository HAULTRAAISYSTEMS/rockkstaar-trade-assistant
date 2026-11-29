"""AI research run for M.C.F.F.: one web-search call grades all three gates."""
from types import SimpleNamespace as NS

import mcff_research as mr
import wealth_mcff

M = {"company": "NVIDIA", "sector": "Technology",
     "evaluation": {"gates": {"financials": {"evidence": [{"label": "Gross margin", "value": "74.9%"}]}}},
     "drafts": {"moat": {"available": True, "score": 8.0, "signals": [{"text": "Gross margin 71.1% (FY to Jan 2026)"}]}}}

ANSWER = ('{"moat": {"score": 9.2, "evidence": "Moat e", "risks": "r", "confidence": "high", "check": ["10-K Item 1A"]},'
          ' "ceo": {"score": 8, "evidence": "c", "risks": "r", "confidence": "bogus", "check": []},'
          ' "future": {"score": "x"}, "notes": ["74.9% is last 12 months; 71.1% is FY26"]}')


def content():
    return [NS(type="server_tool_use"),
            NS(type="web_search_tool_result", content=[NS(url="https://investor.nvidia.com/q4", title="Q4 FY26 results"),
                                                      NS(url="https://investor.nvidia.com/q4", title="dup")]),
            NS(type="text", text="Here you go:\n" + ANSWER)]


def test_parse_grades_cites_and_drops_bad_gates():
    r = mr.parse(content())
    assert r["ok"] and set(r["drafts"]) == {"moat", "ceo"}           # future had no numeric score
    assert r["drafts"]["moat"]["score"] == 9.0                       # half-point steps
    assert r["drafts"]["ceo"]["confidence"] == "low"                 # unknown confidence → low
    assert r["sources"] == [{"label": "Q4 FY26 results", "url": "https://investor.nvidia.com/q4"}]
    assert r["drafts"]["moat"]["sources"] == r["sources"]
    assert "last 12 months" in r["notes"][0]


def test_prompt_carries_app_data_and_drafts():
    p = mr.prompt("NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS)
    assert "Gross margin: 74.9%" in p and "71.1% (FY to Jan 2026)" in p and "web search" in p


def test_run_uses_web_search_tool():
    seen = {}

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                seen.update(kw)
                return NS(content=content())
    r = mr.run(Client, "m", "NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS)
    assert r["ok"] and seen["tools"][0]["type"].startswith("web_search")


def test_unreadable_answer_is_an_error_not_a_grade():
    r = mr.parse([NS(type="text", text="sorry")])
    assert not r["ok"] and r["error"]


def test_cost_is_tokens_plus_searches_at_model_price():
    u = NS(input_tokens=200_000, output_tokens=8_000, cache_read_input_tokens=0, cache_creation_input_tokens=0,
           server_tool_use=NS(web_search_requests=2))
    # Haiku: 0.2M × $0.10 + 0.008M × $0.50 + 2 × $0.01
    assert abs(mr.cost("claude-haiku-5-5", u) - 0.044) < 1e-9
    assert mr.cost("claude-sonnet-5-5", u) > mr.cost("claude-haiku-5-5", u) * 10
    assert mr.cost("m", None) == 0


def test_quick_is_haiku_with_fewer_searches():
    assert mr.DEPTHS["quick"]["model"] == "claude-haiku-5-5" and mr.DEPTHS["deep"]["model"] == "claude-sonnet-5-5"
    assert mr.DEPTHS["quick"]["searches"] < mr.DEPTHS["deep"]["searches"] <= mr.MAX_SEARCHES
    seen = {}

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                seen.update(kw)
                return NS(content=content(), usage=NS(input_tokens=100_000, output_tokens=2_000,
                                                      server_tool_use=NS(web_search_requests=2)))
    r = mr.run(Client, "claude-haiku-5-5", "NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS, searches=2)
    assert seen["tools"][0]["max_uses"] == 2 and r["model"] == "claude-haiku-5-5" and 0 < r["cost"] < 0.05


def test_list_answers_become_paragraphs():
    assert mr.prose(["ROIC held 22-28%.", " Buybacks beat dilution. "]) == "ROIC held 22-28%. Buybacks beat dilution."
    assert mr.prose(None) == "" and mr.prose("Plain.") == "Plain."
    raw = '{"moat": {"score": 8, "evidence": ["A.", "B."], "risks": ["R."], "confidence": "high"}}'
    r = mr.parse([NS(type="text", text=raw)])
    assert r["drafts"]["moat"]["evidence"] == "A. B." and r["drafts"]["moat"]["risks"] == "R."


def test_fair_price_bar_scale_covers_the_fair_band():
    panel = open("templates/_mcff_panel.html", encoding="utf-8").read()
    assert "Math.max(...pts, F.fair * 1.15)" in panel and "Math.min(100, Math.max(0," in panel
    assert "function plain(t)" in panel and "plain(r.evidence)" in panel
