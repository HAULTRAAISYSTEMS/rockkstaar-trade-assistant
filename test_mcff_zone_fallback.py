"""M.C.F.F. keeps the four gates and requires a verified intrinsic entry."""
from datetime import date

import intrinsic_research
from test_wealth_routes import client, confirmed_research, env  # noqa: F401  (fixture)


def test_legacy_zone_cannot_authorize_an_entry(env, monkeypatch):
    app, _path, _prices = env
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda tickers, user, quotes=None: {})
    a = client(app, 1)
    confirmed_research(a, buy_high=1500)
    ev = a.get("/api/wealth/mcff/KLAC").get_json()["evaluation"]
    assert ev["status"] == "HOLD"
    assert ev["valuation"]["zone_source"] is None
    assert ev["valuation"]["zone_text"].startswith("Research only")


def test_current_intrinsic_model_respects_personal_ceiling(env, monkeypatch):
    app, _path, _prices = env
    modeled = {"KLAC": {"class": "Undervalued", "price": 1400.0, "price_source": "schwab", "price_as_of": date.today().isoformat(),
                        "as_of": date.today().isoformat(),
                        "ranges": [{"label": "Accumulation zone", "to": 1550.0}], "value": 1800.0,
                        "decision_current": True, "confidence": {"level": "medium"}}}
    from test_valuation_policy import certify
    modeled["KLAC"] = certify(modeled["KLAC"], 1550.0)
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda tickers, user, quotes=None: modeled)
    a = client(app, 1)
    confirmed_research(a, buy_high=1500)
    ev = a.get("/api/wealth/mcff/KLAC").get_json()["evaluation"]
    assert ev["valuation"]["zone_text"].startswith("Intrinsic value model: Gradual accumulation")
    assert ev["status"] == "BUY ZONE" and ev["valuation"]["buy_high"] == 1500
    assert a.post("/api/wealth/mcff/KLAC", json={"buy_high": 1300}).get_json()["evaluation"]["status"] == "HOLD"
