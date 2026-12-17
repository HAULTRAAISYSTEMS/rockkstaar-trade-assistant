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
    assert r["drafts"]["moat"]["sources"] == []  # search inventory is not a gate citation
    assert r["drafts"]["moat"]["confidence"] == "low" and r["drafts"]["moat"]["criteria_covered"] == 0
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


def test_mcff_links_to_primary_valuation_without_a_second_fair_price():
    panel = open("templates/_mcff_panel.html", encoding="utf-8").read()
    assert "M.intrinsic" in panel and "Review primary valuation" in panel
    assert "fairCard" not in panel
    assert "function plain(t)" in panel and "plain(r.evidence)" in panel


class Seq:
    """Fake client returning queued responses and recording each request."""
    def __init__(self, *responses):
        self.queue, self.calls = list(responses), []
        outer = self

        class messages:
            @staticmethod
            def create(**kw):
                outer.calls.append(kw)
                return outer.queue.pop(0)
        self.messages = messages


def test_pause_turn_is_continued():
    first = NS(content=[NS(type="server_tool_use")], stop_reason="pause_turn")
    c = Seq(first, NS(content=content(), stop_reason="end_turn"))
    r = mr.run(c, "claude-haiku-5-5", "NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS, searches=2)
    assert r["ok"] and len(c.calls) == 2 and c.calls[1]["messages"][1]["role"] == "assistant"


def test_prose_answer_is_turned_into_grades_by_a_tool_call():
    prose_only = NS(content=[NS(type="web_search_tool_result", content=[NS(url="https://sec.gov/x", title="10-K")]),
                             NS(type="text", text="NVIDIA has a wide moat. I would grade it 9.")], stop_reason="end_turn")
    tool = NS(content=[NS(type="tool_use", input={
        "moat": {"score": 9, "evidence": "Wide moat.", "risks": "China.", "confidence": "high", "check": ["10-K"]},
        "ceo": {"score": 8, "evidence": "Founder-led.", "risks": "Key person.", "confidence": "medium"},
        "future": {"score": 8.5, "evidence": "AI demand.", "risks": "Cycle.", "confidence": "medium"}})])
    c = Seq(prose_only, tool)
    r = mr.run(c, "claude-haiku-5-5", "NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS, searches=2)
    assert r["ok"] and set(r["drafts"]) == {"moat", "ceo", "future"} and r["drafts"]["moat"]["score"] == 9.0
    assert c.calls[1]["tool_choice"] == {"type": "tool", "name": "submit_grades"}
    assert "NVIDIA has a wide moat" in c.calls[1]["messages"][0]["content"]
    assert r["drafts"]["moat"]["sources"] == []  # prose conversion cannot invent criterion citations
    assert r["sources"] == [{"label": "10-K", "url": "https://sec.gov/x"}]


def test_empty_answer_says_what_happened():
    c = Seq(NS(content=[NS(type="server_tool_use")], stop_reason="max_tokens"))
    r = mr.run(c, "m", "NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS)
    assert not r["ok"] and "without writing an answer" in r["error"] and "max_tokens" in r["error"]


def test_submit_reads_the_tool_input():
    c = Seq(NS(content=[NS(type="text", text="ok"), NS(type="tool_use", input={"moat": {"score": 7}})]))
    data, _ = mr.submit(c, "m", "sys", "grade it", ["moat"])
    assert data == {"moat": {"score": 7}}
    schema = c.calls[0]["tools"][0]["input_schema"]
    assert schema["required"] == ["moat"] and "confidence" in schema["properties"]["moat"]["properties"]


def test_placeholder_grades_are_dropped_not_scored_zero():
    ph = {"score": 0, "evidence": "No future-outlook notes were provided in the draft; this grade is a placeholder and has not been researched.",
          "risks": "Not assessed.", "confidence": "low"}
    assert mr._gate(ph, ("low", "medium", "high")) is None
    real = {"score": 7, "evidence": "Visa grew payments volume 8% (10-K).", "risks": "Regulation.", "confidence": "medium"}
    assert mr._gate(real, ("low", "medium", "high"))["score"] == 7.0
    prose_only = NS(content=[NS(type="text", text="Visa's moat is its network.")], stop_reason="end_turn")
    tool = NS(content=[NS(type="tool_use", input={
        "moat": {"score": 9, "evidence": "Network effects.", "risks": "Regulation.", "confidence": "high"},
        "future": ph})])
    c = Seq(prose_only, tool)
    r = mr.run(c, "m", "V", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS)
    assert set(r["drafts"]) == {"moat"}
    assert c.calls[1]["tools"][0]["input_schema"]["required"] == []
    assert "never write a placeholder" in c.calls[1]["messages"][0]["content"]


def test_truncated_research_keeps_late_sources_and_synthesizes_requested_gate():
    from datetime import date, timedelta
    day = (date.today() - timedelta(days=10)).isoformat()
    url = "https://example.org/proxy"
    inventory = [NS(url=f"https://example.org/result{i}", title=str(i)) for i in range(10)]
    inventory.append(NS(url=url, title="Proxy"))
    notes = NS(type="text", text="CEO named in annual proxy; ownership and governance disclosed.",
               citations=[NS(url=url, title="Proxy", cited_text="Named CEO and ownership disclosure")])
    search = NS(content=[NS(type="web_search_tool_result", content=inventory), notes], stop_reason="max_tokens")
    criteria = [{"key": k, "points": 2, "claim": "Named CEO and governance details disclosed.",
                 "source_date": day, "source_urls": [url]} for k in mr.intelligence.CRITERIA["ceo"]]
    tool = NS(content=[NS(type="tool_use", input={"ceo": {"score": 8, "evidence": "Proxy notes.",
        "risks": "Key person.", "confidence": "medium", "criteria": criteria}})])
    c = Seq(search, tool)
    r = mr.run(c, "m", "EX", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS, gates=["ceo"])
    assert set(r["drafts"]) == {"ceo"} and r["drafts"]["ceo"]["criteria_covered"] == 4
    assert len(r["sources"]) == 11
    assert "not JSON or grades" in c.calls[0]["messages"][0]["content"]
    assert c.calls[1]["max_tokens"] == 6500
    synthesis = c.calls[1]["messages"][0]["content"]
    assert url in synthesis and "Named CEO and ownership disclosure" in synthesis
    assert set(c.calls[1]["tools"][0]["input_schema"]["properties"]) == {"ceo", "notes"}
    assert r["drafts"]["ceo"]["sources"][0]["url"] == url


def test_citation_only_collection_recovers_partial_grade_without_inventing_sources():
    from datetime import date
    url = "https://example.org/annual"
    search = NS(content=[NS(type="text", text="", citations=[
        NS(url=url, title="Annual report", cited_text="Company serves long-term hospital demand.")])],
        stop_reason="max_tokens")
    criteria = [{"key": next(iter(mr.intelligence.CRITERIA["future"])), "points": 2,
                 "claim": "Company serves long-term hospital demand.", "source_date": date.today().isoformat(),
                 "source_urls": ["https://example.org/invented"]}]
    tool = NS(content=[NS(type="tool_use", input={"future": {"score": 7, "evidence": "Demand.",
        "risks": "Disruption.", "confidence": "high", "criteria": criteria}})])
    c = Seq(search, tool)
    r = mr.run(c, "m", "EX", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS, gates=["future"])
    d = r["drafts"]["future"]
    assert d["criteria_covered"] == 0 and d["confidence"] == "low" and not d["sources"]
    assert "token limit" in d["research_warning"]
    assert r["sources"] == [{"label": "Annual report", "url": url}]


def test_failed_synthesis_reports_failure_and_retains_retrieved_inventory():
    c = Seq(NS(content=[NS(type="web_search_tool_result", content=[NS(url="https://example.org/annual", title="Annual")]),
                        NS(type="text", text="Incomplete notes")], stop_reason="max_tokens"),
            NS(content=[NS(type="text", text="cut off")], stop_reason="max_tokens"))
    r = mr.run(c, "m", "EX", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS)
    assert not r["ok"] and "structured grading" in r["error"] and r["sources"]


def test_reasoning_budget_is_explicit_for_search_and_tool_grading():
    assert mr.reasoning_options("claude-haiku-5-5") == {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
    assert mr.reasoning_options("claude-sonnet-5-5")["thinking"]["type"] == "between_tools"
    assert mr.reasoning_options("claude-sonnet-4-6") == {}
    c = Seq(NS(content=content(), stop_reason="end_turn"))
    mr.run(c, "claude-haiku-5-5", "NVDA", M, wealth_mcff.GATE_LABELS, wealth_mcff.GATE_PROMPTS)
    assert c.calls[0]["thinking"]["type"] == "disabled"
    c = Seq(NS(content=[NS(type="tool_use", input={"moat":{"score":7}})]))
    mr.submit(c, "claude-sonnet-5-5", "s", "grade", ["moat"])
    assert c.calls[0]["thinking"]["type"] == "between_tools"
