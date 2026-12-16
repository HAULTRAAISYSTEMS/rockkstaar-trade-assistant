"""Weighted company estimates, strict entries and research-only cases."""
import pytest

import buy_decision as bd
import future_projection as fp
import intrinsic_research as ir
import thesis_view as tv
import valuation_blend as blend
from test_future_projection import BANK, S_BANK
from test_valuation_sectors import ALL, case, point_for
from test_valuation_zones import build


@pytest.mark.parametrize("ticker", ALL)
def test_same_prices_from_decision_projection_and_different_market_quotes(ticker):
    p, full, base = point_for(case(ticker), .9)
    d = bd.decide(point=p, full=full)
    methods = d["methods"]
    assert len(methods) == 2 and sum(m["weight"] for m in methods) == pytest.approx(1)
    assert methods[0]["value"] == pytest.approx(base)
    w = {"owner": .35 if d["owner"].get("normalized_margin") is not None else .30,
         "power": .20, "book": .30}[methods[1]["key"]]
    assert methods[1]["weight"] == w
    assert d["fair_value"] == pytest.approx((1 - w) * base + w * methods[1]["value"])
    v = tv.projection_payload(full, p["price"])
    assert v["rows"][0]["fair_value"] == d["fair_value"] == v["saved_value"]
    assert v["discounted_buy"] == d["discounted_buy"] == d["fair_value"] * .8
    assert v["rows"][0]["entry_target"] == v["entry"]["required"] == d["entry_20"]
    assert v["returns"]["5"]["expected"] == d["expected"]
    pv = v["rows"][5]["fair_value"] / 1.2**5 + sum(
        row["dividend"] / 1.2**row["year"] for row in v["rows"][1:6])
    assert d["target_math"]["entry"] == pytest.approx(pv)
    assert d["entry_20"] is None or d["entry_20"] <= pv + 1e-8
    moved = bd.decide(point=dict(p, price=p["price"] * 4), full=full, hurdle_rate=.19)
    for k in ("fair_value", "discounted_buy", "entry_20", "target_math"):
        assert moved[k] == d[k]


def test_book_comparison_uses_clean_surplus_and_ignores_funding_debt():
    data = dict(BANK, filed_basis=True, currency="USD", debt=99999)
    proj = blend.combine(fp.build(data, S_BANK), data, {})
    book = proj["components"][1]
    assert book["key"] == "book"
    assert book["value"] == pytest.approx(10 * (.12 - .025) / (.10 - .025))
    assert fp.return_at(proj, proj["fair"][0], 5) == pytest.approx(.10)


def test_dividend_growth_and_flat_payout_are_blended_once():
    data = dict(BANK, method="ddm", filed_basis=True, currency="USD")
    saved = fp.build(data, S_BANK)
    proj = blend.combine(saved, data, {})
    assert proj["components"][1]["key"] == "income"
    assert proj["fair"][0] == pytest.approx(.8 * saved["fair"][0] + .2 * .60 / .10)
    assert proj["div_ps"][1] == pytest.approx(.8 * saved["div_ps"][1] + .2 * .60)
    assert fp.return_at(proj, proj["fair"][0], 5) == pytest.approx(.10)


def test_no_double_blend_and_no_entry_for_failed_thesis_or_stale_data():
    for flags in (dict(quality="Does not qualify"), dict(decision_current=False)):
        p, full, base = build("KLAC", .75, **flags)
        ir.unify(None, None, "KLAC", p, full=full)
        d = bd.decide(point=p, full=full)
        assert d["fair_value"] == p["value"] and p["model_value"] == base
        assert d["target_math"]["entry"] > 0 and not d["live"]
        assert p["decision"]["discounted_buy"] is p["decision"]["entry_20"] is None


def test_no_borrowed_price_or_guessed_blend_when_inputs_are_missing():
    p, full, base = build("TSLA", .8)
    data = full["inputs"]
    incomplete = bd.decide(point=p, full=dict(full, inputs=dict(data, missing=["debt"])))
    assert not incomplete["live"] and "target_math" not in incomplete
    assert incomplete["entry_20"] is None and incomplete["fair_value"] == base
    fx = bd.decide(point=p, full=dict(full, inputs=dict(data, currency="TWD")))
    assert fx["verdict"] == "nodata" and not fx["live"]
    raw = fp.build(data, full["assumptions"]["base"])
    single = blend.combine(raw, dict(data, operating_income=None), {})
    assert len(single["components"]) == 1 and single["fair"] == raw["fair"]


def test_adr_math_uses_flat_earnings_and_explicit_scenario_weights():
    ex = blend.adr_examples({"cases": [{"value": v} for v in (150, 200, 250)]})
    assert ex["fair"] == 200 and ex["discount"] == 160
    assert ex["entry"] * 1.2**5 == pytest.approx(200)


def test_missing_quote_preserves_research_prices_without_unlocking_a_signal():
    p, full, _ = build("KLAC", .9)
    original = bd.decide(point=p, full=full)
    missing = bd.decide(point=dict(p, price=None), full=full)
    assert missing["fair_value"] == original["fair_value"]
    assert missing["target_math"] == original["target_math"]
    assert missing["missing"] == ["a current price"] and not missing["live"]


@pytest.mark.parametrize("ticker", ALL)
def test_five_year_entry_round_trips_across_goals_and_discounts(ticker):
    p, full, _ = point_for(case(ticker), .9)
    original = bd.decide(point=p, full=full)
    for margin in (5, 20, 40):
        last = float("inf")
        for goal in (8, 10, 12, 15, 19, 20, 21, 25, 30):
            v = tv.projection_payload(full, p["price"], {"required_return": goal, "margin_of_safety": margin})
            assert v["fair_value"] == original["fair_value"]
            assert v["discounted_buy"] == pytest.approx(original["fair_value"] * (1 - margin / 100))
            entry = v["entry"]["required"]
            assert (entry or 0) <= last
            if entry:
                checked = bd.decide(point=dict(p, price=entry), full=full)
                assert checked["expected"] == pytest.approx(goal / 100)
            last = entry or 0
