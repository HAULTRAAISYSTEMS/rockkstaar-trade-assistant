"""Verdict-change alerts: evidence-driven only, once per change."""
import json
import os

import pytest

os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")


@pytest.fixture
def db(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "v.db"))
    database.init_db()
    return database


def test_change_is_reported_only_when_the_evidence_changed(db, monkeypatch):
    import browser_push
    import notify_inbox
    import verdict_watch as vw
    sent = []
    monkeypatch.setattr(notify_inbox, "add", lambda *a, **kw: sent.append((a, kw)))

    def no_push(*a, **kw):
        raise RuntimeError("no VAPID key")
    monkeypatch.setattr(browser_push, "send_to_user", no_push)
    conn = db.get_db()
    p1 = {"evidence": "m1", "financial_revision": "f1", "as_of": "2026-09-30"}
    d_wait = {"verdict": "wait", "verdict_label": "Wait for a lower price", "buy_below": 82.28}
    d_acc = {"verdict": "accumulate", "verdict_label": "Accumulate slowly", "buy_below": 96.0}
    assert vw.evaluate(conn, 1, "KLAC", d_wait, p1)["changed"] is False          # first sighting: baseline only
    assert vw.evaluate(conn, 1, "KLAC", d_acc, p1)["changed"] is False           # price-only move: no message
    assert not sent
    p2 = {"evidence": "m2", "financial_revision": "f2", "as_of": "2026-12-31"}
    out = vw.evaluate(conn, 1, "KLAC", d_wait, p2)
    assert out["changed"] and len(sent) == 1
    args, kw = sent[0]
    assert args[1] == "KLAC: Accumulate slowly → Wait for a lower price"
    assert "$96.00 to $82.28" in args[2] and kw["key"] == "verdict:KLAC:m2:f2" and kw["user_id"] == 1
    assert vw.evaluate(conn, 1, "KLAC", d_wait, p2)["changed"] is False          # once
    stored = json.loads(db.get_user_setting(1, vw.KEY + "KLAC"))
    assert stored["verdict"] == "wait" and stored["evidence"] == "m2:f2"
    conn.close()


def test_watchers_and_sweep(db, monkeypatch):
    import buy_decision as bd
    import intrinsic_research as ir
    import verdict_watch as vw
    conn = db.get_db()
    conn.execute("INSERT INTO watchlists (user_id, name, created_at) VALUES (7, 'Core', '2026-01-01')")
    wid = conn.execute("SELECT id FROM watchlists WHERE user_id = 7").fetchone()["id"]
    conn.execute("INSERT INTO watchlist_stocks (watchlist_id, ticker, added_date) VALUES (?, 'klac', '2026-01-01')", (wid,))
    conn.commit()
    assert vw.watchers(conn, "KLAC") == [7]
    seen = []
    monkeypatch.setattr(ir, "latest", lambda c, t: {"inputs": {}, "assumptions": {}})
    monkeypatch.setattr(ir, "cached", lambda c, ts, *a, **kw: {"KLAC": {"value": 90, "financial_current": True}})
    monkeypatch.setattr(ir, "apply_quality", lambda c, u, pts: pts)
    monkeypatch.setattr(bd, "decide", lambda **kw: {"verdict": "wait", "verdict_label": "Wait"})
    monkeypatch.setattr(vw, "evaluate", lambda c, u, t, d, p: seen.append((u, t, d["verdict"])) or {"changed": True})
    assert vw.sweep(conn, "KLAC") == 1 and seen == [(7, "KLAC", "wait")]
    conn.close()
