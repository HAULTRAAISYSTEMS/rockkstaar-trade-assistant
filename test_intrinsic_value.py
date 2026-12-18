from datetime import date, datetime, timezone

from flask import Flask, session
import pytest

import intel_hub as hub
import intrinsic_research as research
import intrinsic_value as iv

TODAY = date(2026, 12, 2)
ENDS = ("2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30")
OLD_ENDS = ("2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30")
QUOTE = {"price": 17.5, "as_of": "2026-12-01", "source": "Schwab"}
FUND = {"company_name": "Fixture", "sector": "Technology", "industry": "Software", "currency": "USD",
        "capital": {"current_shares": 100, "diluted_shares": [100, 98], "beta": 1.05},
        "history": [{"period_end": "2025-12-31", "revenue_num": 960, "net_income_num": 137},
                    {"period_end": "2024-12-31", "revenue_num": 900, "net_income_num": 117}]}


def quarters(ends=ENDS, *, cfo=55, capex=12, source="SEC XBRL"):
    return [{"period_end": d, "label": d, "filed": "2026-10-31", "source": source, "currency": "USD", "revenue": 250,
             "cfo": cfo, "capex": capex, "fcf": cfo-capex, "cash_interest": 3, "tax_expense": 7.5, "pretax": 30,
             "debt": 150, "cash": 85, "equity": 650, "dividends": 9, "net_income": 24,
             "eps": .24, "operating_margin": .19, "fcf_margin": (cfo-capex)/250} for d in ends]


def source(rows=None):
    return {"quarters": quarters() if rows is None else rows, "sources": [{"name": "SEC XBRL"}]}


def data(rows=None, fund=FUND):
    return research.inputs("FIX", fund, source(rows), None, today=TODAY)


def test_cycle_defaults_use_fiscal_years_and_project_products_and_services():
    annual = [
        {"period_end": end, "revenue": revenue, "cfo": cash, "capex": 25, "diluted_shares": 100}
        for end, revenue, cash in [("2026-06-30", 950, 190), ("2025-06-30", 840, 150),
                                   ("2024-06-30", 900, 140), ("2023-06-30", 780, 170)]
    ]
    mix = {"source": "https://www.sec.gov/Archives/example/", "filed": "2026-08-01",
           "history": [{"period_end": r["period_end"], "product": r["revenue"] - service, "services": service}
                       for r, service in zip(annual, [280, 240, 210])]}
    report = data(fund={**FUND, "business_history": annual, "sales_mix": mix})
    m = iv.calculate(report, QUOTE["price"])
    bear, base, bull = (m["scenarios"][case] for case in iv.SCENARIOS)
    assert len(report["cycle"]["years"]) == 4
    assert bear["assumptions"]["growth"] < base["assumptions"]["growth"] < bull["assumptions"]["growth"]
    assert bear["assumptions"]["growth"] < .04
    assert base["forecast"][0]["growth"] == pytest.approx(base["assumptions"]["growth"])
    assert base["forecast"][-1]["growth"] == pytest.approx(base["assumptions"]["terminal"])
    for year in base["forecast"]:
        assert year["revenue"] == pytest.approx(year["product_revenue"] + year["service_revenue"])
    assert base["revenue_cagr"] == pytest.approx((base["forecast"][-1]["revenue"] / 1000)**.1 - 1)
    assert base["forecast_pv"] + base["terminal_pv"] == pytest.approx(base["enterprise_value"])
    assert iv.reverse(base["value"], report, base["assumptions"]) == pytest.approx(base["assumptions"]["growth"])
    # A reporting gap leaves too little consecutive history to infer a cycle.
    incomplete = data(fund={**FUND, "business_history": annual[1:]})
    assert incomplete["cycle"] is None


def test_cross_check_uses_normalized_fcf_and_refuses_mismatched_split_basis():
    fiscal = [{"period_end": f"{year}-06-30", "revenue": rev, "cfo": cf + 20, "capex": 20, "diluted_shares": 100}
              for year, rev, cf in [(2026, 950, 190), (2025, 900, 180), (2024, 800, 160), (2023, 700, 140)]]
    report = data(fund={**FUND, "business_history": fiscal})
    bars = {"symbol": "FIX", "currency": "USD", "intrinsic_source": "Yahoo", "data_granularity": "1d", "splits": [],
            "timestamps": [datetime.fromisoformat(r["period_end"] + "T14:30:00+00:00").timestamp() for r in reversed(fiscal)],
            "closes": [14, 16, 18, 19]}
    check = research.cash_flow_cross_check("FIX", report, bars, 22, TODAY)
    assert check["normalized_fcf"] == pytest.approx(200)
    assert check["multiple"] == pytest.approx(10)
    assert check["current_multiple"] == pytest.approx(11)
    assert check["value"] == pytest.approx(20)
    assert research.cash_flow_cross_check("FIX", {**report, "shares": 1000}, bars, 22, TODAY) is None
    assert research.cash_flow_cross_check("FIX", report, {**bars, "splits": None}, 22, TODAY) is None


