"""Millionaire Roadmap: compounding math, actual-vs-plan, milestones, saved
baselines, owner seeding, goal sync and account isolation."""
import os
import tempfile
from datetime import date

import pytest

import wealth_roadmap as R

TIM = dict(R.OWNER_PLAN)


# ── engine ─────────────────────────────────────────────────────────────────
def test_owner_plan_reaches_a_million_in_2037():
    b = R.baseline(TIM)
    assert b["goal_date"].startswith("2037-")
    first = b["years"][0]
    assert first["year"] == 2027 and first["start"] == 7800.0
    assert first["contributions"] == pytest.approx(30000.0)       # 12 × $2,500 inside 2027
    assert all(r["contributions"] == pytest.approx(30000.0) for r in b["years"])
    # profit is balance change minus contributions, every year
    for r in b["years"]:
        assert r["profit"] == pytest.approx(r["end"] - r["start"] - r["contributions"], abs=0.02)
    assert b["years"][-1]["year"] == 2037 and b["years"][-1]["end"] >= 1_000_000


def test_effective_annual_rate_and_whole_periods():
    assert R.simulate(10000, 0, 10, start=date(2020, 1, 1), years=1)["end_balance"] == pytest.approx(11000.0)
    for freq in ("weekly", "biweekly", "monthly", "annual"):
        out = R.simulate(0, 12000, 0, start=date(2020, 1, 1), years=1, frequency=freq)
        assert out["total_contributions"] == pytest.approx(12000.0), freq


def test_yearly_raise_starts_after_the_first_full_year():
    out = R.simulate(0, 1200, 0, start=date(2020, 1, 1), years=3, increase_pct=10)
    assert [r["contributions"] for r in out["years"]] == pytest.approx([1200.0, 1320.0, 1452.0])


def test_negative_returns_and_unreachable_goals():
    out = R.simulate(10000, 0, -20, start=date(2020, 1, 1), years=2, target=1e6)
    assert out["end_balance"] == pytest.approx(6400.0) and out["goal_date"] is None and not out["reached"]
    capped = R.simulate(0, 100, 0, start=date(2020, 1, 1), target=1e9)
    assert capped["goal_date"] is None and len(capped["years"]) <= R.MAX_YEARS + 1


def test_contributions_start_later_than_compounding():
    out = R.simulate(1000, 1200, 0, start=date(2026, 11, 30), contribution_start=date(2027, 1, 1), years=2)
    assert next(r for r in out["years"] if r["year"] == 2026)["contributions"] == 0


def test_clean_plan_validates():
    today = date(2026, 11, 30)
    assert R.clean_plan(TIM, today)["goal"] == 1_000_000
    for bad in ({**TIM, "goal": 5000}, {**TIM, "return_pct": 500}, {**TIM, "start_balance": -1},
                {**TIM, "frequency": "daily"}, {**TIM, "start_year": 2099}, {**TIM, "annual_contribution": None}):
        with pytest.raises(ValueError):
            R.clean_plan(bad, today)


def _chart(points):
    return {"days": [d for d, _ in points], "value": [v for _, v in points]}


def test_actual_profit_never_counts_deposits():
    chart = _chart([("2027-01-04", 8000.0), ("2027-12-31", 50000.0), ("2028-06-01", 70000.0)])
    hist = {"ok": True, "chart": chart, "years": {2027: 12.5}, "days": 520, "twr_annual_pct": 12.0, "mwr_annual_pct": 11.0}
    out = R.build(TIM, today=date(2028, 6, 1), value_now=70000.0, value_source="schwab_live", history=hist,
                  net_by_year={2027: 30000.0, 2028: 12500.0}, year_targets={}, saved_baseline=None, recorded_milestones={})
    y27 = next(r for r in out["table"] if r["year"] == 2027)
    assert y27["actual_contributions"] == 30000.0
    assert y27["actual_profit"] == pytest.approx(50000 - 8000 - 30000)
    assert y27["actual_return_pct"] == 12.5 and y27["complete"] and y27["variance"] is not None
    now = out["this_year"]
    assert now["actual_profit"] == pytest.approx(70000 - 50000 - 12500)
    assert out["status"] in ("ahead", "behind") and out["forecasts"]["pace"]["return_pct"] == 12.0


