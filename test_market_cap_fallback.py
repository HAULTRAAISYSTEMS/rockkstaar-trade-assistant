"""Market cap and header price survive a Finnhub outage, and never invent data."""
from unittest.mock import patch

import company_market_cap as cm
import company_research_data as crd
import research_workbench as rw
from provider_guard import ProviderGuard

FH = "https://finnhub.io/api/v1/stock/profile2?symbol=KLAC&token=x"
FUND = {"currency": "USD", "shares_outstanding": {"value": 1_300_000_000, "as_of": "2026-10-20", "form": "10-Q"}}


def test_profile_cap_is_used_when_finnhub_answers():
    with patch("finnhub_ttm._finnhub_get", return_value={"marketCapitalization": 139770, "currency": "USD"}):
        got = cm.fetch_market_cap("MRVL")
    assert got["available"] and got["value"] == 139_770_000_000 and not got.get("derived")


def test_cap_is_calculated_from_filed_shares_and_live_price_when_finnhub_gives_nothing():
    with patch("finnhub_ttm._finnhub_get", return_value=None), \
            patch("fundamentals_engine.get_fundamentals", return_value=FUND), \
            patch.object(cm, "_latest_price", return_value=1_000.0):
        got = cm.fetch_market_cap("KLAC")
    assert got["available"] and got["derived"] and got["value"] == 1_300_000_000_000
    assert got["size_band"] == "Mega cap" and "1,300,000,000 shares" in got["source"] and "2026-10-20" in got["source"]


def test_no_cap_is_invented_without_a_price_or_a_verified_share_count():
    for fund, price in ((FUND, None), ({**FUND, "currency": "EUR"}, 10), ({"shares_outstanding": {"value": 5, "form": "20-F"}, "currency": "USD"}, 10),
                        ({"currency": "USD"}, 10), ({**FUND, "shares_outstanding": {"value": -1, "form": "10-K"}}, 10)):
        with patch("finnhub_ttm._finnhub_get", return_value=None), patch("fundamentals_engine.get_fundamentals", return_value=fund), \
                patch.object(cm, "_latest_price", return_value=price):
            got = cm.fetch_market_cap("KLAC")
        assert got["available"] is False, (fund, price)


def test_one_429_costs_about_a_minute_not_half_an_hour_and_repeats_back_off():
    now = [100.0]
    g = ProviderGuard(clock=lambda: now[0], wall=lambda: 1000)
    g.observe(FH, "GET", 429)
    assert g.summary("finnhub")["cooldown_seconds"] == 65
    now[0] += 66
    assert g.blocked(FH, "GET") is None
    g.observe(FH, "GET", 429)                       # a second strike soon after waits twice as long
    assert g.summary("finnhub")["cooldown_seconds"] == 130
    now[0] += 5000                                  # long quiet spell: back to the short wait
    g.observe(FH, "GET", 429)
    assert g.summary("finnhub")["cooldown_seconds"] == 65


def test_an_explicit_retry_after_is_still_obeyed():
    g = ProviderGuard(clock=lambda: 100.0, wall=lambda: 1000)
    g.observe(FH, "GET", 429, {"Retry-After": "300"})
    assert g.summary("finnhub")["cooldown_seconds"] == 300


def test_header_price_falls_back_to_the_live_feed_and_names_it():
    live = {"price": 1000.0, "prev_close": 990.0, "epoch": 1_765_000_000, "source": "Schwab"}
    import types, sys
    fake = types.SimpleNamespace(_thesis_live_price=lambda t, wait_s=0: live)
    with patch("company_research_data.fetch_finnhub_quote", return_value={}), patch.dict(sys.modules, {"app": fake}):
        q = crd._quote_with_fallback("KLAC")
    assert q["c"] == 1000.0 and q["_source"] == "Schwab"
    import valuation
    v = valuation.build_valuation({}, q)
    assert v["price"] == 1000.0 and v["source"] == "Schwab" and v["quote_as_of"]


def test_header_price_stays_finnhub_when_finnhub_answers():
    with patch("company_research_data.fetch_finnhub_quote", return_value={"c": 5.0, "pc": 4.0, "t": 1_765_000_000}):
        q = crd._quote_with_fallback("X")
    import valuation
    assert valuation.build_valuation({}, q)["source"] == "Finnhub"


def test_an_empty_market_cap_is_asked_for_again_within_seconds_not_fifteen_minutes():
    assert rw._has_nothing("marketcap", {"available": False, "message": "x"})
    assert not rw._has_nothing("marketcap", {"available": True, "value": 5})
    assert rw._has_nothing("ttm", {"computed": False}) and rw._has_nothing("snapshot", {"valuation": {}, "unavailable": ["quote"]})
    assert not rw._has_nothing("snapshot", {"valuation": {"price": 9}, "unavailable": []})
    import time
    calls = []

    def load(ticker, part, force):
        calls.append(1)
        return {"available": False, "message": "none"} if len(calls) == 1 else {"available": True, "value": 5e9, "currency": "USD"}

    def settle(wait=3.0):
        end = time.time() + wait
        while time.time() < end:
            got = rw.section("ZZZZ", "marketcap")
            if not got["refreshing"] and got["status"] == "ready":
                return got
            time.sleep(0.02)
        raise AssertionError("section never settled")

    rw._JOBS.clear()
    with patch.object(rw, "_load", load):
        assert settle()["data"]["available"] is False                 # first answer: nothing
        entry = rw._JOBS[("ZZZZ", "marketcap")]
        entry["completed"] -= rw._RETRY_TTL + 1                       # only seconds later it is asked for again ...
        entry["started"] -= 20
        assert rw.section("ZZZZ", "marketcap")["stale"] is True
        deadline = time.time() + 3
        while time.time() < deadline and len(calls) < 2:
            rw.section("ZZZZ", "marketcap"); time.sleep(0.02)
        assert len(calls) == 2 and settle()["data"]["available"] is True   # ... and the retry now succeeds
    rw._JOBS.clear()
