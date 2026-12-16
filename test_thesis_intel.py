"""Investment Thesis Intelligence: filed facts computed by hand, and an AI
narrative that keeps only claims linked to a page the research read."""
from types import SimpleNamespace

import pytest

import thesis_intel as ti

FUND = {"company_name": "Sample Co", "sector": "Technology", "industry": "Semiconductors",
        "capital": {"equity": 50e9},
        "business_history": [
            {"period_end": "2025-12-31", "revenue": 100e9, "gross_profit": 60e9, "operating_income": 30e9,
             "net_income": 24e9, "cfo": 35e9, "capex": 5e9, "sbc": 3e9, "cash": 40e9, "debt": 10e9,
             "diluted_shares": 2.06e9},
            {"period_end": "2024-12-31", "revenue": 80e9, "diluted_shares": 2.0e9}]}
SEG = {"form": "10-K", "filed": "2026-02-20", "axes": [{"axis": "Segments", "years": [{
    "period_end": "2025-12-31", "total": 100e9,
    "members": [{"name": "Data center", "value": 80e9, "share": .8, "yoy": .4},
                {"name": "Gaming", "value": 20e9, "share": .2, "yoy": -.1}]}]}]}


def test_financial_strength_by_hand():
    s = ti.financial_strength(FUND)
    by = {r["label"]: r for r in s["rows"]}
    assert by["Revenue"]["value"] == "$100.0B" and by["Revenue"]["note"] == "25.0% vs prior year"
    assert by["Gross margin"]["value"] == "60.0%" and by["Operating margin"]["value"] == "30.0%"
    assert by["Free cash flow"]["value"] == "$30.0B" and "stock pay $3.0B" in by["Free cash flow"]["note"]
    assert by["Net cash (debt)"]["value"] == "$30.0B" and by["Debt / equity"]["value"] == "0.20x"
    assert by["Share count (1 yr)"]["value"] == "3.0%"
    assert s["source"] == "SEC annual filing, fiscal year ending 2025-12-31"
    assert ti.financial_strength({})["available"] is False


def test_tripwires_from_filed_numbers_and_user_checks():
    s = ti.financial_strength(FUND)
    trips = ti.tripwires(s, [{"rule": "Data center growth above 20%", "ok": False}])
    assert trips[0] == {"text": "Data center growth above 20%", "origin": "Your M.C.F.F. thesis check", "status": "breached"}
    assert any("60.0%" in t["text"] for t in trips)
    dil = next(t for t in trips if "Share count" in t["text"])
    assert dil["status"] == "watch"        # 3.0% is not above the 3% line


def test_facts_include_revenue_mix_and_mcff_evidence():
    ev = {"status": "WATCH", "gates": {"moat": {"passed": True, "score": 8, "evidence": "CUDA ecosystem", "origin": "investor"},
                                       "financials": {"passed": True, "detail": "Margins and cash flow pass"},
                                       "ceo": {"passed": None}, "future": {"passed": False, "score": 4, "risks": "Export rules"}}}
    f = ti.facts("SMPL", FUND, segments=SEG, evaluation=ev)
    assert f["revenue_mix"]["rows"][0] == {"name": "Data center", "value": "$80.0B", "share": "80%", "yoy": "+40%"}
    assert f["mcff"]["passed"] == 2 and f["mcff"]["known"] == 3
    assert ti.revenue_mix({"note": "Not broken out."}) == {"available": False, "note": "Not broken out."}


def test_ai_items_without_a_searched_source_are_dropped():
    raw = {"overview": [{"text": "Designs GPUs.", "sources": ["https://ir.example.com/10k"]},
                        {"text": "Has 95% share.", "sources": []},
                        {"text": "Invented link.", "sources": ["https://made-up.example.org/x"]}],
           "risks": [{"text": "Export controls.", "sources": ["https://ir.example.com/10k/"]}]}
    out, dropped = ti.clean(raw, ["https://ir.example.com/10k"])
    assert [i["text"] for i in out["overview"]] == ["Designs GPUs."] and dropped == 2
    assert out["risks"][0]["text"] == "Export controls." and out["reasons"] == []


def test_run_uses_search_results_and_the_tool_answer():
    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                return SimpleNamespace(stop_reason="end_turn", usage=None, content=[
                    SimpleNamespace(type="web_search_tool_result", content=[SimpleNamespace(url="https://sec.example/10k")]),
                    SimpleNamespace(type="tool_use", name="submit_thesis", input={
                        "overview": [{"text": "Sells chips.", "sources": ["https://sec.example/10k"]}],
                        "reasons": [{"text": "Unsourced praise.", "sources": []}]})])
    out = ti.run(Client(), "claude-haiku-5-5", ti.facts("SMPL", FUND))
    assert out["ok"] and out["sections"]["overview"][0]["text"] == "Sells chips." and out["dropped"] == 1
    assert out["sources"] == ["https://sec.example/10k"]


def test_thesis_card_endpoint_and_ai_job(monkeypatch, tmp_path):
    import time
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "ti.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    from flask import Flask, session
    import wealth_routes
    import filing_signals
    # SMPL is also a real listing. Keep this synthetic report and its SEC
    # index together so live data cannot replace the test company's numbers.
    report = {"form": "10-K", "filed": "2026-02-20", "accession": "example",
              "period_end": "2025-12-31", "url": "https://www.sec.gov/example.htm"}
    monkeypatch.setattr(filing_signals, "fetch_filing_signals", lambda _: {"annual_reports": [report]})
    fixture = dict(FUND, annual_statement=dict(report, years=FUND["business_history"], currency="USD"))
    app = Flask(__name__)
    app.secret_key = "test-ti"
    sample = {"ok": True, "sections": {k: [] for k in ti.SECTIONS} | {"overview": [{"text": "Sells chips.", "sources": ["https://sec.example/10k"]}]},
              "sources": ["https://sec.example/10k"], "dropped": 0, "cost": 0.02, "model": "claude-haiku-5-5"}
    app.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: (fixture, None), price_lookup=lambda ts: {},
        thesis_ai=lambda f, depth: sample))
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/wealth/thesis-intel/smpl").get_json()
    assert d["ok"] and "Financial strength" in d["html"] and "$30.0B" in d["html"] and "No narrative yet" in d["html"]
    assert "Fiscal year ended 2025-12-31" in d["html"] and "Filed 2026-02-20" in d["html"]
    assert "10-K · USD" in d["html"] and report["url"] in d["html"]
    job = c.post("/api/wealth/thesis-intel/SMPL/draft", json={"depth": "quick"}).get_json()["job"]
    for _ in range(50):
        st = c.get(f"/api/wealth/thesis-intel/SMPL/draft/{job}").get_json()
        if not st.get("pending"):
            break
        time.sleep(0.05)
    assert st["ok"]
    html = c.get("/api/wealth/thesis-intel/SMPL").get_json()["html"]
    assert "AI DRAFT" in html and "Sells chips." in html and "https://sec.example/10k" in html
