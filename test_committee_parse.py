"""The committee's answer is read in every shape models actually send."""
import json

import investment_committee as ic

D = {"ticker": "TSLA", "facts": [{"id": "F1"}, {"id": "F2"}], "missing": []}


def view(stance="hold", **kw):
    return {"stance": stance, "conviction": 3, "headline": "h", "points": ["p [F1]"], "would_change_mind": "w",
            "cites": ["F1"], **kw}


def test_plain_shape_still_works():
    c = ic.clean({k: view() for k in ic.ROLE_KEYS}, D)
    assert all(c["views"].values())


def test_views_sent_as_json_strings():
    raw = {k: json.dumps(view("accumulate")) for k in ic.ROLE_KEYS}
    c = ic.clean(raw, D)
    assert all(v and v["stance"] == "accumulate" for v in c["views"].values())


def test_wrapped_list_with_display_names_and_loose_stances():
    raw = {"analysts": [{"role": "Quality analyst", **view("Strong Buy")}, {"role": "Skeptic", **view("Sell")},
                        {"role": "risk", **view("Hold / wait")}], "open_questions": "What is the margin outlook?"}
    c = ic.clean(raw, D)
    assert c["views"]["quality"]["stance"] == "buy" and c["views"]["bear"]["stance"] == "avoid"
    assert c["views"]["risk"]["stance"] == "hold" and c["views"]["growth"] is None
    assert c["open_questions"] == ["What is the margin outlook?"]


def test_string_points_and_cites():
    c = ic.clean({"quality": view(points="one point", cites="F1, F2, F9")}, D)
    v = c["views"]["quality"]
    assert v["points"] == ["one point"] and v["cites"] == ["F1", "F2"] and c["dropped_cites"] == 1


def test_readable_and_room_for_seven_views():
    assert ic.readable({"growth": view()}, D) and not ic.readable({"nonsense": 1}, D) and not ic.readable(None, D)
    assert ic.DEPTHS["deep"]["max_tokens"] >= 12000 and ic.DEPTHS["quick"]["max_tokens"] >= 8000


def test_unreadable_first_answer_is_retried_compact(monkeypatch):
    import types
    import anthropic
    import wealth_routes
    calls = []

    def fake_call(client, model, d, max_tokens=4000, compact=False):
        calls.append(compact)
        usage = {"input_tokens": 1000, "output_tokens": 100}
        if not compact:
            return {"oops": True}, types.SimpleNamespace(usage=usage, stop_reason="max_tokens")
        return {k: view() for k in ic.ROLE_KEYS}, types.SimpleNamespace(usage=usage, stop_reason="tool_use")
    monkeypatch.setattr(ic, "call", fake_call)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: object())
    raw, model, spent = wealth_routes._anthropic_committee(D, "deep")
    assert calls == [False, True] and ic.readable(raw, D) and spent > 0