def test_kla_inline_xbrl_requires_matching_reported_sales():
    from kla_filing_mix import parse

    xml = """<r xmlns:i="urn:ix" xmlns:x="urn:xbrl">
      <x:unit id="usd"><x:measure>iso4217:USD</x:measure></x:unit>
      <x:context id="p"><x:explicitMember dimension="srt:ProductOrServiceAxis">us-gaap:ProductMember</x:explicitMember>
        <x:period><x:startDate>2025-07-01</x:startDate><x:endDate>2026-06-30</x:endDate></x:period></x:context>
      <x:context id="s"><x:explicitMember dimension="srt:ProductOrServiceAxis">us-gaap:ServiceMember</x:explicitMember>
        <x:period><x:startDate>2025-07-01</x:startDate><x:endDate>2026-06-30</x:endDate></x:period></x:context>
      <i:nonFraction contextRef="p" unitRef="usd" name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" scale="3">10,454</i:nonFraction>
      <i:nonFraction contextRef="s" unitRef="usd" name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" scale="3">3,126</i:nonFraction>
    </r>"""
    assert parse(xml, {"2026-06-30": 13_580_000}) == [
        {"period_end": "2026-06-30", "product": 10_454_000, "services": 3_126_000}
    ]
    assert parse(xml, {"2026-06-30": 14_000_000}) == []


def test_one_point_discount_shift_can_move_base_from_premium_to_fair():
    report = data()
    baseline = iv.calculate(report, None)["scenarios"]["base"]
    price = baseline["value"] * 1.12
    result = iv.calculate(report, price, baseline=iv.calculate(report, None)["defaults"])
    assert result["scenarios"]["base"]["market_comparison"]["class"] == "Overvalued"
    alternate = result["discount_zone_changes"][0]
    assert alternate["discount"] == pytest.approx(baseline["assumptions"]["discount"] - .01)
    assert alternate["value"] > baseline["value"]
    assert alternate["zone"] == "Fair value"
    assert iv.calculate(report, None)["discount_zone_changes"] == []


def test_business_history_compares_consecutive_years_and_preserves_negative_cash_flow():
    import business_overview

    out = business_overview.annual({"currency": "USD", "business_history": [
        {"period_end": "2026-01-30", "revenue": 200, "cfo": 40, "capex": -10, "diluted_shares": 10},
        {"period_end": "2025-01-30", "revenue": 100, "cfo": 10, "capex": 15, "diluted_shares": 10},
        {"period_end": "2023-01-30", "revenue": 90, "cfo": None, "capex": 10, "diluted_shares": None},
    ]})
    assert out["rows"][1]["per_share"] == -.5
    assert out["rows"][0]["change"] == pytest.approx({"revenue": 100, "margin": .20, "per_share": 3.5, "shares": 0})
    assert "change" not in out["rows"][1]
    assert out["rows"][2]["per_share"] is None


def test_cash_flow_gordon_and_enterprise_bridge():
    d = data()
    assert not d["missing"]
    assert (d["revenue"], d["cfo"], d["capex"], d["fcf"]) == (1000, 220, 48, 172)
    assert d["dilution"] == pytest.approx(100/98 - 1)
    assert d["initial_margin"] == pytest.approx((172 + 12 * .75) / 1000)
    s = {"years": 5, "growth": 0, "terminal": 0, "margin": .181, "discount": .10}
    v = iv.project(d, s)
    assert v["enterprise_value"] == pytest.approx(1810)
    assert v["equity_value"] == pytest.approx(1745)
    assert v["value"] == pytest.approx(17.45)
    assert len(v["forecast"]) == 5
    assert iv.reverse(v["value"], d, s) == pytest.approx(0, abs=1e-10)


