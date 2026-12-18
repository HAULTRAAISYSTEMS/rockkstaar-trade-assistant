"""Long-term buy decision: value range, cents per $1, 5-year return vs hurdle."""
import pytest

import buy_decision as bd
import intrinsic_research as research
from test_valuation_filing_regression import filed_data

BASE = {"discount": .09, "growth": .10, "terminal": .025}
INPUTS = {"fcf": 1_200.0, "sbc": 200.0, "shares": 100.0, "cash": 300.0, "debt": 100.0, "short_term_investments": 0.0}


def point(value=100.0, price=80.0, level="medium", quality="Qualifies", current=True, **kw):
    return {"value": value, "price": price, "method": "fcff", "assumptions": {"base": BASE},
            "confidence": {"level": level, "reasons": [] if level == "medium" else ["x"]},
            "quality": quality, "decision_current": current, "bear": value * .6, "bull": value * 1.6,
            "price_as_of": "2026-12-11", **kw}


def test_hurdle_validation():
    assert bd.hurdle(None) == .10 and bd.hurdle(12) == .12 and bd.hurdle(.08) == .08
    for bad in (2, 30, .5):
        with pytest.raises(ValueError):
            bd.hurdle(bad)


def test_owner_earnings_value_by_hand():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)
    per, r, g1, f, pv = 10.0, .09, .10, 10.0, 0.0
    for t in range(1, 11):
        gt = g1 if t <= 5 else g1 + (.03 - g1) * (t - 5) / 5
        f *= 1 + gt
        pv += f / (1 + r) ** t
    expected = pv + f * 1.03 / (r - .03) / (1 + r) ** 10 + 2.0
    assert oe["owner_per_share"] == per and oe["value"] == pytest.approx(expected)
    assert bd.owner_earnings_value({**INPUTS, "sbc": 1_300.0}, .09, .10)["value"] is None   # negative after stock pay
    assert bd.owner_earnings_value({**INPUTS, "fcf": None}, .09, .10)["missing"] == ["free cash flow"]
    assert bd.owner_earnings_value(INPUTS, .09, .60)["growth_1_5"] == bd.GROWTH_CAP


def test_expected_return_lenses_and_hurdle_price():
    gap, yg = bd.expected_returns(80, 100, .09, 4.0, .08)
    assert gap == pytest.approx(1.09 * 1.25 ** .2 - 1) and yg == pytest.approx(.13)
    # At the hurdle price both lenses return at least the hurdle.
    p = bd.hurdle_price(100, 90, .09, .10, 4.0, .08)
    gap, yg = bd.expected_returns(p, 90, .09, 4.0, .08)
    assert min(gap, yg) == pytest.approx(.10, abs=1e-9)


def full_for(value):
    return {"inputs": INPUTS, "assumptions": {"base": BASE}, "terminal_share": .6}


def test_agreeing_methods_and_cheap_price_give_buy_zone_with_high_confidence():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    d = bd.decide(point=point(value=oe * 1.05, price=oe * .6), full=full_for(oe), hurdle_rate=.10)
    assert d["confidence"]["level"] == "high" and d["verdict"] == "accumulate"
    assert d["cents_central"] is None  # no verified filing or timestamp
    assert d["conservative"] == pytest.approx(oe) and len(d["methods"]) == 2


def test_disagreeing_methods_withhold_the_signal():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    d = bd.decide(point=point(value=oe * 2.0, price=oe * 1.4), full=full_for(oe))
    assert d["confidence"]["level"] == "low" and d["verdict"] in ("watch", "overvalued") and not d["live"]
    assert any("disagree" in r for r in d["confidence"]["reasons"])


def test_disagreeing_methods_still_agree_on_direction_when_price_is_outside_both():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    dear = bd.decide(point=point(value=oe * 1.6, price=oe * 2.2), full=full_for(oe))
    assert dear["direction"] == "above" and dear["confidence"]["level"] == "low"
    assert dear["verdict"] == "overvalued" and any("above every one" in n for n in dear["notes"])
    cheap = bd.decide(point=point(value=oe * 1.6, price=oe * .6), full=full_for(oe))
    assert cheap["direction"] == "below" and cheap["verdict"] in ("watch", "overvalued")
    edge = bd.decide(point=point(value=oe * 1.6, price=oe * 1.62), full=full_for(oe))   # within 5% of the top
    assert cheap["central"] == dear["central"] == edge["central"]
    assert cheap["confidence"] == dear["confidence"] == edge["confidence"]
    assert edge["verdict"] in ("watch", "overvalued") and not edge["live"]


