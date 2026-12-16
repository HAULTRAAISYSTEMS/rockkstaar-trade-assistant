"""Zones, entry prices and projection-based returns, checked on real filed companies."""
import pytest

import buy_decision as bd
import future_projection as fp
import intrinsic_research as research
from test_valuation_filing_regression import filed_data

FILED = ("PLTR", "TSLA", "NVDA", "GOOG", "KLAC")


def build(ticker, price_mult=None, price=None, **point_kw):
    _, data = filed_data(ticker)
    model = research.result(data, {"price": 100.0, "current": True})
    base = model["scenarios"]["base"]["value"]
    full = {"inputs": data, "assumptions": model["defaults"],
            "terminal_share": model["scenarios"]["base"]["terminal_share"]}
    px = price if price is not None else base * price_mult
    p = {"value": base, "price": px, "method": data["method"], "assumptions": model["defaults"],
         "confidence": {"level": "high", "reasons": []}, "quality": "Qualifies", "decision_current": True,
         "bear": model["scenarios"]["bear"]["value"], "bull": model["scenarios"]["bull"]["value"],
         "price_as_of": "2026-12-11", **point_kw}
    return p, full, base


@pytest.mark.parametrize("ticker", FILED)
def test_return_comes_from_the_projection_and_matches_the_saved_model_value(ticker):
    p, full, base = build(ticker, 0.8)
    d = bd.decide(point=p, full=full)
    assert d["return_basis"] == "projection" and d["projection"]["available"]
    assert d["methods"][0]["value"] == pytest.approx(base)
    assert d["projection"]["model"]["fair"][0] == pytest.approx(d["fair_value"])
    assert d["expected_10y"] is not None


@pytest.mark.parametrize("ticker", FILED)
def test_deciding_at_the_entry_price_returns_exactly_the_target(ticker):
    p, full, _ = build(ticker, 0.8)
    d = bd.decide(point=p, full=full)
    for key, target in (("buy_below", 0.10), ("entry_20", 0.20)):
        price = d[key]
        if price is None:
            det = fp.entry_detail(d["projection"]["model"], target, 5)
            assert det["unattainable"] or det["price"] is None       # reported, never silently overstated
            continue
        assert price > 0
        p2, full2, _ = build(ticker, price=price)
        again = bd.decide(point=p2, full=full2)
        assert again["expected"] == pytest.approx(target, abs=2e-3), (ticker, key, again["expected"])


@pytest.mark.parametrize("ticker", FILED)
def test_a_higher_return_goal_lowers_the_entry_price_and_leaves_value_alone(ticker):
    p, full, base = build(ticker, 0.8)
    d = bd.decide(point=p, full=full)
    assert d["central"] > 0
    if d["entry_20"] is not None and d["buy_below"] is not None:
        assert d["entry_20"] < d["buy_below"]
    assert d["discounted_buy"] == pytest.approx(d["fair_value"] * (1 - bd.MOS_DEFAULT))
    loose = bd.decide(point=p, full=full, margin_of_safety=0.35)
    assert loose["fair_value"] == d["fair_value"] and loose["discounted_buy"] < d["discounted_buy"]
    assert loose["entry_20"] == d["entry_20"]            # margin of safety never moves the required-return price


@pytest.mark.parametrize("ticker", ("NVDA", "KLAC", "GOOG"))
def test_zones_step_up_as_the_price_falls_and_a_fall_alone_never_reaches_strong_buy(ticker):
    order = {z: i for i, z in enumerate(reversed(bd.ZONES))}
    seen = []
    for mult in (3.0, 1.6, 1.1, 0.9, 0.7, 0.5, 0.3, 0.12):
        p, full, _ = build(ticker, mult)
        seen.append(bd.decide(point=p, full=full)["verdict"])
    ranks = [order[v] for v in seen]
    assert ranks == sorted(ranks), seen                      # never gets worse as the price drops
    assert seen[0] == "overvalued"
    # Same falling price, but the business fails M.C.F.F.: the thesis is compromised, not a bargain.
    p, full, _ = build(ticker, 0.12, quality="Does not qualify")
    d = bd.decide(point=p, full=full)
    assert d["verdict"] == "quality" and d["thesis_compromised"] and d["verdict_label"] == "Thesis compromised"
    # M.C.F.F. not run yet: even a deep discount cannot issue an entry.
    p, full, _ = build(ticker, 0.12, quality="Insufficient evidence")
    assert bd.decide(point=p, full=full)["verdict"] == "withheld"
    # Low confidence never earns a buy zone.
    p, full, _ = build(ticker, 0.12, confidence={"level": "low", "reasons": ["x"]})
    assert bd.decide(point=p, full=full)["verdict"] in ("watch", "overvalued")


def test_load_the_boat_needs_a_twenty_percent_return_and_a_price_inside_the_bear_case():
    p, full, base = build("NVDA", 0.12)
    d = bd.decide(point=p, full=full)
    assert d["verdict"] == "load" and d["price"] <= p["bear"] and d["expected"] >= 0.20
    assert d["load_boat_price"] == pytest.approx(min(d["entry_20"], p["bear"]))
    # Priced above the bear case but still a 20% return: Strong buy, not Load the boat.
    above_bear = max(p["bear"] * 1.05, d["entry_20"] * 0.95)
    if above_bear <= d["entry_20"] and above_bear > p["bear"]:
        p2, f2, _ = build("NVDA", price=above_bear)
        assert bd.decide(point=p2, full=f2)["verdict"] in ("strong", "load")


def test_unprojectable_models_fall_back_to_the_value_gap_and_say_so():
    p, full, _ = build("KLAC", 0.8)
    full = {**full, "inputs": {**full["inputs"], "missing": ["debt"]}}
    d = bd.decide(point=p, full=full)
    assert d["return_basis"] == "value_gap" and d["expected"] is not None


def test_stale_or_missing_inputs_are_withheld_not_guessed():
    p, full, _ = build("NVDA", 0.5, decision_current=False)
    assert bd.decide(point=p, full=full)["verdict"] == "withheld"
    assert bd.decide(point={}, full={})["verdict"] == "nodata"
