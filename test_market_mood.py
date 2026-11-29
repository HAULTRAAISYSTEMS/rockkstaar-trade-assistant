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
    a = mm.current(ok)
    b = mm.current(ok)
    assert a["known"] and a is b and len(calls) == 1
    mm._CACHE["at"] = 0.0

    def boom():
        raise RuntimeError("yahoo down")
    assert mm.current(boom)["known"]          # last good reading kept
    mm._CACHE.update(at=0.0, value=None)


def test_card_is_on_the_command_center():
    tpl = open("templates/liquidity.html", encoding="utf-8").read()
    assert 'id="fg-card"' in tpl and "/api/market-mood" in tpl and "js/market_mood.js" in tpl
    js = open("static/js/market_mood.js", encoding="utf-8").read()
    assert "__cmd27Zones" in js and "cmd27:flags" in js and "Compare with CNN" in js
    src = open("app.py", encoding="utf-8").read()
    assert '@app.route("/api/market-mood")' in src
