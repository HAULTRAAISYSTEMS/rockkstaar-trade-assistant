"""Risk Center: concentration, measured risk, stress tests and roadmap effect."""
import math
import os
import tempfile
from datetime import date

import numpy as np
import pytest

import wealth_risk as R


def bars(returns, start_day=19000):
    px, closes = 100.0, [100.0]
    for r in returns:
        px *= math.exp(r)
        closes.append(px)
    return {"timestamps": [(start_day + i) * 86400 for i in range(len(closes))], "closes": closes}


rng = np.random.default_rng(7)
MKT = rng.normal(0.0004, 0.01, 600)
A = 1.5 * MKT + rng.normal(0, 0.004, 600)     # high-beta, tracks the market
B = 0.5 * MKT + rng.normal(0, 0.004, 600)     # low-beta
C = rng.normal(0.0003, 0.012, 600)            # independent


def test_concentration_flags_and_effective_holdings():
    h = [{"ticker": "NVDA", "value": 6000, "sector": "Technology"},
         {"ticker": "KLAC", "value": 2500, "sector": "Semiconductors"},
         {"ticker": "LLY", "value": 1000, "sector": "Health care"},
         {"ticker": "XOM", "value": 300, "sector": "Energy"}]
    c = R.concentration(h, cash=200)
    assert c["total"] == 10000 and c["top1"] == 0.6 and c["cash_weight"] == 0.02
    assert c["effective_holdings"] == pytest.approx(1 / (0.36 + 0.0625 + 0.01 + 0.0009 + 0.0004), abs=0.1)
    texts = [f["text"] for f in c["flags"]]
    assert any("NVDA is 60%" in t for t in texts) and any("KLAC is 25%" in t for t in texts)
    assert any("Technology is 60%" in t for t in texts)
    assert [f["level"] for f in c["flags"]][:2] == ["high", "warn"]


def test_measured_beta_vol_correlation_and_risk_share():
    holdings = [{"ticker": "A", "value": 5000, "sector": "Technology"},
                {"ticker": "B", "value": 3000, "sector": "Utilities"},
                {"ticker": "C", "value": 2000, "sector": "Energy"}]
    m = R.measured(holdings, 0, {"A": bars(A), "B": bars(B), "C": bars(C)}, bars(MKT))
    assert m["per_holding"]["A"]["beta"] == pytest.approx(1.5, abs=0.15)
    assert m["per_holding"]["B"]["beta"] == pytest.approx(0.5, abs=0.15)
    assert m["beta"] == pytest.approx(0.5 * 1.5 + 0.3 * 0.5 + 0.2 * m["per_holding"]["C"]["beta"], abs=0.1)
    assert 0 < m["volatility"] < 0.5 and m["max_drawdown"] < 0
    shares = {r["ticker"]: r["risk_share"] for r in m["risk_contribution"]}
    assert sum(shares.values()) == pytest.approx(1.0, abs=1e-3)          # rounded to 4 places each
    assert shares["A"] > 0.5                                   # the big high-beta holding drives most of the swings
    cm = m["correlation"]
    i, j = cm["tickers"].index("A"), cm["tickers"].index("B")
    assert cm["matrix"][i][j] > 0.5                            # both track the market
    assert m["drawdown_window"][0] <= m["drawdown_window"][1]


def test_measured_without_history_says_nothing():
    m = R.measured([{"ticker": "NEW", "value": 1000, "sector": "Unclassified"}], 0, {"NEW": None}, None)
    assert m["volatility"] is None and m["max_drawdown"] is None and m["beta"] is None


def test_stress_uses_sector_assumptions_and_beta_and_cash_holds():
    h = [{"ticker": "KLAC", "value": 6000, "sector": "Semiconductors"},
         {"ticker": "XYZ", "value": 2000, "sector": "Unclassified"}]
    out = {r["key"]: r for r in R.stress(h, 2000, {"KLAC": 1.4, "XYZ": 2.0}, plan=None, today=date(2026, 11, 30))}
    # Market −20%: KLAC 1.4×, XYZ 2.0×, cash flat
    assert out["decline_20"]["loss"] == pytest.approx(-(6000 * 0.28 + 2000 * 0.40))
    assert out["decline_20"]["loss_pct"] == pytest.approx(-0.248)
    semis = out["semis"]
    assert semis["loss"] == pytest.approx(6000 * -0.45 + 2000 * (2.0 * -0.08))
    assert {x["ticker"]: x["basis"] for x in semis["holdings"]} == {"KLAC": "sector", "XYZ": "beta"}
    assert out["decline_50"]["roadmap"] is None                # no plan, no roadmap effect