def test_failure_reasons_are_business_limits():
    plain = bd.plain_reasons(["Terminal owner cash flow must be positive.", "Saved valuation uses an older model version"])
    assert [p["kind"] for p in plain][0] == "business"


def test_quality_and_price_drive_the_verdict():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    full = full_for(oe)
    assert bd.decide(point=point(value=oe, price=oe * .6, quality="Does not qualify"), full=full)["verdict"] == "quality"
    unchecked = bd.decide(point=point(value=oe, price=oe * .6, quality="Insufficient evidence"), full=full)
    assert unchecked["verdict"] == "withheld" and not unchecked["live"] and any("M.C.F.F." in n for n in unchecked["notes"])
    assert bd.decide(point=point(value=oe, price=oe * 1.6), full=full)["verdict"] == "overvalued"
    wait = bd.decide(point=point(value=oe, price=oe * 1.08), full=full)
    assert wait["verdict"] in ("watch", "overvalued") and wait["buy_below"] < wait["price"]


def test_low_saved_confidence_or_stale_data_never_acts():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    low = bd.decide(point=point(value=oe, price=oe * .5, level="low"), full=full_for(oe))
    assert low["verdict"] in ("watch", "overvalued") and not low["live"]
    assert bd.decide(point=point(value=oe, price=oe * .5, current=False), full=full_for(oe))["verdict"] == "withheld"
    nodata = bd.decide(point={"price": None}, full=None)
    assert nodata["verdict"] == "nodata" and "a current price" in nodata["missing"]


def test_financials_use_method_table_values():
    p = {**point(value=60.0, price=50.0), "method": "residual_income"}
    methods = {"rows": [{"key": "ptbv", "label": "Price to tangible book", "role": "primary", "value": 62.0}]}
    d = bd.decide(point=p, full={"inputs": {}, "assumptions": {"base": BASE}}, methods=methods)
    assert [m["key"] for m in d["methods"]] == ["residual_income", "ptbv"]
    assert d["spread"] == pytest.approx(62 / 60 - 1)


@pytest.mark.parametrize("ticker", ["NVDA", "KLAC", "GOOG", "PLTR", "TSLA"])
def test_filed_companies_produce_a_traceable_decision(ticker):
    _, data = filed_data(ticker)
    model = research.result(data, {"price": 100.0, "current": True})
    full = {"inputs": data, "assumptions": model["defaults"], "terminal_share": model["scenarios"]["base"]["terminal_share"]}
    p = {"value": model["scenarios"]["base"]["value"], "price": 100.0, "method": data["method"],
         "assumptions": model["defaults"], "confidence": model["confidence"], "quality": "Qualifies",
         "decision_current": True, "bear": model["scenarios"]["bear"]["value"], "bull": model["scenarios"]["bull"]["value"]}
    d = bd.decide(point=p, full=full)
    assert d["methods"] and d["methods"][0]["value"] == pytest.approx(p["value"])
    if data["fcf"] - (data["sbc"] or 0) <= 0:
        assert all(m["key"] != "owner" for m in d["methods"])        # GOOG, TSLA: negative after stock pay
    # These filings resolve to low saved confidence: a direction, never a buy signal.
    assert d["verdict"] in ("watch", "overvalued") and not d["live"]


def test_decision_route_renders_and_saves_hurdle():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    ctx = {"point": point(value=oe, price=oe * .6), "full": full_for(oe), "methods": {"rows": []}}
    saved = {}
    legacy.app.config["WTF_CSRF_ENABLED"] = False
    try:
        _route_checks(legacy, client, ctx, saved, patch)
    finally:
        legacy.app.config["WTF_CSRF_ENABLED"] = True


