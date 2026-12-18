"""Regression tests: no real upstream traffic or credentials."""
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from unittest.mock import patch
from urllib.error import HTTPError, URLError
import urllib.request

from provider_guard import ProviderGuard

FH = "https://finnhub.io/api/v1/company-news?symbol=MRVL&token=secret"
POLY = "https://api.polygon.io/v2/reference/news?apiKey=secret"
FMP = "https://financialmodelingprep.com/stable/income-statement?symbol=MRVL&apikey=secret"
NASDAQ = "https://api.nasdaq.com/api/calendar/earnings?date=2026-12-17"


class ProviderGuardTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.g = ProviderGuard(clock=lambda: self.now, wall=lambda: 1000)

    def test_finnhub_shared_and_no_rolling_extension(self):
        self.g.observe(FH, "GET", 429, {"Retry-After": "30"})
        other = "https://finnhub.io/api/v1/quote?symbol=NVDA&token=other"
        self.assertIsNotNone(self.g.blocked(other, "GET"))
        self.now += 29
        self.assertIsNotNone(self.g.blocked(FH, "GET"))
        self.assertEqual(self.g.summary("finnhub")["suppressed_calls"], 2)
        self.now += 1
        self.assertIsNone(self.g.blocked(FH, "GET"))

    def test_retry_after_http_date(self):
        self.g.observe(POLY, "GET", 429, {"retry-after": format_datetime(
            datetime.fromtimestamp(1120, timezone.utc), usegmt=True)})
        self.assertEqual(self.g.summary("polygon")["cooldown_seconds"], 120)
        self.assertIsNone(self.g.blocked(FH, "GET"))

    def test_fmp_access_scoped(self):
        self.g.observe(FMP, "GET", 403)
        self.assertEqual(self.g.blocked(FMP.replace("secret", "new"), "GET").status, 403)
        self.assertIsNone(self.g.blocked(FMP.replace("MRVL", "NVDA"), "GET"))
        self.assertIsNone(self.g.blocked(FMP.replace("income-statement", "balance-sheet-statement"), "GET"))
        self.assertIsNone(self.g.blocked("https://financialmodelingprep.com/api/v3/income-statement/MRVL", "GET"))
        self.assertNotIn("secret", repr(self.g.active))

    def test_yahoo_401_is_not_chart_failure(self):
        quote = "https://query1.finance.yahoo.com/v10/finance/quoteSummary/MRVL"
        self.g.observe(quote, "GET", 401)
        self.assertIsNotNone(self.g.blocked(quote.replace("MRVL", "NVDA"), "GET"))
        self.assertIsNone(self.g.blocked("https://query1.finance.yahoo.com/v8/finance/chart/NVDA", "GET"))

    def test_nasdaq_timeout_is_calendar_specific(self):
        self.g.observe(NASDAQ, "GET", exc=TimeoutError())
        self.assertIsNotNone(self.g.blocked(NASDAQ.replace("17", "18"), "GET"))
        self.assertIsNone(self.g.blocked(NASDAQ.replace("earnings", "dividends"), "GET"))
        self.now += 60
        self.assertIsNone(self.g.blocked(NASDAQ, "GET"))

    def test_never_block_writes_brokers_sec_or_unknown_hosts(self):
        for url in (FH, "https://api.schwabapi.com/orders", "https://www.sec.gov/filings",
                    "https://finnhub.io.evil.example/news"):
            self.g.observe(url, "POST", 429)
            self.assertIsNone(self.g.blocked(url, "POST"))
        for url in ("https://api.schwabapi.com/orders", "https://www.sec.gov/filings",
                    "https://finnhub.io.evil.example/news"):
            self.g.observe(url, "GET", 429)
            self.assertIsNone(self.g.blocked(url, "GET"))
        self.g.observe(FH, "GET", 429)
        self.assertIsNone(self.g.blocked(FH, "POST"))

    def test_success_does_not_clear_a_concurrent_rate_limit(self):
        self.g.observe(POLY, "GET", 429)
        self.g.observe(POLY, "GET", 200)
        self.assertIsNotNone(self.g.blocked(POLY, "GET"))


class IntegrationTest(unittest.TestCase):
    def test_urllib_failure_blocks_other_clients_and_records_once(self):
        import data_health
        try:
            import httpx
        except ImportError:
            httpx = None
        try:
            import requests
        except ImportError:
            requests = None
        self.assertTrue(httpx is not None or requests is not None)
        calls = []
        hits = []
        def fake_open(url, *args, **kw):
            calls.append(url)
            raise HTTPError(url, 429, "rate limit", {"Retry-After": "90"}, None)

        def fake_requests_send(session, req, **kw):
            hits.append(req)
            resp = requests.Response()
            resp.status_code = 200
            return resp

        # Restore global hooks after exercising install, including optional
        # transports when available, so other tests cannot inherit state.
        from contextlib import ExitStack
        with ExitStack() as stack:
            import logging
            stack.callback(logging.setLogRecordFactory, logging.getLogRecordFactory())
            stack.enter_context(patch.object(data_health, "guard", ProviderGuard()))
            stack.enter_context(patch.object(data_health, "_installed", False))
            observe = stack.enter_context(patch.object(data_health, "_observe"))
            stack.enter_context(patch.object(urllib.request, "urlopen", fake_open))
            if httpx is not None:
                stack.enter_context(patch.object(httpx.Client, "send", httpx.Client.send))
            if requests is not None:
                stack.enter_context(patch.object(requests.Session, "send", fake_requests_send))
            data_health.install()
            with self.assertRaises(HTTPError):
                urllib.request.urlopen(FH)
            with self.assertRaises(URLError) as caught:
                urllib.request.urlopen(FH.replace("MRVL", "NVDA"))
            self.assertTrue(caught.exception.provider_cooldown)
            clients = 0
            if httpx is not None:
                def transport(req):
                    hits.append(req)
                    return httpx.Response(200)
                with httpx.Client(transport=httpx.MockTransport(transport)) as client:
                    with self.assertRaises(httpx.RequestError):
                        client.get(FH)
                    self.assertEqual(client.get(POLY).status_code, 200)
                clients += 1
            if requests is not None:
                with requests.Session() as client:
                    first = requests.Request("GET", FH).prepare()
                    other = requests.Request("GET", POLY).prepare()
                    with self.assertRaises(requests.exceptions.RequestException):
                        client.send(first)
                    self.assertEqual(client.send(other).status_code, 200)
                clients += 1
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(hits), clients)
            self.assertEqual(observe.call_count, 1 + clients)


if __name__ == "__main__":
    unittest.main()
