"""M.C.F.F. keeps the four gates and requires a verified intrinsic entry."""
import pytest

import intrinsic_research
from test_wealth_routes import client, env  # noqa: F401  (fixture)


def _save(a):
    g = {"score": 8, "evidence": "e", "origin": "investor"}
    assert a.post("/api/wealth/mcff/KLAC", json={"moat": g, "ceo": g, "future": g}).status_code == 200


def test_legacy_zone_cannot_authorize_an_entry(env, monkeypatch):
    app, _path, _prices = env
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda tickers, user, quotes=None: {})
    a = client(app, 1)
    _save(a)
    ev = a.get("/api/wealth/mcff/KLAC").get_json()["evaluation"]
    assert ev["status"] == "HOLD"
    assert ev["valuation"]["zone_source"] is None
    assert ev["valuation"]["zone_text"].startswith("Research only")


def test_intrinsic_model_wins_when_current(env, monkeypatch):
    app, _path, _prices = env
    modeled = {"KLAC": {"class": "Undervalued", "price": 1400.0, "price_source": "schwab", "price_as_of": "x",
                        "ranges": [{"label": "Accumulation zone", "to": 1550.0}], "value": 1800.0,
                        "decision_current": True, "confidence": {"level": "medium"}}}
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda tickers, user, quotes=None: modeled)
    a = client(app, 1)
    _save(a)
    ev = a.get("/api/wealth/mcff/KLAC").get_json()["evaluation"]
    assert ev["valuation"]["zone_text"].startswith("Intrinsic value model: Gradual accumulation")
