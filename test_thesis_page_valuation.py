"""The Thesis & Valuation card shows every requested figure, from real filed models."""
from unittest.mock import patch

import pytest

import buy_decision as bd
import intrinsic_research as ir
from test_reachability import bars_ending_at, bars_from, walk
from test_valuation_zones import build

HEADLINES = ("Market price", "Blended fair value", "Discounted buy price", "20% return entry price",
             "Load the boat price", "Five-year scenarios · annualized", "Buy target reachability",
             "Future fair value projections", "Reverse valuation", "M.C.F.F. verdict")


def _ctx(ticker, mult, *, verified=True, **kw):
    from datetime import date
    import intrinsic_value as iv

    p, full, _ = build(ticker, mult, **kw)
    if verified:
        # The real filed inputs stay unchanged; simulate a current, saved
        # snapshot and a deliberately nonbinding personal ceiling.
        today = date.today().isoformat()
        full["id"] = 77
        p.update(model_id=77, model_version=iv.VERSION, as_of=today,
                 price_as_of=today, financial_current=True,
                 investor_zone={"high": 1e5})
    return {"point": p, "full": full, "methods": {"rows": []}, "price": p["price"],
            "live": {"as_of": p["price_as_of"]}, "bars": bars_ending_at(p["price"]),
            "data": {"eps_forward_basis": None}}


def _html(ctx, gates=None):
    import test_value_zones as tvz
    legacy, client = tvz._client()
    with patch.object(legacy, "_auth_required", return_value=False), \
            patch.object(legacy, "_ensure_thesis_model"), patch.object(legacy, "_refresh_thesis_mcff", return_value=None), \
            patch.object(legacy, "_thesis_methods_context", return_value=ctx), \
            patch.object(ir, "saved_gates", return_value=gates or []):
        r = client.get("/api/thesis/decision/NVDA").get_json()
    assert r["ok"], r
    return r


def test_card_shows_all_ten_headline_items_and_extras_from_a_real_filed_model():
    r = _html(_ctx("NVDA", 0.9))
    html = r["html"]
    for item in HEADLINES:
        assert item in html, item
    d = r["decision"]
    assert d["live"] and d["verdict"] == "withheld" and not d["buy_allowed"]
    assert d["entry_20"] < d["price"] and d["load_boat_price"] and d["discounted_buy"]
    assert d["cents_fair"] == pytest.approx(d["price"] / d["fair_value"] * 100)
    assert d["blended"] and "How the blend works" in html
    summary = html.split('aria-label="Key prices"', 1)[1].split("</section>", 1)[0]
    assert summary.count('class="tw-target ') == 3
    assert summary.count("data-market-key") == 1
    assert html.count("data-dollar-fair") == 1
    assert f'data-dollar-fair="{d["fair_value"]}"' in html
    assert html.count("Blended fair value") == 1 and "bdx-ladder" not in html
    for field in ("fair_value", "discounted_buy", "entry_20"):
        assert f"${d[field]:,.2f}" in summary
    assert d["fair_basis"] in summary and d["fair_basis"] not in r["methods_html"]
    assert d["reach"]["available"] and d["reverse"]["available"] and d["return_basis"] == "projection"
    assert "model" not in (d.get("projection") or {})                  # the year-by-year model is not repeated here
    assert "bdx-strip" in html and "data-bd-projection" in html
    reach = html.split("Buy target reachability", 1)[1].split("Future fair value projections", 1)[0]
    assert "24-month chance" in reach and "52-week high / low" in reach and "Worst fall on record" in reach
    for label in ("Discounted buy price", "20% return entry price", "Load the boat price"):
        assert label in reach                                         # every target gets a reachability row
    reverse = html.split("Reverse valuation", 1)[1]
    assert "Growth the price needs" in reverse and "EPS for 20% a year" in reverse and "Analyst estimates are not available" in reverse


def test_card_reports_insufficient_data_without_price_history_and_never_invents_odds():
    ctx = _ctx("NVDA", 0.4)
    ctx["bars"] = None
    html = _html(ctx)["html"]
    assert "Insufficient data" in html and "24-month chance" not in html


def test_unverified_filed_estimate_keeps_research_but_never_enables_entry():
    r = _html(_ctx("NVDA", 0.4, verified=False))
    html, d = r["html"], r["decision"]
    assert "Research only" in html and "20% discount scenario" in html
    assert "Discounted buy price" not in html and "data-bd-alert=" not in html
    assert "Buy target reachability" not in html and not d["buy_allowed"]


