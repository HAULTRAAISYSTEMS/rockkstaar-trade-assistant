import pytest
"""The buy price: methods, support, tranches, checklist, market gate, scorecard."""
import math
from datetime import datetime, timezone

import buy_price as bp
import thesis


def _bars(closes, vol=1_000_000, spread=0.01, start=1_500_000_000):
    n = len(closes)
    return {"timestamps": [start + 86400 * i for i in range(n)], "closes": closes,
            "opens": closes, "highs": [c * (1 + spread) for c in closes],
            "lows": [c * (1 - spread) for c in closes], "volumes": [vol] * n}


# --- support -------------------------------------------------------------------

def test_repeated_bounces_make_a_strong_support_zone():
    # Price oscillates between ~100 and ~140 for two years, then sits at 130.
    closes = [120 + 20 * math.sin(i / 15) for i in range(520)] + [130] * 10
    zones = bp.support_zones(_bars(closes), 130)
    assert zones, "expected support below the price"
    low = min(zones, key=lambda z: z["mid"])
    assert 97 < low["mid"] < 103
    assert low["strength"] >= 2 and "Swing low ×" in low["why"]
    assert all(z["mid"] <= 130 * 1.01 for z in zones)


def test_no_support_without_enough_bars():
    assert bp.support_zones(_bars([100] * 30), 100) == []
    assert bp.support_zones(_bars([100] * 300), None) == []


# --- tranches ------------------------------------------------------------------

def test_tranches_use_support_inside_the_value_band():
    zones = [{"lo": 89, "hi": 91, "mid": 90, "strength": 3, "why": "50-day EMA · Swing low", "range_fmt": "$89–$91"},
             {"lo": 69, "hi": 70, "mid": 69.5, "strength": 2, "why": "52-week low", "range_fmt": "$69–$70"}]
    s = bp.tranches(120.0, 95.0, 72.0, zones)
    # The third tranche is a chart level, not the load-the-boat designation
    # (that needs the seven fundamental qualifications on the Buy targets card).
    assert [x["label"] for x in s] == ["Starter", "Add", "Third buy"]
    assert s[0]["level"] == 90 and s[0]["support"]
    assert s[2]["level"] == 69.5 and s[2]["support"]
    assert not s[1]["support"]                       # nothing between 72 and ~87: halfway level, said so
    assert [x["weight_pct"] for x in s] == ["25%", "25%", "50%"]


def test_starter_never_above_todays_price():
    s = bp.tranches(100.0, 150.0, 80.0, [])
    assert s[0]["level"] == 100.0 and "already in the buy zone" in s[0]["why"]
    assert s[2]["level"] == 80.0


def test_deep_in_the_load_zone_steps_down_from_today():
    zones = [{"lo": 89, "hi": 91, "mid": 90, "strength": 2, "why": "Swing low", "range_fmt": "$89–$91"}]
    s = bp.tranches(100.0, 200.0, 150.0, zones)
    assert s[0]["level"] == 100.0 and s[1]["level"] == 90
    assert s[2]["level"] < s[1]["level"]


def test_deepest_buy_is_never_a_years_old_low():
    """DELL, Dec 2026: $352 already under its $434.71 load level; the card
    said load the boat at $116 (a 3-year-old low, -67%)."""
    zones = [{"lo": 314, "hi": 316, "mid": 315, "strength": 2, "why": "50-day EMA", "range_fmt": "$314–$316"},
             {"lo": 270, "hi": 272, "mid": 271, "strength": 1, "why": "Volume shelf", "range_fmt": "$270–$272"},
             {"lo": 116, "hi": 118, "mid": 117, "strength": 4, "why": "52-week low · Swing low ×3", "range_fmt": "$116–$118"}]
    s = bp.tranches(352.0, 705.0, 434.71, zones)
    assert s[1]["level"] == 315 and s[2]["level"] == 271 and s[2]["support"]
    s = bp.tranches(352.0, 705.0, 434.71, [zones[0], zones[2]])        # nothing in range: 15% under today
    assert s[2]["level"] == pytest.approx(352 * 0.85) and not s[2]["support"]
    # Above the load zone: the load tranche stays within 20% of the load level.
    s = bp.tranches(195.0, 167.5, 129.7, [{"lo": 80, "hi": 82, "mid": 81, "strength": 4, "why": "Swing low",
                                           "range_fmt": "$80–$82"}])
    assert s[2]["level"] == 129.7 and not s[2]["support"]


