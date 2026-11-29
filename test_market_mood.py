"""Fear & Greed (market_mood.py): scoring, bands, history, cache."""
import math

import market_mood as mm


def series(n=420, drift=0.0004, wobble=0.01, start=100.0, phase=0.0):
    out, p = [], start
    for i in range(n):
        p *= 1 + drift + wobble * math.sin(i / 7 + phase)
        out.append(round(p, 4))
    return out


def closes(spy_tail=None, vix_tail=None):
    c = {"SPY": series(), "^VIX": series(drift=0, wobble=0.03, start=16, phase=1),
         "TLT": series(drift=0.0001), "HYG": series(drift=0.0002, wobble=0.003),
         "IEF": series(drift=0.0001, wobble=0.002), "RSP": series(drift=0.00035)}
    if spy_tail:
        c["SPY"] = c["SPY"][:-len(spy_tail)] + spy_tail
    if vix_tail:
        c["^VIX"] = c["^VIX"][:-len(vix_tail)] + vix_tail
    return c


def test_bands_match_cnn():
    assert [mm.label(s) for s in (5, 30, 50, 60, 90)] == ["Extreme fear", "Fear", "Neutral", "Greed", "Extreme greed"]


def test_reading_has_five_inputs_history_and_notes():
    r = mm.build(closes())
    assert r["known"] and 0 <= r["score"] <= 100 and len(r["parts"]) == 5
    assert {p["key"] for p in r["parts"]} == {"momentum", "volatility", "safe_haven", "junk", "breadth"}
    assert set(r["history"]) == {"yesterday", "week", "month"} and r["trend"] in ("steady", "toward greed", "toward fear")
    assert r["note"]["invest"] and r["note"]["trade"] and "CNN" in r["inputs"] and r["compare_url"].startswith("https://")


def test_crash_reads_as_fear():
    c = closes()
    base = c["SPY"][-30]
    crash = [base * (1 - 0.012 * i) for i in range(1, 31)]          # -30% over six weeks
    vix = [18 + 1.2 * i for i in range(1, 31)]                       # VIX to ~54
    r = mm.build(closes(spy_tail=crash, vix_tail=vix))
    parts = {p["key"]: p for p in r["parts"]}
    assert parts["momentum"]["score"] < 10 and parts["volatility"]["score"] < 10
    assert r["score"] < 45 and r["label"] in ("Fear", "Extreme fear")
    assert "VIX is elevated" in r["note"]["trade"]


def test_too_little_history_is_unknown_not_a_guess():
    short = {k: v[-120:] for k, v in closes().items()}
    assert mm.build(short)["known"] is False
    assert mm.build({})["known"] is False


def test_current_caches_and_survives_a_failed_fetch(monkeypatch):
    mm._CACHE.update(at=0.0, value=None)
    calls = []

    def ok():
        calls.append(1)
        return closes()
    a = mm.current(ok, lambda: None)
    b = mm.current(ok, lambda: None)
    assert a["known"] and a == b and len(calls) == 1
    mm._CACHE["at"] = 0.0

    def boom():
        raise RuntimeError("yahoo down")
    assert mm.current(boom, lambda: None)["known"]          # last good reading kept
    mm._CACHE.update(at=0.0, value=None)


def test_card_is_on_the_command_center():
    tpl = open("templates/liquidity.html", encoding="utf-8").read()
    assert 'id="fg-card"' in tpl and "/api/market-mood" in tpl and "js/market_mood.js" in tpl
    js = open("static/js/market_mood.js", encoding="utf-8").read()
    assert "__cmd27Zones" in js and "cmd27:flags" in js and "Open on CNN" in js and "d.source === 'cnn'" in js
    src = open("app.py", encoding="utf-8").read()
    assert '@app.route("/api/market-mood")' in src


CNN = {"fear_and_greed": {"score": 22.6, "rating": "extreme fear", "timestamp": "2026-11-27T21:59:42+00:00",
                          "previous_close": 25.1, "previous_1_week": 41.0, "previous_1_month": 58.3, "previous_1_year": 64.2},
       "market_momentum_sp500": {"score": 18.0, "rating": "extreme fear"},
       "put_call_options": {"score": 30.5, "rating": "fear"},
       "junk_bond_demand": {"score": 61.0, "rating": "greed"},
       "market_volatility_vix": {"score": "bad"}}


def test_cnn_number_leads_with_its_history_and_parts():
    own = mm.build(closes())
    r = mm.combine(own, mm.cnn_parse(CNN))
    assert r["source"] == "cnn" and r["score"] == 23 and r["label"] == "Extreme fear"
    assert r["history"]["yesterday"]["score"] == 25 and r["history"]["year"]["score"] == 64
    assert [p["key"] for p in r["parts"]] == ["market_momentum_sp500", "put_call_options", "junk_bond_demand"]
    assert r["trend"] == "toward fear" and r["own"]["score"] == own["score"]


def test_cnn_feed_missing_or_changed_falls_back_to_own():
    assert mm.cnn_parse({}) is None and mm.cnn_parse({"fear_and_greed": {"score": 140}}) is None
    own = mm.build(closes())
    r = mm.combine(own, None)
    assert r["source"] == "tradestaar" and r["score"] == own["score"]
    mm._CACHE.update(at=0.0, value=None)

    def down():
        raise OSError("418")
    v = mm.current(closes, down)
    assert v["known"] and v["source"] == "tradestaar"
    mm._CACHE.update(at=0.0, value=None)
    v = mm.current(closes, lambda: mm.cnn_parse(CNN))
    assert v["source"] == "cnn" and v["score"] == 23
    mm._CACHE.update(at=0.0, value=None)


def test_refresh_is_5_minutes_while_open_and_hourly_when_closed(monkeypatch):
    import market_engine
    for session, want in (("regular", 300), ("pre", 900), ("post", 900), ("closed", 3600)):
        monkeypatch.setattr(market_engine, "market_session", lambda now=None, s=session: s)
        assert mm.ttl() == want
    # A reading cached while closed goes stale at the open bell.
    mm._CACHE.update(at=0.0, value=None)
    calls = []

    def f():
        calls.append(1)
        return closes()
    monkeypatch.setattr(market_engine, "market_session", lambda now=None: "closed")
    assert mm.current(f, lambda: None)["refresh_s"] == 3600
    mm._CACHE["at"] -= 600                     # cached 10 minutes ago
    mm.current(f, lambda: None)
    assert len(calls) == 1                     # still fresh while closed
    monkeypatch.setattr(market_engine, "market_session", lambda now=None: "regular")
    assert mm.current(f, lambda: None)["refresh_s"] == 300 and len(calls) == 2
    mm._CACHE.update(at=0.0, value=None)
    js = open("static/js/market_mood.js", encoding="utf-8").read()
    assert "d.refresh_s" in js and "visibilitychange" in js
