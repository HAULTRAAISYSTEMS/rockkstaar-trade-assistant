"""Investment Committee: dossier, validation, no averaging, the M.C.F.F. hard rule, routes and budget."""
import time

import pytest

import investment_committee as ic

MCFF = {"company": "Sample Co", "sector": "Technology", "research": {"thesis": "Toll road on chip yields."},
        "evaluation": {"status": "BUY ZONE", "reasons": ["All four gates pass."], "gates": {
            "moat": {"score": 8, "passed": True, "threshold": 7, "evidence": "Process control share", "risks": "China"},
            "ceo": {"score": 7, "passed": True, "threshold": 6, "evidence": "Buybacks", "risks": ""},
            "financials": {"score": 8.2, "passed": True, "threshold": 6,
                           "evidence": [{"label": "Operating margin", "value": "38%"}], "risks": []},
            "future": {"score": 7.5, "passed": True, "threshold": 7, "evidence": "Advanced packaging", "risks": "Cycle"}}},
        "v2": {"checks": [{"rule": "Gross margin at least 58%", "actual_fmt": "61.0%", "ok": True}], "alerts": []}}
VAL = {"available": True, "price": 600, "price_source": "sample", "zone_label": "Expensive", "headline": "15% above fair",
       "fair_fmt": "$520.00", "confidence": "high", "methods": [{"label": "PEG", "value_fmt": "$412.08"}],
       "scenarios": [{"label": "Bear", "value_fmt": "$404", "annual_return": 0.026, "how": "7% growth"}],
       "reverse": {"line": "Price assumes 14% growth."}, "multiples": [{"label": "P/E", "fmt": "24×", "value": 24}],
       "profile": {}, "change": None}


def dossier(**kw):
    args = dict(mcff=MCFF, valuation=VAL, position={"held": True, "shares": 4, "value": 2400, "weight": 0.22},
                portfolio={"total": 11000, "cash": 500, "top": [("KLAC", 0.22), ("NVDA", 0.2)]},
                roadmap={"goal": 1_000_000, "return_pct": 10, "annual_contribution": 7000, "frequency": "monthly"})
    args.update(kw)
    return ic.dossier("KLAC", **args)


def view(stance, conv=3, cites=("F1",)):
    return {"stance": stance, "conviction": conv, "headline": f"{stance} case", "points": ["p [F1]"],
            "would_change_mind": "x", "cites": list(cites)}


def test_dossier_has_ids_sources_and_no_cost_basis():
    d = dossier()
    assert [f["id"] for f in d["facts"]][:3] == ["F1", "F2", "F3"]
    assert d["missing"] == [] and set(d["sections"]) == {"mcff", "valuation", "portfolio", "plan"}
    text = ic.prompt(d)
    assert "[F1]" in text and "cost" not in " ".join(f["label"].lower() for f in d["facts"])
    assert "22.0% of the portfolio" in text and "$1,000,000.00" in text
    bare = ic.dossier("KLAC", mcff=None, valuation=None, position=None, portfolio=None, roadmap=None)
    assert bare["facts"] == [] and len(bare["missing"]) == 4


def test_clean_validates_shape_and_drops_invented_citations():
    d = dossier()
    raw = {"quality": view("buy", 9, ["F1", "F999", "[F2]"]), "financials": {"stance": "moon"}, "growth": "nope",
           "valuation": view("avoid", 4), "open_questions": ["What about China?"]}
    c = ic.clean(raw, d)
    q = c["views"]["quality"]
    assert q["conviction"] == 5 and q["cites"] == ["F1", "F2"] and c["dropped_cites"] == 1
    assert c["views"]["financials"] is None and c["views"]["growth"] is None
    assert ic.clean(None, d)["views"]["bear"] is None