def test_scenarios_are_independent_and_sensitivity_is_monotone():
    d = data()
    m = iv.calculate(d, 19)
    cases = m["scenarios"]
    assert cases["bear"]["value"] < cases["base"]["value"] < cases["bull"]["value"]
    edited = iv.calculate(d, 19, assumptions={"bear": {"years": 5, "margin": .10}})
    assert edited["scenarios"]["bear"]["value"] != cases["bear"]["value"]
    assert edited["scenarios"]["base"] == cases["base"]
    assert edited["scenarios"]["bull"] == cases["bull"]
    rows = m["sensitivity"]["rows"]
    assert rows[0]["values"][2] > rows[4]["values"][2]
    assert rows[2]["values"][0] < rows[2]["values"][4]
    assert rows[2]["values"][2] == pytest.approx(cases["base"]["value"])
    assert m["capital_cost"]["wacc"] == pytest.approx((1900/2050)*.095 + (150/2050)*.08*.75)


@pytest.mark.parametrize("params", [{"growth": "NaN"}, {"terminal": .06, "discount": .06}, {"years": 9}, {"discount": True}])
def test_invalid_assumptions_are_rejected(params):
    with pytest.raises(ValueError):
        iv.calculate(data(), 19, assumptions={"base": params})


def test_reported_data_gaps_negative_cash_and_stale_prices():
    negative = data(quarters(cfo=5, capex=35))
    m = research.result(negative, research.market({**QUOTE, "as_of": "2026-10-01"}, TODAY))
    assert m["available"] and m["inputs"]["fcf"] < 0
    assert m["scenarios"]["base"]["forecast"][0]["cash_flow"] < 0
    assert m["scenarios"]["base"]["market_comparison"]["class"] is None
    assert m["reverse_growth"] is None
    assert "Four consecutive comparable reported quarters" in data(quarters()[1:])["missing"]
    assert data(quarters(source="FMP"))["missing"]
    assert data(fund={**FUND, "currency": "EUR"})["missing"]
    assert data(fund={**FUND, "capital": {"diluted_shares": [1000, 100]}})["dilution"] is None


def test_alternatives_use_cost_of_equity_and_require_appropriate_inputs():
    bank = data(fund={**FUND, "business_type": "bank"})
    assert bank["method"] == "residual_income" and not bank["missing"]
    b = iv.calculate(bank, 15)
    assert b["scenarios"]["base"]["enterprise_value"] is None
    assert b["scenarios"]["base"]["value"] > 0
    assert b["scenarios"]["base"]["assumptions"]["discount"] == pytest.approx(b["capital_cost"]["cost_of_equity"])
    reit = data(fund={**FUND, "industry": "Equity REITs"})
    r = iv.project(reit, {"discount": .09, "terminal": 0, "growth": 0, "years": 5, "margin": None})
    assert reit["method"] == "ddm" and r["value"] == pytest.approx(36/.09/100)
    captive = data(fund={**FUND, "business_type": "captive"})
    assert captive["method"] == "residual_income" and not captive["missing"]
    assert iv.calculate(captive, 25)["scenarios"]["base"]["value"] > 0
    assert any("lending arm" in n for n in captive["notes"])
    etf = data(fund={**FUND, "industry": "Exchange Traded Fund"})
    assert iv.calculate(etf, 25)["scenarios"]["base"]["value"] is None


def test_price_zones_and_invested_exposure():
    rules = iv.zones()
    assert [iv.classify(p, 100, rules)["class"] for p in (65, 75, 85, 100, 120, 140)] == list(iv.ZONE_CLASSES)
    # Boundaries belong to the cheaper zone: exactly 30% / 20% / 10% below, 10% / 30% above.
    assert [iv.classify(p, 100, rules)["class"] for p in (70, 80, 90, 110, 130)] == [
        "Aggressive accumulation", "Strong buy", "Gradual accumulation", "Fair value", "Overvalued"]
    ranges = iv.zone_ranges(200, rules)
    assert [r["from"] for r in ranges] == pytest.approx([0, 140, 160, 180, 220, 260])
    assert [r["to"] for r in ranges[:-1]] == pytest.approx([140, 160, 180, 220, 260]) and ranges[-1]["to"] is None
    assert iv.classify(75, 100, rules)["upside"] == pytest.approx(1/3)
    assert iv.classify(75, 100, rules)["margin_of_safety"] == .25
    with pytest.raises(ValueError):
        iv.zones({"strong": .35})            # strong must sit inside aggressive
    with pytest.raises(ValueError):
        iv.zones({"significant": .05})
    # Settings saved under the old five-zone keys are translated, not lost.
    assert iv.zones({"strong": .40, "accumulate": .25, "fair": .08, "premium": .45}) == {
        "aggressive": .40, "strong": .25, "gradual": .10, "premium": .08, "significant": .45}
    v = research.exposure({"FIX": 600, "OTHER": 400}, {"FIX": {"class": "Overvalued"}})
    assert v["covered_pct"] == v["overvalued_pct"] == .60


