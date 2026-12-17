"""M.C.F.F. 2.0: insufficient evidence, score history, reassessment, thesis checks, alerts."""
from datetime import date, datetime, timezone

import pytest

import mcff_history as mh
import mcff_policy
import wealth_mcff as mc

FIN = {"evidence": [{"passed": True}], "verified_on": date.today().isoformat(), "basis": "test", "gate": "financials", "score": 8.0, "passed": True, "risks": [], "threshold": 6}
FUND = {"history": [
    {"period_end": "2026-06-30", "revenue_num": 120.0, "fcf_num": 30.0, "sbc_num": 3.0,
     "gross_margin_num": 0.60, "operating_margin_num": 0.38, "net_margin_num": 0.30, "roic_num": 0.35},
    {"period_end": "2025-06-30", "revenue_num": 100.0}]}


def gate(score=8, evidence="Sustained pricing power", **kw):
    return {"score": score, "origin": "investor", "evidence": evidence, "verified_on": date.today().isoformat(),
            "sources": [{"url": "https://www.sec.gov/Archives/edgar/data/319201/filing.htm"}], **kw}


def research(**kw):
    data = {"moat": gate(), "ceo": gate(), "future": gate(), "buy_high": 150, **kw}
    for g in mcff_policy.JUDGED:
        data[g]["approval"] = mcff_policy.revision(g, data[g], FIN["basis"])
    return data


def ev(r, fin=FIN, price=140):
    return mc.evaluate(r, fin, price=price, value_zone=None)


def test_insufficient_evidence_status():
    assert ev(research())["status"] == "HOLD"
    bare = research(ceo=gate(evidence=" "))
    e = ev(bare)
    assert e["status"] == mc.INSUFFICIENT and "CEO" in " ".join(e["reasons"])
    sourced = research(ceo=gate(evidence="", sources=[{"label": "10-K", "url": None}]))
    assert ev(sourced)["status"] == mc.INSUFFICIENT
    assert ev({"moat": gate()})["status"] == mc.INSUFFICIENT           # unscored gates
    # Fail-any-pillar still wins: a failed gate is DO NOT BUY even with others unsupported.
    assert ev(research(moat=gate(score=3), ceo=gate(evidence="")))["status"] == "DO NOT BUY"
    assert ev(research(), fin={**FIN, "passed": False, "score": 4})["status"] == "DO NOT BUY"


def test_history_appends_only_on_change_and_caps():
    t = datetime(2026, 11, 1, tzinfo=timezone.utc)
    s1 = mh.snapshot(ev(research()), source="save", now=t)
    assert s1["scores"] == {"moat": 8, "ceo": 8, "financials": 8.0, "future": 8}
    h, moved = mh.append([], s1)
    assert moved and len(h) == 1
    h, moved = mh.append(h, mh.snapshot(ev(research()), source="review", now=t))
    assert not moved and len(h) == 1
    for i in range(mh.KEEP + 5):
        h, _ = mh.append(h, mh.snapshot(ev(research(moat=gate(score=7 + (i % 2)))), source="save", now=t))
    assert len(h) == mh.KEEP
    assert mh.series(h)["moat"][-1]["score"] in (7, 8)


def test_ai_draft_score_is_not_recorded_as_a_score():
    r = research(moat={"score": 9, "origin": "ai_draft", "evidence": "x"})
    assert mh.snapshot(ev(r), source="save")["scores"]["moat"] is None


def test_reassessment_by_age_and_new_filing():
    r = research(moat=gate(verified_on="2026-08-01"), ceo=gate(verified_on="2026-04-01"),
                 future=gate(verified_on="2026-11-20"))
    rv = mh.reassessment(r, FUND, today=date(2026, 11, 30))
    by = {x["gate"]: x for x in rv["rows"]}
    assert by["moat"]["due"] and by["moat"]["why"] == "last verified 121 days ago"
    assert by["moat"]["next_review"] == "2026-11-01"
    assert by["ceo"]["due"] and "newer fiscal year" in by["ceo"]["why"]          # filed 2026-06-30 after Apr
    assert by["future"]["due"] is False and by["future"]["next_review"] == "2027-02-20"
    old = mh.reassessment(research(moat=gate(verified_on="2026-07-15")), {}, today=date(2026, 11, 30))
    assert {x["gate"]: x for x in old["rows"]}["moat"]["why"] == "last verified 138 days ago"
    assert rv["due"] >= 1 and rv["line"].startswith("Reassess")