def test_recovery_and_roadmap_delay():
    assert R.recovery_months(-0.2, 0, 8000, 10000, 10) == math.ceil(math.log(1.25) / math.log(1.1 ** (1 / 12)))
    assert R.recovery_months(0, 0, 10000, 10000, 10) == 0
    assert R.recovery_months(-0.5, 0, 5000, 10000, 0) is None   # never, at 0% with no money added
    plan = {"start_balance": 7800, "start_year": 2027, "annual_contribution": 30000, "frequency": "monthly",
            "contribution_increase_pct": 0, "return_pct": 20, "goal": 1_000_000}
    h = [{"ticker": "SPY", "value": 50000, "sector": "Broad market funds"}]
    out = {r["key"]: r for r in R.stress(h, 0, {}, plan=plan, today=date(2027, 6, 1), recovery_pct=10)}
    d50, d10 = out["decline_50"], out["decline_10"]
    assert d50["loss"] == -25000 and d50["recovery_months"] < d50["recovery_months_no_contrib"]
    assert d50["roadmap"]["delay_months"] > d10["roadmap"]["delay_months"] >= 0


def test_overlap_combines_direct_and_fund_exposure():
    h = [{"ticker": "NVDA", "value": 1000, "sector": "Technology"}, {"ticker": "QQQ", "value": 4000, "sector": "Broad market funds"}]
    snaps = {"QQQ": {"constituents": [{"ticker": "NVDA", "weight_pct": 9.0}, {"ticker": "AAPL", "weight_pct": 8.0}],
                     "as_of": "2026-11-01", "source": "issuer"}}
    o = R.overlap(h, snaps, 5000)
    assert o["available"] and o["rows"] == [{"ticker": "NVDA", "direct": 0.2, "via_funds": 0.072, "combined": 0.272}]
    assert R.overlap(h, {}, 5000)["available"] is False


def test_sector_names():
    assert R.sector_name("SMH", "KLAC") == "Semiconductors"
    assert R.sector_name(None, "VOO") == "Broad market funds"
    assert R.sector_name(None, "ZZZZ") == "Unclassified"


# ── route ──────────────────────────────────────────────────────────────────
@pytest.fixture
def client(monkeypatch):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    import database
    monkeypatch.setattr(database, "DB_PATH", path, raising=False)
    if hasattr(database, "_DB_PATH"):
        monkeypatch.setattr(database, "_DB_PATH", path)
    database.init_db()
    import wealth_routes
    from flask import Flask, session
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = "x" * 32
    broker = {"connected": True, "accounts": [{"account_number": "12345678", "account_type": "IRA", "cash_balance": 500.0,
              "equity_positions": [{"symbol": "KLAC", "quantity": 4, "avg_price": 1000.0, "market_value": 5600.0}]}]}
    series = {"KLAC": bars(A), "SPY": bars(MKT)}
    bp = wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session.get("user_id")} if session.get("user_id") else None,
        price_lookup=lambda ts: {t: {"price": 1400.0, "source": "schwab", "live": True, "as_of": "2026-11-30T15:00Z"} for t in ts},
        bars_lookup=lambda t: series.get(t), broker_summary=lambda uid: broker)
    app.register_blueprint(bp)
    yield app
    os.unlink(path)


def test_risk_api_requires_sign_in_and_handles_no_holdings(client):
    assert client.test_client().get("/api/wealth/risk").status_code == 401
    c = client.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 5
    d = c.get("/api/wealth/risk").get_json()
    assert d["ok"] is False and ("holdings" in d["error"].lower() or d.get("empty"))


def test_risk_api_measures_a_real_ledger(client):
    c = client.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 6
    pid = c.post("/api/wealth/portfolios", json={"name": "Taxable", "kind": "taxable"}).get_json()["id"]
    for tx in ({"type": "DEPOSIT", "amount": 7000}, {"type": "BUY", "ticker": "KLAC", "shares": 4, "price": 1000}):
        assert c.post("/api/wealth/transactions", json={"portfolio_id": pid, "date": "2026-01-02", **tx}).status_code in (200, 201)
    d = c.get(f"/api/wealth/risk?p={pid}&recovery=8").get_json()
    assert d["ok"] and d["recovery_pct"] == 8 and d["has_plan"] is False
    conc = d["concentration"]
    assert conc["rows"][0]["ticker"] == "KLAC" and conc["cash"] == 3000
    assert d["measured"]["per_holding"]["KLAC"]["beta"] == pytest.approx(1.5, abs=0.2)
    kinds = {r["kind"] for r in d["stress"]}
    assert kinds == {"decline", "scenario", "history"}
    # another user can't read this account
    other = client.test_client()
    with other.session_transaction() as s:
        s["user_id"] = 7
    assert other.get(f"/api/wealth/risk?p={pid}").status_code == 404