@pytest.fixture
def db(monkeypatch, tmp_path):
    import database

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "val.sqlite"))
    database.init_db()
    from migration_runner import run_migrations
    assert "0015_intrinsic_value" in run_migrations()
    conn = database.get_db()
    yield conn
    conn.close()


def test_earnings_rerating_snapshots_and_assumption_audit(db):
    before = data(quarters(OLD_ENDS[-1:] + ENDS[:3]))
    q = research.market(QUOTE, TODAY)
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)
    research.observe(db, "FIX", before, q, now=now)
    research.observe(db, "FIX", before, q, now=now)
    assert len(research.history(db, "FIX")) == 1
    release = {"period_end": ENDS[-1], "filed": "2026-11-12", "fiscal_label": "Q3", "revenue": 250,
               "eps_gaap": .24, "compare": {"eps_actual": .24, "eps_est": .22}}
    research.observe(db, "FIX", before, q, release={"event_id": "q3", "pending": True},
                     now=datetime(2026, 11, 12, tzinfo=timezone.utc))
    pending = research.earnings_update(research.history(db, "FIX"), [release], quarters())
    assert pending["financials_pending"] and pending["change"] is None
    assert research.cached(db, ["FIX"], today=TODAY)["FIX"]["class"] is None
    after = research.inputs("FIX", FUND, source(quarters(OLD_ENDS) + quarters(cfo=65)), release, today=TODAY)
    research.observe(db, "FIX", after, q, release={"event_id": "q3", "pending": False},
                     now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    points = research.history(db, "FIX")
    cached = research.cached(db, ["FIX"], {"FIX": {"price": 1, "as_of": "2026-11-30"}}, today=TODAY)["FIX"]
    assert cached["price"] == q["price"]
    assert [cached[case] for case in ("bear", "value", "bull")] == [points[-1]["values"][case] for case in iv.SCENARIOS]
    output = research.earnings_update(points, [release], quarters(OLD_ENDS) + quarters(cfo=65))
    assert output["change"]["direction"] == "increased"
    assert output["comparison"]["rows"][0]["year_ago"] == 250
    assert output["release"]["compare"]["eps_est"] == .22
    change = output["change"]
    assert change["input_effect"] + change["assumption_effect"] == pytest.approx(change["difference"])
    assert len(points) == 3 and points[0]["inputs"]["cfo"] == 220


def test_route_edits_only_signed_model_and_preferences_are_private(db, monkeypatch):
    import intrinsic_routes
    import wealth_routes

    monkeypatch.setattr(intrinsic_routes, "_today", lambda: TODAY)
    monkeypatch.setattr(intrinsic_routes, "_risk_free", lambda: None)
    monkeypatch.setattr(hub, "quarters", lambda *a, **k: source())
    quote = dict(QUOTE)
    app = Flask(__name__)
    app.secret_key = "test-intrinsic"
    bp = wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session["user_id"]} if "user_id" in session else None,
        fundamentals_lookup=lambda _: (FUND, TODAY.isoformat()),
        price_lookup=lambda ts: {t: quote for t in ts},
        bars_lookup=lambda _: {"currency": "USD", "timestamps": [1768000000], "closes": [15]},
    )
    app.register_blueprint(bp)
    a, b = app.test_client(), app.test_client()
    for client, ident in ((a, 1), (b, 2)):
        with client.session_transaction() as s:
            s["user_id"] = ident
    url = "/api/wealth/intrinsic/FIX"
    initial = a.get(url).get_json()
    assert initial["ok"] and initial["model"]["available"] and initial["revision"]
    config = {"revision": initial["revision"], "assumptions": {"base": {"years": 5}},
              "zones": {"strong": .21}, "save_zones": True}
    assert b.post(url, json=config).status_code == 409
    edited = a.post(url, json=config).get_json()
    assert edited["model"]["scenarios"]["base"]["assumptions"]["years"] == 5
    assert a.get(url).get_json()["model"]["zones"]["strong"] == .21
    assert b.get(url).get_json()["model"]["zones"]["strong"] == .20
    quote["price"] = 25
    current = a.get(url).get_json()["model"]
    assert current["quote"]["price"] == 25 and current["scenarios"]["base"]["value"] == initial["model"]["scenarios"]["base"]["value"]
    quote["as_of"] = "2026-10-01"
    stale = a.get(url).get_json()["model"]
    assert stale["capital_cost"]["wacc"] == initial["model"]["capital_cost"]["wacc"]
    assert stale["quote"]["price"] == QUOTE["price"]  # Stored fresh print supersedes stale provider response
    assert len(research.history(db, "FIX")) == 1
    assert a.post(url, json={**config, "assumptions": {"base": {"discount": .04, "terminal": .04}}}).status_code == 400


