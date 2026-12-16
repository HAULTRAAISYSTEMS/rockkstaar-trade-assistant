import pytest

import buy_decision as bd
import future_projection as fp
import thesis_view as tv
from test_valuation_zones import build
from test_reachability import bars_from, walk


def test_extras_assemble_every_block_from_the_decision():
    p, full, base = build("NVDA", 0.7)
    d = bd.decide(point=p, full=full)
    closes = walk(1800, start=50.0)
    out = tv.extras(d, full=full, bars=bars_from(closes), data={"eps_forward_basis": {"eps": 5.2, "as_of": "2026-12-10"}},
                    price=d["price"])
    assert out["reach"]["available"] and [t["key"] for t in out["reach"]["targets"]] == ["discounted", "hurdle", "t20", "load"]
    assert out["reverse"]["available"] and out["reverse"]["analyst"]["eps_forward"] == 5.2
    t = {x["key"]: x["price"] for x in out["reach"]["targets"]}
    assert t["t20"] == d["entry_20"] and t["hurdle"] == d["buy_below"] and t["discounted"] == d["discounted_buy"]


def test_extras_never_raise_on_bad_inputs():
    out = tv.extras({"price": 10.0}, full=None, bars=None, data=None, price=10.0)
    assert out["reach"]["available"] is False and out["reverse"] is None


def test_projection_payload_defaults_and_columns():
    p, full, base = build("KLAC", 0.9)
    out = tv.projection_payload(full, p["price"])
    assert out["available"] and len(out["rows"]) == 11 and out["components"][0]["value"] == pytest.approx(base)
    assert out["fair_value"] == pytest.approx(sum(m["value"] * m["weight"] for m in out["components"]))
    assert out["discounted_buy"] == pytest.approx(out["fair_value"] * 0.8) and out["returns"]["5"]["expected"] is not None
    for key in ("revenue", "earnings", "fcf", "eps", "shares", "fair_value", "discounted_buy", "entry_target"):
        assert out["rows"][3][key] is not None, key


def test_adjusting_inputs_moves_the_right_numbers_and_only_those():
    p, full, base = build("KLAC", 0.9)
    a = tv.projection_payload(full, p["price"])
    b = tv.projection_payload(full, p["price"], {"required_return": 0.30, "margin_of_safety": 0.40})
    assert b["fair_value"] == a["fair_value"] and b["discounted_buy"] < a["discounted_buy"]
    assert b["entry"]["required"] < a["entry"]["required"] and b["rows"][4]["entry_target"] < a["rows"][4]["entry_target"]
    g = tv.projection_payload(full, p["price"], {"growth": 0.02})
    base_margin = full["assumptions"]["base"]["margin"]
    hi = tv.projection_payload(full, p["price"], {"margin": base_margin + 0.05})
    lo = tv.projection_payload(full, p["price"], {"margin": base_margin - 0.10})
    assert g["fair_value"] < a["fair_value"] and lo["fair_value"] < a["fair_value"] < hi["fair_value"]
    t = tv.projection_payload(full, p["price"], {"terminal_multiple": 8})
    # A terminal multiple replaces the model's terminal assumption, so it does move intrinsic value; the saved
    # model's own value stays visible next to it.
    assert t["fair_value"] < a["fair_value"] and t["saved_value"] == a["saved_value"] == pytest.approx(a["fair_value"])
    assert a["components"][0]["value"] == pytest.approx(base)
    assert t["adjusted"] and not a["adjusted"] and t["rows"][10]["fair_value"] < a["rows"][10]["fair_value"]
    assert tv.projection_payload(full, p["price"], {"scenario": "bear"})["fair_value"] < a["fair_value"] \
        < tv.projection_payload(full, p["price"], {"scenario": "bull"})["fair_value"]


def test_invalid_inputs_are_rejected_not_clamped():
    p, full, _ = build("KLAC", 0.9)
    for bad in ({"growth": 90}, {"required_return": 0.9}, {"margin_of_safety": 0.9}, {"terminal_multiple": 1},
                {"scenario": "wild"}, {"growth": "abc"}):
        with pytest.raises(ValueError):
            tv.projection_payload(full, p["price"], bad)
    assert tv.projection_payload({"inputs": {"missing": ["x"]}, "assumptions": {}}, 10.0)["available"] is False
