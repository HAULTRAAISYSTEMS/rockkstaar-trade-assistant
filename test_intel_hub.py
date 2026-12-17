"""Intelligence Hub: quarter history, comparisons, guidance tracking, briefs,
events, thesis status, and the wiring into earnings, M.C.F.F., holdings,
Next Dollar and Command Center."""
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

os.environ.setdefault("SECRET_KEY", "test-only-not-a-real-key")

import database
import intel_hub as hub
import mcff_history
import wealth_nextdollar


# ── a company-facts document shaped like EDGAR's ───────────────────────────
def fact(start, end, val, form="10-Q", filed=None, accn="0000000000-26-000001"):
    f = {"end": end, "val": val, "form": form, "filed": filed or end, "accn": accn}
    if start:
        f["start"] = start
    return f


def facts():
    """FY ends Jan 31. Q1-Q3 tagged as three months; Q4 only inside the
    10-K's full year; cash flow year-to-date only."""
    rev = [
        fact("2025-02-01", "2025-05-03", 100.0), fact("2025-05-04", "2025-08-02", 110.0),
        fact("2025-08-03", "2025-11-01", 120.0),
        fact("2025-02-01", "2026-01-31", 460.0, form="10-K"),            # FY → Q4 = 460 - 330 = 130
        fact("2025-02-01", "2025-11-01", 330.0),                         # 9M YTD
        fact("2026-02-01", "2026-05-02", 140.0), fact("2026-05-03", "2026-08-01", 150.0),
        fact("2026-08-02", "2026-10-31", 180.0),
    ]
    ni = [fact(r["start"], r["end"], r["val"] * 0.2, form=r["form"]) for r in rev]
    cogs = [fact(r["start"], r["end"], r["val"] * 0.4, form=r["form"]) for r in rev]
    cfo = [fact("2025-02-01", "2025-05-03", 30.0), fact("2025-02-01", "2025-08-02", 65.0),
           fact("2025-02-01", "2025-11-01", 100.0), fact("2025-02-01", "2026-01-31", 140.0, form="10-K"),
           fact("2026-02-01", "2026-05-02", 40.0), fact("2026-02-01", "2026-08-01", 85.0),
           fact("2026-02-01", "2026-10-31", 135.0)]
    capex = [fact(f["start"], f["end"], f["val"] / 5, form=f["form"]) for f in cfo]
    eps = [fact(r["start"], r["end"], round(r["val"] / 100, 2), form=r["form"]) for r in rev if r["form"] == "10-Q"]
    debt = [fact(None, "2025-11-01", 500.0), fact(None, "2026-10-31", 700.0)]
    us = {"RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": rev}},
          "NetIncomeLoss": {"units": {"USD": ni}}, "CostOfRevenue": {"units": {"USD": cogs}},
          "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cfo}},
          "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": capex}},
          "EarningsPerShareDiluted": {"units": {"USD/shares": eps}},
          "LongTermDebt": {"units": {"USD": debt}}}
    return {"entityName": "Test Co", "facts": {"us-gaap": us}}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    from migration_runner import run_migrations
    run_migrations()
    c = database.get_db()
    yield c
    c.close()


# ── quarter history ────────────────────────────────────────────────────────
def test_quarters_recover_fiscal_q4_and_quarterly_cash_flow_from_ytd():
    qs = hub.build_quarters(facts(), cik="1234")
    assert [q["period_end"] for q in qs] == ["2025-05-03", "2025-08-02", "2025-11-01", "2026-01-31",
                                              "2026-05-02", "2026-08-01", "2026-10-31"]
    q4 = qs[3]
    assert q4["revenue"] == pytest.approx(130.0) and "revenue" in q4["derived"]       # 460 - 330
    assert q4["eps"] is None                     # per-share figures are never derived by subtraction
    assert qs[1]["cfo"] == pytest.approx(35.0)   # 65 - 30
    assert qs[-1]["fcf"] == pytest.approx(50.0 - 10.0)
    assert qs[-1]["gross_margin"] == pytest.approx(0.6) and qs[-1]["net_margin"] == pytest.approx(0.2)
    assert qs[-1]["debt"] == 700.0 and qs[2]["debt"] == 500.0
    assert qs[-1]["url"].startswith("https://www.sec.gov/Archives/edgar/data/1234/")