def test_verified_event_records_and_filed_update_revises_once(db, monkeypatch):
    from flask import Blueprint

    import earnings_scanner
    import intel_routes
    import intrinsic_routes

    monkeypatch.setattr(intrinsic_routes, "_today", lambda: TODAY)
    monkeypatch.setattr(intrinsic_routes, "_risk_free", lambda: None)
    monkeypatch.setattr(hub, "_CONSUMERS", {})
    intrinsic_routes.install(Blueprint("test_intrinsic", __name__), uid=lambda: 1,
                            fundamentals_lookup=lambda _: (FUND, TODAY.isoformat()),
                            price_lookup=lambda ts: {t: QUOTE for t in ts},
                            bars_lookup=lambda _: None, mcff_for=None, intel_routes=intel_routes)

    def file(rows, now):
        hub.quarters("FIX", conn=db, refresh=True, fetch=lambda _: (rows, source()["sources"], "high"), now=now)
        hub.process_pending(db, now=now)

    old = quarters(OLD_ENDS[-1:] + ENDS[:3])
    filed_at = datetime(2026, 11, 1, tzinfo=timezone.utc)
    file(old, filed_at)
    research.observe(db, "FIX", data(old), research.market(QUOTE, TODAY), now=filed_at)
    now = datetime(2026, 11, 12, tzinfo=timezone.utc)
    report = {"period_end": ENDS[-1], "source": "sec", "verified": True, "accn": "0001-26-000007",
              "filed": now.date().isoformat(), "revenue": 250, "eps_gaap": .25}
    record, _ = earnings_scanner.record(db, "FIX", report, {"eps_est": .23}, now)
    assert earnings_scanner.publish_verified(db, record, now)
    assert not earnings_scanner.publish_verified(db, record, now)
    assert hub.process_pending(db, now=now) == 1
    assert research.latest(db, "FIX")["release"]["pending"]
    assert hub.process_pending(db, now=now) == 0

    queue = []
    monkeypatch.setattr(hub, "_spawn", queue.append)
    assert research.recheck_pending(db, now=now) == 1 and queue == ["FIX"]
    file(quarters(cfo=59), datetime(2026, 11, 15, tzinfo=timezone.utc))
    saved = research.history(db, "FIX")
    assert len(saved) == 3 and not saved[-1]["release"]["pending"]
    assert saved[-1]["values"]["base"] > saved[0]["values"]["base"]
    assert research.recheck_pending(db, now=now) == 0


def test_premium_valuation_adds_capital_guard_without_changing_original_controls():
    import wealth_capital

    original = {"ticker": "FIX", "sector": "Technology", "sector_verified": True, "valuation_verified": True,
                "evaluation": {"status": "BUY ZONE", "valuation": {"in_zone": True},
                               "gates": {g: {"score": 9} for g in ("moat", "ceo", "future", "financials")}}}
    from test_valuation_policy import certify
    from valuation_policy import authorize
    point = certify({"value": 100, "price": 60, "current": True, "class": "Deeply undervalued", "margin_of_safety": .4}, 80)
    policy = authorize(point["entry_policy"], "Qualifies", high=80)
    point["entry_policy"] = policy
    original["price"], original["intrinsic"] = 60, point
    original["evaluation"]["valuation"]["entry_policy"] = policy
    portfolio = {"total_value": 100_000, "cash": 2_500, "holdings": {"FIX": 1_000}, "sectors": {"Technology": 5_000}}
    assert wealth_capital.balanced_rank(1_000, [original], portfolio, cash_is_existing=True)["rows"][0]["eligible"]
    premium = {**original, "intrinsic": {"class": "Overvalued", "current": True}}
    row = wealth_capital.balanced_rank(1_000, [premium], portfolio, cash_is_existing=True)["rows"][0]
    assert not row["eligible"] and any("intrinsic valuation" in b for b in row["blocks"])
    accumulation = {**original, "intrinsic": {"class": "Deeply undervalued", "current": True}}
    assert not wealth_capital.balanced_rank(3_000, [accumulation], portfolio, cash_is_existing=True)["rows"][0]["eligible"]


