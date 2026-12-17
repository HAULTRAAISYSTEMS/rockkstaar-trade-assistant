"""Regression tests for automatic research gap recovery across all issuers."""
from datetime import date

import mcff_research as mr
import mcff_intelligence as mi


def draft(g, keys, *, points=2, source="https://example.org/filing", quote=False):
    raw = {"score": 5, "evidence": "Draft evidence.", "risks": "Review execution risks.",
           "confidence": "medium", "criteria": [
               {"key": k, "points": points, "claim": f"Documented evidence supports the {k} criterion.",
                "source_date": date.today().isoformat(), "source_urls": [source]}
               for k in keys]}
    out = mi.attach(g, raw, raw, [{"url": source, "label": "Issuer report"}])
    if quote:
        for c in out["criteria"]:
            if c["points"] is not None:
                c["source_quote"] = "This is a verbatim excerpt of an issuer filing."
    return out


def test_merge_complementary_and_retains_stronger_quote():
    first = draft("moat", ["pricing", "advantage"], quote=True)
    second = draft("moat", ["pricing", "durability", "economics"],
                   points=1.5, source="https://example.org/peers")
    out = mr.merge_gate("moat", first, second)
    assert out["criteria_covered"] == 4
    assert out["criteria_score"] == out["score"] == 7
    assert out["criteria"][0] == first["criteria"][0]
    assert len(out["sources"]) == 2
    assert "economics criterion" in out["evidence"]
    assert all(c["status"] == "source_matched_not_verified" for c in out["criteria"])


def test_merge_does_not_reward_missing_or_override_with_higher_grade():
    first = draft("future", ["demand"], points=0)
    second = draft("future", ["demand"], points=2.5)
    assert mr.merge_gate("future", first, second) == first
    third = draft("future", ["position"])
    out = mr.merge_gate("future", first, third)
    assert out["criteria_covered"] == 2 and out["criteria_score"] is None
    assert out["criteria"][0]["points"] == 0 and out["confidence"] == "low"


def test_followup_only_missing_gates_and_focuses_missing_keys():
    calls = []
    def run(gates, focus):
        calls.append((gates, focus))
        if not focus:
            return {"ok": True, "cost": .04, "drafts": {
                "moat": draft("moat", ["pricing", "advantage"], quote=True),
                "ceo": draft("ceo", list(mi.CRITERIA["ceo"])),
            }}
        g = gates[0]
        return {"ok": True, "cost": .025, "drafts": {g: draft(g, focus[g])}}
    out = mr.complete(run, mr.GATES, "quick", .20)
    assert calls[0] == (mr.GATES, None)
    assert set(g for g, _ in calls[1:]) == {("moat",), ("future",)}
    assert dict(calls[1:])[("moat",)] == {"moat": ["durability", "economics"]}
    assert out["cost"] == .09 and all(d["criteria_covered"] == 4 for d in out["drafts"].values())
    assert out["drafts"]["moat"]["criteria"][0]["source_quote"]
    assert out["drafts"]["future"]["followup_status"] == "complete"


def test_budget_skips_followup_in_priority_order():
    calls = []
    def run(gates, focus):
        calls.append(gates)
        return {"ok": True, "cost": .04 if not focus else .03,
                "drafts": {g: draft(g, ["pricing"] if g == "moat" else []) for g in gates}}
    out = mr.complete(run, mr.GATES, "quick", .10)
    assert calls == [mr.GATES, ("ceo",)]
    assert out["followup"]["budget_limited"] == ["future", "moat"]
    assert out["drafts"]["moat"]["followup_status"] == "budget_limited"
    assert out["cost"] == .07


def test_single_gate_and_auth_failure_do_not_retry():
    calls = []
    def run(gates, focus):
        calls.append(gates)
        return {"ok": False, "error": "ANTHROPIC_API_KEY missing", "cost": 0}
    mr.complete(run, mr.GATES, "quick", 1)
    mr.complete(run, ["moat"], "quick", 1)
    assert calls == [mr.GATES, ("moat",)]


def test_failed_followup_preserves_partial_research():
    first = draft("moat", ["pricing"], quote=True)
    def run(gates, focus):
        if focus:
            raise RuntimeError("provider unavailable")
        return {"ok": True, "cost": .05, "drafts": {"moat": first}}
    out = mr.complete(run, ["moat", "future"], "quick", .20)
    assert out["drafts"]["moat"]["criteria"] == first["criteria"]
    assert out["drafts"]["moat"]["followup_status"] == "incomplete"
    assert out["cost"] == .05


def test_targeting_prompt_includes_specific_missing_criterion():
    p = mr.prompt("ANY", {}, {"moat": "Moat"}, {"moat": "Moat"}, gates=["moat"],
                  focus={"moat": ["economics"]})
    assert 'Prioritize the still-missing criteria when specified: {"moat": ["economics"]}' in p