def _route_checks(legacy, client, ctx, saved, patch):
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx), \
            patch.object(legacy, "set_user_setting", side_effect=lambda u, k, v: saved.__setitem__(k, v)), \
            patch.object(legacy, "get_user_setting", side_effect=lambda u, k, d=None: saved.get(k, d)):
        r = client.get("/api/thesis/decision/ACME").get_json()
        assert r["ok"] and "Research only" in r["html"] and "data-market-key" in r["html"] and "tw-rail" in r["html"] and r["decision"]["hurdle"] == .10
        r = client.post("/api/thesis/decision/ACME", json={"hurdle": 14}).get_json()
        assert r["decision"]["hurdle"] == .14 and saved[bd.HURDLE_SETTING] == "0.14"
        bad = client.post("/api/thesis/decision/ACME", json={"hurdle": 40})
        assert bad.status_code == 400


def test_rank_orders_actionable_by_expected_return_and_keeps_the_rest():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    pts = {"CHEAP": point(value=oe, price=oe * .6), "FAIR": point(value=oe, price=oe * .95),
           "LOW": point(value=oe, price=oe * .5, level="low"), "NONE": {}}
    fulls = {t: full_for(oe) for t in ("CHEAP", "FAIR", "LOW")}
    r = bd.rank(pts, fulls, hurdle_rate=.10)
    assert [d["ticker"] for d in r["rows"]][0] == "CHEAP"
    assert [d["ticker"] for d in r["rows"]][-2:] == ["LOW", "NONE"]
    assert r["counts"]["nodata"] == 1 and r["total"] == 4 and not r["rows"][-2]["live"]


def test_ranking_page_renders():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_all_watch_tickers", return_value=["ACME", "NEWCO"]), \
            patch("wealth_service.default_price_lookup", return_value={}), \
            patch("intrinsic_research.portfolio_view", return_value={"ACME": point(value=oe, price=oe * .6)}), \
            patch("intrinsic_research.latest", side_effect=lambda c, t: full_for(oe) if t == "ACME" else None):
        html = client.get("/valuation/ranking").get_data(as_text=True)
    assert "works hardest" in html and "ACME" in html and "NEWCO" in html and "Not enough data yet" in html


def test_what_you_have_to_believe_uses_the_reverse_dcf():
    _, data = filed_data("KLAC")
    model = research.result(data, {"price": 60.0, "current": True})
    b = bd.believe(60.0, data, model["defaults"]["base"], model["defaults"]["base"]["growth"])
    import intrinsic_value as iv
    implied = iv.reverse(60.0, data, model["defaults"]["base"])
    if implied is None:
        assert b is None
    else:
        assert b["implied"] == pytest.approx(implied) and "the price assumes revenue growth" in b["sentence"]
        assert b["tone"] in ("pos", "warn", "neg", "neutral")
    assert bd.believe(60.0, {}, {}, .1) is None


def test_shareholder_yield_counts_dividends_buybacks_and_dilution():
    base = {"shares": 100.0, "fcf": 1_000.0, "sbc": 100.0}
    sy = bd.shareholder_yield(50.0, {**base, "dividends": -200.0, "dilution": -0.02})
    assert sy["dividend_yield"] == pytest.approx(200 / 5000) and sy["net_buyback_yield"] == pytest.approx(.02)
    assert sy["total"] == pytest.approx(.06) and sy["owner_yield"] == pytest.approx(900 / 5000)
    assert any("Buybacks shrank" in n for n in sy["notes"])
    diluted = bd.shareholder_yield(50.0, {**base, "dividends": None, "dilution": .05})
    assert diluted["total"] == pytest.approx(-.05) and any("more value leaves" in n for n in diluted["notes"])
    unknown = bd.shareholder_yield(50.0, {**base, "dividends": 100.0})
    assert unknown["total"] is None and any("isn't available" in n for n in unknown["notes"])
    assert bd.shareholder_yield(None, base) is None


def test_cash_flow_agreement_cannot_erase_scenario_risk():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    p = point(value=oe * 1.05, price=oe * 1.4, level="low")
    p["confidence"] = {"level": "low", "reasons": ["Scenario spread is wide or scenario order needs review"]}
    p["bear"], p["bull"] = oe * .3, oe * 1.8          # bear under a third of bull, but in order
    d = bd.decide(point=p, full=full_for(oe))
    assert d["confidence"]["level"] == "low" and d["verdict"] in ("watch", "overvalued")
    assert d["confidence"]["reasons"] == p["confidence"]["reasons"]
    assert not d["live"] and not d["buy_allowed"]
    # Out of order, or methods disagreeing, keeps it low.
    p2 = dict(p, bear=oe * 1.2)
    assert bd.decide(point=p2, full=full_for(oe))["confidence"]["level"] == "low"
    p3 = dict(p, value=oe * 2.5, bull=oe * 3)
    assert bd.decide(point=p3, full=full_for(oe))["confidence"]["level"] == "low"
    # Any other reason still blocks.
    p4 = dict(p, confidence={"level": "low", "reasons": ["Scenario spread is wide", "Debt composition has not been verified"]})
    low = bd.decide(point=p4, full=full_for(oe))
    assert low["confidence"]["level"] == "low"
    assert [r["kind"] for r in low["confidence"]["plain"]] == ["business", "data"]