# --- methods -------------------------------------------------------------------

def test_forward_method_reads_both_fmp_shapes_and_skips_past_years():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    stable = {"rows": [{"date": "2025-12-31", "epsAvg": 9, "revenueAvg": 90e9},
                       {"date": "2026-12-31", "epsAvg": 2.0, "revenueAvg": 100e9, "numAnalystsEps": 30},
                       {"date": "2027-12-31", "epsAvg": 3.0, "revenueAvg": 120e9, "numAnalystsEps": 28}]}
    m = bp.forward_method(stable, 400.0, now)
    assert m["usable"]
    mult = thesis._base_multiple(0.20)
    assert abs(m["fair"] - 3.0 * mult / 1.10) < 1e-6
    assert abs(m["load"] - m["fair"] * 0.75) < 1e-6
    v3 = {"rows": [{"date": "2026-12-31", "estimatedEpsAvg": 2.0, "estimatedRevenueAvg": 100e9},
                   {"date": "2027-12-31", "estimatedEpsAvg": 3.0, "estimatedRevenueAvg": 120e9,
                    "numberAnalystsEstimatedEps": 28}]}
    assert abs(bp.forward_method(v3, 400.0, now)["fair"] - m["fair"]) < 1e-6


def test_forward_method_is_honest_when_it_cannot_answer():
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    assert bp.forward_method(None, 100)["pending"]
    plan = bp.forward_method({"reason": "your FMP plan does not include this data"}, 100)
    assert not plan["usable"] and "FMP plan" in plan["note"]
    loss = bp.forward_method({"rows": [{"date": "2026-12-31", "epsAvg": -1}, {"date": "2027-12-31", "epsAvg": -0.5}]}, 100, now)
    assert not loss["usable"] and "loss" in loss["note"]


def test_peers_method_adjusts_for_growth_and_uses_cheapest_quarter_for_load():
    peers = {"available": True, "metric_label": "P/E", "median_pe": 20.0, "premium": 0.5, "median_growth5": 0.05,
             "median_growth": 0.40, "peers": [{"value": v} for v in (12.0, 16.0, 20.0, 24.0, 28.0)]}
    m = bp.peers_method(peers, 150.0, growth=0.15)
    adj = 1 + bp.PEER_GROWTH_SLOPE * 0.10
    assert abs(m["fair"] - 150.0 * 20.0 * adj / 30.0) < 1e-6
    assert abs(m["load"] - 150.0 * 16.0 * adj / 30.0) < 1e-6
    capped = bp.peers_method(peers, 150.0, growth=2.0)
    assert abs(capped["fair"] - 150.0 * 20.0 * bp.PEER_ADJ_BOUNDS[1] / 30.0) < 1e-6
    # Only last-12-months growth for peers: no like-for-like rate, so no adjustment
    # (KLAC: peers' +33% TTM vs its +13%/yr trend had cut its peer value 30%).
    ttm_only = dict(peers, median_growth5=None)
    m2 = bp.peers_method(ttm_only, 150.0, growth=0.13)
    assert abs(m2["fair"] - 150.0 * 20.0 / 30.0) < 1e-6 and "No growth adjustment" in m2["note"]
    assert bp.peers_method(None, 150, 0.1)["pending"]
    assert not bp.peers_method({"available": False}, 150, 0.1)["usable"]


