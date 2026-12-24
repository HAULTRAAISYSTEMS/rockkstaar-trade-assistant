import threading
import time

import market_engine as me


def _reset():
    me._LQ_STATE.update({"at": 0.0, "refreshing": False, "started_at": 0.0, "gen": 0, "stage": ""})
    me._LQ_CACHE.clear()
    me._LQ_WANTED.clear()


def test_a_stuck_refresh_is_replaced_and_the_feed_recovers(monkeypatch):
    _reset()
    monkeypatch.delenv("TRADESTAAR_NO_BACKGROUND", raising=False)
    release = threading.Event()
    calls = []

    def fake_refresh():
        calls.append(len(calls))
        if len(calls) == 1:
            release.wait(5)               # the first one hangs inside a provider call
            return False
        me._LQ_CACHE["XLK"] = {"at": time.time(), "quote": {"price": 100.0, "change_pct": 1.0, "epoch": time.time()}}
        return True
    monkeypatch.setattr(me, "_refresh_live_quotes", fake_refresh)
    monkeypatch.setattr(me, "_lq_share_read", lambda now: None)
    me.live_quotes(["XLK"])
    for _ in range(100):
        if calls:
            break
        time.sleep(0.01)
    assert calls == [0] and me._LQ_STATE["refreshing"]
    # Not stuck yet: no second refresh while the first is within its allowance.
    me._LQ_STATE["at"] = 0.0
    me.live_quotes(["XLK"])
    time.sleep(0.1)
    assert calls == [0]
    # Pretend it has been hanging longer than the allowance.
    me._LQ_STATE["started_at"] = time.time() - me._LQ_STUCK_S - 1
    me._LQ_STATE["at"] = 0.0
    me.live_quotes(["XLK"])
    for _ in range(200):
        if len(calls) == 2:
            break
        time.sleep(0.01)
    assert len(calls) == 2
    time.sleep(0.1)
    assert me.live_quotes(["XLK"])["XLK"]["price"] == 100.0
    release.set()                          # the old thread finishing late must not clear a newer refresh's flag
    time.sleep(0.2)
    _reset()


def test_the_old_thread_finishing_late_leaves_the_new_refresh_marked_running(monkeypatch):
    _reset()
    monkeypatch.delenv("TRADESTAAR_NO_BACKGROUND", raising=False)
    gate = threading.Event()
    monkeypatch.setattr(me, "_lq_share_read", lambda now: None)

    def hang():
        gate.wait(5)
        return False
    monkeypatch.setattr(me, "_refresh_live_quotes", hang)
    me.live_quotes(["XLK"])
    time.sleep(0.05)
    me._LQ_STATE["started_at"] = time.time() - me._LQ_STUCK_S - 1
    me._LQ_STATE["at"] = 0.0
    second_gate = threading.Event()
    monkeypatch.setattr(me, "_refresh_live_quotes", lambda: second_gate.wait(5) or False)
    me.live_quotes(["XLK"])
    time.sleep(0.05)
    gate.set()                             # first (stale) thread ends
    time.sleep(0.2)
    assert me._LQ_STATE["refreshing"] is True
    second_gate.set()
    time.sleep(0.2)
    assert me._LQ_STATE["refreshing"] is False
    _reset()


def test_status_reports_how_long_a_refresh_has_run_and_where():
    _reset()
    me._LQ_STATE.update({"refreshing": True, "started_at": time.time() - 12, "stage": "yahoo"})
    st = me.live_quotes_status()
    assert st["refreshing_for_s"] >= 11 and st["refresh_stage"] == "yahoo"
    _reset()
