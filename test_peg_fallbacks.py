"""PEG when the trailing one can't be computed: 3-year and forward."""
from datetime import datetime, timezone
import os

os.environ.setdefault("SECRET_KEY", "abcdefabcdefabcdefabcdef123456")
import app as legacy

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def test_forward_growth_uses_two_year_rate_when_available():
    est = {"rows": [{"date": "2025-12-31", "epsAvg": 9},
                    {"date": "2026-12-31", "epsAvg": 2.0, "numAnalystsEps": 40},
                    {"date": "2027-12-31", "epsAvg": 2.6, "numAnalystsEps": 38},
                    {"date": "2028-12-31", "epsAvg": 3.38, "numAnalystsEps": 25}]}
    g = legacy.forward_growth(est, NOW)
    assert g["available"] and g["years"] == 2 and g["fy1"]["year"] == 2026
    assert abs(g["growth"] - 0.30) < 1e-3


def test_forward_growth_one_year_and_honest_failures():
    one = legacy.forward_growth({"rows": [{"date": "2026-12-31", "epsAvg": 2.0},
                                          {"date": "2027-12-31", "epsAvg": 2.5}]}, NOW)
    assert one["years"] == 1 and abs(one["growth"] - 0.25) < 1e-9
    assert legacy.forward_growth({"reason": "your FMP plan does not include this data"}, NOW)["reason"].startswith("your FMP")
    loss = legacy.forward_growth({"rows": [{"date": "2026-12-31", "epsAvg": -1}, {"date": "2027-12-31", "epsAvg": 1}]}, NOW)
    assert not loss["available"] and "loss" in loss["reason"]
    assert not legacy.forward_growth({"rows": [{"date": "2026-12-31", "epsAvg": 1}]}, NOW)["available"]


def test_endpoint(monkeypatch):
    import buy_price
    monkeypatch.setattr(buy_price, "fetch_estimates", lambda t: {"reason": "no estimates"})
    c = legacy.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    d = c.get("/api/quarter/forward-growth/TSLA").get_json()
    assert d["ticker"] == "TSLA" and d["available"] is False


def test_page_has_the_fallbacks():
    html = open("templates/fundamentals.html").read()
    for bit in ("qdEps3y", "forward-growth", "'3-yr'", "'fwd'", "n/m (EPS falling)"):
        assert bit in html
