"""Filtering Live Research to a ticker outside the runner's list (ADSK) showed
nothing. One ticker now looks back a week and is fetched on demand."""
import time
import unittest
from unittest.mock import patch

from flask import Flask

import live_research_ondemand as od
from live_research_routes import create_live_research_blueprint


class OnDemandTests(unittest.TestCase):
    def setUp(self):
        od._LAST.clear(); od._RUNNING.clear()
        app = Flask(__name__); app.secret_key = "t"
        app.register_blueprint(create_live_research_blueprint(
            require_admin=lambda v: v, current_user=lambda: {"id": 1, "is_admin": True},
            tracked_tickers=lambda _u: []))
        self.client = app.test_client()

    def test_empty_ticker_is_fetched_then_shown_with_a_week_window(self):
        calls = []
        rows = [[], [{"id": "1", "ticker": "ADSK", "headline": "Autodesk filed 10-Q"}]]

        def listed(**kw):
            calls.append(kw["max_age_hours"])
            return rows.pop(0)
        with patch("live_research_routes.svc.list_live_headlines", side_effect=listed), \
             patch.object(od, "ensure_fresh", return_value=True) as fresh:
            d = self.client.get("/api/live-research/headlines?ticker=adsk").get_json()
        fresh.assert_called_once_with("ADSK")
        self.assertEqual([168, 168], calls[:2])
        self.assertEqual(168, d["window_hours"]); self.assertEqual("ADSK", d["ticker"])
        self.assertEqual("ADSK", d["headlines"][0]["ticker"])
        self.assertIn("sec.gov", d["sec_url"])

    def test_a_search_word_that_matches_nothing_is_dropped(self):
        seen = []

        def listed(**kw):
            seen.append((kw["max_age_hours"], kw.get("search")))
            return [] if kw.get("search") else [{"id": "1", "ticker": "ADSK"}]
        with patch("live_research_routes.svc.list_live_headlines", side_effect=listed), \
             patch.object(od, "ensure_fresh", return_value=True):
            d = self.client.get("/api/live-research/headlines?ticker=ADSK&q=news").get_json()
        self.assertEqual("1", d["headlines"][0]["id"])
        self.assertIn("news", d["note"]); self.assertEqual((168, None), seen[-1])

    def test_falls_back_to_the_last_30_days(self):
        def listed(**kw):
            return [{"id": "10q"}] if kw["max_age_hours"] == 720 else []
        with patch("live_research_routes.svc.list_live_headlines", side_effect=listed), \
             patch.object(od, "ensure_fresh", return_value=False):
            d = self.client.get("/api/live-research/headlines?ticker=ADSK").get_json()
        self.assertEqual(720, d["window_hours"]); self.assertEqual("10q", d["headlines"][0]["id"])
        self.assertIn("30 days", d["note"])

    def test_unfiltered_feed_stays_24_hours_and_never_fetches(self):
        with patch("live_research_routes.svc.list_live_headlines", return_value=[]) as listed, \
             patch.object(od, "ensure_fresh") as fresh:
            d = self.client.get("/api/live-research/headlines").get_json()
        fresh.assert_not_called()
        self.assertEqual(24, listed.call_args.kwargs["max_age_hours"]); self.assertEqual(24, d["window_hours"])

    def test_search_box_turns_a_ticker_or_name_into_the_company_filter(self):
        import live_research_routes as routes
        names = {"ADSK": ("ADSK", "Autodesk, Inc."), "AUTODESK": ("ADSK", "Autodesk, Inc."),
                 "NWSA": ("NWSA", "News Corp")}
        with patch.object(routes.research_search, "resolve_company",
                          side_effect=lambda q: names.get(q.upper(), (None, None))):
            self.assertEqual("ADSK", routes.ticker_from_text("adsk"))
            self.assertEqual("ADSK", routes.ticker_from_text("$adsk"))
            self.assertEqual("ADSK", routes.ticker_from_text("Autodesk"))
            self.assertIsNone(routes.ticker_from_text("news"))       # a word, not News Corp
            self.assertIsNone(routes.ticker_from_text("guidance"))
            self.assertIsNone(routes.ticker_from_text("aut"))        # too short for a name match
            r = self.client.get("/live-research?q=adsk&category=Earnings")
        self.assertEqual(302, r.status_code)
        self.assertIn("ticker=ADSK", r.headers["Location"]); self.assertIn("typed=adsk", r.headers["Location"])
        self.assertNotIn("q=", r.headers["Location"].split("?")[1].replace("typed=", ""))
        with patch.object(routes.research_search, "resolve_company", side_effect=AssertionError("not called")):
            # Asked for the word: no guessing.
            with patch("live_research_routes.svc.list_published", return_value=[]), \
                 patch("live_research_routes.svc.list_live_headlines", return_value=[]), \
                 patch("live_research_routes.svc.get_alert_preferences", return_value={}), \
                 patch("live_research_routes.render_template", return_value="ok"):
                self.assertEqual(200, self.client.get("/live-research?q=adsk&literal=1").status_code)

    def test_refresh_runs_once_per_15_minutes(self):
        n = []
        self.assertTrue(od.ensure_fresh("ADSK", refresh=lambda t: n.append(t)))
        self.assertFalse(od.ensure_fresh("ADSK", refresh=lambda t: n.append(t)))
        self.assertEqual(["ADSK"], n)

    def test_slow_refresh_returns_without_blocking(self):
        start = time.time()
        self.assertFalse(od.ensure_fresh("SLOW", wait_s=0.1, refresh=lambda t: time.sleep(0.5)))
        self.assertLess(time.time() - start, 0.4)

    def test_rotating_slice_covers_every_ticker(self):
        ts = [f"T{i}" for i in range(25)]
        seen = set()
        for k in range(3):
            seen.update(od.rotating_slice(ts, 10, now=k * 300))
        self.assertEqual(set(ts), seen)
        self.assertEqual(["A", "B"], od.rotating_slice(["A", "B"], 10))

    def test_refresh_ingests_headlines_and_filings_as_incoming(self):
        import live_research_search as search
        got = {}

        class Conn:
            def commit(self): got["commit"] = True
            def rollback(self): pass
        with patch.object(search, "resolve_company", return_value=("ADSK", "Autodesk")), \
             patch.object(search, "_provider_items", return_value=["news"]), \
             patch.object(search, "_sec_items", return_value=["10-Q"]), \
             patch("live_research_runner._admin_actor", return_value={"id": 1, "is_admin": True}), \
             patch("live_research_ingestion.ingest", side_effect=lambda items, actor, conn: got.update(items=items) or {"created": 2}):
            od.refresh_ticker("adsk", conn=Conn())
        self.assertEqual(["news", "10-Q"], got["items"]); self.assertTrue(got["commit"])


if __name__ == "__main__":
    unittest.main()