def test_ai_prose_cannot_insert_unverified_numbers(monkeypatch):
    import mcff_research

    monkeypatch.setattr(mcff_research, "tool_call", lambda *a, **k: ({"headline": "Earnings were $50 billion."}, None))
    assert hub.ai_brief({"valuation": {"base_value": 25}}, object())[0] is None
    monkeypatch.setattr(mcff_research, "tool_call", lambda *a, **k: ({"headline": "Cash generation improved."}, None))
    assert hub.ai_brief({"valuation": {"base_value": 25}}, object())[0]["by"] == "ai"


def test_legacy_sec_cache_has_usd_basis_without_fabricating_fmp_currency():
    rows = quarters()
    for row in rows:
        row.pop("currency")
    assert not data(rows)["missing"]
    for row in rows:
        row["source"] = "FMP"
    assert "USD financials with a verified USD listing/share basis" in data(rows)["missing"]


def test_dated_sec_cover_shares_restore_klac_dcf_without_finnhub():
    from datetime import timezone

    def stamp(day):
        return datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()

    facts = {"facts": {"dei": {hub.SHARES_TAG: {"units": {"shares": [
        {"form": "10-Q", "end": "2026-04-27", "filed": "2026-04-30", "val": 130_627_521},
        {"form": "10-Q", "end": "2026-10-26", "filed": "2026-10-29", "val": 1_302_962_435},
    ]}}}}}
    rows = quarters()
    rows[-1]["cover_shares"] = hub.cover_shares(facts)
    fund = {**FUND, "capital": {}}
    bars = {"symbol": "KLAC", "currency": "USD", "timestamps": [stamp("2025-11-01"), stamp("2026-12-01")],
            "splits": [{"date": stamp("2026-06-12"), "numerator": 10, "denominator": 1}]}
    model = research.inputs("KLAC", fund, source(rows), None, today=TODAY, bars=bars)
    assert model["shares"] == 1_302_962_435 and model["share_as_of"] == "2026-10-26"
    assert research.result(model, research.market(QUOTE, TODAY))["available"]
    assert research.inputs("KLAC", fund, source(rows), None, today=TODAY, bars={**bars, "symbol": "NVDA"})["shares"] is None
    # A newer split can adjust a dated SEC denominator. The split that came
    # before the October count must not be applied again.
    rows[-1]["cover_shares"] = {"value": 130_627_521, "as_of": "2026-04-27", "filed": "2026-04-30"}
    normalized = research.inputs("KLAC", fund, source(rows), None, today=date(2026, 8, 1),
                                 bars={**bars, "timestamps": [stamp("2025-11-01"), stamp("2026-07-31")]})
    assert normalized["shares"] == 1_306_275_210
    assert "adjusted" in normalized["share_source"]


def test_dcf_queues_old_quarter_cache_even_if_fresh(db, monkeypatch):
    queued = []
    monkeypatch.setattr(hub, "_spawn", queued.append)
    hub.put_snapshot(db, "KLAC", "quarters", "latest", {"quarters": quarters()}, sources=[],
                     as_of="2026-10-29", confidence="high")
    old = hub.quarters("KLAC", conn=db, valuation=True)
    assert old["valuation_refresh_pending"] and len(old["quarters"]) == 4 and queued == ["KLAC"]
    hub.quarters("KLAC", conn=db, refresh=True, fetch=lambda _: (quarters(), [], "high"))
    updated = hub.quarters("KLAC", conn=db, valuation=True)
    assert "valuation_refresh_pending" not in updated and queued == ["KLAC"]


def test_schema_bump_does_not_force_a_rebuild_of_every_company(db, monkeypatch):
    """A fresh schema-2 snapshot is still served: bumping QUARTERS_SCHEMA on
    deploy queued every ticker's SEC rebuild at once and starved sign-in."""
    queued = []
    monkeypatch.setattr(hub, "_spawn", queued.append)
    assert hub.QUARTERS_SCHEMA > hub.MIN_QUARTERS_SCHEMA == 2
    hub.put_snapshot(db, "KLAC", "quarters", "latest", {"quarters": quarters(), "schema": 2}, sources=[],
                     as_of="2026-10-29", confidence="high")
    got = hub.quarters("KLAC", conn=db, valuation=True)
    assert "valuation_refresh_pending" not in got and queued == []


