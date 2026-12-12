"""Treasury fallback yield and the watchlist confidence audit."""
from datetime import date
from unittest.mock import patch

import pytest

import confidence_audit as ca
import treasury_yield as ty

CSV = ('Date,"1 Mo","3 Mo","2 Yr","5 Yr","10 Yr","30 Yr"\n'
       '12/11/2026,3.71,3.66,3.48,3.62,4.12,4.71\n'
       '12/10/2026,3.70,3.65,3.50,3.64,4.15,4.73\n'
       '12/09/2026,N/A,3.65,3.50,3.64,,4.73\n')


class Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status


def test_parse_takes_the_latest_ten_year_print():
    p = ty.parse(CSV)
    assert p == {"rate": pytest.approx(.0412), "as_of": "2026-12-11", "source": ty.SOURCE}
    assert ty.parse("") is None and ty.parse('Date,"10 Yr"\n12/11/2026,abc\n') is None
    assert ty.parse('Date,"10 Yr"\n12/11/2026,41.2\n') is None          # out of range, not a percent


def test_ten_year_caches_and_falls_back_to_last_year_in_january():
    ty.reset_cache()
    calls = []

    def get(url, **kw):
        calls.append(url)
        return Resp("Date,\"10 Yr\"\n" if "/2027/" in url else CSV)
    p = ty.ten_year(today=date(2027, 1, 2), get=get)
    assert p["as_of"] == "2026-12-11" and len(calls) == 2
    assert ty.ten_year(today=date(2027, 1, 2), get=get) == p and len(calls) == 2   # cached
    ty.reset_cache()
    assert ty.ten_year(today=date(2026, 12, 12), get=lambda *a, **k: Resp("", 503)) is None
    ty.reset_cache()


def test_risk_free_uses_treasury_when_market_feed_is_down(monkeypatch):
    import intrinsic_routes
    monkeypatch.setattr(intrinsic_routes, "_today", lambda: date(2026, 12, 12))
    with patch("market_engine.get_market_context", side_effect=RuntimeError("blocked")), \
            patch.object(ty, "ten_year", return_value={"rate": .0412, "as_of": "2026-12-11", "source": ty.SOURCE}):
        assert intrinsic_routes._risk_free()["source"] == ty.SOURCE
    with patch("market_engine.get_market_context", side_effect=RuntimeError("blocked")), \
            patch.object(ty, "ten_year", return_value={"rate": .0412, "as_of": "2026-11-01", "source": ty.SOURCE}):
        assert intrinsic_routes._risk_free() is None                     # stale print is not used


def test_audit_separates_data_gaps_from_business_limits():
    pts = {
        "AAA": {"confidence": {"level": "low", "reasons": [
            "Discount rate uses a fallback for beta or the Treasury yield"]}, "created_at": "2026-12-10T00:00:00"},
        "BBB": {"confidence": {"level": "low", "reasons": [
            "Discount rate uses a fallback for beta or the Treasury yield",
            "Over 85% of enterprise value comes from the terminal forecast"]}},
        "CCC": {"confidence": {"level": "medium", "reasons": []}},
        "DDD": None,
    }
    a = ca.audit(pts)
    assert (a["total"], a["low"], a["unlocked"], a["missing"], a["fixable"]) == (4, 2, 1, 1, 1)
    assert a["rows"][0]["ticker"] == "BBB" or a["rows"][0]["data_gaps"] >= a["rows"][1]["data_gaps"]
    top = a["summary"][0]
    assert top["kind"] == ca.DATA and top["count"] == 2
    assert ca.classify("Scenario spread is wide or scenario order needs review")[0] == ca.BUSINESS
    assert ca.classify("Something new")[0] == ca.REVIEW


def test_confidence_page_renders():
    import test_value_zones as tvz
    legacy, client = tvz._client()
    point = {"confidence": {"level": "low", "reasons": ["Discount rate uses a fallback for beta or the Treasury yield"]},
             "created_at": "2026-12-11T10:00:00"}
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_all_watch_tickers", return_value=["NVDA", "KLAC"]), \
            patch("intrinsic_research.latest", side_effect=lambda conn, t: point if t == "NVDA" else None):
        html = client.get("/valuation/confidence").get_data(as_text=True)
    assert "Why is a value" in html and "NVDA" in html and "KLAC" in html
    assert "Live beta or 10-year Treasury yield was unavailable." in html and "not built" in html
