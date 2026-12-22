import threading
from datetime import datetime, timezone

import browser_push
import live_research_runner as runner


def test_sweep_starts_somewhere_new_each_five_minutes_and_loses_nobody():
    names = ["A", "B", "C", "D"]
    t0 = datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 21, 22, 5, tzinfo=timezone.utc)
    a, b = browser_push._rotated(names, t0), browser_push._rotated(names, t1)
    assert a != b and sorted(a) == sorted(b) == names
    assert browser_push._rotated([], t0) == []


def test_watchdog_fires_when_the_run_does_not_finish():
    fired = threading.Event()
    t = runner._arm_watchdog(0.05, on_expire=fired.set)
    assert fired.wait(2)
    t.cancel()


def test_watchdog_is_cancelled_by_a_run_that_finishes():
    fired = threading.Event()
    t = runner._arm_watchdog(0.2, on_expire=fired.set)
    t.cancel()
    assert not fired.wait(0.5)


def test_deadline_wrapper_cancels_its_watchdog(monkeypatch):
    made = []
    real = runner._arm_watchdog
    monkeypatch.setattr(runner, "_arm_watchdog", lambda s, on_expire=None: made.append(real(s, on_expire=lambda: None)) or made[-1])
    monkeypatch.setattr(runner, "main", lambda: 0)
    assert runner._run_with_deadline(30) == 0
    assert made and made[0].finished.is_set()


def test_a_step_that_starts_after_the_soft_budget_is_skipped(monkeypatch):
    monkeypatch.setattr(runner, "_elapsed", lambda: runner.SOFT_BUDGET + 1)
    ran, timings = [], {}
    runner._step("late", lambda: ran.append(1), timings)
    assert ran == [] and timings["late"] == "skipped"


def test_a_failing_step_does_not_stop_the_next_one(monkeypatch):
    monkeypatch.setattr(runner, "_elapsed", lambda: 0.0)
    ran, timings = [], {}

    def boom():
        raise RuntimeError("provider down")
    runner._step("a", boom, timings)
    runner._step("b", lambda: ran.append("b"), timings)
    assert ran == ["b"] and set(timings) == {"a", "b"}


def test_a_slow_network_timeout_inside_a_step_is_not_the_run_deadline(monkeypatch):
    monkeypatch.setattr(runner, "_elapsed", lambda: 0.0)
    timings = {}

    def slow():
        raise TimeoutError("socket read timed out")
    runner._step("a", slow, timings)          # swallowed like any provider failure
    assert "a" in timings

    def expired():
        raise runner._RunExpired("whole run")
    try:
        runner._step("b", expired, timings)
        assert False, "the run deadline must propagate"
    except runner._RunExpired:
        pass


def test_late_steps_rotate_so_none_is_always_the_one_skipped():
    steps = [("a", 1), ("b", 2), ("c", 3)]
    firsts = {runner._rotated_steps(steps, datetime(2026, 12, 22, 9, m, tzinfo=timezone.utc))[0][0] for m in (0, 5, 10)}
    assert firsts == {"a", "b", "c"}
    assert runner._rotated_steps([]) == []


def test_the_hard_limit_leaves_room_before_the_next_five_minute_run():
    import inspect
    seconds = inspect.signature(runner._run_with_deadline).parameters["seconds"].default
    assert seconds + 25 + 40 < 300          # watchdog plus container start and stop still ends before the next run
    assert runner.SOFT_BUDGET < seconds


def test_main_runs_every_step_and_reports_timings(monkeypatch, capsys):
    import sys, types
    monkeypatch.setattr(sys, "argv", ["x"])
    monkeypatch.setattr(runner, "run", lambda t: {"ok": 1})

    class Conn:
        def execute(self, *a, **k):
            return types.SimpleNamespace(fetchall=lambda: [])

        def commit(self): pass
        def close(self): pass
    monkeypatch.setattr(runner, "get_db", lambda: Conn())
    monkeypatch.setitem(sys.modules, "schwab", types.SimpleNamespace(quotes_user_id=lambda: 1))
    monkeypatch.setitem(sys.modules, "insider_feed", types.SimpleNamespace(sync=lambda: {}, alert_new_buys=lambda *a, **k: []))
    monkeypatch.setitem(sys.modules, "memory_edge", types.SimpleNamespace(recall_ping=lambda *a, **k: {}))
    for mod, fn, ret in [("uptime_watchdog", "run", {}), ("ipo_refresh", "run", {}), ("value_zone_scan", "run", {}),
                         ("inbox_feeds", "run", {}), ("earnings_scanner", "run_once", {})]:
        monkeypatch.setitem(sys.modules, mod, types.SimpleNamespace(**{fn: (lambda r=ret: r)}))
    assert runner.main() == 0
    out = capsys.readouterr().out
    assert '"run_seconds"' in out and '"steps"' in out and '"sweep"' in out
    assert '"insider_feed"' in out and '"earnings_scanner"' in out and '"inbox_feeds"' in out