def test_model_method_is_shown_but_not_counted_when_history_anchor_applies():
    t = {"available": True, "base": 40.0, "bull": 55.0, "basis": "free cash flow", "growth_pct": "+20%"}
    assert bp.model_method(t, None)["usable"]
    off = bp.model_method(t, {"method": "history"})
    assert not off["usable"] and off["fair"] == 40.0 and "not counted" in off["note"]


def test_history_method_prices_percentiles_at_todays_earnings():
    series = [10 + i * 0.1 for i in range(300)]
    m = bp.history_method({"available": True, "label": "P/E", "series": series, "today": 30.0, "years": 3.0}, 300.0)
    assert m["usable"]
    assert abs(m["fair"] - 300 * thesis._quantile(series, .5) / 30) < 1e-9
    assert m["load"] < m["fair"]
    assert not bp.history_method({"available": True, "series": series[:100], "today": 30, "years": 1}, 300)["usable"]


# --- market gate --------------------------------------------------------------

def _up(n=120, s=100):
    return [s + i for i in range(n)]


def _down(n=120, s=300):
    return [s - i for i in range(n)]


def test_market_gate_follows_the_rockkstaar_rules():
    flat = [100.0] * 120
    assert bp.market_gate({"SPY": _up(), "QQQ": _up(), "^VIX": [15.0], "DX-Y.NYB": flat})["env"] == "risk-on"
    assert bp.market_gate({"SPY": _up(), "QQQ": _up(), "^VIX": [22.0], "DX-Y.NYB": flat})["env"] == "caution"
    assert bp.market_gate({"SPY": _up(), "QQQ": _up(), "^VIX": [27.0], "DX-Y.NYB": flat})["env"] == "risk-off"
    assert bp.market_gate({"SPY": _down(), "QQQ": _up(), "^VIX": [15.0], "DX-Y.NYB": flat})["env"] == "risk-off"
    surging = flat[:-21] + [100 + i * 0.2 for i in range(21)]
    assert bp.market_gate({"SPY": _up(), "QQQ": _up(), "^VIX": [15.0], "DX-Y.NYB": surging})["env"] == "risk-off"
    assert not bp.market_gate({})["available"]


# --- scorecard ----------------------------------------------------------------

def _monthly_bars(closes, start=datetime(2015, 1, 28, tzinfo=timezone.utc)):
    ts = []
    for i in range(len(closes)):
        y, m = start.year + (start.month - 1 + i) // 12, (start.month - 1 + i) % 12 + 1
        ts.append(int(datetime(y, m, 28, tzinfo=timezone.utc).timestamp()))
    return {"timestamps": ts, "closes": closes}


def _hist(years, ni):
    return [{"period_end": f"{y}-12-31", "revenue_num": 100e9, "net_income_num": ni, "fcf_num": ni} for y in years][::-1]


def test_scorecard_compares_buy_zone_months_with_buying_every_month():
    # Earnings flat; the price swings, so the multiple swings: cheap months bounce.
    closes = [100 + 40 * math.sin(i / 6) for i in range(120)]
    card = bp.scorecard({"history": _hist(range(2013, 2025), 1e9)}, _monthly_bars(closes), 1e8)
    assert card["available"]
    h = next(m for m in card["methods"] if m["key"] == "history")
    assert h["available"] and h["buy"]["months"] >= bp.MIN_SIGNALS
    assert h["grade"] == "worked" and h["edge"] > 0
    assert card["baseline"]["months"] >= 12


def test_scorecard_uses_no_filing_before_it_was_public():
    closes = [100.0] * 60
    # Only one annual report, ending Dec 2019 → public mid-March 2020; nothing before can be scored.
    card = bp.scorecard({"history": _hist([2019], 1e9) + _hist([2018], 1e9)}, _monthly_bars(closes, datetime(2018, 6, 28, tzinfo=timezone.utc)), 1e8)
    # The replay may be unavailable, but if it ran it began after the 2018 report was public.
    if card.get("available"):
        assert datetime.strptime(card["first"], "%b %Y") >= datetime(2019, 3, 1)


