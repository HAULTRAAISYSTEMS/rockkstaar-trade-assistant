"""Shared test setup.

The EDGAR extraction is cached per worker so that force-refreshing a scorecard
does not re-download and re-parse tens of megabytes of company facts. Tests all
fetch the same ticker against different stubbed filings, so without this the
second test in a file would score the first one's data.
"""
import os

import pytest

# app.py starts the scanner, the intel alert loop, two cache pre-warms and the
# demo seed at import time. A test that imports it for one function otherwise
# fires all of that: real network calls, writes to whatever database the
# environment points at, and pages of log noise interleaved with the results.
os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")
os.environ.setdefault("SECRET_KEY", "test-only-not-a-real-key")

import fundamentals_engine


@pytest.fixture(autouse=True)
def _clear_edgar_extract_cache():
    fundamentals_engine.clear_edgar_extract_cache()
    yield
    fundamentals_engine.clear_edgar_extract_cache()


@pytest.fixture(autouse=True)
def _no_live_earnings_release(monkeypatch):
    """The research page asks SEC for a pending earnings release. Tests stay
    offline; earnings_release's own tests call fetch() with a stub."""
    import earnings_release
    monkeypatch.setattr(earnings_release, "latest", lambda ticker: None)


@pytest.fixture(autouse=True)
def _no_live_yahoo_statements(monkeypatch):
    """The 10-Q drill's last backup asks Yahoo Finance for statements. Tests
    stay offline; test_quarter_yahoo installs its own fake ticker."""
    import quarter_yahoo

    class _Offline:
        def __init__(self, sym):
            raise RuntimeError("offline in tests")
    monkeypatch.setattr(quarter_yahoo, "_ticker", _Offline)
    quarter_yahoo._CACHE.clear()


@pytest.fixture(autouse=True)
def _no_live_treasury_yield(monkeypatch):
    """The valuation's Treasury fallback stays offline; its tests pass a stub get."""
    import treasury_yield

    def _offline(*a, **k):
        raise RuntimeError("offline in tests")
    monkeypatch.setattr(treasury_yield, "_default_get", lambda: _offline)
    treasury_yield.reset_cache()
    yield
    treasury_yield.reset_cache()


@pytest.fixture(autouse=True)
def _value_zone_cache_in_memory(monkeypatch):
    """Value-zone badges persist to the database in the app. In tests each
    test gets its own empty store, so one test's zones never leak into the
    next through the shared database file."""
    import database
    store = {}
    monkeypatch.setattr(database, "get_value_zones_cache_many",
                        lambda ts: {t.upper(): store[t.upper()] for t in ts if t.upper() in store})
    monkeypatch.setattr(database, "save_value_zones_cache",
                        lambda t, z, at: store.__setitem__(t.upper(), (at, z)))
