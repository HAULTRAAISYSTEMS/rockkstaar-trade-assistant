"""Capital deployment with valuation zones: margin of safety, confidence,
expected return vs the investor's objective (a hurdle, never a discount rate)."""
import pytest

import wealth_capital as wc

GOOD = {"status": "BUY ZONE", "gates": {"moat": {"score": 8}, "financials": {"score": 8}, "future": {"score": 7}},
        "valuation": {"in_zone": True, "zone_text": "Intrinsic"}}
STATE = {"holdings": {"AAA": 10_000}, "cash": 50_000, "total_value": 100_000, "sectors": {"Tech": 10_000}}


def _cand(t, value, price, level="medium", cls="Strong buy", discount=0.09, expected=.25):
    from test_valuation_policy import certify
    from valuation_policy import authorize
    c = {"ticker": t, "sector": "Tech", "sector_verified": True, "valuation_verified": True, "price": price,
            "evaluation": GOOD, "intrinsic": {"value": value, "price": price, "current": True, "class": cls,
                                              "margin_of_safety": 1 - price / value, "confidence": {"level": level},
                                              "assumptions": {"base": {"discount": discount}}}}
    p = certify(c["intrinsic"], value*.90, expected=expected)
    p["entry_policy"] = authorize(p["entry_policy"], "Qualifies", high=value*.90)
    c["intrinsic"] = p
    c["evaluation"] = {**GOOD, "valuation": {**GOOD["valuation"], "entry_policy": p["entry_policy"]}}
    return c


def test_expected_return_by_hand_and_objective_is_only_a_hurdle():
    er = wc.expected_return({"value": 100.0, "price": 75.0, "assumptions": {"base": {"discount": .09}}})
    assert er["annual"] == pytest.approx(1.09 * (100 / 75) ** 0.1 - 1)          # ≈ 12.2%
    out = wc.balanced_rank(1_000, [_cand("BBB", 100, 75, expected=er["annual"])], STATE, cash_is_existing=True, return_objective=.20)
    row = out["rows"][0]
    assert row["meets_objective"] is False and row["expected_return"] == pytest.approx(er["annual"])
    assert row["components"]["return"] == pytest.approx(er["annual"] / .20 * 100, abs=.1)
    # Changing the objective never changes the valuation inputs or the margin of safety.
    low = wc.balanced_rank(1_000, [_cand("BBB", 100, 75, expected=er["annual"])], STATE, cash_is_existing=True, return_objective=.10)["rows"][0]
    assert low["meets_objective"] is True and low["margin_of_safety"] == row["margin_of_safety"] == pytest.approx(.25)
    assert "never used as a discount rate" in out["objective_note"]


def test_zone_scales_the_deployment_and_low_confidence_gets_none():
    deep = wc.balanced_rank(1_000, [_cand("DEEP", 100, 60, cls="Aggressive accumulation")], STATE, cash_is_existing=True)["rows"][0]
    grad = wc.balanced_rank(1_000, [_cand("GRAD", 100, 85, cls="Gradual accumulation")], STATE, cash_is_existing=True)["rows"][0]
    assert deep["zone_deploy_share"] == 1.0 and grad["zone_deploy_share"] == pytest.approx(1 / 3, abs=1e-4)
    assert grad["zone_allocation"] == pytest.approx(grad["max_allocation"] / 3, abs=.01)
    low = wc.balanced_rank(1_000, [_cand("LOW", 100, 60, level="low", cls="Aggressive accumulation")], STATE,
                           cash_is_existing=True)["rows"][0]
    assert low["zone_deploy_share"] == 0 and low["expected_return"] is None and low["components"]["confidence"] == 0


def test_margin_of_safety_and_quality_order_the_candidates():
    rows = wc.balanced_rank(1_000, [_cand("SMALL", 100, 88, cls="Gradual accumulation"),
                                    _cand("BIG", 100, 65, cls="Aggressive accumulation")], STATE,
                            cash_is_existing=True)["rows"]
    assert [r["ticker"] for r in rows] == ["BIG", "SMALL"]
    assert rows[0]["components"]["valuation"] == 100 and rows[1]["components"]["valuation"] == pytest.approx(40)


def test_overvalued_blocks_deployment_with_old_or_new_labels():
    for cls in ("Overvalued", "Significantly overvalued"):
        row = wc.balanced_rank(1_000, [_cand("PRICY", 100, 140, cls=cls)], STATE, cash_is_existing=True)["rows"][0]
        assert not row["eligible"] and row["zone_allocation"] is None
