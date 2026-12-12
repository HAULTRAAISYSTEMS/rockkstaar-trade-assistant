"""Why-I-own-it journal: reasons, filed-rule checks, earnings reviews, alerts."""
import os

import pytest

os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")


@pytest.fixture
def db(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "j.db"))
    database.init_db()
    return database


def fund(gm, period="2026-06-30", rev=110.0):
    return {"history": [{"period_end": period, "revenue_num": rev, "gross_margin_num": gm},
                        {"period_end": "2025-06-30", "revenue_num": 100.0, "gross_margin_num": 60.0}]}


REASONS = [{"text": "Pricing power: gross margin stays above 55%", "metric": "gross_margin", "op": "min", "value": 55},
           {"text": "Management is excellent"},
           {"text": "", "metric": "gross_margin"},                                   # dropped: no text
           {"text": "Bad rule kept as words", "metric": "nope", "op": "min", "value": 5}]


def test_save_and_review(db):
    import own_journal as oj
    j = oj.save(1, "KLAC", REASONS, {"price": 140.0, "verdict_label": "Overpriced at this price", "cents_central": 158})
    assert [r["text"] for r in j["reasons"]] == [REASONS[0]["text"], "Management is excellent", "Bad rule kept as words"]
    assert j["reasons"][0]["rule"] == {"metric": "gross_margin", "op": "min", "value": 55.0, "note": ""}
    assert "rule" not in j["reasons"][2] and j["entry"]["price"] == 140.0
    r = oj.review(oj.load(1, "KLAC"), fund(61.0), {"verdict_label": "Wait for a lower price", "price": 120.0})
    assert [x["status"] for x in r["rows"]] == ["holding", "judge", "judge"] and r["broken"] == 0
    assert r["then"]["verdict"] == "Overpriced at this price" and r["now"]["verdict"] == "Wait for a lower price"
    # Editing keeps the original entry snapshot.
    j2 = oj.save(1, "KLAC", REASONS[:1], {"price": 99.0})
    assert j2["entry"]["price"] == 140.0
    with pytest.raises(ValueError):
        oj.save(1, "KLAC", [{"text": "  "}])


def test_sweep_records_each_period_once_and_alerts_on_newly_broken(db, monkeypatch):
    import browser_push
    import notify_inbox
    import own_journal as oj
    sent = []
    monkeypatch.setattr(browser_push, "send_to_user", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no push")))
    monkeypatch.setattr(notify_inbox, "add", lambda *a, **kw: sent.append((a, kw)))
    oj.save(3, "KLAC", REASONS[:2])
    conn = db.get_db()
    assert oj.owners(conn, "KLAC") == [3]
    assert oj.sweep(conn, "KLAC", fund(61.0, "2026-06-30")) == 0          # holding: review recorded, no alert
    assert oj.sweep(conn, "KLAC", fund(50.0, "2026-06-30")) == 0          # same period: not reviewed twice
    assert oj.sweep(conn, "KLAC", fund(50.0, "2026-09-30")) == 1          # new period breaks the rule
    assert len(sent) == 1 and "a reason you own it just broke" in sent[0][0][1]
    assert "Pricing power" in sent[0][0][2] and sent[0][1]["key"] == "journal:KLAC:2026-09-30"
    assert oj.sweep(conn, "KLAC", fund(49.0, "2026-12-31")) == 0          # still broken: not newly broken
    reviews = oj.load(3, "KLAC")["reviews"]
    assert [v["period_end"] for v in reviews] == ["2026-06-30", "2026-09-30", "2026-12-31"]
    conn.close()


def test_journal_route_renders_and_saves(db, monkeypatch):
    import web_app
    import app as legacy
    import wealth_routes
    monkeypatch.setattr(legacy, "_auth_required", lambda: False)
    monkeypatch.setattr("fundamentals_engine.get_fundamentals", lambda t: fund(61.0))
    monkeypatch.setattr("intrinsic_research.portfolio_view", lambda *a, **kw: {})
    monkeypatch.setattr("wealth_service.default_price_lookup", lambda ts: {})
    web_app.app.config["WTF_CSRF_ENABLED"] = False
    try:
        c = web_app.app.test_client()
        with c.session_transaction() as s:
            s["user_id"] = 1
        html = c.get("/api/wealth/own-journal/KLAC").get_json()["html"]
        assert "Why I own it" in html and "Write your reasons" in html
        r = c.post("/api/wealth/own-journal/KLAC", json={"reasons": REASONS[:2]}).get_json()
        assert r["ok"] and "Pricing power" in r["html"] and "holding" in r["html"]
        assert c.post("/api/wealth/own-journal/KLAC", json={"reasons": []}).status_code == 400
    finally:
        web_app.app.config["WTF_CSRF_ENABLED"] = True
