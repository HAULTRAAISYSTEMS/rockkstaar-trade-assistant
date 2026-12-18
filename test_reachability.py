"""Reachability statistics against known answers and brute force."""
import math
import random
from statistics import NormalDist

import pytest

import reachability as rc

DAY = 86400
T0 = 1_500_000_000


def bars_from(closes, step=DAY):
    return {"timestamps": [T0 + i * step for i in range(len(closes))], "closes": list(closes),
            "highs": [c * 1.01 for c in closes], "lows": [c * 0.99 for c in closes]}


def bars_ending_at(price, n=1800, **kw):
    """Daily bars whose last close is `price`, so history and quote share one share basis."""
    series = walk(n, **kw)
    return bars_from([c * price / series[-1] for c in series])


def walk(n, mu=0.0003, sigma=0.015, seed=7, start=100.0):
    rnd, c, out = random.Random(seed), start, []
    for _ in range(n):
        c *= math.exp(mu + sigma * rnd.gauss(0, 1))
        out.append(c)
    return out


def test_first_passage_matches_the_zero_log_drift_identity_and_edge_cases():
    # With no log drift, P(touch) = 2 * Phi(b / (sigma sqrt(T))).
    p = rc.first_passage(100, 80, 1.0, 0.30, 0.0)
    assert p == pytest.approx(2 * NormalDist().cdf(math.log(0.8) / 0.30), abs=1e-12)
    # Longer horizon and higher volatility make touching likelier; positive drift makes it less likely.
    assert rc.first_passage(100, 80, 3.0, 0.30, 0.0) > p
    assert rc.first_passage(100, 80, 1.0, 0.50, 0.0) > p
    assert rc.first_passage(100, 80, 1.0, 0.30, 0.10) < p
    assert rc.first_passage(100, 100, 1.0, 0.30, 0.0) is None and rc.first_passage(100, 80, 1.0, 0, 0.0) is None


def test_touch_frequency_equals_brute_force():
    closes = walk(1500)
    for months, drop in ((12, 0.15), (12, 0.35), (24, 0.25)):
        h = round(months / 12 * 252)
        starts = len(closes) - h
        brute = sum(1 for i in range(starts) if min(closes[i + 1:i + h + 1]) <= closes[i] * (1 - drop)) / starts
        share, windows, independent = rc.touch_frequency(closes, drop, months)
        assert share == pytest.approx(brute) and windows == starts and independent == round(starts / h)


def test_touch_frequency_needs_enough_history():
    assert rc.touch_frequency(walk(900), 0.2, 36) is None            # 36 months needs ~3 years + 2 years of starts
    assert rc.touch_frequency(walk(1500), 0.2, 36) is not None


def test_volatility_and_drawdown_by_hand():
    # Daily returns alternate +1% and -1%: log returns +-0.00995..., sample sd ~ 0.00995.
    closes, c = [], 100.0
    for i in range(400):
        c *= 1.01 if i % 2 == 0 else 0.99
        closes.append(c)
    r = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    m = sum(r) / len(r)
    expect = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) * 252)
    assert rc.volatility(closes) == pytest.approx(expect)
    assert rc.volatility(closes[:100]) is None                     # under a year: no estimate
    rows = rc._clean(bars_from([100, 120, 90, 110, 60, 130]))
    dd = rc.max_drawdown(rows)
    assert dd["depth"] == pytest.approx(60 / 120 - 1)


def test_short_history_says_insufficient_data_instead_of_inventing_numbers():
    out = rc.analyse(bars_from(walk(120)), 100.0, {"a": {"label": "A", "price": 80.0}})
    assert out["available"] is False and "Insufficient data" in out["reason"]
    # 14 months: facts are available, the model range is not (needs two years), 12-month frequency is not either.
    out = rc.analyse(bars_from(walk(300)), 100.0, {"a": {"label": "A", "price": 80.0}})
    row = out["targets"][0]["horizons"][0]
    assert out["available"] and row["model"] is None and row["frequency"] is None and row["insufficient"]


def test_full_analysis_blocks_and_ordering():
    closes = walk(2000)
    price = closes[-1]
    out = rc.analyse(bars_from(closes), price, {
        "near": {"label": "Near", "price": price * 0.9}, "far": {"label": "Far", "price": price * 0.5},
        "above": {"label": "Above", "price": price * 1.2}, "none": {"label": "None", "price": None}})
    f = out["facts"]
    assert f["high_52w"] >= price * 0.99 and f["low_52w"] <= price * 1.01 and f["vol_1y"] > 0 and f["drawdown"]["depth"] < 0
    near, far, above, none = out["targets"]
    assert near["decline"] == pytest.approx(0.1) and far["decline"] == pytest.approx(0.5)
    assert above["status"] == "reached" and none["status"] == "none"
    for h_near, h_far in zip(near["horizons"], far["horizons"]):
        assert h_near["model"]["low"] <= h_near["model"]["high"]
        assert h_far["model"]["high"] < h_near["model"]["low"] + 1e-12          # a deeper fall is less likely
        assert h_far["frequency"]["share"] <= h_near["frequency"]["share"]
    near_by_horizon = [h["model"]["high"] for h in near["horizons"]]
    assert near_by_horizon == sorted(near_by_horizon)                            # longer horizon, higher chance


def test_an_unadjusted_ten_for_one_split_is_refused_not_shown_as_a_crash():
    series = walk(1200, start=2000.0)
    cut = 900
    raw = series[:cut] + [v / 10 for v in series[cut:]]               # closes as printed, with no split adjustment
    out = rc.analyse(bars_from(raw), raw[-1], {"x": {"label": "x", "price": raw[-1] * 0.8}})
    assert out["available"] is False and "split" in out["reason"] and "withheld" in out["reason"]
    adjusted = [v * 10 for v in series[:cut]] if False else series      # the adjusted series is fine
    assert rc.analyse(bars_from(adjusted), adjusted[-1], {"x": {"label": "x", "price": adjusted[-1] * 0.8}})["available"]


def test_price_on_a_different_share_basis_than_the_history_is_refused():
    series = walk(1200, start=200.0)
    out = rc.analyse(bars_from(series), series[-1] / 10, {"x": {"label": "x", "price": 1.0}})
    assert out["available"] is False and "share basis" in out["reason"]