def test_missing_figures_stay_missing():
    f = facts()
    del f["facts"]["us-gaap"]["CostOfRevenue"]
    qs = hub.build_quarters(f)
    assert all(q["gross_profit"] is None and q["gross_margin"] is None for q in qs)


def test_comparisons_quarter_and_year_ago():
    qs = hub.build_quarters(facts())
    c = hub.comparisons(qs)
    rev = next(r for r in c["rows"] if r["key"] == "revenue")
    assert rev["qoq"]["value"] == pytest.approx(20.0)                       # 150 → 180
    assert rev["yoy"]["value"] == pytest.approx(50.0)                       # 120 → 180
    gm = next(r for r in c["rows"] if r["key"] == "gross_margin")
    assert gm["yoy"] == {"kind": "pts", "value": pytest.approx(0.0)}


def test_press_release_quarter_added_only_when_newer_and_labelled_unaudited():
    qs = hub.build_quarters(facts())
    res = {"data": {"period_end": "2027-01-30", "revenue": 200.0, "net_income": 50.0, "eps_gaap": 0.5},
           "filed": "2027-03-01", "url": "u"}
    out = hub.with_release(qs, res)
    assert out[-1]["release_only"] and out[-1]["source"] == "Press release (unaudited)" and out[-1]["fcf"] is None
    same = {"data": {"period_end": "2026-10-31", "revenue": 180.0}}
    assert hub.with_release(qs, same) == qs


def test_red_flags_from_filed_figures_only():
    qs = hub.build_quarters(facts())
    assert any("Debt up 40%" in f["text"] for f in hub.red_flags(qs))
    qs[-1]["revenue"] = 100.0                                               # down from 120 a year ago
    assert any("fell" in f["text"] for f in hub.red_flags(qs))


# ── guidance vs delivered ──────────────────────────────────────────────────
def test_guidance_track_marks_above_within_below():
    rels = [
        {"period_end": "2026-08-01", "fiscal_label": "Q2 FY2027", "url": "a",
         "guidance": [{"metric": "revenue", "basis": "gaap", "low": 3.705e9, "high": 4.095e9, "mid": 3.9e9, "text": "rev"},
                      {"metric": "eps", "basis": "adjusted", "low": 1.0, "high": 1.2, "mid": 1.1, "text": "eps"}]},
        {"period_end": "2026-10-31", "fiscal_label": "Q3 FY2027", "revenue": 3.155e9, "eps_adj": 1.25},
    ]
    t = {x["metric"]: x for x in hub.guidance_track(rels)}
    assert t["revenue"]["outcome"] == "below" and t["adjusted EPS"]["outcome"] == "above"
    assert t["revenue"]["period"] == "Q3 FY2027" and t["revenue"]["guided_in"] == "Q2 FY2027"


# ── events ─────────────────────────────────────────────────────────────────
def test_publish_once_and_each_consumer_runs_once(db):
    seen = []
    hub.register("earnings.verified", lambda c, e: seen.append(e["ticker"]), name="t-ok")

    def boom(c, e):
        raise RuntimeError("down")
    hub.register("earnings.verified", boom, name="t-boom")
    hub.register("earnings.verified", lambda c, e: None, name="_refresh_company")   # no network in tests
    try:
        assert hub.publish(db, "earnings.verified", "MRVL", "earnres|MRVL|2026-10", {"title": "x"})
        assert not hub.publish(db, "earnings.verified", "MRVL", "earnres|MRVL|2026-10", {"title": "x"})
        assert hub.process_pending(db) == 1 and hub.process_pending(db) == 0
        assert seen == ["MRVL"]
        row = dict(db.execute("SELECT * FROM intel_events").fetchone())
        assert row["processed_at"] and "down" in row["error"]           # recorded, did not stop the others
    finally:
        hub._CONSUMERS["earnings.verified"] = [f for f in hub._CONSUMERS["earnings.verified"]
                                               if f._intel_name not in ("t-ok", "t-boom", "_refresh_company")]
        hub.register("earnings.verified", hub._refresh_company)


