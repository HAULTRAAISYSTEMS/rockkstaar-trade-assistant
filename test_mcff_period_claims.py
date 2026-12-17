"""Offline regressions for fresh research contracts and margin period selection."""
import unittest
from datetime import date
import importlib.util
from margin_period_policy import usable_ttm_margin
import mcff_intelligence as mi
from mcff_claim_requirements import peer_comparison
import mcff_research as mr
from unittest.mock import patch

ISSUER = "https://www.sec.gov/Archives/edgar/data/42/000000004226000001/report.htm"
PEER = "https://www.sec.gov/Archives/edgar/data/99/000000009926000001/report.htm"
CTX = {"criterion_contract": 2, "issuer_symbol": "EX", "issuer_cik": "42"}
SOURCES = [{"url": u, "label": "Filing"} for u in (ISSUER, PEER)]
DAY = date.today().isoformat()


def criterion(key, **kwargs):
    return {"key": key, "claim": "Management disclosed an outcome in its filing.", "points": 2,
            "source_date": DAY, "source_urls": [ISSUER], **kwargs}


class TestPeriods(unittest.TestCase):
    def test_unknown_or_old_ttm_does_not_override_annual(self):
        for end in (None, "", "not a date", "2025-12-31", "2026-01-31", "2027-03-31"):
            self.assertFalse(usable_ttm_margin(.525, end, "2026-01-31", today=date(2026, 12, 17)))
        self.assertTrue(usable_ttm_margin(.525, "2026-10-31", "2026-01-31", today=date(2026, 12, 17)))
        self.assertFalse(usable_ttm_margin(float("nan"), "2026-10-31", "2026-01-31", today=date(2026, 12, 17)))

    @unittest.skipUnless(importlib.util.find_spec("requests"), "full app dependencies required")
    def test_scorecard_uses_annual_for_undated_vendor_margins(self):
        import fundamentals_engine as fe
        from test_fundamentals_units import _raw, _row
        f = fe.score_fundamentals(_raw(fiscal_period_ends=["2026-01-31"], _ttm_metrics={
            "gross_margin_ttm": .525, "operating_margin_ttm": .175, "net_margin_ttm": .136,
            "period_end": "2026-10-31", "metric_period_end": None}))
        for key, value in (("gross_margin", "60.0%"), ("operating_margin", "40.0%"), ("net_margin", "30.0%")):
            r = _row(f, key)
            self.assertEqual(r["value"], value)
            self.assertEqual(r["metadata"]["period_kind"], "FY")
        self.assertTrue(f["ttm_margins"]["available"])
        self.assertEqual(f["ttm_margins"]["used_in_scorecard"], [])

    def test_supplemental_vendor_remains_visible_but_not_scored(self):
        f = {"history": [{"period_end": "2026-01-31", "gross_margin_num": .51}],
             "sections": [{"rows": [{"key": "gross_margin", "value": "51.0%", "metadata": {
                 "period_kind": "FY", "period_end": "2026-01-31", "evidence_status": "DERIVED"}}]}],
             "ttm_margins": {"gross_margin": "52.5%", "period_end": None, "used_in_scorecard": []}}
        r = mi.metric_context(f)[0]
        self.assertEqual(r["relation"], "consistent_display")
        self.assertEqual(r["vendor_ttm"]["value"], "52.5%")
        self.assertFalse(r["vendor_ttm"]["used_in_scorecard"])


class TestClaims(unittest.TestCase):
    def test_ceo_revenue_only_is_not_execution(self):
        c = criterion("execution")
        out = mi.research_score("ceo", {"criteria": [c]}, SOURCES, CTX)
        self.assertEqual(out["criteria_covered"], 0)
        self.assertIn("CEO name", out["criteria"][0]["evidence_gap"])
        c.update(ceo_name="Alex Example", ceo_since="2021", claim="Alex Example has served since 2021 and met the targets.")
        self.assertEqual(mi.research_score("ceo", {"criteria": [c]}, SOURCES, CTX)["criteria_covered"], 1)

    def test_peer_requires_comparable_multiyear_and_independent_source(self):
        c = criterion("economics")
        c["source_urls"] = [ISSUER, PEER]
        c["peer_comparison"] = {"peer_ticker": "PEER", "metric": "roic",
            "issuer_value_pct": 10, "peer_value_pct": 15,
            "issuer_period_start": "2021-01-01", "issuer_period_end": "2024-12-31",
            "peer_period_start": "2021-02-01", "peer_period_end": "2025-01-31",
            "issuer_url": ISSUER, "peer_url": PEER}
        out = mi.research_score("moat", {"criteria": [c]}, SOURCES, CTX)
        self.assertEqual(out["criteria_covered"], 1)
        self.assertEqual(len(out["criteria"][-1]["sources"]), 2)
        self.assertEqual(out["criteria"][-1]["peer_comparison"]["peer_ticker"], "PEER")
        for bad in ({"peer_ticker": "EX"}, {"peer_url": ISSUER}, {"peer_period_start": "2024-01-01"},
                    {"metric": []}, {"peer_url": "https://example.org/invented"}):
            raw = {**c, "peer_comparison": {**c["peer_comparison"], **bad}}
            self.assertEqual(mi.research_score("moat", {"criteria": [raw]}, SOURCES, CTX)["criteria_covered"], 0)
        self.assertEqual(mi.research_score("moat", {"criteria": [c]}, SOURCES[:1], CTX)["criteria_covered"], 0)

    def test_other_issuer_source_not_allowed_for_pricing(self):
        c = criterion("pricing")
        c["source_urls"] = [PEER]
        self.assertEqual(mi.research_score("moat", {"criteria": [c]}, SOURCES, CTX)["criteria_covered"], 0)

    def test_peer_only_followup_skips_issuer_download(self):
        import mcff_filing_research as filings
        with patch.object(filings, "collect") as collect, patch.object(mr, "_web_run", return_value={"ok": False}) as web:
            mr.run(None, "model", "EX", {}, {"moat": "Moat"}, {"moat": "Moat"},
                   gates=["moat"], focus={"moat": ["economics"]})
        collect.assert_not_called()
        self.assertEqual(web.call_args.kwargs["focus"], {"moat": ["economics"]})


if __name__ == "__main__":
    unittest.main()
