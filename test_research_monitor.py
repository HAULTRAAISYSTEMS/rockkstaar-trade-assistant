from datetime import date, timedelta
import time
import research_monitor as rm
import wealth_mcff as mc
import mcff_policy as policy
from test_wealth_routes import env, client

TODAY = date.today()
FILED = (TODAY - timedelta(days=1)).isoformat()
PERIOD = (TODAY - timedelta(days=45)).isoformat()
URL = "https://www.sec.gov/Archives/edgar/data/123/000000012326000001/doc.htm"

def fund():
    return {"ticker": "KLAC", "filing_signals": {
        "issuer_profile": {"source": "SEC submissions", "cik": "0000000123"},
        "recent_filings": [{"form": "10-Q", "filed": FILED, "period_end": PERIOD, "url": URL}],
        "signals": [{"form": "8-K", "item": "5.02", "date": FILED, "url": URL.replace("000001", "000002")}]
    }}

def test_disclosure_identity_and_dates():
    f = fund()
    f["filing_signals"]["annual_reports"] = f["filing_signals"]["recent_filings"][:]
    events = rm.disclosures(f, today=TODAY)
    assert len(events) == 2
    assert events[0]["filed"] == FILED and events[0]["period_end"] == PERIOD
    assert events[1]["label"] == "Leadership or compensation disclosure"
    f["reconciliation"] = {"cik": "456"}
    assert not rm.disclosures(f, today=TODAY)

def test_reject_invalid_and_old_disclosures():
    f = fund()
    row = f["filing_signals"]["recent_filings"][0]
    signals = f["filing_signals"]["signals"]
    signals[0]["url"] = URL.replace("www.sec.gov", "sec.gov.example.com")
    for url in [URL.replace("/123/", "/456/"), URL.replace("https:", "http:"), URL+"?x=1"]:
        row["url"] = url
        assert not rm.disclosures(f, today=TODAY)
    row["url"] = URL
    row["filed"] = (TODAY + timedelta(days=1)).isoformat()
    assert not rm.disclosures(f, today=TODAY)
    row["filed"] = (TODAY - timedelta(days=100)).isoformat()
    row["period_end"] = row["filed"]
    assert not rm.disclosures(f, today=TODAY)

def test_event_dedup_and_research_invalidation(env):
    import database
    import wealth_store
    conn = database.get_db()
    try:
        assert rm.publish_recent(conn, "KLAC", fund(), today=TODAY) == 2
        assert rm.publish_recent(conn, "KLAC", fund(), today=TODAY) == 0
        ev = wealth_store.mcff_events(["KLAC", "NVDA"], conn=conn)
        assert set(ev) == {"KLAC"} and ev["KLAC"]["date"] == FILED
        fin = {"basis": "original"}
        original = rm.draft_basis(fin, "quick")
        mc.attach_events(fin, ev["KLAC"])
        assert rm.draft_basis(fin, "quick") != original
        assert rm.draft_basis(fin, "quick") != rm.draft_basis(fin, "deep")
    finally:
        conn.close()

def test_cached_ai_draft_not_reused_after_filing(env):
    import database
    import wealth_store
    app, *_ = env
    c = client(app, 1)
    d = c.post("/api/wealth/mcff/KLAC/autodraft", json={"all": True}).get_json()
    job = d["job"]
    for _ in range(100):
        d = c.get(f"/api/wealth/mcff/KLAC/autodraft/{job}").get_json()
        if not d.get("pending"): break
        time.sleep(.05)
    assert d["ok"]
    assert c.post("/api/wealth/mcff/KLAC/autodraft", json={"all": True, "cache_only": True}).get_json()["cached"]
    assert c.post("/api/wealth/mcff/KLAC/autodraft", json={"all": True, "cache_only": True, "depth": "deep"}).get_json()["none"]
    conn = database.get_db()
    try:
        assert rm.publish_recent(conn, "KLAC", fund(), today=TODAY)
    finally:
        conn.close()
    assert c.post("/api/wealth/mcff/KLAC/autodraft", json={"all": True, "cache_only": True}).get_json()["none"]
    assert not c.get(f"/api/wealth/mcff/KLAC/autodraft/{job}").get_json()["ok"]
    assert client(app, 2).get(f"/api/wealth/mcff/KLAC/autodraft/{job}").status_code == 404

def test_filing_reassesses_only_followers(env, monkeypatch):
    import database
    import intel_hub as hub
    import wealth_store
    app, *_ = env
    c = client(app, 1)
    entry = {"score": 8, "evidence": "Research in progress"}
    assert c.post("/api/wealth/mcff/KLAC", json={"moat": entry, "buy_high": 1500}).get_json()["ok"]
    before = len(wealth_store.mcff_history(1, "KLAC"))
    conn = database.get_db()
    try:
        assert rm.publish_recent(conn, "KLAC", fund(), today=TODAY) == 2
        assert hub.process_pending(conn) == 2
        h = wealth_store.mcff_history(1, "KLAC")
        assert len(h) >= before + 1 and h[-1]["source"].startswith("filing ")
        events = [e for e in hub.recent_events(conn, ["KLAC"], user_id=1) if e["kind"] == "mcff.reassessed"]
        assert events and all(e["user_id"] == 1 for e in events)
        assert not [e for e in hub.recent_events(conn, ["KLAC"], user_id=2) if e["kind"] == "mcff.reassessed"]
    finally:
        conn.close()
