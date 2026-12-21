import pytest

import startup_schema as ss


class Lock(Exception):
    pgcode = "55P03"


def _flaky(fail_times, exc=Lock):
    calls = {"n": 0}

    def init():
        calls["n"] += 1
        if calls["n"] <= fail_times:
            raise exc("canceling statement due to lock timeout")
    return init, calls


def test_second_try_succeeds_after_a_lock_wait():
    init, calls = _flaky(1)
    waits = []
    assert ss.run(init, schema_present=lambda: True, production=True, sleep=waits.append) == "ok"
    assert calls["n"] == 2 and waits == [6.0]


def test_still_locked_but_tables_exist_serves_degraded_in_production():
    init, calls = _flaky(99)
    assert ss.run(init, schema_present=lambda: True, production=True, sleep=lambda s: None) == "degraded"
    assert calls["n"] == 4


def test_still_locked_and_no_tables_stops_the_start():
    init, _ = _flaky(99)
    with pytest.raises(Lock):
        ss.run(init, schema_present=lambda: False, production=True, sleep=lambda s: None)


def test_other_errors_still_stop_the_start_at_once():
    init, calls = _flaky(99, exc=ValueError)
    with pytest.raises(ValueError):
        ss.run(init, schema_present=lambda: True, production=True, sleep=lambda s: None)
    assert calls["n"] == 1


def test_development_never_blocks_on_a_lock():
    init, _ = _flaky(99)
    assert ss.run(init, schema_present=lambda: False, production=False, sleep=lambda s: None) == "degraded"


def test_background_retry_stops_once_it_works():
    init, calls = _flaky(2)
    t = ss.retry_in_background(init, every=0, tries=5, sleep=lambda s: None)
    t.join(2)
    assert calls["n"] == 3 and not t.is_alive()