def test_single_method_without_a_dcf_is_low_and_ladder_hides_research_buy_price():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    p = {**point(value=oe, price=oe * 8), "value": None, "bear": None, "bull": None}
    d = bd.decide(point=p, full=full_for(oe))
    assert d["confidence"]["level"] == "low" and d["verdict"] in ("watch", "overvalued") and not d["live"]
    assert any("Only one valuation method" in r for r in d["confidence"]["reasons"])
    assert all(a["kind"] == "now" for a in d["ladder"]["above"])          # no buy-below on research cards
    live = bd.decide(point=point(value=oe * 1.05, price=oe * .6), full=full_for(oe))
    kinds = [a["kind"] for a in live["ladder"]["above"]]
    assert not live["live"] and kinds == ["now"]
    labels = [m["label"] for m in live["ladder"]["below"]]
    assert sorted(labels) == ["DCF", "Owner earnings"]
    assert all(0 <= m["pos"] <= 100 for m in live["ladder"]["below"])


def test_decision_uses_the_live_header_price():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    ctx = {"point": point(value=oe, price=oe * .6), "full": full_for(oe), "methods": {"rows": []},
           "price": round(oe * .62, 2), "live": {"as_of": "2026-12-12T19:57Z"}}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx):
        d = client.get("/api/thesis/decision/ACME").get_json()["decision"]
    assert d["price"] == ctx["price"] and d["price_as_of"] == "2026-12-12T19:57Z"


def _klac_case():
    _, data = filed_data("KLAC")
    model = research.result(data, {"price": 140.0, "current": True})
    full = {"inputs": data, "assumptions": model["defaults"], "capital_cost": model["capital_cost"],
            "terminal_share": model["scenarios"]["base"]["terminal_share"]}
    p = {"value": model["scenarios"]["base"]["value"], "price": 140.0, "method": "fcff",
         "assumptions": model["defaults"], "confidence": {"level": "medium", "reasons": []}, "quality": "Qualifies",
         "decision_current": True, "bear": model["scenarios"]["bear"]["value"], "bull": model["scenarios"]["bull"]["value"]}
    return p, full, model


def test_own_case_reruns_the_saved_model():
    p, full, model = _klac_case()
    base = model["defaults"]["base"]
    same = bd.own_case(point=p, full=full, hurdle_rate=.10, overrides={})
    assert same["dcf"] == pytest.approx(p["value"])
    faster = bd.own_case(point=p, full=full, hurdle_rate=.10, overrides={"growth": (base["growth"] + .10) * 100})
    assert faster["dcf"] > p["value"] and faster["settings"]["growth"] == pytest.approx(base["growth"] + .10)
    dearer = bd.own_case(point=p, full=full, hurdle_rate=.10, overrides={"discount": 12})
    assert dearer["dcf"] < p["value"]
    for bad in ({"growth": 80}, {"discount": 3}):
        with pytest.raises(ValueError):
            bd.own_case(point=p, full=full, hurdle_rate=.10, overrides=bad)
    d = bd.decide(point=p, full=full)
    assert d["case_base"]["growth"] == pytest.approx(base["growth"])


