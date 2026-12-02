"""Only one full EDGAR company-facts document is downloaded and parsed per
process at a time (memory: a burst of rebuilds froze the app)."""
import threading
import time

import fundamentals_engine as fe


def test_company_facts_downloads_never_overlap(monkeypatch):
    live, peak = [0], [0]
    lock = threading.Lock()

    def fake(ticker):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.03)
        with lock:
            live[0] -= 1
        return {"ticker": ticker}
    fe.clear_edgar_extract_cache()
    monkeypatch.setattr(fe, "_fetch_fundamentals_edgar", fake)
    threads = [threading.Thread(target=fe.fetch_fundamentals_edgar, args=(t,)) for t in ("AAA", "BBB", "CCC", "DDD")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert peak[0] == 1
    fe.clear_edgar_extract_cache()


def test_waiter_gets_none_instead_of_hanging(monkeypatch):
    fe.clear_edgar_extract_cache()
    monkeypatch.setattr(fe, "EDGAR_FACTS_WAIT", 0.05)
    monkeypatch.setattr(fe, "_fetch_fundamentals_edgar", lambda t: {"ticker": t})
    assert fe.EDGAR_FACTS_GATE.acquire(timeout=1)
    try:
        with fe.edgar_facts_slot(0.05) as ok:
            assert ok is False
    finally:
        fe.EDGAR_FACTS_GATE.release()
    assert fe.fetch_fundamentals_edgar("EEE") == {"ticker": "EEE"}
    fe.clear_edgar_extract_cache()


def test_quarter_facts_shares_the_slot(monkeypatch):
    import quarter_facts as qf
    monkeypatch.setattr(fe, "_edgar_cik", lambda t: ("0000320193", "X"))
    assert fe.EDGAR_FACTS_GATE.acquire(timeout=1)
    try:
        monkeypatch.setattr(fe, "EDGAR_FACTS_WAIT", 0.05)
        monkeypatch.setattr(fe, "edgar_facts_slot", lambda wait=0.05, _f=fe.edgar_facts_slot: _f(0.05))
        assert qf.fetch_facts("AAPL") == (None, "0000320193")
    finally:
        fe.EDGAR_FACTS_GATE.release()


def test_scorecard_built_without_edgar_for_a_busy_slot_is_not_cached(monkeypatch):
    import database
    saved = []
    monkeypatch.setattr(database, "save_fundamentals_cache", lambda t, r: saved.append(t))
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: None)

    def raw(t):
        fe._EDGAR_BUSY.skipped = True
        return {"ticker": t}
    monkeypatch.setattr(fe, "fetch_fundamentals_raw", raw)
    monkeypatch.setattr(fe, "score_fundamentals", lambda r: {"capital": {}})
    out = fe.get_fundamentals("ZZZ")
    assert saved == [] and "refresh in a minute" in out["source_notes"][-1]
    monkeypatch.setattr(fe, "fetch_fundamentals_raw", lambda t: {"ticker": t})
    fe.get_fundamentals("ZZZ")
    assert saved == ["ZZZ"]