def test_mrvl_verified_release_is_published_to_the_hub(db):
    import earnings_scanner as es
    data = {"revenue": 3155.2e6, "eps_adj": 1.11, "period_end": "2026-10-31", "fiscal_label": "Q3 FY2027",
            "compare": {"eps_verdict": "BEAT", "rev_verdict": "MEET", "eps_actual": 1.11, "eps_est": 1.10}}
    row = {"id": "MRVL|2026-10", "ticker": "MRVL", "fiscal_label": "Q3 FY2027", "period_end": "2026-10-31",
           "source": "sec", "url": "x", "data": json.dumps(data), "verified": 1}
    now = datetime(2026, 12, 1, 21, 10, tzinfo=timezone.utc)
    assert es.publish_verified(db, row, now) and not es.publish_verified(db, row, now)
    ev = hub.recent_events(db, ["MRVL"], now=now)[0]
    assert ev["kind"] == "earnings.verified" and ev["payload"]["eps_verdict"] == "BEAT"
    assert ev["payload"]["title"].startswith("MRVL Q3 FY2027")


def test_scanner_tick_publishes_mrvl_crdo_okta(db):
    import test_earnings_scanner as T
    s = T.scanner(db, [], inbox=[])
    s.tick(T.et(2026, 12, 1, 16, 10))
    kinds = {(r["ticker"], r["kind"]) for r in db.execute("SELECT ticker, kind FROM intel_events").fetchall()}
    assert kinds == {("MRVL", "earnings.verified"), ("CRDO", "earnings.verified"), ("OKTA", "earnings.verified")}


# ── briefs and the cache ───────────────────────────────────────────────────
class FakeClient:
    def __init__(self):
        self.calls = 0
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        block = SimpleNamespace(type="tool_use", input={"headline": "Revenue +50% y/y.", "improved": ["Revenue +50% y/y."],
                                                         "deteriorated": [], "guidance": [], "risks": [], "material": []})
        return SimpleNamespace(content=[block], usage={"input_tokens": 2000, "output_tokens": 300})


def test_brief_is_written_once_and_shared(db):
    qs = hub.build_quarters(facts())
    inp = hub.brief_inputs("TST", qs, hub.comparisons(qs), [], None, hub.red_flags(qs))
    fake = FakeClient()
    a = hub.brief(db, "TST", inp, user_id=1, allow_ai=True, budget_left=1.0, client_factory=lambda: fake)
    assert a["by"] == "ai" and not a["cached"] and a["cost"] > 0
    b = hub.brief(db, "TST", inp, user_id=2, allow_ai=True, budget_left=1.0, client_factory=lambda: fake)
    assert b["cached"] and fake.calls == 1                                     # second reader pays nothing
    assert hub.ai_spend_since(db, 1, 0) == pytest.approx(a["cost"]) and hub.ai_spend_since(db, 2, 0) == 0
    inp2 = {**inp, "red_flags": ["new"]}                                       # new evidence → new brief
    hub.brief(db, "TST", inp2, user_id=1, allow_ai=True, budget_left=1.0, client_factory=lambda: fake)
    assert fake.calls == 2


def test_brief_falls_back_to_rules_when_capped(db):
    qs = hub.build_quarters(facts())
    inp = hub.brief_inputs("TST", qs, hub.comparisons(qs), [], None, [])
    out = hub.brief(db, "TST", inp, user_id=1, allow_ai=True, budget_left=0.0, client_factory=lambda: 1 / 0)
    assert out["by"] == "rules" and "limit" in out["ai_note"]
    assert any("Revenue +50.0% y/y" in x for x in out["improved"])


# ── thesis status ──────────────────────────────────────────────────────────
def test_thesis_broken_by_tripwire():
    out = hub.thesis_status(qs=[], mcff_hist=[], mcff_status="HOLD", result=None, has_thesis=True,
                            checks=[{"ok": False, "rule": "Gross margin at least 40%", "actual_fmt": "35%"}])
    assert out["status"] == "Broken" and "tripwire" in out["reasons"][0]


def test_thesis_strengthening_and_insufficient():
    qs = hub.build_quarters(facts())
    qs[-1]["debt"] = qs[2]["debt"]                                            # no debt flag
    res = {"compare": {"eps_verdict": "BEAT", "rev_verdict": "BEAT"}}
    out = hub.thesis_status(qs=qs, mcff_hist=[], mcff_status=None, checks=[], result=res, has_thesis=True)
    assert out["status"] == "Strengthening"
    assert hub.thesis_status(qs=qs[:2], mcff_hist=[], mcff_status=None, checks=[], result=None,
                             has_thesis=False)["status"] == "Insufficient Evidence"


