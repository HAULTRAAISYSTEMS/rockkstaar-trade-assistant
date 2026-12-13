"""Radar scanners, early-momentum rules, news alerts and the alert
performance log. Quotes, tickers and stories are made-up fixtures."""
import time
from datetime import datetime, timedelta, timezone

import pytest

import database
import radar
import radar_alerts as ra


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    import radar_data
    monkeypatch.setattr(radar, "DIR", tmp_path / "radar")
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "m.db"))
    database.init_db()
    monkeypatch.setattr(radar_data, "float_for", lambda sym, **kw: {"float": None, "outstanding": None})
    monkeypatch.setattr(radar_data, "profile_for", lambda sym, now, **kw: None)
    radar_data._float_cache.clear()
    yield


def row(sym, price, gain, rvol, *, float_out=5e6, news=True):
    cat = {"headline": f"{sym} wins contract", "published_at": datetime.now(timezone.utc).isoformat(),
           "label": "Government contract", "score": 70} if news else None
    return {"symbol": sym, "price": price, "gain_pct": gain, "rvol": rvol, "status": "Normal", "volume": 1e6,
            "float_info": {"float": None, "outstanding": float_out}, "catalyst": cat, "catalyst_checked": 1,
            "session": "regular", "spread_pct": 0.4}


def test_three_scanners_have_their_own_defaults_and_settings():
    c = radar.clean_criteria({})
    assert radar.mode_criteria(c, "early")["gain_min"] == 2.0 and radar.mode_criteria(c, "early")["rvol_min"] == 2.0
    assert radar.mode_criteria(c, "developing")["gain_min"] == 5.0 and radar.mode_criteria(c, "developing")["rvol_min"] == 3.0
    assert radar.mode_criteria(c, "five")["gain_min"] == 10.0 and radar.mode_criteria(c, "five")["rvol_min"] == 5.0
    c2 = radar.update_criteria(c, {"mode": "early", "gain_min": "3", "alerts": True})
    assert radar.mode_criteria(c2, "early")["gain_min"] == 3.0 and radar.mode_criteria(c2, "early")["alerts"]
    assert c2["gain_min"] == 10.0                                  # Five-Pillar untouched
    c3 = radar.update_criteria(c2, {"mode": "early", "reset": True})
    assert radar.mode_criteria(c3, "early")["gain_min"] == 2.0
    c4 = radar.update_criteria(c2, {"cooldown_min": "5", "fast60_pct": "0.2", "news_alerts": False})
    assert c4["cooldown_min"] == 5 and c4["fast60_pct"] == 2.0 and c4["news_alerts"] is False   # 0.2 under the floor: ignored
    assert radar.mode_criteria(c4, "early")["gain_min"] == 3.0     # other scanners kept


def test_view_scores_each_scanner_and_counts_all_three():
    snap = {"full_at": time.time(), "hot_at": time.time(),
            "rows": [row("AAAQ", 3.0, 3.0, 2.5), row("BBBQ", 5.0, 6.0, 3.5), row("CCCQ", 7.0, 12.0, 6.0),
                     row("DDDQ", 4.0, 12.0, 6.0, news=False)]}
    c = radar.clean_criteria({})
    early = radar.view(c, snap, mode="early")
    assert early["scanner"] == "early" and {r["symbol"] for r in early["rows"] if r["full_match"]} == {"AAAQ", "BBBQ", "CCCQ"}
    assert early["scanners"]["developing"]["full"] == 2 and early["scanners"]["five"]["full"] == 1
    five = radar.view(c, snap, mode="five")
    d = next(r for r in five["rows"] if r["symbol"] == "DDDQ")
    assert d["pillars"]["catalyst"] == "fail" and not d["full_match"]


def test_alerts_go_per_scanner_with_their_own_keys(monkeypatch):
    sent = []
    sc = radar.Scanner(quotes=lambda s: {}, universe=lambda: [], news_for=lambda t: [], halts_fetch=lambda: "",
                       clock=time.time, add=lambda kind, title, body, **k: sent.append((title, k["key"])) or True,
                       push=lambda *a: None)
    snap = {"full_at": time.time(), "hot_at": time.time(), "rows": [row("CCCQ", 7.0, 12.0, 6.0)]}
    c = radar.update_criteria(radar.clean_criteria({}), {"mode": "early", "alerts": True})
    assert sc.alert(snap, {1: c}) == 2                       # Five-Pillar + Early
    keys = sorted(k for _, k in sent)
    assert keys[0].startswith("radar|CCCQ|") and keys[1].startswith("radar|early|CCCQ|")
    assert any(t.startswith("📡 Early Detection · CCCQ") for t, _ in sent)
    hist = ra.history(1)
    assert {h["mode"] for h in hist} == {"five", "early"} and hist[0]["pillar_score"] == 5


