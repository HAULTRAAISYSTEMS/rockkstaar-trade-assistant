"""Cross-surface regressions using synthetic filings, not ticker-specific rules."""
import unittest
import financial_consistency as fc
import report_card
import valuation_engine
import valuation_policy
import wealth_mcff

END = "2026-01-31"
START = "2025-02-01"

def fixture():
    f = {"ticker": "EXAMPLE", "currency": "USD", "score_percent": 90,
         "scored_metrics": 1, "total_metrics": 1, "fiscal_period_ends": [END],
         "history": [{"period_end": END, "revenue_num": 100}],
         "business_history": [{"period_end": END, "revenue": 100}],
         "reconciliation": {"version": 2, "security": "EXAMPLE", "statement_symbol": "EXAMPLE",
                            "cik": "0000000001", "metrics": {}}}
    s = {"metric": "revenue", "security": "EXAMPLE", "statement_symbol": "EXAMPLE",
         "cik": "0000000001", "period_kind": "FY", "period_start": START, "period_end": END,
         "reporting_currency": "USD", "unit": "USD", "value": 100, "accession": "000000000126000001",
         "source": "SEC", "accounting_basis": "US-GAAP", "adjustment": "reported"}
    f["reconciliation"]["metrics"]["revenue@" + END] = {"selected": s, "status": "VERIFIED"}
    return f

class FinancialConsistency(unittest.TestCase):
    def test_agreement_and_tolerance(self):
        f = fixture()
        f["history"][0]["revenue_num"] = 101
        self.assertEqual(fc.audit(f)["status"], "consistent")
        self.assertEqual(fc.audit(f)["checked"], 2)

    def test_same_period_conflict_reaches_all_surfaces(self):
        f = fixture()
        f["business_history"][0]["revenue"] = 110
        a = fc.audit(f)
        self.assertTrue(a["blocking"])
        self.assertIsNone(report_card.yearly_series(f)["revenue"][0][1])
        self.assertEqual(f["business_history"][0]["revenue"], 110)
        gate = wealth_mcff.financials_gate(f)
        self.assertIsNone(gate["passed"])
        self.assertEqual(gate["confidence"], "low")
        result = valuation_engine.analyze({"available": True}, f, 100)
        self.assertFalse(result["available"])
        self.assertIn("reconciliation", result["note"])
        contract = valuation_policy.model_contract({}, {"inputs": {"financial_consistency": a}}, {})
        self.assertIn("FINANCIAL_RECONCILIATION_REQUIRED", contract["reason_codes"])

    def test_interim_ttm_not_compared_to_fy(self):
        f = fixture()
        rows = [{"period_end": d, "source": "SEC XBRL", "currency": "USD", "url": "filing",
                 "revenue": 50} for d in ("2025-07-31", "2025-10-31", END, "2026-04-30")]
        self.assertEqual(fc.audit(f, rows)["status"], "consistent")

    def test_same_fy_quarter_window(self):
        f = fixture()
        rows = [{"period_end": d, "source": "SEC XBRL", "currency": "USD", "url": "filing",
                 "revenue": 25} for d in ("2025-04-30", "2025-07-31", "2025-10-31", END)]
        self.assertEqual(fc.audit(f, rows)["checked"], 3)
        rows[0]["revenue"] = 50
        self.assertTrue(fc.audit(f, rows)["blocking"])
        rows[0]["currency"] = "EUR"
        self.assertFalse(fc.audit(f, rows)["blocking"])

    def test_quarterly_chart_conflict_hides_the_dots_not_the_filed_year(self):
        f = fixture()
        f["quarterly"] = {"revenue": [{"end": d, "val": 50}
            for d in ("2025-04-30", "2025-07-31", "2025-10-31", END)]}
        a = fc.audit(f)
        self.assertFalse(a["blocking"])                       # does not withhold the grade
        self.assertEqual(a["status"], "consistent")           # annual figures agree with the filing
        self.assertEqual(len(a["chart_withheld"]), 1)
        self.assertIn("did not add up", fc.chart_note(a))
        m = fc.masked(f, a)
        self.assertEqual(m["quarterly"]["revenue"], [])       # the wrong dots are not shown
        self.assertEqual(m["business_history"][0]["revenue"], 100)   # filed annual figure untouched
        self.assertEqual(m["history"][0]["revenue_num"], 100)

    def test_quarterly_conflict_in_one_year_leaves_other_years_dots(self):
        f = fixture()
        earlier = [{"end": "2024-04-30", "val": 25}, {"end": "2024-07-31", "val": 25}]
        f["quarterly"] = {"revenue": earlier + [{"end": d, "val": 50}
            for d in ("2025-04-30", "2025-07-31", "2025-10-31", END)]}
        m = fc.masked(f)
        self.assertEqual(m["quarterly"]["revenue"], earlier)

    def test_a_real_annual_conflict_still_blocks_even_with_a_chart_conflict(self):
        f = fixture()
        f["business_history"][0]["revenue"] = 110
        f["quarterly"] = {"revenue": [{"end": d, "val": 50}
            for d in ("2025-04-30", "2025-07-31", "2025-10-31", END)]}
        a = fc.audit(f)
        self.assertTrue(a["blocking"]) and self.assertEqual(a["status"], "review")

    def test_no_provenance_not_assessed(self):
        f = fixture()
        f["reconciliation"]["metrics"]["revenue@" + END]["selected"]["unit"] = "EUR"
        self.assertEqual(fc.audit(f)["status"], "not_assessed")
        self.assertEqual(fc.audit({})["status"], "not_assessed")

    def test_fcf_total_does_not_invent_inputs(self):
        f = {"history": [{"period_end": END, "fcf_num": 12, "revenue_num": 100}]}
        row = report_card._history_as_long(f)[0]
        self.assertIsNone(row["cfo"])
        self.assertIsNone(row["capex"])
        self.assertEqual(report_card.yearly_series(f)["fcf"], [(END, 12)])

if __name__ == "__main__":
    unittest.main()


class ReportCardKeepsItsGrade(unittest.TestCase):
    def build(self, quarterly):
        f = fixture()
        f["industry_rubric"] = {"eligible": True, "score_percent": 82, "version": "3.0.0", "coverage": 1.0,
                                "kind": "operating", "blocked_rows": [], "missing_required": [], "unverified_required": []}
        f["quarterly"] = {"revenue": quarterly}
        return report_card.build(f)

    def test_chart_only_conflict_does_not_withhold_the_grade(self):
        bad = [{"end": d, "val": 50} for d in ("2025-04-30", "2025-07-31", "2025-10-31", END)]
        card = self.build(bad)
        self.assertTrue(card["available"])
        self.assertTrue(card["grade"]["available"], card["grade"].get("text"))
        self.assertIn("did not add up", card["source_note"])
        self.assertFalse(card["financial_consistency"]["blocking"])

    def test_annual_conflict_still_withholds_it(self):
        f = fixture()
        f["business_history"][0]["revenue"] = 110
        f["industry_rubric"] = {"eligible": True, "score_percent": 82, "version": "3.0.0", "coverage": 1.0,
                                "kind": "operating", "blocked_rows": [], "missing_required": [], "unverified_required": []}
        card = report_card.build(f)
        self.assertFalse((card.get("grade") or {}).get("available"))      # no letter shown
        self.assertTrue(fc.audit(f)["blocking"])
