"""Independent checks for the Thesis valuation comparisons and model defaults."""
from datetime import date
import json
from pathlib import Path
from unittest import TestCase

from jinja2 import Environment, FileSystemLoader

import business_type
import buy_decision
import future_projection as fp
import intel_hub
import intrinsic_research as ir
import intrinsic_value as iv
import valuation_evidence as evidence
import valuation_router as router

TODAY = date(2026, 12, 11)
FIXTURES = json.loads((Path(__file__).parent / "tests/fixtures/sec_valuation_2026_q4.json").read_text())
ENV = Environment(loader=FileSystemLoader(str(Path(__file__).parent / "templates")), autoescape=True)


def filed(ticker, annual=None):
    f = FIXTURES[ticker]
    rows = intel_hub.build_quarters(f, f["cik"])
    rows[-1]["cover_shares"] = intel_hub.cover_shares(f)
    return ir.inputs(ticker, {"company_name": f["entity"], "currency": "USD", "business_history": annual or []},
                     {"quarters": rows, "schema": intel_hub.QUARTERS_SCHEMA}, None, today=TODAY, bars=f["bars"])


def by_key(vm):
    assert vm["available"], vm
    return {r["key"]: r for r in vm["rows"]}


class TestValuationEvidence(TestCase):
    def test_sector_routes_match_filing_engine(self):
        for ticker, industry, expected in (
                ("GEN", "Software - Application", "fcff"), ("V", "Credit Services", "fcff"),
                ("MS", "Capital Markets", "residual_income"), ("PGR", "Insurance", "residual_income"),
                ("DE", "Farm Machinery", "residual_income"), ("GEN", "Consumer Finance", "residual_income"),
                ("LANDX", "REIT - Industrial", "ddm"), ("FUNDX", "Exchange Traded Fund", "unsupported")):
            f = {"industry": industry}
            with self.subTest(ticker=ticker, industry=industry):
                self.assertEqual(business_type.valuation_method(ticker, f), expected)
                rows = by_key(router.build(ticker, f))
                key = {"residual_income": "residual_income", "unsupported": "etf"}.get(expected, "dcf")
                self.assertEqual(rows[key]["role"], "primary")
                if key != "dcf":
                    self.assertEqual(rows["dcf"]["role"], "na")

    def test_fiscal_cycle_replaces_fixed_margin_spreads_when_complete(self):
        years = [dict(period_end=f"{2025-i}-12-31", revenue=100, cfo=25, capex=10, operating_income=m)
                 for i, m in enumerate([10, 20, 30, 40])]
        data = filed("TSLA", years)
        cases = iv.defaults(data, iv.capital_cost(data, 100))
        for key, quartile in zip(iv.SCENARIOS, (.175, .25, .325)):
            self.assertAlmostEqual(cases[key]["margin"], .75 * quartile + .25 * data["operating_margin"], places=5)
        years[1].pop("operating_income")
        fallback = filed("TSLA", years)
        self.assertNotIn("operating_quartiles", fallback["cycle"])
        self.assertEqual(iv.defaults(fallback, iv.capital_cost(fallback, 100))["base"]["margin"],
                         round(.75*fallback["normalized_operating_margin"] + .25*fallback["operating_margin"], 5))

    def test_model_base_is_never_the_portfolio_median(self):
        point = {"method": "fcff", "value": 999, "model_value": 80, "bear": 0, "bull": 200}
        rows = by_key(router.build("ABC", {}, point=point))
        self.assertEqual(rows["dcf"]["value"], 80)
        self.assertEqual(rows["scenarios"]["value"], 90)
        for bad in (None, -5, float("inf"), 81):
            self.assertIsNone(evidence.scenarios(dict(point, bear=bad)))

    def test_forward_and_trailing_are_independent_comparisons(self):
        full = {"inputs": dict(share_basis_verified=True, currency="USD", filed_basis=True,
                               period_end="2026-09-30", ttm_eps=3), "capital_cost": {"cost_of_equity": .10}}
        hm = {"rows": [{"key": "pe", "windows": [dict(years=5, median=20, n=55, available=True)]}]}
        forecast = dict(eps=5.5, as_of="2026-12-10", symbol="XYZ", currency="USD")
        vm = router.build("XYZ", {"eps_forward_basis": forecast}, hm=hm, point_full=full, today=TODAY)
        rows = by_key(vm)
        self.assertEqual(rows["history"]["value"], 60)
        self.assertAlmostEqual(rows["forward"]["value"], 100)
        self.assertIsNone(vm["spread"])
        self.assertIn("Yahoo forward EPS", ENV.get_template("_valuation_methods.html").render(vm=vm, ticker="XYZ"))
        for change in (dict(symbol="ABC"), dict(as_of="2026-11-28"), dict(as_of="2026-12-12"),
                       dict(currency="EUR"), dict(eps=-1), dict(eps=float("nan"))):
            self.assertIsNone(evidence.earnings_prices("XYZ", full, hm, dict(forecast, **change), TODAY)["forward"])
        full["inputs"]["abnormal_earnings"] = True
        self.assertIsNone(evidence.earnings_prices("XYZ", full, hm, forecast, TODAY)["history"])
        full["inputs"]["share_basis_verified"] = False
        self.assertIsNone(evidence.earnings_prices("XYZ", full, hm, forecast, TODAY)["forward"])

    def test_market_anchored_segments_never_become_independent_prices(self):
        parts = dict(available=True, period_end="2025-12-31", per_share=81, rows=[dict(edited=True), dict(edited=False)])
        self.assertIsNone(evidence.segment_price(parts))
        parts["rows"][1]["edited"] = True
        vm = router.build("XYZ", {}, segments=2, parts=parts)
        self.assertEqual(by_key(vm)["sotp"]["value"], 81)
        self.assertIsNone(vm["spread"])

    def test_filed_models_and_low_confidence_rendering(self):
        for ticker in ("TSLA", "NVDA", "GOOG", "KLAC", "CRWD"):
            with self.subTest(ticker=ticker):
                data = filed(ticker)
                model = ir.result(data, {"price": 180., "current": True})
                values = {k: sc["value"] for k, sc in model["scenarios"].items()}
                self.assertEqual(values["base"], iv.calculate(data, 90)["scenarios"]["base"]["value"])
                point = dict(value=values["base"], method=data["method"], price=180., confidence=model["confidence"],
                             decision_current=True, bear=values["bear"], bull=values["bull"])
                full = dict(inputs=data, assumptions=model["defaults"], capital_cost=model["capital_cost"])
                d = buy_decision.decide(point=point, full=full)
                d["drivers"] = evidence.drivers(point, full)
                html = ENV.get_template("_buy_decision.html").render(d=d, ticker=ticker, alert_price=None)
                self.assertNotIn("Load the boat price", html)
                if ticker == "TSLA":
                    self.assertIn("Entry prices withheld", html)
                    self.assertIn("Probability-weighted value", html)
                    self.assertNotIn("Buy target reachability", html)
                    self.assertNotIn("Discounted buy price", html)
                    self.assertAlmostEqual(d["methods"][0]["value"], values["base"])
                    profit = data["operating_income"] * (1 - data["tax_rate"])
                    power = (profit / model["defaults"]["base"]["discount"] + fp._bridge(data)) / data["shares"]
                    fair = .8 * values["base"] + .2 * power
                    self.assertAlmostEqual(d["fair_value"], fair)
                    self.assertIsNone(d["cents_fair"])  # research estimate only


