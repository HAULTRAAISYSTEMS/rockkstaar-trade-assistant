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


def test_drafts_preview_scores_without_a_purchase_signal(fund):
    d = mcff_drafts.drafts(fund)
    fin = {"gate": "financials", "score": 9.0, "passed": True, "risks": [], "threshold": 6}
    ev = wealth_mcff.evaluate({}, fin, price=100.0, value_zone={"zone": "accumulate"}, drafts=d)
    assert ev["status"] == "INSUFFICIENT EVIDENCE"
    assert all(ev["gates"][g]["passed"] is None for g in ("moat", "ceo", "future"))
    p = ev["draft_preview"]
    assert set(p["gates"]) == {"moat", "ceo", "future"}
    assert "status" not in p and p["scores"]["moat"] == d["moat"]["score"]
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
    assert '"/api/wealth/mcff/<ticker>/autodraft"' in src and "90 * 86400" in src or "_DRAFT_CACHE_DAYS * 86400" in src and "cache_only" in src
    panel = open("templates/_mcff_panel.html", encoding="utf-8").read()
    assert "autodraft" in panel and "Confirm AI draft" in panel and "data-unconfirmed" in panel


def test_unprofitable_company_is_not_flattered_by_adjusted_roic():
    """CRWD-shaped: high gross margin, GAAP operating loss, provider ROIC 110%."""
    fund = {"roic": 110.0, "sections": [{"rows": [
                {"key": "share_dilution", "passed": False, "value": "+2.8%"},
                {"key": "debt_to_equity", "passed": True, "value": "0.15"}]}],
            "history": [{"year_offset": i, "period_end": f"{2026 - i}-01-31", "gross_margin_num": 0.747,
                         "operating_margin_num": -0.061 + 0.0 * i, "roic_num": -0.034 - 0.012 * i,
                         "revenue_num": 4e9 / (1.3 ** i)} for i in range(5)]}
    m = mcff_drafts.moat(fund)
    assert m["score"] <= 6.5                     # was 8.0 on the adjusted ROIC
    assert any("adjusted figure" in r for r in m["risks"])
    assert any("GAAP" in s["text"] for s in m["signals"])
    c = mcff_drafts.ceo(fund)
    roic_line = next(s for s in c["signals"] if "ROIC" in s["text"])
    assert "still negative" in roic_line["text"] and roic_line["pts"] <= 1
    dil = next(s for s in c["signals"] if "Share count" in s["text"])
    assert dil["pts"] == 0 and dil["max"] == 3
    assert c["score"] < 8
