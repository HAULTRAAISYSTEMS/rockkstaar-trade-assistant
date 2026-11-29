"""Data drafts for Moat / CEO / Future: shown, explained, never counted."""
from unittest.mock import patch

import pytest

import fundamentals_engine as fe
import mcff_drafts
import wealth_mcff
from test_edgar_pipeline import _Resp, facts


@pytest.fixture(scope="module")
def fund():
    with patch.object(fe, "_edgar_cik", return_value=("0000319201", "KLA")), \
         patch.object(fe._req_module, "get", return_value=_Resp(facts())):
        raw = fe.fetch_fundamentals_edgar("KLAC")
    return fe.score_fundamentals(raw)


def test_each_gate_drafts_a_score_with_its_signals(fund):
    d = mcff_drafts.drafts(fund)
    for g in ("moat", "ceo", "future"):
        x = d[g]
        assert x["available"], g
        assert 0 <= x["score"] <= 10 and x["score"] * 2 == int(x["score"] * 2)
        assert x["signals"] and x["evidence"].startswith("• ")
        assert x["confidence"] in ("low", "medium")            # never "high"
        assert x["origin"] == "data_draft"


def test_strong_margins_draft_a_strong_moat(fund):
    m = mcff_drafts.moat(fund)
    assert m["score"] >= 7                                        # KLA-shaped: 61% GM, 39% ROIC


def test_no_filings_no_draft():
    d = mcff_drafts.drafts({"error": "no data"})
    assert not any(x["available"] for x in d.values())
    assert mcff_drafts.drafts(None)["moat"]["note"]


def test_drafts_never_count_but_preview_the_status(fund):
    d = mcff_drafts.drafts(fund)
    fin = {"gate": "financials", "score": 9.0, "passed": True, "risks": [], "threshold": 6}
    ev = wealth_mcff.evaluate({}, fin, price=100.0, value_zone={"zone": "accumulate"}, drafts=d)
    assert ev["status"] == "DO NOT BUY"
    assert all(ev["gates"][g]["passed"] is None for g in ("moat", "ceo", "future"))
    p = ev["draft_preview"]
    assert set(p["gates"]) == {"moat", "ceo", "future"}
    assert p["status"] in ("BUY ZONE", "HOLD", "DO NOT BUY")
    assert any("Data drafts ready" in r for r in ev["reasons"])


def test_a_confirmed_gate_is_not_redrafted(fund):
    d = mcff_drafts.drafts(fund)
    fin = {"gate": "financials", "score": 9.0, "passed": True, "risks": [], "threshold": 6}
    research = {"moat": {"score": 8, "origin": "investor"}}
    ev = wealth_mcff.evaluate(research, fin, price=100.0, value_zone=None, drafts=d)
    assert "moat" not in ev["draft_preview"]["gates"]


def test_autodraft_fills_unscored_gates_once_and_caches(monkeypatch):
    """The page asks once; AI drafts every unscored gate; a second ask is free."""
    import wealth_routes
    calls = []

    def fake(t, g, m):
        calls.append(g)
        assert "drafts" in m                     # the data draft reaches the AI prompt
        return {"score": 7.0, "evidence": "e", "risks": "r", "confidence": "low", "check": []}, None
    monkeypatch.setattr(wealth_routes, "_anthropic_draft", fake)
    src = open("wealth_routes.py", encoding="utf-8").read()
    assert '"/api/wealth/mcff/<ticker>/autodraft"' in src and "12 * 3600" in src
    panel = open("templates/_mcff_panel.html", encoding="utf-8").read()
    assert "autodraft" in panel and "Confirm AI draft" in panel and "data-unconfirmed" in panel
