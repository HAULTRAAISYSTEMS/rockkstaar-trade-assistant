"""M.C.F.F. buy zone: the intrinsic-value model when one is current, the
app's value zone otherwise (a company never loses its buy zone just because
it has no model yet)."""
import pytest

import intrinsic_research
from test_wealth_routes import client, env  # noqa: F401  (fixture)


def _save(a):
    g = {"score": 8, "evidence": "e", "origin": "investor"}
    assert a.post("/api/wealth/mcff/KLAC", json={"moat": g, "ceo": g, "future": g}).status_code == 200


def test_falls_back_to_app_value_zone_without_a_model(env, monkeypatch):
    app, _path, _prices = env
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda tickers, user, quotes=None: {})
    a = client(app, 1)
    _save(a)
    ev = a.get("/api/wealth/mcff/KLAC").get_json()["evaluation"]
    assert ev["valuation"]["zone_source"] == "value_zone"
    assert ev["valuation"]["zone_text"].startswith("App value zone (no current intrinsic model): Accumulate")


def test_intrinsic_model_wins_when_current(env, monkeypatch):
    app, _path, _prices = env
    modeled = {"KLAC": {"class": "Undervalued", "price": 1400.0, "price_source": "schwab", "price_as_of": "x",
                        "ranges": [{"label": "Accumulation zone", "to": 1550.0}], "value": 1800.0}}
    monkeypatch.setattr(intrinsic_research, "portfolio_view", lambda tickers, user, quotes=None: modeled)
    a = client(app, 1)
    _save(a)
    ev = a.get("/api/wealth/mcff/KLAC").get_json()["evaluation"]
    assert ev["valuation"]["zone_text"].startswith("Intrinsic value model: Undervalued")


def test_real_app_wires_the_fallback():
    import web_app  # noqa: F401
    src = open("web_app.py").read()
    assert "zone_lookup=_wealth_zone" in src
