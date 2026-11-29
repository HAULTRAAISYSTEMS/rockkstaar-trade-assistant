"""Outlook: assumptions, projection, goal odds, stress tests, income."""
import math
from datetime import datetime, timezone, timedelta

import numpy as np
import pytest

import wealth_outlook as wo


def _bars(start, n, drift, vol, seed):
    rng = np.random.default_rng(seed)
    t0 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    px, ts, p = [], [], 100.0
    for i in range(n):
        p *= math.exp(drift / 252 + vol / math.sqrt(252) * rng.standard_normal())
        px.append(p); ts.append(t0 + i * 86400)
    return {"timestamps": ts, "closes": px}


def test_stats_and_shrunk_assumptions():
    mkt = _bars("2019-01-01", 2000, 0.10, 0.16, 1)
    st = wo.stats(_bars("2019-01-01", 2000, 0.80, 0.50, 2), mkt)
    assert st["years"] > 5 and 0.35 < st["vol"] < 0.65 and st["beta"] is not None
    a = wo.assume(st)
    assert a["mu"] <= wo.MU_MAX and a["history_weight"] <= wo.HISTORY_WEIGHT_MAX
    assert wo.assume({"years": 0, "vol": None, "hist": None, "beta": None}) == pytest.approx(
        {"mu": wo.RF + 1.2 * wo.ERP, "vol": 0.30, "beta": 1.2, "history_weight": 0.0, "years": 0})


def test_projection_bands_are_ordered_and_start_at_value():
    p = wo.projection(10000, 2700, 0.09, 0.2, years=10)
    b = p["bands"]
    assert b["p50"][0] == pytest.approx(10000) and p["contributed"][10] == pytest.approx(37000)
    for y in range(1, 11):
        assert b["p10"][y] <= b["p25"][y] <= b["p50"][y] <= b["p75"][y] <= b["p90"][y]
    # Zero volatility is plain compounding with contributions.
    flat = wo.simulate(1000, 100, 0.05, 1e-9, years=2, paths=3)
    assert flat[0, -1] == pytest.approx(((1000 + 100) * 1.05 + 100) * 1.05, rel=1e-6)


def test_goal_odds_and_the_contribution_for_80():
    g = wo.goal_odds(10000, 1000, 0.08, 0.18, 100000, 10)
    assert 0 <= g["probability"] < 0.8 and g["contribution_for_80"] > 1000
    easy = wo.goal_odds(10000, 5000, 0.08, 0.10, 20000, 10)
    assert easy["probability"] > 0.95 and easy["contribution_for_80"] is None


def test_stress_uses_real_history_when_it_covers_the_window():
    old = _bars("2006-01-01", 6000, 0.08, 0.3, 3)
    new = _bars("2023-01-01", 800, 0.2, 0.4, 4)
    out = wo.stress([{"ticker": "OLD", "value": 5000}, {"ticker": "NEW", "value": 5000}],
                    {"OLD": old, "NEW": new}, {"OLD": 1.0, "NEW": 1.5}, 10000, 0)
    gfc = next(s for s in out if s["key"] == "gfc")
    per = {h["ticker"]: h for h in gfc["holdings"]}
    assert per["OLD"]["est"] is False and per["NEW"]["est"] is True
    assert per["NEW"]["drop"] == pytest.approx(max(-0.95, 1.5 * -0.552))
    assert gfc["loss"] == pytest.approx(gfc["loss_pct"] * 10000, abs=1)


def test_build_end_to_end_and_income():
    mkt = _bars("2019-01-01", 2000, 0.10, 0.16, 1)
    bars = {"AAA": _bars("2019-01-01", 2000, 0.3, 0.4, 5), "BBB": _bars("2024-01-01", 300, 0.1, 0.3, 6)}
    r = wo.build([{"ticker": "AAA", "value": 6000}, {"ticker": "BBB", "value": 4000}], 500, 2700, bars, mkt, 120)
    assert r["ok"] and r["value"] == 10500 and len(r["stress"]) == 3 and r["income"]["annual"] == 120
    assert wo.MU_MIN <= r["mu"] <= wo.MU_MAX and r["sigma"] > 0
    assert wo.build([], 0, 0, {}, None)["ok"] is False