def test_own_case_route():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    p, full, model = _klac_case()
    ctx = {"point": p, "full": full, "methods": {"rows": []}, "price": 140.0, "live": {"as_of": "2026-12-12T19:57Z"}}
    legacy.app.config["WTF_CSRF_ENABLED"] = False
    try:
        with patch.object(legacy, "_auth_required", return_value=False), \
                patch.object(legacy, "_thesis_methods_context", return_value=ctx):
            r = client.post("/api/thesis/decision/KLAC/case", json={"growth": 20, "discount": 9}).get_json()
            assert r["ok"] and r["mine"]["central"] and "not saved" in r["note"]
            assert client.post("/api/thesis/decision/KLAC/case", json={"oops": 1}).status_code == 400
            assert client.post("/api/thesis/decision/KLAC/case", json={"growth": 90}).status_code == 400
            html = client.get("/api/thesis/decision/KLAC").get_json()["html"]
            assert "Make your own case" in html and 'name="growth"' in html
    finally:
        legacy.app.config["WTF_CSRF_ENABLED"] = True


def test_portfolio_mix_groups_money_by_verdict():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    pts = {"CHEAP": point(value=oe * 1.05, price=oe * .6), "DEAR": point(value=oe * 1.05, price=oe * 1.6),
           "BAD": point(value=oe * 1.05, price=oe * .6, quality="Does not qualify"),
           "LOW": point(value=oe * 1.05, price=oe * .6, level="low"), "NEW": {}}
    fulls = {t: full_for(oe) for t in ("CHEAP", "DEAR", "BAD", "LOW")}
    mix = bd.portfolio_mix({"CHEAP": 1000, "DEAR": 3000, "BAD": 500, "LOW": 400, "NEW": 100}, pts, fulls)
    g = {x["key"]: x for x in mix["groups"]}
    assert mix["total"] == 5000 and g["accumulate"]["value"] == 0 and g["overvalued"]["value"] == 0
    assert g["quality"]["value"] == 500 and g["unrated"]["value"] == 4500
    assert sum(x["share"] for x in mix["groups"]) == pytest.approx(1)
    assert mix["rated_share"] == 0
    cheap = bd.decide(point=pts["CHEAP"], full=fulls["CHEAP"])["expected"]
    dear = bd.decide(point=pts["DEAR"], full=fulls["DEAR"])["expected"]
    assert mix["expected"] is None and cheap is not None and dear is not None
    assert bd.portfolio_mix({}, {}, {})["expected"] is None


def test_peer_table_ranks_saved_models_and_lists_the_rest():
    from test_valuation_policy import real_model
    p, full = real_model(quality="Insufficient evidence")
    pts = {k: dict(p, price=p["value"] * mult) for k, mult in
           (("AAA", .6), ("BBB", 1.3), ("LOW", .5), ("STALE", .4))}
    pts["LOW"]["confidence"] = {"level": "low", "reasons": ["Beta unavailable"]}
    pts["STALE"]["price_as_of"] = "2000-01-01"
    fulls = {t: full for t in pts}
    subj = bd.decide(point=dict(p, price=p["value"] * .9), full=full)
    assert subj["cents_central"] == pytest.approx(subj["price"] / subj["central"] * 100)
    t = bd.peer_table("SUBJ", subj, [*pts, "NEW", "SUBJ"], pts, fulls)
    assert [r["ticker"] for r in t["rows"]] == ["AAA", "SUBJ", "BBB"]
    assert t["unvalued"] == ["NEW"] and t["count"] == 3
    assert t["withheld"] == ["LOW", "STALE"]
    assert t["cheaper_live"] == []  # Comparisons do not confer M.C.F.F. approval.
    assert next(r for r in t["rows"] if r["ticker"] == "SUBJ")["subject"]


def test_peers_route_renders():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    pts = {"ACME": point(value=oe * 1.05, price=oe * .9), "PEER": point(value=oe * 1.05, price=oe * .6)}
    legacy._THESIS_PEERS.pop("ACME", None)
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch("thesis.fetch_peers", return_value=["PEER", "NEWCO"]), \
            patch("wealth_service.default_price_lookup", return_value={}), \
            patch("intrinsic_research.portfolio_view", return_value=pts), \
            patch("intrinsic_research.latest", side_effect=lambda c, tk: full_for(oe) if tk in pts else None):
        r = client.get("/api/thesis/decision/ACME/peers").get_json()
    assert r["ok"] and "Vs. its peers" in r["html"] and "PEER" in r["html"] and "NEWCO" in r["html"]


