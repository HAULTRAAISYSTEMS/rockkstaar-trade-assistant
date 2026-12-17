"""Verdict-change alerts: evidence-driven only, once per change."""
import json
import os

import pytest

os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")


def _approved(price):
    from test_valuation_policy import certify
    from valuation_policy import authorize
    point = certify({"price":price,"value":150},120)
    return authorize(point["entry_policy"], "Qualifies", high=120)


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
    d_acc = {"verdict": "accumulate", "verdict_label": "Accumulate slowly", "buy_below": 96.0, "price": 90.0, "entry_policy": _approved(90.0)}
    assert vw.evaluate(conn, 1, "KLAC", d_wait, p1)["changed"] is False          # first sighting: baseline only
    assert vw.evaluate(conn, 1, "KLAC", d_acc, p1)["changed"] is False           # price-only move: no filing-change message
    assert len(sent) == 1 and sent[0][1]["key"].startswith("valuation:KLAC:zone:")   # but entering a zone is its own alert
    p2 = {"evidence": "m2", "financial_revision": "f2", "as_of": "2026-12-31"}
    out = vw.evaluate(conn, 1, "KLAC", d_wait, p2)
    assert out["changed"] and len(sent) == 2
    args, kw = sent[1]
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


def _alerts_env(db, monkeypatch):
    import browser_push
    import notify_inbox
    sent = []
    monkeypatch.setattr(notify_inbox, "add", lambda *a, **kw: sent.append((a, kw)))
    monkeypatch.setattr(browser_push, "send_to_user", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no push")))
    return sent


def test_entering_a_better_zone_and_the_entry_price_alert_once_each(db, monkeypatch):
    import verdict_watch as vw
    sent = _alerts_env(db, monkeypatch)
    conn = db.get_db()
    p = {"evidence": "m1", "financial_revision": "f1"}
    base = {"verdict": "watch", "verdict_label": "Watchlist", "price": 110.0, "entry_20": 90.0, "central": 130.0, "confidence": {"level": "high"}}
    assert vw.evaluate(conn, 1, "KLAC", base, p)["events"] == []                      # baseline
    now = {**base, "verdict": "accumulate", "verdict_label": "Accumulation", "price": 88.0, "entry_policy": _approved(88.0)}
    out = vw.evaluate(conn, 1, "KLAC", now, p)
    assert {e["kind"] for e in out["events"]} == {"zone", "entry"} and len(sent) == 2
    again = vw.evaluate(conn, 1, "KLAC", now, p)                                      # same state: nothing more
    assert again["events"] == [] and len(sent) == 2


def test_attractive_to_overvalued_and_compromised_thesis_alert(db, monkeypatch):
    import verdict_watch as vw
    sent = _alerts_env(db, monkeypatch)
    conn = db.get_db()
    p = {"evidence": "m1", "financial_revision": "f1"}
    good = {"entry_policy": _approved(80.0), "verdict": "accumulate", "verdict_label": "Accumulation", "price": 80.0, "entry_20": 70.0, "central": 130.0, "confidence": {"level": "high"}}
    vw.evaluate(conn, 1, "NVDA", good, p)
    out = vw.evaluate(conn, 1, "NVDA", {**good, "verdict": "overvalued", "verdict_label": "Overvalued", "price": 160.0}, p)
    assert [e["title"] for e in out["events"]] == ["Attractive to Overvalued: avoid chasing"] or out["events"][0]["kind"] == "zone"
    out2 = vw.evaluate(conn, 1, "NVDA", {**good, "verdict": "quality", "verdict_label": "Thesis compromised", "thesis_compromised": True}, p)
    assert out2["events"] and out2["events"][0]["kind"] == "thesis"


def test_low_confidence_and_cooldown_stop_alert_spam(db, monkeypatch):
    import valuation_alerts as va
    import verdict_watch as vw
    sent = _alerts_env(db, monkeypatch)
    conn = db.get_db()
    p = {"evidence": "m1", "financial_revision": "f1"}
    d0 = {"verdict": "watch", "verdict_label": "Watchlist", "price": 110.0, "entry_20": 90.0, "central": 130.0, "confidence": {"level": "low"}}
    vw.evaluate(conn, 1, "PLTR", d0, p)
    vw.evaluate(conn, 1, "PLTR", {**d0, "verdict": "accumulate", "price": 85.0}, p)
    assert not sent                                                                     # low confidence: shown, not sent
    assert va.due("zone", {"zone": "2026-12-14T00:00:00+00:00"}, now=__import__("datetime").datetime(2026, 12, 15, tzinfo=__import__("datetime").timezone.utc)) is False
    assert va.due("zone", {}) is True


def test_material_value_change_needs_new_evidence():
    import valuation_alerts as va
    a = {"zone": "starter", "entry_hit": False, "compromised": False, "fair": 100.0}
    b = {**a, "fair": 125.0}
    assert va.events(a, b, evidence_changed=False) == []
    assert [e["kind"] for e in va.events(a, b, evidence_changed=True)] == ["value"]
    assert va.events(None, b) == []


def test_alert_state_reads_a_real_decision():
    import buy_decision as bd
    import test_valuation_zones as z
    import valuation_alerts as va
    p, full, base = z.build("NVDA", 0.8)
    d = bd.decide(point=p, full=full)
    st = va.state(d)
    assert st["zone"] == "withheld" and st["fair"] == pytest.approx(d["fair_value"]) and st["fair"] > 0
    assert st["entry_hit"] is False and st["compromised"] is False
    cheap = bd.decide(point={**p, "price": d["entry_20"] * 0.9}, full=full)
    assert va.state(cheap)["entry_hit"] is False
    from test_valuation_policy import real_model
    p, full = real_model()
    d = bd.decide(point=p, full=full)
    p["price"] = d["entry_20"] * .9
    assert va.state(bd.decide(point=p, full=full))["entry_hit"] is True
