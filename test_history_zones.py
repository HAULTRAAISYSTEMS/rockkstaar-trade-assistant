"""Price ladder: a company the cash model can't explain is zoned against its own history."""
import thesis


def targets(base, bull):
    return {"available": True, "base": base, "bull": bull, "basis": "free cash flow, last 12 months"}


def hist(series, today=377.1, years=2.9):
    return {"available": True, "label": "P/FCF", "series": sorted(series), "today": today, "years": years}


SERIES = [146.6 + (401.5 - 146.6) * i / 729 for i in range(730)]      # TSLA-like P/FCF history


def test_tesla_case_switches_to_own_history():
    a = thesis.history_anchor(targets(32.58, 42.11), hist(SERIES), {"low": 297.38, "high": 498.83}, 405.32)
    assert a and a["method"] == "history"
    assert 150 < a["load_top"] < a["accum_top"] < a["bull"]          # dollars a $400 stock can plausibly reach
    assert round(a["accum_top"]) == round(405.32 * thesis._quantile(SERIES, .5) / 377.1)
    assert "$32.58" in a["note"]
    z = thesis.build_zones(405.32, a["accum_top"], a["bull"], a["load_top"], thesis.HISTORY_ZONE_META)
    assert z["current"] in ("fair", "pricey") and "median" in z["rows"][2]["action"]


def test_normal_company_keeps_the_value_model():
    assert thesis.history_anchor(targets(180.0, 240.0), hist(SERIES), {"low": 150.0, "high": 260.0}, 200.0) is None


def test_needs_enough_history():
    assert thesis.history_anchor(targets(32.58, 42.11), hist(SERIES[:100], years=0.4), {"low": 297.38, "high": 498.83}, 405.32) is None
    assert thesis.history_anchor(targets(32.58, 42.11), None, {"low": 297.38, "high": 498.83}, 405.32) is None


def test_zone_for_and_restate_respect_custom_load_top():
    assert thesis.zone_for(170, 250, 430, 160) == "accumulate"
    assert thesis.zone_for(150, 250, 430, 160) == "load"
    s = {"accum_top": 250.0, "bull": 430.0, "load_top": 160.0, "zone": "fair", "zone_label": "Fair"}
    assert thesis.restate_zone(s, 155.0)["zone"] == "load"
    assert thesis.buy_plan(250.0, 160.0)[-1]["price"] == 160.0