def test_research_decision_endpoint_withholds_all_entry_fields():
    from unittest.mock import patch
    import test_value_zones as tvz
    legacy, client = tvz._client()
    data = filed("TSLA")
    model = ir.result(data, {"price": 180., "current": True})
    values = {k: sc["value"] for k, sc in model["scenarios"].items()}
    point = dict(value=values["base"], method=data["method"], price=180., confidence=model["confidence"],
                 decision_current=True, bear=values["bear"], bull=values["bull"])
    ctx = dict(point=point, full=dict(inputs=data, assumptions=model["defaults"], capital_cost=model["capital_cost"]),
               methods={"rows": []}, price=180., data={}, live={})
    with (patch.object(legacy, "_auth_required", return_value=False),
          patch.object(legacy, "_ensure_thesis_model"), patch.object(legacy, "_refresh_thesis_mcff", return_value=None),
          patch.object(legacy, "_thesis_methods_context", return_value=ctx)):
        response = client.get("/api/thesis/decision/TSLA").get_json()
    assert response["ok"]
    decision = response["decision"]
    assert not decision["live"] and decision["drivers"]["scenarios"]["cases"] == values
    assert all(decision[key] is None for key in ("entry_20", "discounted_buy", "buy_below", "load_boat_price", "reach"))
    assert "Entry prices withheld" in response["html"] and "data-bd-alert=" not in response["html"]
