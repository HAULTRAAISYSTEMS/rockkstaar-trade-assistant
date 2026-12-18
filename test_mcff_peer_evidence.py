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

def financial_statement(*, conflicting_income=False, ambiguous_balance=False, burn=False):
    prior = "0000000042-25-000001"
    numerator = "NetCashProvidedByUsedInOperatingActivities" if burn else "NetIncomeLoss"
    balance = "CashAndCashEquivalentsAtCarryingValue" if burn else "StockholdersEquity"
    def fact(y, value, *, latest=True, instant=False):
        return dict(form="10-K", accn=ACC if latest else prior,
                    filed="2026-02-01" if latest else "2025-02-01",
                    end=f"{y}-12-31", val=value,
                    **({} if instant else {"start": f"{y}-01-01"}))
    n = -10 if burn else 10
    balance_rows = [fact(y, 100, instant=True) for y in (2025, 2024)]
    balance_rows.append(fact(2023, 50, latest=False, instant=True))
    if ambiguous_balance:
        balance_rows.extend([fact(2023, 50, instant=True), fact(2023, 60, instant=True)])
    facts = {
        "Revenues": {"units":{"USD":[fact(y, 200) for y in (2025,2024,2023)]}},
        numerator: {"units":{"USD":[fact(y, n) for y in (2025,2024,2023)] +
                                     [fact(2023, n+1 if conflicting_income else n, latest=False)]}},
        balance: {"units":{"USD":balance_rows}},
    }
    if not burn:
        facts["NetCashProvidedByUsedInOperatingActivities"]={"units":{"USD":[fact(y,30) for y in (2025,2024,2023)]}}
    return from_companyfacts({"us-gaap":facts}, "USD")

class SectorPeerTests(unittest.TestCase):
    def test_prior_balance_requires_matching_income_and_links(self):
        s = observations(financial_statement(), "BANK", "42", "end_equity_roe", TODAY)
        self.assertEqual([r["pct"] for r in s["periods"]], [10, 10, 20])
        self.assertEqual(s["average_pct"], 13.33)
        self.assertEqual(len(s["additional_sources"]), 1)
        self.assertIn("000000004225000001", s["additional_sources"][0]["url"])
        self.assertIsNone(observations(financial_statement(conflicting_income=True), "BANK", "42", "end_equity_roe", TODAY))
        self.assertIsNone(observations(financial_statement(ambiguous_balance=True), "BANK", "42", "end_equity_roe", TODAY))

    def test_reit_operating_cash_margin(self):
        s = observations(financial_statement(), "REIT", "42", "operating_cash_margin", TODAY)
        self.assertEqual(s["average_pct"], 15)

    def test_biotech_burn_ratio_not_runway_or_moat_grade(self):
        s = observations(financial_statement(burn=True), "BIO", "42", "cash_burn_to_cash", TODAY)
        self.assertEqual(s["average_pct"], 13.33)
        self.assertIsNone(observations(financial_statement(), "BIO", "42", "cash_burn_to_cash", TODAY))
        s["sic"] = "2836"
        peers = [{**s, "ticker": "P1", "cik": "43"}, {**s, "ticker":"P2", "cik":"44"}]
        result = compare(s, peers, "cash_burn_to_cash", context_only=True, exact_sic=True)
        self.assertTrue(result["comparison_available"])
        self.assertFalse(result["available"])
        from mcff_intelligence import research_score
        raw = {"criteria":[{"key":"economics", "points":2.5, "claim":"this is an excellent moat"}]}
        ctx = {"criterion_contract":3, "peer_financials":result}
        self.assertIsNone(research_score("moat",raw,[],ctx)["criteria"][-1]["points"])

    def test_specialized_peer_rejects_sic_mismatch(self):
        s = observations(financial_statement(), "BANK", "42", "end_equity_roe", TODAY)
        s["sic"]="6022"
        p = {**s, "ticker":"P1", "cik":"43", "sic":"6311"}
        q = {**s, "ticker":"P2", "cik":"44"}
        r = compare(s, [p,q], "end_equity_roe", exact_sic=True)
        self.assertFalse(r["available"])
        self.assertEqual([x["ticker"] for x in r["peers"]], ["P2"])

    def test_observation_rejects_tampered_ratio(self):
        st = financial_statement()
        st["comparable_metrics"]["end_equity_roe"][0]["pct"] = 999
        self.assertIsNone(observations(st, "BANK", "42", "end_equity_roe", TODAY))
