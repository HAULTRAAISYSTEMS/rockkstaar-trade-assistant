import live_research_runner as runner

class FakeConn:
    def __init__(self): self.committed=False; self.closed=False
    def execute(self,sql,params=None):
        class Cursor:
            def fetchone(self): return {"id":7,"username":"admin","is_admin":1}
        return Cursor()
    def commit(self): self.committed=True
    def close(self): self.closed=True
class News:
    articles=({"headline":"NVIDIA announces update","source":"Company News","url":"https://example.com/nvda","summary":"Verified provider summary","published_at":"2026-08-27T00:00:00Z"},)
def empty_discovery(**kwargs): return [],{"events_discovered":0,"tickers_resolved":0,"low_importance":0,"stale":0,"malformed":0,"provider_failures":[]}

def test_runner_uses_phase6_draft_ingestion(monkeypatch):
    conn=FakeConn(); captured={}
    monkeypatch.setattr(runner,"get_db",lambda:conn); monkeypatch.setattr(runner,"discover_market_news",empty_discovery); monkeypatch.setattr(runner,"fetch_headlines",lambda ticker:News())
    def fake_ingest(items,actor,db): captured.setdefault("batches",[]).append(list(items)); captured["actor"]=actor; return {"created":len(captured["batches"][-1]),"duplicates":0,"skipped":0,"errors":[]}
    monkeypatch.setattr(runner,"ingest",fake_ingest); result=runner.run(["NVDA"])
    assert result["drafts_created"]==1 and captured["actor"]["is_admin"] is True and captured["batches"][-1][0].ticker=="NVDA" and conn.committed and conn.closed

def test_runner_provider_failure_is_contained(monkeypatch):
    conn=FakeConn(); monkeypatch.setattr(runner,"get_db",lambda:conn); monkeypatch.setattr(runner,"discover_market_news",empty_discovery)
    monkeypatch.setattr(runner,"fetch_headlines",lambda ticker:(_ for _ in ()).throw(RuntimeError("provider down"))); monkeypatch.setattr(runner,"ingest",lambda *a,**k:{"created":0,"duplicates":0,"skipped":0,"errors":[]})
    result=runner.run(["NVDA"]); assert result["drafts_created"]==0 and result["provider_failures"]==["NVDA:RuntimeError"] and conn.committed and conn.closed

def test_default_universe_includes_nvda(monkeypatch): monkeypatch.delenv("LIVE_RESEARCH_TICKERS",raising=False); assert "NVDA" in runner._tickers_from_env()

def test_sweep_stops_starting_tickers_after_budget(monkeypatch):
    conn=FakeConn(); seen=[]
    monkeypatch.setattr(runner,"get_db",lambda:conn); monkeypatch.setattr(runner,"discover_market_news",empty_discovery)
    monkeypatch.setattr(runner,"ingest",lambda *a,**k:{"created":0,"duplicates":0,"skipped":0,"errors":[]})
    clock={"t":0.0}
    def slow(ticker): seen.append(ticker); clock["t"]+=40; return News()
    monkeypatch.setattr(runner,"fetch_headlines",slow); monkeypatch.setattr(runner,"_elapsed",lambda:clock["t"])
    result=runner.run(["A","B","C","D","E"])
    assert len(seen)==3 and result["provider_failures"]==["sweep_budget:2_tickers_deferred"] and conn.committed and conn.closed

def test_rotated_for_budget_covers_every_ticker_across_runs():
    names=["A","B","C"]
    firsts={runner._rotated_for_budget(names, now=i*300)[0] for i in range(3)}
    assert firsts==set(names) and sorted(runner._rotated_for_budget(names, now=300))==names
