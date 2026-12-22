"""The free M.C.F.F. walk-through: same verdicts as the screen, real numbers per test, honest about what rules cannot judge."""
import auto_mcff as am
from test_auto_mcff import fund, PASS
from test_wealth_routes import env, client, confirmed_research  # noqa: F401


def walk(f=None, fin=PASS, ev=None, drafts=None):
    return am.walkthrough(am.screen(f or fund(), fin), ev, drafts)


def test_every_gate_has_rule_numbers_verdict_and_what_rules_cannot_see():
    w = walk()
    assert [c["key"] for c in w["cards"]] == ["moat", "ceo", "financials", "future"]
    for c in w["cards"]:
        assert c["rule"] and c["verdict"] == "rule_pass"
    moat = w["cards"][0]
    assert all(t["ok"] for t in moat["tests"]) and any("operating margin" in t["text"] for t in moat["tests"])
    assert moat["judges"] and "moat" in moat["judges"].lower() or "pricing" in moat["judges"]
    assert w["cards"][2]["judges"] == ""                       # Financials is fully rule based
    assert w["cards"][2]["yours"]["state"] == "automatic"


def test_walkthrough_agrees_with_the_screen_the_valuation_and_thesis_read():
    scr = am.screen(fund(op=.10), PASS)
    w = am.walkthrough(scr)
    by = {c["key"]: c for c in w["cards"]}
    assert by["moat"]["verdict"] == "rule_fail" and scr["gates"]["moat"]["passed"] is False
    assert any(not t["ok"] for t in by["moat"]["tests"])
    assert by["ceo"]["verdict"] == "rule_pass"
    assert any("Rule concerns" in x or "Moat" in x for x in w["feeds"])


def test_missing_history_is_undecided_not_passed():
    w = am.walkthrough(am.screen(fund(n=3), PASS))
    by = {c["key"]: c for c in w["cards"]}
    assert by["moat"]["verdict"] == "undecided" and by["moat"]["tests"] == [] and by["moat"]["reasons"]


def test_a_free_pass_never_counts_as_your_confirmation():
    w = walk()
    for key in ("moat", "ceo", "future"):
        c = next(x for x in w["cards"] if x["key"] == key)
        assert c["yours"]["state"] == "open"
    assert w["open"] == ["Moat", "CEO", "Future"]
    assert any("never unlocks a buy" in x for x in w["feeds"])
    assert any("Auto-screened" in x for x in w["feeds"])


def test_your_confirmed_gate_and_data_draft_are_shown_separately():
    ev = {"gates": {"moat": {"counted": True, "score": 8, "passed": True}}}
    drafts = {"ceo": {"available": True, "score": 6.5}}
    by = {c["key"]: c for c in walk(ev=ev, drafts=drafts)["cards"]}
    assert by["moat"]["yours"]["state"] == "confirmed" and by["moat"]["yours"]["score"] == 8
    assert by["ceo"]["yours"]["state"] == "draft" and by["ceo"]["yours"]["score"] == 6.5
    assert by["future"]["yours"]["state"] == "open"


def test_no_screen_means_no_walkthrough():
    assert am.walkthrough(None) is None


def test_mcff_api_returns_the_walkthrough_and_the_page_renders_it(env):
    app, *_ = env
    a = client(app, 1)
    d = a.get("/api/wealth/mcff/KLAC").get_json()
    assert d["ok"] and "walkthrough" in d
    if d["walkthrough"]:
        assert [c["key"] for c in d["walkthrough"]["cards"]] == ["moat", "ceo", "financials", "future"]
    src = open("templates/_mcff_panel.html").read()
    assert "function walkCard" in src and "h += walkCard();" in src and "data-walk-go" in src


def test_thesis_page_lists_each_test_with_the_screen_numbers():
    src = open("templates/_buy_decision.html").read()
    assert "g.tests" in src and "Full walk-through" in src
