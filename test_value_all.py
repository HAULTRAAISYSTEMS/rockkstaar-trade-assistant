"""Value all: paced, capped, resumable status."""
import os

import pytest

os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")


@pytest.fixture
def db(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "va.db"))
    database.init_db()
    return database


def test_values_only_what_needs_it_paced_and_capped(db, monkeypatch):
    import value_all as va
    current = {"KLAC"}
    monkeypatch.setattr(va, "needs_model", lambda conn, t: t not in current)
    monkeypatch.setattr(va, "MAX_PER_RUN", 3)
    built, naps = [], []

    def ensure(conn, t):
        if t == "BAD":
            raise RuntimeError("boom")
        built.append(t)
    state = va.start(1, ["KLAC", "AMAT", "BAD", "ANET", "LRCX"], ensure, get_db=db.get_db,
                     sleep=naps.append, background=False)
    assert built == ["AMAT", "ANET"] and naps == [va.GAP_SECONDS] * 2
    s = va.status(1)
    assert not s["running"] and s["done"] == 3 and s["failed"] == ["BAD"]
    assert s["already_current"] == 1 and s["left_for_later"] == 1 and s["finished"]
    none = va.start(1, ["KLAC"], ensure, get_db=db.get_db, background=False)
    assert none["total"] == 0 and not none["running"]


def test_value_all_route(db, monkeypatch):
    import web_app
    import app as legacy
    import value_all as va
    monkeypatch.setattr(legacy, "_auth_required", lambda: False)
    monkeypatch.setattr(legacy, "_all_watch_tickers", lambda: ["AMAT"])
    calls = []
    monkeypatch.setattr(va, "start", lambda user, tickers, ensure, get_db: calls.append(tickers) or {"running": True, "total": 1, "done": 0})
    web_app.app.config["WTF_CSRF_ENABLED"] = False
    try:
        c = web_app.app.test_client()
        with c.session_transaction() as s:
            s["user_id"] = 1
        r = c.post("/api/valuation/value-all", json={}).get_json()
        assert r["ok"] and r["running"] and calls == [["AMAT"]]
        assert c.get("/api/valuation/value-all").get_json()["ok"]
    finally:
        web_app.app.config["WTF_CSRF_ENABLED"] = True