def test_earnings_journal_explains_each_revision(db):
    import earnings_journal
    before = data(quarters(OLD_ENDS[-1:] + ENDS[:3]))
    q = research.market(QUOTE, TODAY)
    research.observe(db, "FIX", before, q, now=datetime(2026, 11, 1, tzinfo=timezone.utc))
    release = {"period_end": ENDS[-1], "filed": "2026-11-12", "fiscal_label": "Q3", "revenue": 250}
    after = research.inputs("FIX", FUND, source(quarters(OLD_ENDS) + quarters(cfo=65)), release, today=TODAY)
    research.observe(db, "FIX", after, q, release={"event_id": "q3", "pending": False},
                     now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    points = research.history(db, "FIX")
    j = earnings_journal.build(points, comparison={"latest": "Q3", "rows": []})
    assert j["available"] and len(j["entries"]) == 1 and j["first"]["period_end"] == points[0]["period_end"]
    e = j["entries"][0]
    ch = research.change(points[0], points[-1])
    assert e["direction"] == ch["direction"] == "increased"
    assert e["text"].startswith("Intrinsic value increased from") and "from new filed results" in e["text"]
    assert any(i["label"] == "Free cash flow" for i in e["inputs"])
    # Delivered growth is annualised between the two period ends and set against the earlier model's assumption.
    rev = next((d for d in e["delivered"] if d["metric"].startswith("Revenue")), None)
    if rev:
        assert rev["assumed"] == points[0]["assumptions"]["base"]["growth"]


def test_earnings_journal_route_renders(db):
    from flask import Flask, session
    import intrinsic_routes
    from flask import Blueprint
    research.observe(db, "FIX", data(quarters(OLD_ENDS[-1:] + ENDS[:3])), research.market(QUOTE, TODAY),
                     now=datetime(2026, 11, 1, tzinfo=timezone.utc))
    bp = Blueprint("w", __name__, template_folder="templates")
    intrinsic_routes.install(bp, uid=lambda: 1, fundamentals_lookup=lambda t: (FUND, None),
                             price_lookup=lambda ts: {}, bars_lookup=lambda t: None,
                             mcff_for=lambda *a, **k: {}, intel_routes=None)
    import os
    app = Flask(__name__, template_folder=os.path.join(os.path.dirname(__file__), "templates"))
    app.register_blueprint(bp)
    html = app.test_client().get("/api/wealth/intrinsic/FIX/journal").get_json()["html"]
    assert "Valuation journal" in html and "First model" in html


# ── Hand-calculated references (Valuation audit, Dec 2026) ─────────────────
import intrinsic_value as _iv


def _fcff_ref(**kw):
    d = {"method": "fcff", "missing": [], "revenue": 100.0, "initial_margin": 0.10, "cash": 20.0, "debt": 47.5,
         "shares": 10.0, "equity": None, "earnings": None, "dividends": None, "roe": None}
    d.update(kw)
    return d


def test_fcff_dcf_matches_a_growing_perpetuity_by_hand():
    """Constant 2% growth, 10% margin on $100 revenue, 10% WACC:
    EV = 10 × 1.02 / (0.10 − 0.02) = 127.5 exactly, forecast + terminal.
    Equity = EV + cash 20 − debt 47.5 = 100 → $10.00 a share on 10 shares."""
    s = {"growth": 0.02, "margin": 0.10, "discount": 0.10, "terminal": 0.02, "years": 5}
    r = _iv.project(_fcff_ref(), s)
    assert abs(r["enterprise_value"] - 127.5) < 1e-9
    assert abs(r["equity_value"] - 100.0) < 1e-9 and abs(r["value"] - 10.0) < 1e-9
    pv5 = sum(10 * 1.02 ** t / 1.1 ** t for t in range(1, 6))
    assert abs(r["forecast_pv"] - pv5) < 1e-9 and abs(r["terminal_pv"] - (127.5 - pv5)) < 1e-9
    # Ten years changes the split between forecast and terminal, not the total.
    r10 = _iv.project(_fcff_ref(), dict(s, years=10))
    assert abs(r10["enterprise_value"] - 127.5) < 1e-9 and r10["terminal_share"] < r["terminal_share"]


def test_net_debt_bridges_enterprise_to_equity_only_for_fcff():
    s = {"growth": 0.02, "margin": 0.10, "discount": 0.10, "terminal": 0.02, "years": 5}
    rich = _iv.project(_fcff_ref(cash=60.0, debt=0.0), s)
    assert abs(rich["equity_value"] - 187.5) < 1e-9          # 127.5 + 60 cash
    broke = _iv.project(_fcff_ref(cash=0.0, debt=200.0), s)
    assert broke["equity_value"] < 0 and broke["value"] == 0  # debt above EV: no negative share price


def test_residual_income_matches_by_hand():
    """Book $100, ROE 15%, cost of equity 10%, growth 2% with retention set so
    book grows 2%: RI₁ = 100 × (0.15 − 0.10) = 5, PV = 5 / 0.08 = 62.5.
    Equity = book 100 + 62.5 = 162.5 → $16.25 on 10 shares. No debt bridge."""
    d = {"method": "residual_income", "missing": [], "equity": 100.0, "roe": 0.15, "earnings": 15.0,
         "dividends": 15.0 * (1 - 0.02 / 0.15), "shares": 10.0, "cash": 999.0, "debt": 999.0}
    r = _iv.project(d, {"growth": 0.02, "margin": None, "discount": 0.10, "terminal": 0.02, "years": 5})
    assert abs(r["equity_value"] - 162.5) < 1e-9 and abs(r["value"] - 16.25) < 1e-9 and r["enterprise_value"] is None


def test_reverse_dcf_recovers_the_growth_behind_a_price():
    s = {"growth": 0.10, "margin": 0.10, "discount": 0.10, "terminal": 0.02, "years": 5}
    g = _iv.reverse(10.0, _fcff_ref(), s)
    assert abs(g - 0.02) < 1e-6                     # $10 is exactly the 2%-growth value above
    assert _iv.reverse(10_000.0, _fcff_ref(), s) is None    # beyond the modeled bounds: no number at all


def test_reverse_dcf_says_whether_the_implied_growth_is_believable():
    assert _iv.reverse_plausibility(0.06, [0.05, 0.07, 0.08], 10)["tone"] == "pos"
    assert _iv.reverse_plausibility(0.15, [0.05, 0.07, 0.08], 10)["verdict"].startswith("A stretch")
    assert _iv.reverse_plausibility(0.35, [0.30, 0.40], 10)["verdict"].startswith("Hard to believe — few companies")
    assert _iv.reverse_plausibility(0.20, [], 5)["tone"] == "neutral" and _iv.reverse_plausibility(None, [0.1], 5) is None


def test_open_valuation_upgrades_only_the_requested_filing_snapshot(db, monkeypatch):
    requested = []
    monkeypatch.setattr(hub, "_spawn", requested.append)
    for ticker in ("TSLA", "DELL"):
        hub.put_snapshot(db, ticker, "quarters", "latest",
                         {"quarters": quarters(), "schema": hub.QUARTERS_SCHEMA - 1},
                         sources=[], as_of="2026-10-31", confidence="high")
    old = hub.quarters("TSLA", conn=db, valuation=True, upgrade_schema=True)
    assert old["valuation_refresh_pending"] and old["schema"] == hub.QUARTERS_SCHEMA - 1
    assert requested == ["TSLA"]
    assert not hub.quarters("DELL", conn=db, valuation=True).get("valuation_refresh_pending")
    low = hub.quarters("TSLA", conn=db, refresh=True, fetch=lambda _: (quarters(source="FMP"), [], "medium"))
    assert low["quarters"][0]["source"] == "SEC XBRL" and low["schema"] == old["schema"]
    new = hub.quarters("TSLA", conn=db, refresh=True, fetch=lambda _: (quarters(), [], "high"))
    assert new["schema"] == hub.QUARTERS_SCHEMA
    assert not hub.quarters("TSLA", conn=db, valuation=True, upgrade_schema=True).get("valuation_refresh_pending")


def test_same_period_treasury_rate_reversal_restores_current_estimate(db):
    inputs = data()
    quote = research.market(QUOTE, TODAY)
    for rate in (.04, .05, .04, .04):
        research.observe(db, "FIX", dict(inputs, risk_free={"rate": rate}), quote)
    points = research.history(db, "FIX")
    assert [p["inputs"]["risk_free"]["rate"] for p in points] == [.04, .05, .04]
    assert points[0]["values"] == points[-1]["values"] != points[1]["values"]
    assert research.latest(db, "FIX")["id"] == points[-1]["id"]
