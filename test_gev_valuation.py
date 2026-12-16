"""GE Vernova SEC Company Facts subset and 10-Q liquidity disclosure.

https://data.sec.gov/api/xbrl/companyfacts/CIK0001996810.json
https://www.sec.gov/Archives/edgar/data/1996810/000199681026000163/gev-20260930.htm
"""
import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

import fundamentals_engine as fe
import intel_hub as hub
import intrinsic_research as ir
import intrinsic_value as iv
import valuation_filing as vf
from test_value_zones import _client

FACTS = (Path(__file__).parent / "tests/fixtures/gev_2026_q3.json").read_bytes()
TEXT = ("As of September 30, 2026 , our Cash, cash equivalents, and restricted cash "
        "was <span>$16.8 billion</span> , $0.4 billion of which was restricted use cash.")
TODAY = date(2026, 12, 16)
CIK = "0001996810"
BARS = dict(symbol="GEV", currency="USD", splits=[], timestamps=[1790775000, 1797431400])


def fetch(text=TEXT):
    with patch.object(fe, "_edgar_cik", return_value=(CIK, "GE Vernova Inc.")), patch.object(fe._req_module, "get") as get:
        resp = get.return_value.__enter__.return_value
        resp.status_code = 200
        resp.json.return_value = {}
        resp.iter_content.side_effect = [[FACTS], [text.encode()]]
        return hub._fetch_quarters("GEV")[0]


def inputs(rows):
    return ir.inputs("GEV", {"currency": "USD"}, {"quarters": rows, "schema": hub.QUARTERS_SCHEMA},
                     None, today=TODAY, bars=BARS)


def test_gev_equity_expense_and_cash_bridge():
    rows = fetch()
    assert [r["sbc"] / 1e6 for r in rows[-4:]] == [257 - 180, 65, 70, 59]
    assert rows[-4]["fact_sources"]["sbc"]["derived"]
    assert rows[-1]["cash"] == 16_764_000_000  # preserve original consolidated amount
    d = inputs(rows)
    assert not d["missing"] and d["share_basis_verified"]
    assert d["interest"] is None and d["fcff"] is None
    assert d["sbc"] == 271_000_000 and d["shares"] == 268_000_000
    assert d["operating_income"] == 2_827_000_000 and d["revenue"] == 44_041_000_000
    assert d["cash"] == 16_364_000_000 and d["debt"] == 2_826_000_000
    assert d["cash_disclosure"]["rounded"]
    base = iv.calculate(d, 759.67)["scenarios"]["base"]
    assert base["value"] == iv.calculate(d, 200)["scenarios"]["base"]["value"] > 0
    assert len(base["forecast"]) == 10
    assert base["value"] == pytest.approx(
        (base["enterprise_value"] + (16764 - 400 - 2826 - 1156) * 1e6) / 268e6)
    d.update(beta=1.1, risk_free={"rate": .04})
    level = ir.model_confidence(d, dict(bear=80, base=100, bull=120))
    assert level["level"] == "low" and any("restricted cash" in r for r in level["reasons"])


@pytest.mark.parametrize("text", ["", TEXT.replace("September", "June"), TEXT.replace("16.8", "16.6"),
                                  TEXT.replace("0.4", "19.1"), TEXT + TEXT])
def test_missing_or_conflicting_disclosure_blocks_value(text):
    d = inputs(fetch(text))
    assert d["cash"] is None and any("Restricted cash" in m for m in d["missing"])
    assert not iv.calculate(d, 759.67)["available"]


def test_exact_cash_needs_same_accession_and_equity_expense_needs_issuer():
    facts = json.loads(FACTS)
    tags = facts["facts"]["us-gaap"]
    cash = tags[hub.COMBINED_CASH]["units"]["USD"][-1]
    part = dict(cash, val=350_000_000)
    tags["RestrictedCash"] = {"units": {"USD": [part]}}
    latest = hub.build_quarters(facts, CIK)[-1]
    assert latest["cash_disclosure"]["rounded"] is False
    part.update(accn="another-filing")
    assert "cash_disclosure" not in hub.build_quarters(facts, CIK)[-1]
    assert hub.build_quarters(facts, "12345")[-1]["sbc"] is None
    assert vf.restricted_cash_disclosure(TEXT, "2026-09-30", cash["val"])["restricted"] == 400e6


def test_gev_thesis_overview(monkeypatch):
    legacy, client = _client()
    quote = ir.market({"price": 759.67, "as_of": TODAY.isoformat()}, TODAY)
    model = ir.result(inputs(fetch()), quote)
    with patch.object(ir, "latest", return_value=None), patch.object(ir, "_insert", return_value=True):
        full = ir.record(None, "GEV", model)
    monkeypatch.setattr(legacy, "_auth_required", lambda: False)
    monkeypatch.setattr(legacy, "_ensure_thesis_model", lambda t: False)
    monkeypatch.setattr(legacy, "_refresh_thesis_mcff", lambda u, t: None)
    monkeypatch.setattr(legacy, "_thesis_live_price", lambda t: quote)
    monkeypatch.setattr(legacy, "_thesis_ath_bars", lambda t: BARS)
    monkeypatch.setattr(fe, "get_fundamentals", lambda t: {"currency": "USD"})
    monkeypatch.setattr("opportunity_engine.get_fundamentals", lambda t: {})
    monkeypatch.setattr(hub, "segments", lambda *a, **kw: {})
    monkeypatch.setattr(ir, "latest", lambda c, t: full)
    monkeypatch.setattr(ir, "history", lambda c, t: [full])
    response = client.get("/api/thesis/decision/GEV")
    assert response.status_code == 200
    result = response.get_json()
    assert result["decision"]["fair_value"] > 0 and not result["decision"]["live"]
    html = result["html"]
    assert "Research estimate" in html and "restricted funds" in html and "Entry prices withheld" in html
    assert "data-bd-alert=" not in html and "data-dollar-fair" not in html and "Discounted buy price" not in html


def test_old_combined_cash_snapshot_is_refreshed_once(monkeypatch):
    rows = fetch()
    rows[-1].pop("cash_disclosure")
    snap = dict(data=dict(quarters=rows, schema=hub.QUARTERS_SCHEMA), created_ts=hub._now().timestamp(),
                created_at=hub._now().isoformat(), sources=[], as_of=rows[-1]["filed"], confidence="high")
    queued = []
    monkeypatch.setattr(hub, "get_snapshot", lambda *args: snap)
    monkeypatch.setattr(hub, "_spawn", queued.append)
    assert hub.quarters("GEV", conn=object(), valuation=True, upgrade_schema=True)["valuation_refresh_pending"]
    rows[-1]["cash_disclosure"] = None
    hub.quarters("GEV", conn=object(), valuation=True, upgrade_schema=True)
    assert queued == ["GEV"]