def test_scorecard_needs_data():
    assert not bp.scorecard({"history": []}, _monthly_bars([100] * 60), 1e8)["available"]
    assert not bp.scorecard({"history": _hist(range(2013, 2025), 1e9)}, _monthly_bars([100] * 20), 1e8)["available"]


def test_failed_method_does_not_vote():
    card = {"methods": [{"key": "history", "available": True, "grade": "failed"}]}
    m = {"key": "history", "usable": True, "fair": 200.0, "load": 150.0, "pending": False, "label": "Own history"}
    m2 = dict(m, key="model", label="Cash-flow value")
    items = bp.checklist(100.0, "accumulate", [m, m2], [], {"available": True, "confirmed": True, "score": 4},
                         {"available": True, "env": "risk-on", "label": "Risk-on", "text": ""}, card)
    value = next(i for i in items if i["key"] == "value")
    assert not value["ok"] and value["detail"].startswith("1 of 1")


# --- the whole card -------------------------------------------------------------

def _th_out(price=100.0, accum=120.0, load=90.0, bull=150.0):
    zones = thesis.build_zones(price, accum, bull, load)
    return {"ticker": "TEST", "price": price,
            "targets": {"available": True, "base": accum, "bull": bull, "basis": "net income", "basis_key": "earnings",
                        "growth": 0.1, "growth_pct": "+10%", "shares": 1e8},
            "value": {"available": True, "zones": zones, "anchor": None, "history": {"available": False},
                      "trend": {"available": True, "confirmed": True, "score": 3}}}


def test_build_marks_pending_until_async_inputs_arrive():
    closes = [100 + 10 * math.sin(i / 12) for i in range(400)]
    out = bp.build(_th_out(), {"history": _hist(range(2016, 2025), 1e9)}, _bars(closes))
    assert out["available"] and out["pending"]
    assert out["answer"].startswith("Buy")
    full = bp.build(_th_out(), {"history": _hist(range(2016, 2025), 1e9)}, _bars(closes),
                    estimates={"reason": "no estimates"}, peers={"available": False},
                    gate={"available": True, "env": "caution", "label": "Caution", "text": ""})
    assert not full["pending"] and len(full["checks"]) == 4 and len(full["methods"]) == 4
    assert full["tone"] in ("accum", "load")


def test_split_methods_cap_the_card_at_starter_size():
    closes = [100 + 10 * math.sin(i / 12) for i in range(400)]
    th_out = _th_out()
    th_out["value"]["signal"] = thesis.load_signal("accumulate", {"confirmed": True},
                                                   thesis.methods_split(250.0, 120.0, 100.0))
    out = bp.build(th_out, {"history": _hist(range(2016, 2025), 1e9)}, _bars(closes),
                   estimates={"reason": "no estimates"}, peers={"available": False},
                   gate={"available": True, "env": "on", "label": "Risk-on", "text": ""})
    assert out["title"].startswith("Starter size at most") and out["tone"] == "fair"
    assert "$250.00" in out["text"] and "$120.00" in out["text"]


def test_build_never_raises():
    assert not bp.build({}, {}, None)["available"]
    assert not bp.build({"value": {"available": True}, "price": 10}, {}, None)["available"]


def test_api_returns_rendered_card(monkeypatch):
    import os
    os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
    import app as legacy
    closes = [100 + 10 * math.sin(i / 12) for i in range(400)]
    monkeypatch.setattr(legacy, "_thesis_daily_bars", lambda t: _bars(closes))
    monkeypatch.setattr(legacy, "_thesis_ath_bars", lambda t: None)
    monkeypatch.setattr(legacy, "_thesis_live_price", lambda t: None)
    monkeypatch.setattr(legacy, "build_thesis", lambda *a, **k: _th_out(), raising=False)
    import thesis as th
    monkeypatch.setattr(th, "build_thesis", lambda *a, **k: _th_out())
    monkeypatch.setattr(th, "fetch_peers", lambda t: [])
    import fundamentals_engine as fe
    monkeypatch.setattr(fe, "get_fundamentals", lambda t, force_refresh=False: {"history": []})
    monkeypatch.setattr(bp, "fetch_estimates", lambda t, *a: {"reason": "your FMP plan does not include this data"})
    monkeypatch.setattr(bp, "current_gate", lambda: {"available": False, "env": None, "text": "Market data unavailable right now."})
    client = legacy.app.test_client()
    with client.session_transaction() as s:
        s["user_id"] = 1
    monkeypatch.setattr(legacy, "_auth_required", lambda: False, raising=False)
    r = client.get("/api/thesis/buy-price/TEST")
    d = r.get_json()
    assert d and d.get("ok"), d
    assert 'id="buy-price"' in d["html"] and "data-bp-pending" not in d["html"]
    assert "FMP plan" in d["html"]


