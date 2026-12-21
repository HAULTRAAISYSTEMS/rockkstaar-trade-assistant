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