def test_first_visit_builds_the_model_and_says_so():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    built = []
    ctx = {"point": {}, "full": None, "methods": {"rows": []}, "price": 190.57, "live": {"as_of": "2026-12-12T19:59Z"}}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_ensure_thesis_model", side_effect=lambda t: built.append(t)), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx):
        r = client.get("/api/thesis/decision/ANET").get_json()
        assert built == ["ANET"] and r["decision"]["building"] and "Building the valuation" in r["html"]
        late = client.get("/api/thesis/decision/ANET?attempt=8").get_json()
        assert not late["decision"]["building"] and "Not enough data yet" in late["html"]
    ctx["full"] = {"inputs": {"missing": ["Four consecutive comparable reported quarters"]}}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_ensure_thesis_model", lambda t: None), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx):
        r = client.get("/api/thesis/decision/ANET?attempt=9").get_json()
        assert "Four consecutive comparable reported quarters" in r["html"]


def test_young_company_gets_an_outlook_and_a_premium_buy_price():
    p, full, model = _klac_case()
    young = {**full, "inputs": {**full["inputs"], "history_years": 2, "filed_quarters": 9}}
    d = bd.decide(point=p, full=young, hurdle_rate=.10)
    y = d["young"]
    assert y and y["years"] == 2 and y["hurdle"] == pytest.approx(.15)
    assert y["paths"]["base"]["revenue_y5"] > y["revenue"] > 0
    assert y["paths"]["bear"]["value"] <= y["paths"]["base"]["value"] <= y["paths"]["bull"]["value"]
    if d.get("buy_below"):
        assert d["buy_below"] < y["buy_below_plain"]
    assert d["confidence"]["level"] != "high"
    old = bd.decide(point=p, full={**full, "inputs": {**full["inputs"], "history_years": 8}}, hurdle_rate=.10)
    assert old["young"] is None


def test_young_growth_uses_same_quarter_a_year_earlier():
    import intrinsic_research as ir
    rows = [{"period_end": "2025-09-30", "revenue": 100.0}, {"period_end": "2025-12-31", "revenue": 110.0},
            {"period_end": "2026-03-31", "revenue": 120.0}, {"period_end": "2026-06-30", "revenue": 130.0},
            {"period_end": "2026-09-30", "revenue": 150.0}]
    assert ir._young_growth(rows) == pytest.approx(.5)
    assert ir._young_growth(rows[:3]) is None
    assert ir._young_growth([{"period_end": "2025-09-30", "revenue": 10.0}, {"period_end": "2026-09-30", "revenue": 100.0}]) == pytest.approx(.8)


def test_structural_gap_is_shown_at_once_not_as_building():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    ctx = {"point": {}, "full": {"inputs": {"missing": ["Verified ordinary-share to depositary-share ratio"]}},
           "methods": {"rows": []}, "price": 50.0, "live": {"as_of": "2026-12-12T19:59Z"}}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_ensure_thesis_model", lambda t: None), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx):
        r = client.get("/api/thesis/decision/ADRX").get_json()
    assert not r["decision"]["building"] and "depositary" in r["html"]


def test_worth_owning_shows_each_saved_gate_and_rebuild_route():
    import json as _json
    from unittest.mock import patch
    import test_value_zones as tvz
    import intrinsic_research as ir
    from flask import current_app
    legacy, client = tvz._client()
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    ctx = {"point": point(value=oe, price=oe * .6), "full": full_for(oe), "methods": {"rows": []}}
    gates = [{"key": "moat", "name": "Moat", "score": 6.5, "passed": False},
             {"key": "ceo", "name": "CEO", "score": 7.0, "passed": True},
             {"key": "financials", "name": "Financials", "score": 7.8, "passed": False},
             {"key": "future", "name": "Future", "score": 7.5, "passed": True}]
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx), \
            patch.object(ir, "saved_gates", return_value=gates):
        html = client.get("/api/thesis/decision/ACME").get_json()["html"]
    assert "2 of 4 M.C.F.F. gates pass" in html
    import re
    visible = " ".join(re.sub("<[^>]*>", "", html).split())
    assert "Moat 6.5/10 ✗" in visible and "CEO 7/10 ✓" in visible
    legacy.app.config["WTF_CSRF_ENABLED"] = False
    try:
        with legacy.app.app_context():
            bp = legacy.app.blueprints["wealth"]
        with patch.object(legacy, "_auth_required", return_value=False), \
                patch.object(bp, "intrinsic_rebuild", lambda conn, t: {"quarters": 8, "period_end": "2026-09-30",
                                                                        "debt": 6991e6, "debt_basis": "x", "cash": 2315e6},
                             create=True):
            r = client.post("/api/thesis/decision/ACME/rebuild").get_json()
        assert r["ok"] and r["debt"] == 6991e6
    finally:
        legacy.app.config["WTF_CSRF_ENABLED"] = True