def test_api_answers_fast_with_what_is_ready(monkeypatch):
    import os
    os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
    import app as legacy
    closes = [100 + 10 * math.sin(i / 12) for i in range(400)]
    monkeypatch.setattr(legacy, "_thesis_daily_bars", lambda t: _bars(closes))
    monkeypatch.setattr(legacy, "_thesis_ath_bars", lambda t: None)
    monkeypatch.setattr(legacy, "_thesis_live_price", lambda t: None)
    monkeypatch.setattr(legacy, "build_thesis", lambda *a, **k: _th_out(), raising=False)
    import thesis as th
    monkeypatch.setattr(th, "build_thesis", lambda *a, **k: _th_out())
    monkeypatch.setattr(th, "fetch_peers", lambda t: [])
    import fundamentals_engine as fe
    monkeypatch.setattr(fe, "get_fundamentals", lambda t, force_refresh=False: {"history": []})
    import time as _tm
    monkeypatch.setattr(legacy, "_BP_WAIT_S", 0.3)
    legacy._BP_INFLIGHT.clear()
    monkeypatch.setattr(bp, "fetch_estimates", lambda t, *a: (_tm.sleep(1.5), {"reason": "slow"})[1])
    monkeypatch.setattr(bp, "current_gate", lambda: {"available": False, "env": None, "text": "Market data unavailable right now."})
    client = legacy.app.test_client()
    with client.session_transaction() as s:
        s["user_id"] = 1
    monkeypatch.setattr(legacy, "_auth_required", lambda: False, raising=False)
    r = client.get("/api/thesis/buy-price/TEST")
    d = r.get_json()
    assert d and d.get("ok") and d["partial"] is True, d
    assert "data-bp-pending" in d["html"]
    _tm.sleep(1.5)
    d = client.get("/api/thesis/buy-price/TEST").get_json()
    assert d["partial"] is False and "data-bp-pending" not in d["html"]
    legacy._BP_INFLIGHT.clear()


def test_low_confidence_turns_buys_into_research_levels():
    """Same rule as the buy-targets card: Low confidence never says Buy."""
    closes = [100 + 10 * math.sin(i / 12) for i in range(400)]
    th_out = _th_out()
    th_out["targets"]["earnings_trough"] = {"ratio": 0.45, "label": "Earnings"}
    out = bp.build(th_out, {"history": _hist(range(2016, 2025), 1e9)}, _bars(closes),
                   estimates={"reason": "no estimates"}, peers={"available": False},
                   gate={"available": True, "env": "on", "label": "Risk-on", "text": ""})
    assert out["research_only"] and out["confidence"]["level"] == "low"
    assert out["answer"].startswith("Research levels") and "Buy" not in out["answer"]
    assert out["title"].startswith("Research levels only")
    from flask import Flask, render_template
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    app.add_url_rule("/api/thesis/buy-price/<ticker>", "api_thesis_buy_price", lambda ticker: "")
    with app.test_request_context():
        html = render_template("_buy_price.html", bp=out, bp_basis="auto")
    assert "Historical and relative estimates" in html and "Comparison estimate" in html
    assert "Load under" not in html and "tone-load" not in html and "Starter" not in html