def test_alert_users_needs_a_scanner_alert_on(monkeypatch):
    c = database.get_db()
    radar.save_criteria(3, radar.update_criteria(radar.clean_criteria({}), {"alerts": False}), conn=c)
    radar.save_criteria(4, radar.update_criteria(radar.clean_criteria({"alerts": False}), {"mode": "developing", "alerts": True}), conn=c)
    assert set(radar.alert_users(conn=c)) == {4}
    c.close()


def _r(**kw):
    base = {"symbol": "RUNQ", "price": 3.0, "high": 3.5, "volume": 1_000_000, "avg10_volume": 390_000,
            "spread_pct": 0.5, "spread_state": "ok", "session": "regular"}
    base.update(kw)
    return base


def test_premarket_high_break_and_volume_surge():
    now = 10_000.0
    trail = [(now - 120, 3.00, 1_000_000), (now - 60, 3.02, 1_003_000), (now, 3.06, 1_008_000)]
    hit = radar.detect_running(trail, _r(price=3.06, volume=1_008_000, high=3.50, pm_high=3.04), now)
    assert hit["kind"] == "pm_high" and hit["level"] == 3.04
    # Quiet minutes, then the last minute trades 20x a normal minute.
    surge = [(now - 120, 3.00, 1_000_000), (now - 60, 3.00, 1_000_500), (now, 3.01, 1_020_500)]
    hit = radar.detect_running(surge, _r(price=3.01, volume=1_020_500, high=3.50), now)
    assert hit["kind"] == "volume_surge" and hit["vol_x"] == 20.0
    # A closed-market or broken quote never counts as a move.
    assert radar.detect_running(trail, _r(price=3.06, volume=1_008_000, spread_state="closed"), now) is None