def test_outcome_shows_the_split_and_never_averages():
    d = dossier()
    raw = {k: view(s, 4) for k, s in zip(ic.ROLE_KEYS, ("buy", "accumulate", "buy", "avoid", "hold", "avoid", "hold"))}
    s = ic.session(raw, d, "BUY ZONE", model="m", cost=0.01, at="2026-11-30T19:00", depth="quick")
    o = s["outcome"]
    assert o["shape"] == "Split" and o["sides"] == {"for": 3, "against": 2, "wait": 2}
    assert o["clashes"] and all(c["for"] in ("quality", "financials", "growth") for c in o["clashes"])
    assert "average" not in str(o).lower() and "score" not in o                       # no blended number
    united = ic.session({k: view("hold") for k in ic.ROLE_KEYS}, d, "HOLD", model="m", cost=0, at="", depth="quick")
    assert united["outcome"]["shape"] == "United: wait" and united["outcome"]["clashes"] == []


def test_mcff_rule_overrules_buy_votes():
    d = dossier()
    raw = {k: view("buy", 5) for k in ic.ROLE_KEYS}
    s = ic.session(raw, d, "DO NOT BUY", model="m", cost=0, at="", depth="quick")
    assert s["outcome"]["blocked"] and "cannot override" in s["outcome"]["gate"]
    assert all(v["stance"] == "hold" and v["overruled"] for v in s["views"])
    ins = ic.session(raw, d, "INSUFFICIENT EVIDENCE", model="m", cost=0, at="", depth="quick")
    assert ins["outcome"]["blocked"]


# ── routes ─────────────────────────────────────────────────────────────────
from test_wealth_routes import client  # noqa: E402


@pytest.fixture
def app(monkeypatch):
    import os
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    import database
    monkeypatch.setattr(database, "DB_PATH", path, raising=False)
    if hasattr(database, "_DB_PATH"):
        monkeypatch.setattr(database, "_DB_PATH", path)
    database.init_db()
    import wealth_routes
    from flask import Flask, session
    calls = []

    def fake(d, depth):
        calls.append((d, depth))
        if depth == "deep":
            raise RuntimeError("boom")
        return ({k: view("buy" if k != "bear" else "avoid", 4, ["F1"]) for k in ic.ROLE_KEYS}, "claude-haiku-5-5", 0.004)
    a = Flask(__name__, template_folder="templates", static_folder="static")
    a.secret_key = "x" * 32
    a.register_blueprint(wealth_routes.create_wealth_blueprint(
        current_user=lambda: {"id": session.get("user_id")} if session.get("user_id") else None,
        price_lookup=lambda ts: {t: {"price": 600.0, "source": "sample"} for t in ts}, bars_lookup=lambda t: None,
        fundamentals_lookup=lambda t: ({"company_name": "Sample", "score_percent": 80, "red_flags": [], "sections": [],
                                        "valuation": {"pe": 24}}, "2026-11-30"),
        committee_ai=fake))
    a.calls = calls
    yield a
    os.unlink(path)


def wait(c, url, job):
    for _ in range(100):
        d = c.get(f"{url}/job/{job}").get_json()
        if not d.get("pending"):
            return d
        time.sleep(0.05)
    raise AssertionError("job never finished")


