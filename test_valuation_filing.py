"""Explicit no-debt disclosures: the filing's own index names the main document."""
import json

import valuation_filing as vf

DIR = "https://www.sec.gov/Archives/edgar/data/1321655/000132165526000042/"
END = "2026-09-30"
STATEMENT = "As of September 30, 2026, the Company had no outstanding borrowings."


class _Resp:
    def __init__(self, status=200, body=b"", payload=None):
        self.status_code = status
        self._body = body
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, _n):
        yield self._body


def _get_factory(routes):
    seen = []

    def get(url, **kw):
        seen.append(url)
        status, body, payload = routes.get(url, (404, b"", None))
        return _Resp(status, body, payload)
    return get, seen


def test_main_document_comes_from_the_filing_index_not_the_ticker_pattern():
    index = {"directory": {"item": [
        {"name": "ex31.htm", "type": "EX-31.1"},
        {"name": "form10q-093026.htm", "type": "10-Q"},
    ]}}
    get, _ = _get_factory({DIR + "index.json": (200, b"", index)})
    url = vf.main_document_url(DIR, get=get, headers={}, end=END, ticker="PLTR")
    assert url == DIR + "form10q-093026.htm"


def test_falls_back_to_the_ticker_pattern_when_the_index_is_unavailable():
    get, _ = _get_factory({})
    url = vf.main_document_url(DIR, get=get, headers={}, end=END, ticker="PLTR")
    assert url == DIR + "pltr-20260930.htm"


def test_fetch_zero_debt_reads_the_indexed_document_and_returns_the_disclosure():
    html = f"<html><body><p>Liquidity. {STATEMENT} Cash was $1 billion.</p></body></html>".encode()
    index = {"directory": {"item": [{"name": "form10q-093026.htm", "type": "10-Q"}]}}
    get, seen = _get_factory({DIR + "index.json": (200, b"", index),
                              DIR + "form10q-093026.htm": (200, html, None)})
    row = {"url": DIR, "period_end": END}
    out = vf.fetch_zero_debt("PLTR", row, get=get, headers={})
    assert out and out["text"] == STATEMENT and out["url"] == DIR + "form10q-093026.htm"


def test_no_debt_phrasing_variant_is_recognised_but_facility_only_is_not():
    assert vf.zero_debt_disclosure(
        "As of September 30, 2026, we had no debt outstanding.", END) == \
        "As of September 30, 2026, we had no debt outstanding."
    assert vf.zero_debt_disclosure(
        "As of September 30, 2026, we had no debt outstanding under the revolving facility.", END) is None


def test_archive_requests_do_not_carry_the_data_sec_host_header():
    # Company-facts headers pin Host: data.sec.gov; the archive document is on www.sec.gov.
    sent = []
    html = f"<p>{STATEMENT}</p>".encode()
    index = {"directory": {"item": [{"name": "form10q.htm", "type": "10-Q"}]}}

    def get(url, headers=None, **kw):
        sent.append(dict(headers or {}))
        status, body, payload = {
            DIR + "index.json": (200, b"", index), DIR + "form10q.htm": (200, html, None),
        }.get(url, (404, b"", None))
        return _Resp(status, body, payload)
    headers = {"User-Agent": "x", "Accept-Encoding": "gzip", "Host": "data.sec.gov"}
    out = vf.fetch_zero_debt("PLTR", {"url": DIR, "period_end": END}, get=get, headers=headers)
    assert out is not None
    assert sent and all("Host" not in h and "host" not in {k.lower() for k in h} for h in sent)
    assert "Host" in headers  # caller's dict is not mutated