def test_thesis_weakening_on_miss():
    qs = hub.build_quarters(facts())
    out = hub.thesis_status(qs=qs, mcff_hist=[], mcff_status=None, checks=[], has_thesis=True,
                            result={"compare": {"eps_verdict": "MISS", "rev_verdict": "MEET"}})
    assert out["status"] == "Weakening" and "missed" in " ".join(out["reasons"])


# ── M.C.F.F. history explains itself ───────────────────────────────────────
def test_reassessment_recorded_even_when_unchanged_and_explained():
    ev = {"status": "HOLD", "gates": {"financials": {"score": 7.0, "passed": True, "counted": True},
                                      "moat": {"score": 8.0, "passed": True, "counted": True}}}
    a = mcff_history.snapshot(ev, source="save")
    hist, moved = mcff_history.append([], a)
    b = mcff_history.snapshot(ev, source="earnings Q3 FY2027 (SEC 8-K)")
    hist2, moved2 = mcff_history.append(hist, b)
    assert not moved2
    hist3, moved3 = mcff_history.append(hist, b, force=True)
    assert moved3 and hist3[-1]["unchanged"]
    why = mcff_history.explain(hist3[-2], hist3[-1])
    assert not why["changed"] and why["summary"].startswith("Unchanged at HOLD")
    assert any("not re-scored automatically" in w for w in why["why"])
    ev2 = {"status": "DO NOT BUY", "gates": {"financials": {"score": 4.0, "passed": False, "counted": True},
                                             "moat": {"score": 8.0, "passed": True, "counted": True}}}
    c = mcff_history.snapshot(ev2, source="earnings")
    w = mcff_history.explain(hist3[-1], c)
    assert w["changed"] and "Status HOLD → DO NOT BUY" in w["summary"] and "Financials now fails." in w["why"]


# ── Next Dollar uses the evidence ──────────────────────────────────────────
def _cand(t, status="BUY ZONE", intel=None):
    from test_valuation_policy import certify
    from valuation_policy import authorize
    point = certify({"value": 150, "price": 100}, 120)
    policy = authorize(point["entry_policy"], "Qualifies", high=120)
    return {"ticker": t, "price": 100.0, "sector": "Tech", "intel": intel,
            "evaluation": {"status": status, "reasons": [], "valuation": {"zone_text": "In zone.", "entry_policy": policy}},
            "scenarios": [{"case": "base", "annual_return_pct": 12.0, "years": 5, "growth": 0.1, "exit_pe": 20},
                          {"case": "conservative", "annual_return_pct": 6.0}]}


def test_next_dollar_blocks_a_broken_thesis_and_states_uncertainty():
    out = wealth_nextdollar.rank(1000, [
        _cand("AAA", intel={"thesis": {"status": "Broken", "reasons": ["Your tripwire broke: GM ≥ 40%."]}}),
        _cand("BBB", intel={"thesis": {"status": "Intact", "reasons": ["No deterioration."]},
                            "earnings": {"label": "Q3 FY2027", "eps": "BEAT", "rev": "MEET"}}),
        _cand("CCC", intel=None)], total_value=10000, holdings={}, sectors={})
    rows = {r["ticker"]: r for r in out["rows"]}
    assert not rows["AAA"]["eligible"] and "Thesis broken" in rows["AAA"]["blocks"][-1]
    assert rows["BBB"]["eligible"] and any("Q3 FY2027: EPS BEAT" in e for e in rows["BBB"]["evidence"])
    assert "No verified earnings release on record yet." in rows["CCC"]["uncertainty"]


