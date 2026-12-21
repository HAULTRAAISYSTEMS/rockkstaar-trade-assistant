"""Stale-while-revalidate for fundamentals, one load per company, and the gentle warmer."""
import threading
import time

import pytest

import database
import fundamentals_engine as fe
import fundamentals_warm as warm


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    fe._REFRESHING.clear()
    fe._INFLIGHT.clear()
    yield
    fe._REFRESHING.clear()


def card(**kw):
    return {"ticker": "KLAC", "scorecard_version": fe.SCORECARD_VERSION, **kw}


def test_day_old_scorecard_is_served_at_once_and_refreshed_in_the_background(monkeypatch):
    done = threading.Event()
    calls = []
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: None)
    monkeypatch.setattr(database, "get_fundamentals_cache_aged", lambda t: (card(score=7), 30.0))
    monkeypatch.setattr(fe, "_get_fundamentals_cold", lambda t, force: (calls.append(t), done.set()))
    start = time.time()
    first = fe.get_fundamentals("klac")
    assert time.time() - start < 1 and first["score"] == 7
    assert first["_cache"] == {"stale": True, "age_hours": 30.0, "refreshing": True}
    assert done.wait(3) and calls == ["KLAC"]


def test_a_burst_of_page_views_starts_one_refresh(monkeypatch):
    gate, calls = threading.Event(), []
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: None)
    monkeypatch.setattr(database, "get_fundamentals_cache_aged", lambda t: (card(), 30.0))
    monkeypatch.setattr(fe, "_get_fundamentals_cold", lambda t, force: (calls.append(t), gate.wait(3)))
    for _ in range(5):
        assert fe.get_fundamentals("KLAC")["_cache"]["refreshing"]
    time.sleep(.2)
    gate.set()
    assert calls == ["KLAC"]


def test_older_than_a_week_or_an_old_scorecard_build_loads_in_full(monkeypatch):
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: None)
    monkeypatch.setattr(fe, "_get_fundamentals_cold", lambda t, force: {"cold": True})
    monkeypatch.setattr(database, "get_fundamentals_cache_aged", lambda t: (card(), fe.STALE_OK_HOURS + 1))
    assert fe.get_fundamentals("KLAC") == {"cold": True}
    monkeypatch.setattr(database, "get_fundamentals_cache_aged",
                        lambda t: ({"scorecard_version": "old"}, 30.0))
    assert fe.get_fundamentals("KLAC") == {"cold": True}


def test_refresh_requested_skips_the_cache_and_fresh_cache_is_untouched(monkeypatch):
    monkeypatch.setattr(fe, "_get_fundamentals_cold", lambda t, force: {"cold": force})
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: card(fresh=True))
    assert fe.get_fundamentals("KLAC")["fresh"] is True
    assert fe.get_fundamentals("KLAC", force_refresh=True) == {"cold": True}


def test_two_tabs_opening_the_same_company_share_one_load(monkeypatch):
    store, calls = {}, []
    monkeypatch.setattr(database, "get_fundamentals_cache", lambda t: store.get(t))
    monkeypatch.setattr(database, "get_fundamentals_cache_aged", lambda t: None)

    def cold(t, force):
        calls.append(t)
        time.sleep(.3)
        store[t] = card(loaded=True)
        return store[t]
    monkeypatch.setattr(fe, "_get_fundamentals_cold", cold)
    out = []
    threads = [threading.Thread(target=lambda: out.append(fe.get_fundamentals("KLAC"))) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert calls == ["KLAC"] and len(out) == 3 and all(o["loaded"] for o in out)


def test_aged_cache_read_returns_data_and_age(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"), raising=False)
    database.init_db() if hasattr(database, "init_db") else None
    database.save_fundamentals_cache("KLAC", card(x=1))
    data, age = database.get_fundamentals_cache_aged("klac")
    assert data["x"] == 1 and 0 <= age < 1
    assert database.get_fundamentals_cache_aged("NOPE") is None


def test_warmer_only_reloads_due_sec_sourced_companies_and_stops_when_busy():
    v = "v9"
    rows = {"AAA": ({"scorecard_version": v}, 25.0),                              # due
            "BBB": ({"scorecard_version": v}, 5.0),                               # fresh
            "CCC": ({"scorecard_version": v, "data_source_note": "FMP"}, 99.0),   # not SEC: spare the free plan
            "DDD": ({"scorecard_version": "old"}, 2.0),                           # rebuilt after a scorecard change
            "EEE": None}                                                          # never opened
    assert warm.pick(["aaa", "BBB", "CCC", "DDD", "EEE", "AAA"], rows.get, v) == ["AAA", "DDD"]
    seen, state = [], {"n": 0}

    def busy():
        state["n"] += 1
        return state["n"] > 1
    assert warm.run(["AAA", "DDD"], load=seen.append, busy=busy, sleep=lambda s: None) == ["AAA"]
    assert seen == ["AAA"]


def test_report_card_says_when_it_is_showing_saved_data():
    import report_card
    assert "30 hours old" in report_card._stale_note({"_cache": {"stale": True, "age_hours": 30.0, "refreshing": True}})
    assert report_card._stale_note({}) is None


def test_step_timer_records_each_step_and_flags_slow_ones(caplog):
    import logging
    import fundamentals_engine as fe
    t = fe._StepTimer("ZZZ")
    with t.step("a"):
        pass
    with t.step("a"):
        pass
    t.steps["slow"] = 5.0
    with caplog.at_level(logging.INFO, logger=fe.logger.name):
        s = t.log()
    assert set(s["steps_s"]) == {"a", "slow"} and s["total_s"] >= 0
    assert "slow=5.0s" in caplog.text