def test_saved_gates_reads_the_latest_mcff(tmp_path, monkeypatch):
    import json as _json
    import database
    import intrinsic_research as ir
    from wealth_store import MCFF_HISTORY_KEY
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "g.db"))
    database.init_db()
    c = database.get_db()
    hist = [{"passed": {"moat": True}, "scores": {"moat": 8}},
            {"passed": {"moat": False, "ceo": True, "financials": False, "future": True},
             "scores": {"moat": 6.5, "ceo": 7, "financials": 7.8, "future": 7.5}}]
    c.execute("INSERT INTO user_settings (user_id, key, value) VALUES (1, ?, ?)", (MCFF_HISTORY_KEY + "PWR", _json.dumps(hist)))
    c.commit()
    g = ir.saved_gates(c, 1, "pwr")
    assert [(x["name"], x["score"], x["passed"]) for x in g] == [
        ("Moat", 6.5, False), ("CEO", 7.0, True), ("Financials", 7.8, False), ("Future", 7.5, True)]
    assert ir.saved_gates(c, 1, "NONE") == []
    c.close()


def test_low_confidence_gives_a_direction_but_never_load_the_boat_or_accumulate():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    cheap = bd.decide(point=point(value=oe, price=oe * .5, level="low"), full=full_for(oe))
    assert cheap["verdict"] in ("watch", "overvalued") and not cheap["live"]
    assert cheap["verdict_label"] == "Valuation uncertain"
    assert any("direction, not a buy signal" in n for n in cheap["notes"])
    assert bd.VERDICTS["load"][0] == "Load the boat" and bd.VERDICTS["overvalued"][0].startswith("Overvalued")


def test_entry_20_is_a_separate_line_below_the_hurdle_price_and_never_changes_value():
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    d = bd.decide(point=point(value=oe, price=oe * .6), full=full_for(oe))
    assert d["entry_20"] is not None and d["buy_below"] is not None
    assert d["entry_20"] < d["buy_below"]          # a 20% goal needs a lower price than a 10% hurdle
    assert d["central"] == bd.decide(point=point(value=oe, price=oe * .6), full=full_for(oe))["central"]


def test_ten_year_return_is_the_value_gap_over_ten_years():
    r = bd.ten_year_return(100.0, 200.0, 0.10)
    assert abs(r - ((1.10) * 2 ** 0.1 - 1)) < 1e-12
    assert bd.ten_year_return(None, 200.0, 0.10) is None and bd.ten_year_return(100.0, 0, 0.10) is None


def _verdict_text(gates, quality):
    import re
    from unittest.mock import patch
    import test_value_zones as tvz
    import intrinsic_research as ir
    legacy, client = tvz._client()
    oe = bd.owner_earnings_value(INPUTS, .09, .10)["value"]
    pt = point(value=oe, price=oe * .6)
    pt["quality"] = quality
    ctx = {"point": pt, "full": full_for(oe), "methods": {"rows": []}}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx), \
            patch.object(ir, "saved_gates", return_value=gates):
        html = client.get("/api/thesis/decision/ACME").get_json()["html"]
    return " ".join(re.sub("<[^>]*>", "", html).split())


def test_verdict_says_not_run_when_nothing_is_saved():
    assert "M.C.F.F. not run yet" in _verdict_text([], "Insufficient evidence")


def test_verdict_flags_an_out_of_date_saved_check_even_when_all_gates_passed():
    gates = [{"key": k, "name": k.title(), "score": 8.0, "passed": True} for k in ("moat", "ceo", "financials", "future")]
    text = _verdict_text(gates, "Insufficient evidence")
    assert "4 of 4 M.C.F.F. gates pass" in text and "out of date, re-run" in text


def test_verdict_has_no_stale_note_when_the_saved_check_is_current():
    gates = [{"key": k, "name": k.title(), "score": 8.0, "passed": True} for k in ("moat", "ceo", "financials", "future")]
    assert "out of date" not in _verdict_text(gates, "Qualifies")