# ── morning brief ──────────────────────────────────────────────────────────
def test_morning_ranks_holdings_first_and_ignores_others(db):
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    hub.publish(db, "earnings.verified", "MRVL", "r1", {"title": "MRVL Q3 FY2027: BEAT"}, now=now - timedelta(hours=10))
    hub.publish(db, "earnings.verified", "NVDA", "r2", {"title": "NVDA beat"}, now=now - timedelta(hours=1))
    hub.publish(db, "thesis.changed", "MRVL", "r1", {"from": "Intact", "to": "Weakening", "reasons": ["miss"]},
                user_id=7, now=now - timedelta(hours=9))
    hub.publish(db, "thesis.changed", "MRVL", "r1", {"from": "Intact", "to": "Broken"}, user_id=8, now=now)
    m = hub.morning(db, 7, ["MRVL"], ["CRDO"], now=now,
                    upcoming=[{"ticker": "CRDO", "event_date": "2026-12-03", "when": "tomorrow", "eps_est": 0.4}])
    texts = [i["text"] for i in m["items"]]
    assert set(texts[:2]) == {"MRVL Q3 FY2027: BEAT", "MRVL thesis Intact → Weakening."}   # held, material
    assert not any("NVDA" in t for t in texts) and not any("Broken" in t for t in texts)   # not mine
    assert texts[-1].startswith("CRDO reports tomorrow")
    assert hub.morning_text(m).startswith("Your brief.")


# ── routes on the real app ─────────────────────────────────────────────────
@pytest.fixture
def app_client(db, monkeypatch):
    import web_app
    monkeypatch.setattr(hub, "quarters", lambda t, **kw: {"quarters": hub.build_quarters(facts(), "1"), "sources": [{"name": "SEC"}],
                                                          "as_of": "2026-12-01", "confidence": "high",
                                                          "fetched_at": "2026-12-01T00:00:00+00:00", "age_hours": 1})
    monkeypatch.setattr(hub, "segments", lambda t, **kw: {"available": False, "pending": True, "note": "Reading the latest annual report…"})
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
        s["authenticated"] = True
    return c


def test_dossier_endpoint_has_history_comparison_brief_and_sources(app_client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = app_client.get("/api/intel/dossier/TST")
    assert r.status_code == 200
    d = r.get_json()
    assert d["ok"] and len(d["quarters"]) == 7 and d["comparison"]["rows"][0]["key"] == "revenue"
    assert d["brief"]["by"] == "rules" and d["sources"][0]["name"] == "SEC" and d["confidence"] == "high"
    assert d["segments"]["available"] is False and not d["ai"]["configured"]
    assert "inputs" not in d


def test_holdings_and_morning_endpoints(app_client):
    h = app_client.get("/api/intel/holdings?t=TST,bad$").get_json()
    assert list(h["holdings"]) == ["TST"]
    assert h["holdings"]["TST"]["thesis"]["status"] in hub.THESIS_STATES
    assert h["holdings"]["TST"]["growth"][-1] == 50
    m = app_client.get("/api/intel/morning").get_json()
    assert m["ok"] and "speech" in m


# ── end to end: a verified release reassesses M.C.F.F. and the thesis ──────
def test_verified_release_reassesses_followers_and_explains(monkeypatch):
    import test_wealth_routes as W
    gen = W.env.__wrapped__(monkeypatch) if hasattr(W.env, "__wrapped__") else None
    if gen is None:
        pytest.skip("fixture not callable directly")
    app, path, _prices = next(gen)
    try:
        import wealth_store
        a = W.client(app, 1)
        g = {"score": 8, "evidence": "e", "origin": "investor"}
        a.post("/api/wealth/mcff/KLAC", json={"moat": g, "ceo": g, "future": g, "buy_high": 1500})
        before = len(wealth_store.mcff_history(1, "KLAC"))
        monkeypatch.setattr(hub, "quarters", lambda t, **kw: {"quarters": hub.build_quarters(facts()), "sources": []})
        hub.register("earnings.verified", lambda c, e: None, name="_refresh_company")
        conn = database.get_db()
        try:
            hub.publish(conn, "earnings.verified", "KLAC", "KLAC|2026-09", {"fiscal_label": "Q1 FY2027", "source": "SEC 8-K"})
            assert hub.process_pending(conn) == 1
            hist = wealth_store.mcff_history(1, "KLAC")
            assert len(hist) == before + 1 and hist[-1]["source"].startswith("earnings Q1 FY2027")   # kept even if unchanged
            ev = [e for e in hub.recent_events(conn, ["KLAC"], user_id=1) if e["kind"] == "mcff.reassessed"]
            assert ev and ev[0]["user_id"] == 1 and "after Q1 FY2027" in ev[0]["payload"]["summary"]
            th = hub.get_snapshot(conn, "KLAC", "thesis", "latest", user_id=1)
            assert th["data"]["status"] in hub.THESIS_STATES
            assert hub.get_snapshot(conn, "KLAC", "thesis", "latest", user_id=2) is None              # user 2 has no research
        finally:
            conn.close()
            hub.register("earnings.verified", hub._refresh_company)
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


# ── memory: small concept files, one company at a time ────────────────────
def test_fetch_concepts_only_downloads_the_tags_it_uses():
    urls = []
    full = facts()["facts"]["us-gaap"]

    def get(url, timeout, headers):
        urls.append(url)
        tag = url.rsplit("/", 1)[1][:-5]
        if tag in full:
            return SimpleNamespace(status_code=200, json=lambda: {"units": full[tag]["units"]})
        return SimpleNamespace(status_code=404, json=lambda: {})
    got = hub.fetch_concepts("320193", get=get)
    assert all("companyconcept/CIK0000320193/" in u for u in urls)
    assert sum("/dei/EntityCommonStockSharesOutstanding.json" in u for u in urls) == 1
    assert not any("companyfacts" in u for u in urls)
    assert len(urls) == len(hub._concept_tags()) + 1
    assert hub.build_quarters(got) == hub.build_quarters(facts())


def test_background_builds_run_one_at_a_time(monkeypatch):
    # A preceding research page may still be fetching unrelated filings.
    # Exercise the real queue on a fresh module with its own lock and worker.
    import importlib.util
    spec = importlib.util.find_spec("intel_hub")
    hub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hub)
    import threading
    import time
    live, peak, done = [0], [0], []
    lock = threading.Lock()
    monkeypatch.setattr(hub, "BUILD_PAUSE_S", 0.0)

    def fake(t, refresh=False, **kw):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.02)
        with lock:
            live[0] -= 1
            done.append(t)
    monkeypatch.setattr(hub, "quarters", fake)
    for t in ("AAA", "BBB", "CCC", "DDD", "AAA"):
        hub._spawn(t)
    for _ in range(200):
        if len(done) >= 4 and not hub._BUILDING:
            break
        time.sleep(0.01)
    assert sorted(done) == ["AAA", "BBB", "CCC", "DDD"] and peak[0] == 1