def test_routes_dossier_convene_history_and_privacy(app):
    assert app.test_client().get("/api/wealth/committee/KLAC").status_code == 401
    c = client(app, 1)
    d = c.get("/api/wealth/committee/KLAC").get_json()
    assert d["ok"] and d["dossier"]["facts"] and d["sessions"] == [] and d["budget"]["estimate"]["quick"] == ic.ESTIMATE["quick"]
    assert d["mcff_status"] == "INSUFFICIENT EVIDENCE"
    start = c.post("/api/wealth/committee/KLAC", json={"depth": "quick"}).get_json()
    assert start["pending"]
    done = wait(c, "/api/wealth/committee/KLAC", start["job"])
    assert done["ok"] and done["outcome"]["blocked"]                     # unresearched → buy votes overruled
    assert all(v["stance"] != "buy" for v in done["views"]) and done["cost"] == 0.004
    assert len(c.get("/api/wealth/committee/KLAC").get_json()["sessions"]) == 1
    # Other users: no sessions, can't read the job.
    other = client(app, 2)
    assert other.get("/api/wealth/committee/KLAC").get_json()["sessions"] == []
    assert other.get(f"/api/wealth/committee/KLAC/job/{start['job']}").status_code == 404
    # A failed AI call reports, saves nothing.
    bad = wait(c, "/api/wealth/committee/KLAC", c.post("/api/wealth/committee/KLAC", json={"depth": "deep"}).get_json()["job"])
    assert bad["ok"] is False and "boom" in bad["error"]
    assert len(c.get("/api/wealth/committee/KLAC").get_json()["sessions"]) == 1
    # Spend counts against the shared daily limit.
    assert c.get("/api/wealth/committee/KLAC").get_json()["budget"]["spent"] == pytest.approx(0.004)


def test_budget_blocks_a_meeting(app):
    import database
    c = client(app, 3)
    database.set_user_setting(3, "mcff_ai_cap", "0.10")
    import wealth_store
    wealth_store.ai_job_start("x1", 3, "KLAC#IC", time.time())
    wealth_store.ai_job_finish("x1", {"ok": True, "cost": 0.095})
    r = c.post("/api/wealth/committee/KLAC", json={"depth": "quick"})
    assert r.status_code == 402 and "Daily AI limit" in r.get_json()["error"]


def test_ai_jobs_are_kept_for_the_cache_and_daily_spend(app):
    import wealth_store
    now = time.time()
    wealth_store.ai_job_start("old1", 9, "AAA", now - 7200)
    wealth_store.ai_job_finish("old1", {"ok": True, "cost": 0.5})
    wealth_store.ai_job_start("new1", 9, "AAA", now)                    # used to delete rows older than 1 hour
    assert wealth_store.ai_spend_since(9, now - 3 * 3600) >= 0.5


def test_page_renders_in_the_app_and_is_in_the_research_menu():
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    html = c.get("/wealth/committee").get_data(as_text=True)
    assert 'id="committee"' in html and "Skeptic" in html and 'href="/wealth/committee"' in html
    html = c.get("/wealth/committee?ticker=KLAC").get_data(as_text=True)
    assert 'data-ticker="KLAC"' in html and "not investment advice" in html


class _Block:
    def __init__(self, type, **kw):
        self.type = type
        self.__dict__.update(kw)


class _Resp:
    def __init__(self, content):
        self.content, self.usage, self.stop_reason = content, None, "end_turn"


class _Client:
    """Rejects a forced tool_choice the way newer models do."""
    def __init__(self, answer):
        self.answer, self.calls = answer, []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if kw.get("tool_choice", {}).get("type") in ("tool", "any"):
            raise Exception("Error code: 400 - tool_choice: type \"tool\" and \"any\" are not supported for this model.")
        return _Resp(self.answer)


def test_call_falls_back_when_forced_tool_choice_is_rejected():
    d = dossier()
    views = {k: view("hold") for k in ic.ROLE_KEYS}
    c = _Client([_Block("tool_use", input=views)])
    raw, _ = ic.call(c, "claude-sonnet-5-5", d)
    assert raw == views and len(c.calls) == 2 and c.calls[1]["tool_choice"] == {"type": "auto"}
    # Some models write the JSON as text instead of calling the tool.
    c2 = _Client([_Block("text", text="Here you go: " + __import__("json").dumps(views))])
    assert ic.call(c2, "m", d)[0] == views
    assert ic.call(_Client([_Block("text", text="no json")]), "m", d)[0] is None


def test_other_errors_are_not_swallowed():
    class Boom(_Client):
        def create(self, **kw):
            raise RuntimeError("Error code: 401 - invalid x-api-key")
    with pytest.raises(RuntimeError):
        ic.call(Boom([]), "m", dossier())
