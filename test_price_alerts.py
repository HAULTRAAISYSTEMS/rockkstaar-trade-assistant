"""Price alerts fire: the checker, the chart API and re-arming."""
import os

import pytest

os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")
os.environ.setdefault("SECRET_KEY", "test-only-price-alerts")


@pytest.fixture
def db(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    return database


@pytest.fixture
def client(db, monkeypatch):
    import app as legacy
    import web_app
    monkeypatch.setattr(legacy, "_MKT_AVAILABLE", False)
    web_app.app.config["WTF_CSRF_ENABLED"] = False
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    yield c
    web_app.app.config["WTF_CSRF_ENABLED"] = True


def test_direction_and_crossing():
    import price_alert_engine as pae
    assert pae.direction_for(110, 100) == "above" and pae.direction_for(90, 100) == "below"
    assert pae.crossed("above", 110, 110) and not pae.crossed("above", 110, 109.99)
    assert pae.crossed("below", 90, 89.5) and not pae.crossed("below", 90, None)


def test_alert_fires_once_and_notifies(db, monkeypatch):
    import price_alert_engine as pae
    import browser_push
    sent = []
    monkeypatch.setattr(browser_push, "send_to_user", lambda uid, payload, conn=None: sent.append((uid, payload)))
    monkeypatch.setattr(pae, "_telegram", lambda *a: None)
    aid = db.create_price_alert(7, "NVDA", "above", 170.0)
    assert pae.check_once(quotes={"NVDA": {"price": 169.9}})["fired"] == []
    assert pae.check_once(quotes={"NVDA": {"price": 170.2}})["fired"] == [aid]
    assert pae.check_once(quotes={"NVDA": {"price": 171}})["fired"] == []      # once only
    assert sent and sent[0][0] == 7 and "NVDA" in sent[0][1]["title"] and sent[0][1]["tag"] == f"price-{aid}"
    row = [a for a in db.get_price_alerts(7) if a["id"] == aid][0]
    assert not row["enabled"] and row["triggered_at"] and row["triggered_price"] == pytest.approx(170.2)
    db.set_price_alert_enabled(aid, 7, True)                                    # resume re-arms
    row = [a for a in db.get_price_alerts(7) if a["id"] == aid][0]
    assert row["enabled"] and row["triggered_at"] is None


def test_chart_api_sets_direction_from_current_price(client):
    r = client.post("/api/alerts/price", json={"ticker": "goog", "price": 300, "current": 297.1, "note": "Line"})
    a = r.get_json()["alert"]
    assert a["direction"] == "above" and a["ticker"] == "GOOG" and a["price"] == 300
    r = client.post("/api/alerts/price", json={"ticker": "GOOG", "price": 290, "current": 297.1})
    assert r.get_json()["alert"]["direction"] == "below"
    # The same line twice re-arms instead of erroring on the unique key.
    assert client.post("/api/alerts/price", json={"ticker": "GOOG", "price": 300, "current": 297.1}).get_json()["ok"]
    got = client.get("/api/alerts/price?ticker=GOOG").get_json()["alerts"]
    assert sorted(x["price"] for x in got) == [290, 300] and got[0]["source"] == "chart"
    assert client.delete(f"/api/alerts/price/{got[0]['id']}").get_json()["ok"]
    assert len(client.get("/api/alerts/price?ticker=GOOG").get_json()["alerts"]) == 1
    assert client.post("/api/alerts/price", json={"ticker": "GOOG", "price": -1}).status_code == 400
    assert client.post("/api/alerts/price", json={"ticker": "<x>", "price": 5}).status_code == 400


def test_chart_has_alert_controls():
    js = open("static/js/chart_tools.js", encoding="utf-8").read()
    assert "data-ct-cmd=\"alert\"" in js and "function ctAlertFromSelected()" in js
    assert "ctDrawAlerts(ctx, dim, axisLabels)" in js and "KeyW" in js


def test_valuation_level_follows_new_evidence_and_respects_confidence(client, db, monkeypatch):
    import intrinsic_research as ir
    import price_alert_engine as pae
    import notify_inbox
    from datetime import datetime, timezone

    state = {"value": 100, "price": 90, "bear": 80, "bull": 120, "as_of": "2026-09-30",
             "current": True, "decision_current": True, "financial_current": True, "confidence": {"level": "medium"},
             "evidence": "model-a", "financial_revision": "filing-a"}
    from test_valuation_policy import certify
    from valuation_policy import authorize

    def snapshot(*args, **kwargs):
        p = certify({**state, "model_value": state["value"]}, 95)
        p["investor_zone"] = {"high": 95}
        p["entry_policy"] = authorize(p["entry_policy"], "Qualifies", high=95)
        return {"TSLA": p}

    monkeypatch.setattr(ir, "cached", snapshot)
    monkeypatch.setattr(ir, "saved_quality", lambda *a, **kw: {"TSLA": ("Qualifies", 36)})
    changes, fired = [], []
    monkeypatch.setattr(notify_inbox, "add", lambda *a, **kw: changes.append(a))
    monkeypatch.setattr(pae, "_deliver", lambda r, p, conn: fired.append((r["target_price"], p)))
    url = "/api/wealth/intrinsic/TSLA/dollar-value"
    assert client.get(url).get_json()["ladder"][2]["price"] == 80
    assert client.post(url, json={"discount_bps": 2000, "expected_price": 81}).status_code == 409
    assert client.post(url, json={"discount_bps": 2000, "expected_price": 80}).status_code == 201
    assert client.post(url, json={"discount_bps": 2000, "expected_price": 80}).status_code == 409
    now = datetime.now(timezone.utc)
    quote = {"TSLA": {"price": 91, "as_of": now.isoformat()}}
    assert not pae.check_once(quotes=quote, now=now)["fired"]
    assert not changes
    state.update(value=105, evidence="model-b")  # capital-cost evidence, same filing
    assert not pae.check_once(quotes=quote, now=now)["fired"]
    assert db.get_price_alerts(1)[0]["target_price"] == 84 and not changes
    state.update(value=110, evidence="model-c", financial_revision="filing-b",
                 confidence={"level": "low"})
    quote["TSLA"]["price"] = 80
    assert not pae.check_once(quotes=quote, now=now)["fired"]
    assert client.post(url, json={"discount_bps": 4000, "expected_price": 66}).status_code == 409
    assert db.get_price_alerts(1)[0]["target_price"] == 84 and not changes
    state.update(confidence={"level": "medium"}, current=False, decision_current=False)
    # The stricter policy pauses target updates until the model and quote are current.
    assert not pae.check_once(quotes={}, now=now)["fired"]
    assert not changes
    state.update(current=True, decision_current=True)
    quote["TSLA"]["as_of"] = "2000-01-01T21:00:00Z"
    assert not pae.check_once(quotes=quote, now=now)["fired"]
    quote["TSLA"]["as_of"] = now.isoformat()
    assert pae.check_once(quotes=quote, now=now)["fired"]
    assert fired == [(88, 80)] and len(changes) == 1
    assert "$84.00 to $88.00" in changes[0][2]
    assert not pae.check_once(quotes=quote, now=now)["fired"]


def test_distinct_discount_levels_can_share_a_rounded_alert_price(client, monkeypatch):
    import intrinsic_research as ir

    point = {"value": 1.01, "price": 1.30, "current": True, "decision_current": True,
             "confidence": {"level": "medium"}, "evidence": "model", "financial_revision": "filings"}
    from test_valuation_policy import certify
    from valuation_policy import authorize
    point = certify({**point, "model_value": point["value"]}, .9)
    point["investor_zone"] = {"high": .9}
    point["entry_policy"] = authorize(point["entry_policy"], "Qualifies", high=.9)
    monkeypatch.setattr(ir, "cached", lambda *a, **kw: {"FIX": dict(point)})
    monkeypatch.setattr(ir, "saved_quality", lambda *a, **kw: {"FIX": ("Qualifies", 36)})
    url = "/api/wealth/intrinsic/FIX/dollar-value"
    for discount in (2000, 2001):
        assert client.post(url, json={"discount_bps": discount, "expected_price": .80}).status_code == 201


def test_hurdle_alert_follows_the_buy_decision_and_fires_once(client, db, monkeypatch):
    """5-year hurdle alert: set from the Thesis card, follows new filings, gated on
    quality and confidence, fires on a fresh print under the hurdle price."""
    from datetime import datetime, timezone
    from unittest.mock import patch
    import app as legacy
    import buy_decision as bd
    import intrinsic_research as ir
    import notify_inbox
    import price_alert_engine as pae
    import test_buy_decision as tb

    from test_valuation_policy import real_model
    import wealth_store
    state, full = real_model(investor_zone={"high": 100})
    state.update(price=state["value"] * 1.2, evidence="model-a", financial_revision="filing-a")
    wealth_store.save_research(1, "ACME", {"buy_high": 100}, previous={})
    monkeypatch.setattr(ir, "cached", lambda *a, **kw: {"ACME": dict(state)})
    monkeypatch.setattr(ir, "saved_quality", lambda *a, **kw: {"ACME": ("Qualifies", 36)})
    monkeypatch.setattr(ir, "latest", lambda conn, t: full)
    changes, fired = [], []
    monkeypatch.setattr(notify_inbox, "add", lambda *a, **kw: changes.append(a))
    monkeypatch.setattr(pae, "_deliver", lambda r, p, conn: fired.append((r["target_price"], p, r.get("hurdle"))))
    expected = pae.hurdle_target(state, full, .10)
    assert expected and expected < state["price"]

    ctx = {"point": state, "full": full, "methods": {"rows": []}}
    with patch.object(legacy, "_thesis_methods_context", return_value=ctx):
        url = "/api/thesis/decision/ACME/alert"
        assert client.post(url, json={"expected_price": expected + 1}).status_code == 409
        assert client.post(url, json={"expected_price": expected}).status_code == 201
        assert client.post(url, json={"expected_price": expected}).status_code == 409      # one per company
        card = client.get("/api/thesis/decision/ACME").get_json()["html"]
        assert "Alert me below" in card
    row = db.get_price_alerts(1)[0]
    assert row["direction"] == "below" and row["source"] == "hurdle" and row["target_price"] == expected

    now = datetime.now(timezone.utc)
    quote = {"ACME": {"price": expected + 0.5, "as_of": now.isoformat()}}
    assert not pae.check_once(quotes=quote, now=now)["fired"]
    state.update(confidence={"level": "low", "reasons": ["x"]})               # low confidence pauses it
    quote["ACME"]["price"] = expected - 1
    assert not pae.check_once(quotes=quote, now=now)["fired"]
    state.update(confidence={"level": "medium", "reasons": []},
                 evidence="model-b", financial_revision="filing-b")
    # A stricter saved ceiling must be followed even if the valuation formula is unchanged.
    from valuation_policy import alert_target
    old = wealth_store.get_research(1, "ACME")
    wealth_store.save_research(1, "ACME", {"buy_high": expected * .8}, previous=old)
    state["investor_zone"] = {"high": expected * .8}
    new_target = pae.hurdle_target(state, full, .10)
    quote["ACME"]["price"] = new_target - 0.01
    assert pae.check_once(quotes=quote, now=now)["fired"]
    assert fired[0][0] == new_target and fired[0][2] == .10
    assert len(changes) == (1 if new_target != expected else 0)
    assert not pae.check_once(quotes=quote, now=now)["fired"]


def test_hurdle_alert_refused_without_quality(client, monkeypatch):
    from unittest.mock import patch
    import app as legacy
    import buy_decision as bd
    import test_buy_decision as tb
    oe = bd.owner_earnings_value(tb.INPUTS, .09, .10)["value"]
    p = {**tb.point(value=oe, price=oe, quality="Insufficient evidence"), "financial_current": True,
         "evidence": "e", "financial_revision": "f"}
    with patch.object(legacy, "_thesis_methods_context", return_value={"point": p, "full": tb.full_for(oe), "methods": {}}):
        assert client.post("/api/thesis/decision/ACME/alert", json={"expected_price": 1}).status_code == 409
