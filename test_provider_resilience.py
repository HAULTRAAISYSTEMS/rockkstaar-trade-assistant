"""Targeted outage and secret-safety regressions; no network or real keys."""
import io
import logging
import os
import tempfile
import unittest
from unittest.mock import patch

from provider_guard import ProviderGuard, SharedCooldowns
from provider_redaction import redact, install
from provider_calendar import fetch, STABLE, LEGACY

FH = "https://finnhub.io/api/v1/calendar/earnings?token=synthetic"
FMP = "https://financialmodelingprep.com/stable/earnings-calendar?apikey=synthetic"


class Response:
    def __init__(self, code=200, data=None):
        self.status_code, self.data = code, data
    def json(self):
        return self.data


class ProviderResilienceTest(unittest.TestCase):
    def test_shared_cooldown_across_independent_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "breaker.db")
            now = [100.0]
            a = ProviderGuard(clock=lambda: now[0], shared=SharedCooldowns(path))
            b = ProviderGuard(clock=lambda: now[0], shared=SharedCooldowns(path))
            a.observe(FH, "GET", 429, {"Retry-After": "45"})
            other = "https://finnhub.io/api/v1/quote?symbol=EXAMPLE"
            self.assertEqual(b.blocked(other, "GET").status, 429)
            self.assertEqual(b.provider_remaining("finnhub"), 45)
            self.assertEqual(b.summary("finnhub")["active_cooldowns"], 1)
            self.assertIsNone(b.blocked(FMP, "GET"))
            self.assertIsNone(b.blocked(FH, "POST"))
            now[0] += 45
            self.assertIsNone(b.blocked(other, "GET"))

    def test_finnhub_entitlement_is_endpoint_scoped(self):
        g = ProviderGuard()
        g.observe(FH, "GET", 403)
        self.assertEqual(g.blocked(FH + "&from=2026-01-01", "GET").status, 403)
        self.assertIsNone(g.blocked("https://finnhub.io/api/v1/quote?symbol=EXAMPLE", "GET"))

    def test_transient_failure_and_alpaca_feed_scope(self):
        g = ProviderGuard()
        sip = "https://data.alpaca.markets/v2/stocks/EXAMPLE/bars?feed=sip"
        g.observe(sip, "GET", 503)
        self.assertEqual(g.blocked(sip, "GET").status, 503)
        self.assertIsNone(g.blocked(sip.replace("sip", "delayed_sip"), "GET"))
        g.observe(sip, "GET", 429)
        self.assertEqual(g.blocked(sip.replace("sip", "delayed_sip"), "GET").status, 429)

    def test_stable_calendar_is_first_and_empty_is_valid(self):
        with patch("provider_calendar.LEGACY", "unused"):
            calls = []
            def get(url, **kw):
                calls.append(url)
                return Response(data=[])
            self.assertEqual(fetch(get, "key", "2026-01-01", "2026-01-08"), ([], ""))
            self.assertEqual(calls, [STABLE])

    def test_legacy_after_entitlement_rejection(self):
        calls = []
        def get(url, **kw):
            calls.append(url)
            return Response(403) if url == STABLE else Response(data=[{"symbol": "EXAMPLE"}])
        self.assertEqual(fetch(get, "key", "2026-01-01", "2026-01-08"), ([{"symbol": "EXAMPLE"}], ""))
        self.assertEqual(calls, [STABLE, LEGACY])

    def test_no_second_request_on_rate_limit_or_invalid_key(self):
        for code in (401, 429, 503):
            calls = []
            def get(url, **kw):
                calls.append(url)
                return Response(code)
            self.assertEqual(fetch(get, "key", "a", "b"), (None, f"FMP HTTP {code}"))
            self.assertEqual(calls, [STABLE])

    def test_cooldown_exception_preserves_reason(self):
        def get(url, **kw):
            exc = RuntimeError("apikey=synthetic")
            exc.provider_status = 429
            raise exc
        self.assertEqual(fetch(get, "key", "a", "b"), (None, "FMP HTTP 429"))

    def test_error_payload_is_not_exposed(self):
        rows, reason = fetch(lambda *a, **kw: Response(data={"Error Message": "apikey=synthetic"}), "key", "a", "b")
        self.assertIsNone(rows)
        self.assertNotIn("synthetic", reason)

    def test_market_wide_calendar_never_bypasses_cooldown(self):
        import intel_engine as ie
        from datetime import date
        with patch.dict(os.environ, {"FINNHUB_API_KEY": "test-key"}), \
             patch.object(ie, "_earnings_from_nasdaq", return_value=[]), \
             patch.object(ie, "_earnings_from_fmp", return_value=([], "HTTP 403")), \
             patch.object(ie, "_fh_is_rate_limited", return_value=True), \
             patch.object(ie, "_earnings_finnhub_direct") as direct:
            self.assertEqual(ie._market_wide_earnings(date(2026, 1, 1), set(), set()), ([], "none"))
            direct.assert_not_called()

    def test_calendar_snapshot_has_original_date_and_stale_marker(self):
        import intel_engine as ie
        from datetime import date
        with patch.object(ie, "_load_earnings_snapshot", return_value={
            "saved": "2026-01-01", "items": [{"ticker": "EXAMPLE", "date": "2026-01-04",
                                            "source": "fmp", "eps_provider_pair": True}]}):
            rows, saved = ie._snapshot_items(date(2026, 1, 2), set(), set())
            self.assertEqual(saved, "2026-01-01")
            self.assertTrue(rows[0]["stale"])
            self.assertEqual(rows[0]["snapshot_date"], saved)
            self.assertEqual(rows[0]["source"], "fmp")
            self.assertFalse(rows[0]["eps_provider_pair"])
            self.assertEqual(ie._snapshot_items(date(2026, 1, 10), set(), set()), ([], None))

    def test_redaction_urls_headers_and_configured_secrets(self):
        with patch.dict(os.environ, {"FMP_API_KEY": "TEST&API SECRET"}):
            for msg in ("GET https://example.com?a=b&apikey=synthetic",
                        "Authorization: Bearer synthetic", "token=synthetic",
                        "raw TEST&API SECRET", "encoded TEST%26API%20SECRET"):
                cleaned = redact(msg)
                self.assertNotIn("synthetic", cleaned)
                self.assertNotIn("TEST", cleaned)
                self.assertIn("[REDACTED]", cleaned)

    def test_logging_redacts_tracebacks_and_formatted_args(self):
        old = logging.getLogRecordFactory()
        log = logging.getLogger("test_provider_resilience")
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        old_level, old_propagate = log.level, log.propagate
        try:
            install()
            install()
            log.addHandler(handler)
            log.setLevel(logging.WARNING)
            log.propagate = False
            try:
                raise RuntimeError("https://example.com?token=synthetic")
            except RuntimeError:
                log.exception("failed %s", "apikey=synthetic")
            self.assertNotIn("synthetic", stream.getvalue())
            self.assertIn("RuntimeError", stream.getvalue())
            self.assertIn("[REDACTED]", stream.getvalue())
        finally:
            log.removeHandler(handler)
            log.setLevel(old_level)
            log.propagate = old_propagate
            logging.setLogRecordFactory(old)


if __name__ == "__main__":
    unittest.main()