def test_compromised_thesis_banner_names_the_failed_gate():
    ctx = _ctx("NVDA", 0.1, quality="Does not qualify")
    gates = [{"key": "moat", "name": "Moat", "score": 4.0, "passed": False}, {"key": "ceo", "name": "CEO", "score": 7.0, "passed": True}]
    html = _html(ctx, gates)["html"]
    assert "20% discount scenario" in html and "20% annual return · 5 years" in html
    assert "Discounted buy price" not in html and "data-bd-alert=" not in html
    assert "Thesis compromised" in html and "failed on Moat" in html


def test_projection_route_serves_the_saved_model_and_validates_input():
    import test_value_zones as tvz
    legacy, client = tvz._client()
    p, full, base = build("KLAC", 0.9)
    legacy.app.config["WTF_CSRF_ENABLED"] = False
    try:
        with patch.object(legacy, "_auth_required", return_value=False), \
                patch.object(ir, "latest", return_value=full), \
                patch.object(legacy, "_thesis_live_price", return_value={"price": p["price"], "as_of": "2026-12-12"}):
            ok = client.get("/api/thesis/projection/KLAC").get_json()
            assert ok["ok"] and ok["available"] and len(ok["rows"]) == 11 and ok["components"][0]["value"] == pytest.approx(base)
            assert ok["fair_value"] == pytest.approx(bd.decide(point=p, full=full)["fair_value"])
            moved = client.post("/api/thesis/projection/KLAC", json={"required_return": 30, "margin_of_safety": 40}).get_json()
            assert moved["fair_value"] == ok["fair_value"] and moved["entry"]["required"] < ok["entry"]["required"]
            bad = client.post("/api/thesis/projection/KLAC", json={"growth": 90})
            assert bad.status_code == 400 and "outside" in bad.get_json()["error"]
            assert client.get("/api/thesis/projection/not%20a%20ticker!").status_code in (400, 404)
    finally:
        legacy.app.config["WTF_CSRF_ENABLED"] = True


def test_page_says_already_below_the_target_when_the_price_has_fallen_that_far():
    html = _html(_ctx("NVDA", 0.4))["html"]
    assert "Already at or below the 20% entry price" in html


def test_history_section_compares_previous_and_current_and_names_what_changed():
    from test_thesis_change import real
    older, newer = real(price=100), real(price=80)
    older = {**older, "period_end": "2026-06-30", "created_at": "2026-07-30T00:00:00"}
    newer = {**newer, "period_end": "2026-09-30", "created_at": "2026-10-30T00:00:00"}
    with patch.object(ir, "history", return_value=[older, newer]):
        r = _html(_ctx("NVDA", 0.9))
    html, vh = r["html"], r["decision"]["valuation_history"]
    assert vh["available"] and vh["count"] == 2 and vh["change"]["kind"] in ("cheaper_not_better", "unchanged", "pricier_not_worse")
    assert "Valuation history" in html and "2026-06-30" in html and "2026-09-30" in html and "pj-fair" in html


def test_history_section_says_so_when_nothing_is_saved():
    with patch.object(ir, "history", return_value=[]):
        r = _html(_ctx("NVDA", 0.9))
    assert r["decision"]["valuation_history"]["available"] is False
    assert "No valuation has been saved" in r["html"]


@pytest.mark.parametrize("overrides", [
    {"confidence": {"level": "low", "reasons": ["Scenario spread is wide or scenario order needs review"]}},
    {"decision_current": False},
    {"price_as_of": "2000-01-01"},
    {"model_id": 12345},
])
def test_unverified_comparisons_cannot_appear_in_overview_or_model_lab(overrides):
    ctx = _ctx("NVDA", .4)
    ctx["point"].update(overrides)
    ctx["live"]["as_of"] = ctx["point"]["price_as_of"]
    html = _html(ctx)["html"]
    assert "Dollar comparison withheld" in html
    assert "data-dollar-fair" not in html and 'data-k="cents_central"' not in html
    assert "data-bd-alert=" not in html and "Discounted buy price" not in html


def test_ownership_review_is_separate_from_current_fair_value_and_price():
    gates = [{"name": name, "passed": True, "score": 8}
             for name in ("Moat", "CEO", "Financials", "Future")]
    approved = _html(_ctx("NVDA", 1.5), gates)
    assert "Passes your long-term ownership screen" in approved["html"]
    assert not approved["decision"]["buy_allowed"]
    gates[0].update(passed=None, score=None)
    pending = _html(_ctx("NVDA", 1.5, quality="Insufficient evidence"), gates)
    assert "Long-term ownership is undecided" in pending["html"]
    assert "saved check is out of date" not in pending["html"]
    assert pending["decision"]["fair_value"] == approved["decision"]["fair_value"]
    assert "data-received" in pending["html"] and "data-dollar-fair" in pending["html"]
    assert "Discounted buy price" not in pending["html"] and "data-bd-alert=" not in pending["html"]