def test_debt_from_lease_inclusive_concepts():
    # Quanta Services tags noncurrent debt as LongTermDebtAndCapitalLeaseObligations
    # and the current portion as DebtCurrent; both are read and added.
    f = facts()
    us = f["facts"]["us-gaap"]
    us.pop("LongTermDebt")
    us["LongTermDebtAndCapitalLeaseObligations"] = {"units": {"USD": [fact(None, "2026-10-31", 6351.7)]}}
    us["DebtCurrent"] = {"units": {"USD": [fact(None, "2026-10-31", 639.3)]}}
    q = hub.build_quarters(f, cik="1234")[-1]
    assert q["debt"] == pytest.approx(6991.0)
    assert q["debt_basis"] == "LongTermDebtAndCapitalLeaseObligations + DebtCurrent"


def test_diluted_shares_fall_back_to_basic_and_diluted_concept():
    # Filers with no dilution difference tag one weighted-average share count.
    f = facts()
    us = f["facts"]["us-gaap"]
    shares = [fact(r["start"], r["end"], 1000.0, form=r["form"]) for r in us["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"] if r["form"] == "10-Q"]
    us["WeightedAverageNumberOfShareOutstandingBasicAndDiluted"] = {"units": {"shares": shares}}
    q = hub.build_quarters(f, cik="1234")[-1]
    assert q["diluted_shares"] is not None
    assert q["fact_sources"]["diluted_shares"]["tag"] == "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"


def test_debt_read_from_notes_payable_when_no_debt_total_is_tagged():
    f = facts()
    us = f["facts"]["us-gaap"]
    for tag in ("LongTermDebt", "LongTermDebtNoncurrent", "DebtInstrumentCarryingAmount"):
        us.pop(tag, None)
    us["LongTermNotesPayable"] = {"units": {"USD": [fact(None, "2026-10-31", 450.0)]}}
    q = hub.build_quarters(f, cik="1234")[-1]
    assert q["debt"] == pytest.approx(450.0)
    assert q["debt_basis"] == "LongTermNotesPayable"
