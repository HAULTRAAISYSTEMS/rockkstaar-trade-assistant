"""One valuation answer: intrinsic model, then Valuation Intelligence, then the value zone."""
import valuation_view as vv


def test_intrinsic_maps_to_badge_with_levels():
    m = {"class": "Undervalued", "value": 200.0, "price": 150.0, "margin_of_safety": .25,
         "ranges": [{"label": "Strong accumulation zone", "to": 140.0}, {"label": "Accumulation zone", "to": 170.0}]}
    from test_valuation_policy import certify
    from valuation_policy import authorize
    m = certify(m, 170)
    m["entry_policy"] = authorize(m["entry_policy"], "Qualifies", high=170)
    a = vv.from_intrinsic("MRVL", m)
    assert a["badge"] == "accumulate" and a["accum_top"] == 170.0 and a["load_top"] == 140.0
    z = vv.as_badge_zone(a, {"zone": "pricey", "signal": {"key": "load"}, "accum_top": 1, "load_top": 1})
    assert z["zone"] == "accumulate" and z["signal"] is None and "Intrinsic value model" in z["zone_label"]
    assert z["price"] == 150.0                                # the buy-zone row needs it (was NaN%)


def test_resolve_order(monkeypatch):
    import intrinsic_research
    import wealth_store
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda ts, u, quotes=None: {
        "AAA": {"class": "Overvalued", "value": 10.0, "price": 13.0, "ranges": []}, "BBB": {"class": None}})
    monkeypatch.setattr(wealth_store, "valuation_zone", lambda u, t: {
        "BBB": {"current": {"zone": "attractive", "fair": 50.0, "price": 40.0, "date": "2026-12-01"}}}.get(t, {}))
    out = vv.resolve(1, ["AAA", "BBB", "CCC"])
    assert out["AAA"]["source"] == vv.SOURCE_INTRINSIC and out["AAA"]["badge"] == "pricey"
    assert out["BBB"]["source"] == vv.SOURCE_ENGINE and out["BBB"]["class"] == "Relative valuation research"
    assert "CCC" not in out and vv.resolve(None, ["AAA"]) == {}


def test_zones_api_uses_the_one_answer(monkeypatch):
    import app as legacy
    import web_app
    monkeypatch.setattr(vv, "resolve", lambda u, ts, quotes=None: {
        "AAA": vv.from_intrinsic("AAA", {"class": "Deeply undervalued", "value": 10.0, "price": 5.0, "ranges": []})})
    monkeypatch.setattr(legacy, "_value_zones_cached", lambda t: {"available": True, "zone": "pricey", "zone_label": "Pricey",
                                                                  "accum_top": 1.0, "load_top": 0.5} if t == "BBB" else None)
    monkeypatch.setattr(legacy, "_load_value_zones", lambda ts: None)
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
        s["authenticated"] = True
    d = c.get("/api/thesis/zones?tickers=AAA,BBB,CCC").get_json()
    assert d["zones"]["AAA"]["zone"] == "research" and d["zones"]["AAA"]["source"] == vv.SOURCE_INTRINSIC
    assert d["zones"]["BBB"]["zone"] == "pricey" and d["zones"]["BBB"]["source"] == "App value zone"
    assert d["pending"] == ["CCC"]


def test_low_confidence_intrinsic_result_blocks_legacy_discount_badge(monkeypatch):
    import intrinsic_research
    import wealth_store

    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda *args, **kwargs: {
        "PLTR": {"class": None, "value": 40, "price": 180, "confidence": {"level": "low"}}
    })
    monkeypatch.setattr(wealth_store, "valuation_zone", lambda *args: {
        "current": {"zone": "attractive", "fair": 445, "price": 180}
    })
    answer = vv.resolve(1, ["PLTR"])["PLTR"]
    assert answer["source"] == vv.SOURCE_INTRINSIC
    assert answer["badge"] == "research" and not answer["actionable"]
    assert answer["accum_top"] is None
    legacy = vv.research_zone({"zone": "accumulate", "accum_top": 450})
    assert legacy["zone"] == "research" and not legacy["actionable"] and legacy["accum_top"] is None
