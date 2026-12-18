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

    def test_quarterly_chart_conflict(self):
        f = fixture()
        f["quarterly"] = {"revenue": [{"end": d, "val": 50}
            for d in ("2025-04-30", "2025-07-31", "2025-10-31", END)]}
        self.assertTrue(fc.audit(f)["blocking"])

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