def test_pace_needs_a_year_of_verified_history():
    hist = {"ok": True, "chart": _chart([("2026-06-01", 5000.0), ("2026-11-30", 9000.0)]), "years": {},
            "days": 182, "twr_annual_pct": 60.0}
    out = R.build(TIM, today=date(2026, 11, 30), value_now=9000.0, value_source="ledger", history=hist,
                  net_by_year={2026: 3000.0}, year_targets={}, saved_baseline=None, recorded_milestones={})
    assert out["forecasts"]["pace"]["return_pct"] is None      # six months of 60% isn't a pace
    assert not out["started"] and out["expected_now"] == 7800.0 and out["variance"] == 1200.0
    assert out["this_year"]["contributions"] == 3000.0          # pre-plan year still shows its numbers


def test_milestones_from_history_record_and_forecast():
    hist = {"ok": True, "chart": _chart([("2026-02-01", 9000.0), ("2026-03-10", 10400.0), ("2026-11-30", 26000.0)]),
            "years": {}, "days": 300}
    out = R.build(TIM, today=date(2026, 11, 30), value_now=26000.0, value_source="schwab_live", history=hist,
                  net_by_year={}, year_targets={}, saved_baseline=None, recorded_milestones={})
    m = {x["amount"]: x for x in out["milestones"]}
    assert m[10_000]["achieved"] == "2026-03-10" and m[10_000]["source"] == "history"
    assert m[25_000]["achieved"] == "2026-11-30"
    assert m[50_000]["achieved"] is None and m[50_000]["estimate"]
    assert m[1_000_000]["is_goal"] and 2_000_000 in m and 5_000_000 not in m


def test_without_verified_history_nothing_is_invented():
    out = R.build(TIM, today=date(2026, 11, 30), value_now=None, value_source="none", history={"ok": False},
                  net_by_year={}, year_targets={}, saved_baseline=None, recorded_milestones={})
    assert out["value"] is None and out["status"] is None and out["goal_pct"] is None
    assert all(r["actual_end"] is None and r["actual_profit"] is None for r in out["table"])
    assert out["milestones"][0]["achieved"] is None


def test_saved_baseline_is_used_not_recomputed():
    old = R.baseline({**TIM, "return_pct": 10})
    out = R.build(TIM, today=date(2027, 6, 1), value_now=20000.0, value_source="ledger", history={"ok": False},
                  net_by_year={}, year_targets={}, saved_baseline={**old, "saved_at": "2026-11-30"}, recorded_milestones={})
    assert out["baseline"]["goal_date"] == old["goal_date"] and out["baseline"]["saved_at"] == "2026-11-30"


def test_performance_goal_overrides_the_years_targets():
    out = R.build(TIM, today=date(2027, 6, 1), value_now=20000.0, value_source="ledger", history={"ok": False},
                  net_by_year={2027: 10000.0}, year_targets={2027: {"contribution": 36000.0, "return_pct": 15.0}},
                  saved_baseline=None, recorded_milestones={})
    assert out["this_year"]["contribution_target"] == 36000.0 and out["this_year"]["return_target_pct"] == 15.0


# ── routes ─────────────────────────────────────────────────────────────────
@pytest.fixture
def env(monkeypatch):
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
    bp = wealth_routes.create_wealth_blueprint(
        current_user=lambda: ({"id": session.get("user_id"), "is_admin": session.get("is_admin", 0)}
                              if session.get("user_id") else None),
        price_lookup=lambda ts: {}, bars_lookup=lambda t: None, broker_summary=lambda uid: {"connected": False, "accounts": []})
    app.register_blueprint(bp)
    yield app
    os.unlink(path)


def client(app, uid, admin=False):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = uid
        s["is_admin"] = 1 if admin else 0
    return c


