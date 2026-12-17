from datetime import date, datetime, timezone
from unittest.mock import patch

import pytest
import filing_segments
import intrinsic_research as ir
import intrinsic_value as iv
import reverse_valuation
import sotp
import thesis_intel
import valuation_outcomes as outcomes
import valuation_review as review
import wealth_mcff as mc
from test_wealth_mcff import FUND, research
from test_valuation_filing_regression import filed_data


def evaluate(score=82, flags=(), threshold=6):
    f = mc.financials_gate(dict(FUND, score_percent=score, red_flags=list(flags)), fetched_at=date.today().isoformat())
    return mc.evaluate(research(fin=f, thresholds={"financials": threshold}), f, price=100, value_zone=None)


def test_warning_is_not_a_veto_and_custom_threshold_preserves_blockers():
    warning = {"key": "debt_growing_faster_than_revenue", "label": "Leverage"}
    block = {"key": "restated_financials", "label": "Restatement"}
    assert review.quality(evaluate(flags=[warning]))["quality"] == "Qualifies"
    assert review.quality(evaluate(55, [warning]))["quality"] == "Does not qualify"
    assert review.quality(evaluate(55, [warning], 5))["quality"] == "Qualifies"
    report = review.quality(evaluate(90, [warning, block], 5))
    assert report["financial"]["blocking"] == ["Restatement"]
    assert report["financial"]["warnings"] == ["Leverage"]
    assert report["quality"] == "Does not qualify"


@pytest.mark.parametrize("history,status", [
    ([(2025, 94827), (2024, 97690), (2023, 96773)], "watch"),
    ([(2025, 40), (2024, 50), (2023, 60)], "breached"),
    ([(2025, 40), (2024, 50), (2022, 60)], "unchecked"),
    ([(2025, 40), (2024, 50)], "unchecked")])
def test_consecutive_year_rule(history, status):
    strength = thesis_intel.financial_strength({"business_history": [
        dict(period_end=f"{y}-12-31", revenue=v) for y, v in history]})
    assert thesis_intel.tripwires(strength)[0]["status"] == status


def test_segments_tied_to_exact_annual_filing():
    doc = dict(accn="0001628280-26-003952", report_date="2025-12-31")
    axes = filing_segments.segment_evidence(doc, [])
    year = axes[0]["years"][0]
    assert sum(m["value"] for m in year["members"]) == year["total"] == 94827000000
    assert not filing_segments.segment_evidence(dict(doc, accn="new"), [])
    assert not filing_segments.segment_evidence(dict(doc, report_date="2026-12-31"), [])
    assert filing_segments.segment_evidence(doc, axes) == axes


def test_tesla_math_share_basis_and_reverse_margin():
    _, data = filed_data("TSLA")
    base = dict(growth=.2355, margin=.0627, discount=.1264, terminal=.025, years=10,
                reinvestment_rate=.5, terminal_roic=.15, operating_tax_rate=data["tax_rate"])
    a = review.audit(dict(inputs=data, version=iv.VERSION, assumptions={"base":base}), 366.73)
    assert a["owner"] == -997000000 and a["current"] != a["diluted"]
    assert a["corroborated"] and a["ending"] == 3953000000 and not a["aligned"]
    assert a["forecast"] < 0 and a["terminal_share"] > 1
    assert a["goal_exit"] == pytest.approx(912.5415936)
    assert round(a["total"], 2) == 18.48
    assert a["grid"][1]["cells"][1]["value"] == a["total"]
    assert reverse_valuation.solve_margin(a["total"], data, base) == pytest.approx(.0627)
    cap = sotp.capital_basis(data, {})
    assert a["bridge"] == pytest.approx((cap["cash"]-cap["debt"])/cap["shares"])
    assert a["total"] == pytest.approx(a["forecast"] + a["terminal"] + a["bridge"])


def test_saved_forecast_is_immutable_and_date_gated():
    _, data = filed_data("NVDA")
    quote = dict(price=100, current=True, as_of="2026-12-11")
    model = ir.result(data, quote)
    now = datetime(2026,12,11,tzinfo=timezone.utc)
    r = outcomes.freeze(data, model["defaults"], quote, now)
    assert r and set(r["price_cagr"]) == {"3", "5", "10"}
    assert not outcomes.freeze(data, model["defaults"], dict(quote, as_of="2026-12-12"), now)
    assert not outcomes.freeze(dict(data, filed="2026-12-12"), model["defaults"], quote, now)


def test_forward_validation_counts_nonoverlapping_loss_and_missing_data():
    rec = {"issued":"2020-05-01", "priced":"2020-05-01","version":8,
           "price_cagr":{"3":[-.1,.1,.3], "10":[0,.1,.2]}}
    results = {("A",rec["priced"],3):dict(stock=0, benchmark=1, end="2023-05-01")}
    three, ten = outcomes.evaluate([("A",rec),("A",rec),("B",rec)],results,date(2026,12,15))
    assert three["n"] == three["missing"] == three["overlap"] == 1
    assert three["mean_absolute_error"] == pytest.approx(1.1)
    assert three["range_hit_rate"] == 0 and three["mean_excess"] == -1
    assert ten["n"] == 0 and ten["pending"] == 3


def test_decision_uses_current_score_and_shared_methods():
    import test_value_zones as tvz
    from test_thesis_page_valuation import _ctx
    import valuation_router as router
    legacy, client = tvz._client()
    ctx = _ctx("TSLA", .9)
    ctx["full"]["version"] = iv.VERSION
    ctx["methods"] = router.build("TSLA", {}, point=ctx["point"], point_full=ctx["full"],price=ctx["price"])
    with (patch.object(legacy, "_auth_required", return_value=False),
          patch.object(legacy, "_ensure_thesis_model"),
          patch.object(legacy, "_refresh_thesis_mcff", return_value=evaluate(55)),
          patch.object(legacy, "_thesis_methods_context", return_value=ctx)):
        response = client.get("/api/thesis/decision/TSLA").get_json()
    assert response["ok"], response
    d = response["decision"]
    assert "Financial review required" in response["html"] and "5.5/10" in response["html"]
    assert "Thesis compromised" not in response["html"]
    assert "Entry prices withheld" in response["html"] and d["entry_20"] is None
    assert f"${d['fair_value']:,.2f}" in response["html"]
    assert "Blended fair value" not in response["methods_html"]
    assert "Check the valuation math" in response["html"]


def test_outcome_report_reads_only_frozen_observations():
    import sqlite3
    import json
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("create table intel_snapshots (ticker text, kind text, data text)")
        frozen = dict(issued="2020-01-01", priced="2020-01-01", version=8, price_cagr={"5":[0,.1,.2]})
        conn.execute("insert into intel_snapshots values (?,?,?)", ("DELISTED", ir.KIND, json.dumps({"forecast_record": frozen})))
        conn.execute("insert into intel_snapshots values (?,?,?)", ("DELISTED", ir.KIND, "{}"))
        rows = outcomes.report(conn, {("DELISTED","2020-01-01",5):dict(end="2024-12-31",stock="0",benchmark="2")}, date(2026,12,15))
        assert rows[0]["mean_absolute_error"] == pytest.approx(1.1)
    finally:
        conn.close()
