"""Thesis-change classifier: cheaper vs better, from numbers only."""
import pytest

import thesis_change as tc


from test_valuation_filing_regression import filed_data
import intrinsic_research as research
import intrinsic_value as iv


def real(ticker="NVDA", price=100.0, scale_fcf=1.0, scale_rev=1.0, growth_bump=0.0):
    """A saved valuation point computed by the real model from real filed figures."""
    _, data = filed_data(ticker)
    data = dict(data)
    if scale_fcf != 1.0 and data.get("fcf") is not None:
        data["fcf"] = data["fcf"] * scale_fcf
    if scale_rev != 1.0 and data.get("revenue") is not None:
        data["revenue"] = data["revenue"] * scale_rev
    model = research.result(data, {"price": price, "current": True})
    assumptions = {k: dict(v) for k, v in model["defaults"].items()}
    if growth_bump:
        for case in assumptions.values():
            case["growth"] = (case.get("growth") or 0) + growth_bump
    vals = {c: iv.project(data, assumptions[c])["value"] for c in ("bear", "base", "bull")}
    return {"version": iv.VERSION, "period_end": data["period_end"], "method": data["method"],
            "values": vals, "price": price, "inputs": data, "assumptions": assumptions}


def with_price(p, price):
    return {**p, "price": price}


def test_price_falls_value_holds_is_cheaper_not_better():
    b = real(price=100)
    r = tc.classify(b, with_price(b, 80))
    assert r["kind"] == "cheaper_not_better" and r["fundamental"] == "none"
    assert "not the business improving" in r["summary"]


def test_large_price_drop_without_filed_change_is_labelled_fear_not_fundamentals():
    b = real(price=100)
    r = tc.classify(b, with_price(b, 70))
    assert r["kind"] == "cheaper_not_better" and "fear" in r["label"].lower()
    assert any("cannot be known from numbers alone" in x for x in r["reasons"])


def test_value_falls_with_price_is_a_value_trap_not_a_bargain():
    b = real(price=100)
    a = real(price=70, scale_fcf=0.6, scale_rev=0.9)
    b["period_end"] = "2026-06-30"
    assert a["values"]["base"] < b["values"]["base"] * 0.97
    r = tc.classify(b, a)
    assert r["kind"] == "cheaper_but_worse" and r["fundamental"] == "deterioration" and "value trap" in r["summary"]


def test_value_rises_and_price_per_value_falls_is_better_and_cheaper():
    b = real(price=100)
    a = real(price=95, scale_fcf=1.4, scale_rev=1.1)
    b["period_end"] = "2026-06-30"
    assert a["values"]["base"] > b["values"]["base"] * 1.03
    r = tc.classify(b, a)
    assert r["kind"] == "better_and_cheaper" and r["fundamental"] == "improvement"
    assert r["discount_after"] < r["discount_before"]


def test_value_rises_but_price_rose_faster_is_better_not_cheaper():
    b = real(price=100)
    a = real(price=1000, scale_fcf=1.4, scale_rev=1.1)
    b["period_end"] = "2026-06-30"
    r = tc.classify(b, a)
    assert r["kind"] == "better"


def test_pricier_not_worse_and_unchanged():
    b = real(price=100)
    assert tc.classify(b, with_price(b, 125))["kind"] == "pricier_not_worse"
    assert tc.classify(b, with_price(b, 101))["kind"] == "unchanged"


def test_failed_mcff_gate_is_deterioration_even_if_value_is_flat():
    b = real(price=100)
    g0 = [{"key": "moat", "name": "Moat", "passed": True}, {"key": "ceo", "name": "CEO", "passed": True}]
    g1 = [{"key": "moat", "name": "Moat", "passed": False}, {"key": "ceo", "name": "CEO", "passed": True}]
    r = tc.classify(b, with_price(b, 90), gates_before=g0, gates_after=g1)
    assert r["kind"] == "cheaper_but_worse" and r["gate_moves"][0]["name"] == "Moat"
    assert any("Moat failed" in x for x in r["reasons"])


def test_assumption_driven_rise_is_flagged():
    b = real(price=100)
    a = real(price=100, growth_bump=0.06)           # same filed figures, bolder assumption
    assert a["values"]["base"] > b["values"]["base"] * 1.03
    r = tc.classify(b, a)
    assert r["kind"] == "assumptions" and r["assumptions_drive"]
    assert r["fundamental"] == "unknown"
    assert "changed assumptions" in r["summary"]


def test_missing_data_is_named_not_filled():
    b = real(price=100)
    assert tc.classify(None, b)["kind"] == "unknown"
    r = tc.classify({**b, "price": None}, with_price(b, 90))
    assert any("earlier price was not saved" in x for x in r["reasons"])


def test_series_keeps_period_values_and_assumptions():
    s = tc.series([real(price=90), real(price=95, scale_rev=1.2)])
    assert s[1]["base"] > s[0]["base"] and "growth" in s[1]["assumptions"]


def test_blend_only_change_is_visible_even_when_primary_is_unchanged():
    current = real()
    previous = dict(current, overview={"value": 80})
    newer = dict(current, overview={"value": 85})
    result = tc.classify(previous, newer)
    assert result["kind"] == "blend" and result["fundamental"] == "unknown"
    assert any("$80.00 → $85.00" in reason for reason in result["reasons"])