def test_owner_is_seeded_other_users_start_blank(env):
    owner = client(env, 1, admin=True).get("/api/wealth/roadmap").get_json()
    assert owner["ok"] and owner["plan"]["start_balance"] == 7800.0 and owner["plan"]["goal"] == 1_000_000
    assert owner["baseline"]["goal_date"].startswith("2037-") and len(owner["baselines"]) == 1
    other = client(env, 2).get("/api/wealth/roadmap").get_json()
    assert other["needs_setup"] and other["suggestion"]["start_balance"] is None


def test_save_keeps_old_plan_as_history_and_isolates_users(env):
    c = client(env, 2)
    plan = {**TIM, "start_balance": 1000, "annual_contribution": 12000, "return_pct": 10}
    assert c.put("/api/wealth/roadmap", json={"plan": plan}).get_json()["ok"]
    again = c.put("/api/wealth/roadmap", json={"plan": plan}).get_json()
    assert again["ok"] and again["changed"] is False
    c.put("/api/wealth/roadmap", json={"plan": {**plan, "annual_contribution": 18000}, "note": "raise"})
    d = c.get("/api/wealth/roadmap").get_json()
    assert [b["note"] for b in d["baselines"]] == ["Starting plan", "raise"]
    assert d["plan"]["annual_contribution"] == 18000
    # user 3 sees none of it
    assert client(env, 3).get("/api/wealth/roadmap").get_json()["needs_setup"]


def test_bad_plan_is_rejected(env):
    r = client(env, 2).put("/api/wealth/roadmap", json={"plan": {**TIM, "goal": 10}})
    assert r.status_code == 400 and "goal" in r.get_json()["error"]


def test_sync_goals_writes_performance_goals_once_the_plan_has_started(env):
    import wealth_store
    c = client(env, 2)
    today = date.today()
    plan = {**TIM, "start_year": today.year, "annual_contribution": 24000, "return_pct": 12}
    c.put("/api/wealth/roadmap", json={"plan": plan, "sync_goals": True})
    goals, _ = wealth_store.performance_settings(2)
    assert goals[today.year] == {"return_pct": 12, "contribution": 24000}
    assert goals[today.year + 1]["contribution"] == 24000
    later = client(env, 4)
    later.put("/api/wealth/roadmap", json={"plan": {**TIM, "start_year": today.year + 2}, "sync_goals": True})
    goals, _ = wealth_store.performance_settings(4)
    assert goals == {}                                         # plan hasn't started by next year


def test_other_users_portfolio_is_not_readable(env):
    a = client(env, 2)
    pid = a.post("/api/wealth/portfolios", json={"name": "Roth", "kind": "roth_ira"}).get_json()["id"]
    assert client(env, 3).get(f"/api/wealth/roadmap?p={pid}").status_code == 404
    assert env.test_client().get("/api/wealth/roadmap").status_code == 401


def test_simulator_is_hypothetical_and_validated(env):
    c = client(env, 2)
    body = {"start_balance": 7800, "annual_contribution": 30000, "frequency": "monthly", "years": 15,
            "target": 1_000_000, "start_date": "2027-01-01", "presets": ["market", "exceptional"], "custom_return": 7}
    d = c.post("/api/wealth/roadmap/simulate", json=body).get_json()
    assert d["ok"] and d["hypothetical"]
    assert [s["return_pct"] for s in d["scenarios"]] == [7, 10, 20]
    assert d["scenarios"][0]["label"] == "Custom 7%"
    assert c.post("/api/wealth/roadmap/simulate", json={**body, "years": 0}).status_code == 400
    assert c.post("/api/wealth/roadmap/simulate", json={**body, "frequency": "daily"}).status_code == 400


def test_page_renders_in_the_app_and_is_in_the_portfolio_menu():
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    html = c.get("/wealth/roadmap").get_data(as_text=True)
    assert "Millionaire Roadmap" in html and 'id="roadmap"' in html
    assert 'href="/wealth/roadmap"' in html                    # Portfolio → Plan menu + section tabs
    assert "Hypothetical" in html                              # simulator is labelled