def test_halt_resumption_is_flagged(monkeypatch):
    import exchange_schedule
    monkeypatch.setattr(exchange_schedule, "session_status", lambda now=None: {"session": "regular", "label": "OPEN"})
    sc = radar.Scanner(quotes=lambda s: {}, universe=lambda: [], news_for=lambda t: [], halts_fetch=lambda: "",
                       clock=lambda: 5000.0, add=None, push=lambda *a: None)
    sc.rows["HLTQ"] = {"symbol": "HLTQ", "price": 4.0, "gain_pct": 30.0, "volume": 1e6, "avg10_volume": 1e5}
    sc.halts = [{"symbol": "HLTQ", "active": False, "reason": "LUDP",
                 "resumed_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}]
    sc.track([])
    assert sc.running["HLTQ"]["kind"] == "resumed" and sc.running["HLTQ"]["reason"] == "LUDP"


def test_news_alert_format_never_invents_unknowns(monkeypatch):
    item = {"lead": "XYZQ", "label": "Government contract", "score": 91, "price": 3.14, "gain_pct": 3.8, "rvol": 4.7,
            "float": 5.2e6, "age_s": 12, "direction": "bullish", "spread_pct": 0.45, "dilution": "unknown",
            "headline": "XYZQ Awarded $40 Million Contract"}
    title, body = radar.news_alert_text(item)
    assert title == "BREAKING NEWS · XYZQ · Government contract · 91/100"
    assert "Free float: 5.2M" in body and "News age: 12s" in body and "Dilution risk: unknown" in body
    _, body2 = radar.news_alert_text(dict(item, float=None, rvol=None, spread_pct=None))
    assert "Free float: unknown" in body2 and "Relative volume: unknown" in body2 and "Spread: unknown" in body2


def test_breaking_news_alert_respects_score_and_price_range():
    sent = []
    add = lambda kind, title, body, **k: sent.append((k["user_id"], title)) or True
    now = datetime.now(timezone.utc)
    story = {"id": "77", "headline": "XYZQ Awarded $40 Million Contract", "symbols": ["XYZQ"],
             "published_at": now.isoformat(), "detected_at": now.isoformat(),
             "analysis": {"score": 72, "label": "Government contract", "direction": "bullish"},
             "prices": {"XYZQ": {"price": 3.0, "at_publication": True}, "_latency_s": 4.0}}
    snap = {"rows": [{"symbol": "XYZQ", "price": 3.05, "gain_pct": 1.0}]}
    users = {1: radar.clean_criteria({}), 2: radar.clean_criteria({"news_min_score": 80}),
             3: radar.clean_criteria({"news_alerts": False})}
    assert radar.alert_news(story, users=users, add=add, push=lambda *a: None, snap=snap, now=now) == 1
    assert sent[0][0] == 1 and sent[0][1].startswith("BREAKING NEWS · XYZQ")
    h = ra.history(1)[0]
    assert h["kind"] == "news" and h["news_price"] == 3.0 and h["latency_s"] == 4.0
    # Recycled stories never alert.
    assert radar.alert_news(dict(story, id="78", recycled_of="77"), users=users, add=add, push=lambda *a: None, snap=snap) == 0


def test_performance_has_no_look_ahead_and_keeps_losers():
    t0 = 1_000_000.0
    ra.record(user_id=1, kind="match", mode="five", symbol="WINQ", price=10.0, at=t0, catalyst="FDA approval",
              spread_pct=0.5, session="regular", key="a")
    ra.record(user_id=1, kind="match", mode="early", symbol="LOSQ", price=5.0, at=t0, catalyst="Partnership",
              spread_pct=1.0, session="pre_market", key="b")
    ra.record(user_id=1, kind="news", symbol="GONQ", price=2.0, at=t0, key="c")        # never priced again
    assert ra.tracked_symbols(t0 + 10) == {"WINQ", "LOSQ", "GONQ"}
    ra.update({"WINQ": 10.5, "LOSQ": 4.9}, t0 + 30)            # before the 1-minute mark: no checkpoint yet
    assert ra.history(1)[0]["outcomes"] == {}
    ra.update({"WINQ": 11.0, "LOSQ": 4.8}, t0 + 65)
    ra.update({"WINQ": 12.0, "LOSQ": 4.5}, t0 + 15 * 60 + 5)
    ra.update({"WINQ": 11.5, "LOSQ": 4.6}, t0 + 61 * 60)
    h = {a["symbol"]: a for a in ra.history(1)}
    assert h["WINQ"]["outcomes"]["1"] == 10.0 and h["WINQ"]["outcomes"]["15"] == 20.0
    assert h["WINQ"]["outcomes"]["5"] is None                  # no price seen at 5 minutes: missing, not guessed
    assert h["WINQ"]["max_gain_pct"] == 20.0 and h["LOSQ"]["max_loss_pct"] == -10.0
    assert h["GONQ"]["done"] and h["GONQ"]["outcomes"]["15"] is None
    st = ra.stats(1, slippage_pct=0.25)
    o = st["overall"]
    assert o["alerts"] == 3 and o["priced_15m"] == 2 and o["missing_15m"] == 1
    assert o["avg"][15] == pytest.approx((20.0 - 10.0) / 2)
    assert o["avg_net_15m"] == pytest.approx(((20 - .75) + (-10 - 1.25)) / 2)
    assert o["win_rate_15m"] == 0.5 and o["false_breakout_rate"] == pytest.approx(1 / 3, abs=.01)
    assert set(st["by_session"]) >= {"regular", "pre_market"} and "no look-ahead" in st["method"]


def test_routes(monkeypatch):
    import web_app
    snap = {"full_at": time.time(), "hot_at": time.time(), "rows": [row("AAAQ", 3.0, 3.0, 2.5)]}
    radar._write(radar.DIR / radar.SNAPSHOT, snap)
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/radar/scan?mode=early").get_json()
    assert d["scanner"] == "early" and d["rows"][0]["full_match"] and d["scanners"]["five"]["full"] == 0
    monkeypatch.setitem(web_app.app.config, "WTF_CSRF_ENABLED", False)
    r = c.post("/api/radar/settings", json={"mode": "developing", "gain_min": 7}).get_json()
    assert r["criteria"]["modes"]["developing"]["gain_min"] == 7.0 and r["criteria"]["gain_min"] == 10.0
    a = c.get("/api/radar/alerts").get_json()
    assert a["ok"] and a["checkpoints"] == [1, 5, 15, 30, 60]
    html = c.get("/radar").get_data(as_text=True)
    assert 'data-mode="early"' in html and "Alert history &amp; performance" in html and "js/radar_alerts.js" in html
