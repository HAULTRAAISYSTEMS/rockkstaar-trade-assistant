"""'Value all': build or refresh saved valuations for a whole watchlist.

Runs in one background thread per user, a few seconds apart, and caps each
run, so a large watchlist never bursts the free data-plan limits (FMP free:
250 calls a day). Progress lives in user_settings so any worker can report it.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

KEY = "value_all_job"
MAX_PER_RUN = 40
GAP_SECONDS = 6
STALE_SECONDS = 30 * 60
_RUNNING: set = set()
_LOCK = threading.Lock()


def needs_model(conn, ticker):
    import intel_hub as hub
    import intrinsic_research as research
    import intrinsic_value as iv
    p = research.latest(conn, ticker)
    return (not p or p.get("version") != iv.VERSION or
            ((p["inputs"].get("quarter_schema") or 0) < hub.QUARTERS_SCHEMA and not p["inputs"].get("filed_basis")))


def status(user):
    from database import get_user_setting
    try:
        s = json.loads(get_user_setting(user, KEY, "") or "{}")
    except (TypeError, ValueError):
        s = {}
    if s.get("running") and time.time() - float(s.get("beat") or 0) > STALE_SECONDS:
        s["running"] = False                      # a restarted worker left it unfinished
    return s


def _save(user, state):
    from database import set_user_setting
    state["beat"] = time.time()
    set_user_setting(user, KEY, json.dumps(state))


def start(user, tickers, ensure, *, get_db, sleep=time.sleep, background=True):
    """Queue every ticker without a current model. Returns the initial state."""
    if status(user).get("running"):
        return {**status(user), "already": True}
    conn = get_db()
    try:
        todo = [t for t in tickers if needs_model(conn, t)]
    finally:
        conn.close()
    skipped = max(0, len(todo) - MAX_PER_RUN)
    todo = todo[:MAX_PER_RUN]
    state = {"running": bool(todo), "total": len(todo), "done": 0, "current": None, "failed": [],
             "already_current": len(tickers) - len(todo) - skipped, "left_for_later": skipped,
             "started": datetime.now(timezone.utc).isoformat()}
    _save(user, state)
    if not todo:
        return state

    def run():
        with _LOCK:
            if user in _RUNNING:
                return
            _RUNNING.add(user)
        try:
            for i, t in enumerate(todo):
                state["current"] = t
                _save(user, state)
                c = get_db()
                try:
                    ensure(c, t)
                except Exception as exc:
                    logger.info("value all %s: %s", t, exc)
                    state["failed"].append(t)
                finally:
                    c.close()
                state["done"] = i + 1
                _save(user, state)
                if i + 1 < len(todo):
                    sleep(GAP_SECONDS)
        finally:
            state.update(running=False, current=None, finished=datetime.now(timezone.utc).isoformat())
            _save(user, state)
            with _LOCK:
                _RUNNING.discard(user)

    if background:
        threading.Thread(target=run, daemon=True, name=f"value-all-{user}").start()
    else:
        run()
    return state