def test_thesis_checks_clean_and_run():
    checks = mh.clean_checks([{"metric": "gross_margin", "op": "min", "value": "55"},
                              {"metric": "revenue_growth", "op": "min", "value": 25},
                              {"metric": "sbc_revenue", "op": "max", "value": 2},
                              {"metric": "bogus", "op": "min", "value": 1}, {"metric": "roic", "op": "?", "value": 1}])
    assert [c["metric"] for c in checks] == ["gross_margin", "revenue_growth", "sbc_revenue"]
    rows = {c["metric"]: c for c in mh.run_checks(checks, FUND)}
    assert rows["gross_margin"]["ok"] is True and rows["gross_margin"]["actual_fmt"] == "60.0%"
    assert rows["revenue_growth"]["ok"] is False and rows["revenue_growth"]["actual"] == pytest.approx(0.20)
    assert rows["sbc_revenue"]["ok"] is False                                   # 2.5% > 2%
    assert mh.run_checks(checks, {})[0]["ok"] is None                         # no data → no verdict
    assert mh.metrics({"history": [{"operating_margin_num": 38.0}]})["values"]["operating_margin"] == pytest.approx(0.38)


def test_alerts_compare_with_the_last_different_snapshot():
    t0 = datetime(2026, 10, 1, tzinfo=timezone.utc)
    h, _ = mh.append([], mh.snapshot(ev(research()), source="save", now=t0))
    worse = research(moat=gate(score=6.5), ceo=gate(score=6.5))       # moat fails (needs 7), CEO drops 1.5
    e = ev(worse)
    h, _ = mh.append(h, mh.snapshot(e, source="save"))
    checks = mh.run_checks(mh.clean_checks([{"metric": "revenue_growth", "op": "min", "value": 25}]), FUND)
    al = mh.alerts(h, e, checks, {"due": 0})
    kinds = [a["kind"] for a in al]
    assert "gate" in kinds and "score" in kinds and "status" in kinds and "thesis" in kinds
    assert any("Moat now fails" in a["text"] for a in al)
    assert any("CEO fell 8.0 → 6.5" in a["text"] for a in al)
    assert mh.alerts([], ev(research()), [], {"due": 0}) == []


def test_build_never_raises():
    assert mh.build(None, {}, None, None)["available"] is True
    assert mh.build("x", None, None, None)["available"] is False


# ── routes ─────────────────────────────────────────────────────────────────
from test_wealth_routes import client, confirmed_research, env  # noqa: E402,F401  (fixture reuse)


def test_routes_record_history_keep_checks_and_flag_alerts(env):
    app, *_ = env
    a = client(app, 1)
    first = a.get("/api/wealth/mcff/KLAC").get_json()
    assert first["v2"]["available"] and first["v2"]["history"] == []            # nothing judged → no record
    confirmed = confirmed_research(a, buy_high=1500)
    g = confirmed["research"]["moat"]
    c = a.post("/api/wealth/mcff/KLAC/thesis-checks",
               json={"checks": [{"metric": "gross_margin", "op": "min", "value": 99}, {"metric": "x"}]}).get_json()
    assert c["ok"] and len(c["v2"]["checks"]) == 1 and c["v2"]["checks"][0]["metric"] == "gross_margin"
    # Saving the gates again keeps the checks (the form doesn't send them).
    weak = dict(g, score=5)
    saved = a.post("/api/wealth/mcff/KLAC", json={"moat": weak, "ceo": g, "future": g, "buy_high": 1500}).get_json()
    assert saved["evaluation"]["status"] == mc.INSUFFICIENT
    saved = a.post("/api/wealth/mcff/KLAC/confirm",
                   json={"gate": "moat", "draft_id": saved["draft_ids"]["moat"]}).get_json()
    assert saved["research"]["thesis_checks"][0]["value"] == 99
    hist = saved["v2"]["history"]
    assert [h["status"] for h in hist[-3:]] == ["HOLD", mc.INSUFFICIENT, "DO NOT BUY"]
    assert hist[-1]["source"] == "confirm moat"
    assert any("Moat now fails" in x["text"] for x in saved["v2"]["alerts"])
    row = a.get("/api/wealth/mcff-status").get_json()["rows"][0]
    assert row["ticker"] == "KLAC" and any(x["kind"] == "gate" for x in row["alerts"])
    # Viewing without a change adds nothing; another user sees nothing.
    assert len(a.get("/api/wealth/mcff/KLAC").get_json()["v2"]["history"]) == len(hist)
    assert client(app, 2).get("/api/wealth/mcff/KLAC").get_json()["v2"]["history"] == []
