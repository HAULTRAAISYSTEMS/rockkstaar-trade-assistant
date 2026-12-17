import unittest
from datetime import date
from annual_filings import from_companyfacts
from mcff_peer_evidence import observations, compare

TODAY = date(2026, 12, 17)
ACC = "0000000042-26-000001"

def statement(margin=20, wrong_start=False, namespace="us-gaap"):
    facts = {}
    for tag, value in (("Revenues", 100), ("OperatingIncomeLoss", margin)):
        items = []
        for y in (2025, 2024, 2023):
            start = f"{y}-01-01" if tag == "Revenues" or not wrong_start else f"{y}-02-01"
            items.append(dict(form="10-K", accn=ACC, filed="2026-02-01", start=start, end=f"{y}-12-31", val=value))
        facts[tag] = {"units": {"USD": items}}
    return from_companyfacts({namespace: facts}, "USD")

class IndependentPeerTests(unittest.TestCase):
    def test_exact_source_and_mean(self):
        s = observations(statement(), "ABC", "42", "operating_margin", TODAY)
        self.assertEqual(s["average_pct"], 20)
        self.assertEqual(len(s["periods"]), 3)
        self.assertIn("/42/000000004226000001/", s["url"])

    def test_misaligned_inputs_are_unavailable(self):
        self.assertIsNone(observations(statement(wrong_start=True), "ABC", "42", "operating_margin", TODAY))

    def test_named_sample_and_duplicate_issuer(self):
        def obs(t, cik, m):
            return observations(statement(m), t, cik, "operating_margin", TODAY)
        s = obs("ABC", "42", 20)
        p, q = obs("DEF", "43", 10), obs("GHI", "44", 30)
        self.assertFalse(compare(s, [p, p, s], "operating_margin")["available"])
        result = compare(s, [p, q], "operating_margin")
        self.assertTrue(result["available"])
        self.assertEqual(result["sample_median_pct"], 20)
        self.assertEqual(result["spread_pp"], 0)

    def test_fiscal_and_basis_mismatch(self):
        s = observations(statement(), "ABC", "42", "operating_margin", TODAY)
        p = observations(statement(namespace="ifrs-full"), "DEF", "43", "operating_margin", TODAY)
        self.assertEqual(compare(s, [p], "operating_margin")["peers"], [])
        self.assertIsNone(observations(statement(), "ABC", "42", "operating_margin", date(2028, 1, 1)))

    def test_missing_and_nonpositive_denominator(self):
        self.assertIsNone(observations({}, "ABC", "42", "operating_margin", TODAY))
        self.assertIsNone(observations(statement(), "ABC", "42", "end_equity_roe", TODAY))
        self.assertIsNone(observations(statement(), "ABC", None, "operating_margin", TODAY))

class ContractTests(unittest.TestCase):
    def test_ai_comparison_cannot_substitute_for_computed_evidence(self):
        from mcff_intelligence import research_score
        raw = {"criteria": [{"key": "economics", "claim": "AI claims excellent returns versus peers",
                             "points": 2.5, "source_date": "2026-02-01",
                             "source_urls": ["https://example.com/a"]}]}
        ctx = {"criterion_contract": 3, "issuer_symbol": "ABC", "issuer_cik": "42"}
        result = research_score("moat", raw, [{"url": "https://example.com/a"}], ctx)
        self.assertIsNone(result["criteria"][-1]["points"])
        self.assertIn("Independent", result["criteria"][-1]["evidence_gap"])

    def test_computed_sources_replace_ai_numbers(self):
        from mcff_intelligence import research_score
        def obs(t, cik, m):
            return observations(statement(m), t, cik, "operating_margin", TODAY)
        result = compare(obs("ABC", "42", 20), [obs("DEF", "43", 10), obs("GHI", "44", 15)], "operating_margin")
        ctx = {"criterion_contract": 3, "issuer_symbol": "ABC", "issuer_cik": "42", "peer_financials": result}
        raw = {"criteria": [{"key": "economics", "claim": "AI claims 99 percent", "points": 2.0}]}
        out = research_score("moat", raw, [], ctx)["criteria"][-1]
        self.assertEqual(out["points"], 2.0)
        self.assertEqual(out["date_status"], "computed_filing_dates")
        self.assertEqual(len(out["sources"]), 3)
        self.assertIn("12.5%", out["claim"])
        self.assertNotIn("99", out["claim"])
        self.assertEqual(out["status"], "source_matched_not_verified")
