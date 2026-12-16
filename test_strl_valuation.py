"""STRL Thesis regression using SEC Company Facts, CIK 874238, through 2026 Q3."""
from datetime import date, datetime, timezone
from unittest.mock import patch

import pytest

import fundamentals_engine
import historical_multiples
import intel_hub
import intrinsic_research as ir
from test_value_zones import _client

TODAY = date(2026, 12, 16)
QUOTE_TIME = datetime(2026, 12, 16, 13, 40, tzinfo=timezone.utc)


def snapshot():
    # Quarter, filing date, accession suffix, revenue, EBIT, net income, CFO,
    # capex and SBC in USD thousands. Q4 and YTD cash flows are differenced.
    reported = [
        ("2025-12-31", "2026-02-26", "024", 755613, 119967, 87597, 186051, 26389, 5940),
        ("2026-03-31", "2026-05-05", "055", 825675, 137814, 95969, 165568, 19629, 7497),
        ("2026-06-30", "2026-08-04", "103", 1168179, 219261, 155826, 162453, 50017, 7900),
        ("2026-09-30", "2026-10-29", "125", 1563927, 306842, 214933, 99074, 45812, 11000),
    ]
    rows = [dict(period_end=end, filed=filed, source="SEC XBRL", currency="USD",
                 url=f"https://www.sec.gov/Archives/edgar/data/874238/000087423826000{suffix}/",
                 revenue=sales*1000, operating_income=op*1000, net_income=net*1000,
                 cfo=cfo*1000, capex=capex*1000, sbc=sbc*1000)
            for end, filed, suffix, sales, op, net, cfo, capex, sbc in reported]
    rows[-1].update(common_shares=30_600_000, diluted_shares=31_071_000, cash=216_937_000,
                    debt=95_270_000, debt_basis="LongTermDebtNoncurrent + LongTermDebtCurrent",
                    finance_lease_debt=270_000, minority_claims=47_000_000, equity=1_507_944_000,
                    cover_shares=dict(value=30_502_537, as_of="2026-10-27", filed="2026-10-29"))
    data = ir.inputs("STRL", {"currency": "USD"}, {"quarters": rows, "schema": intel_hub.QUARTERS_SCHEMA},
                     None, today=TODAY, bars=dict(symbol="STRL", currency="USD", splits=[],
                                                 timestamps=[1790812800, QUOTE_TIME.timestamp()]))
    assert not data["missing"] and data["share_basis_verified"]
    assert data["shares"] == 31_071_000 and data["revenue"] == 4_313_394_000
    assert data["fcf"] == 471_299_000 and data["sbc"] == 32_337_000
    model = ir.result(data, ir.market({}, TODAY))
    with patch.object(ir, "latest", return_value=None), patch.object(ir, "_insert", return_value=True):
        return ir.record(None, "STRL", model, now=QUOTE_TIME)


def decision(monkeypatch, full, bars=None):
    legacy, client = _client()
    monkeypatch.setattr(legacy, "_auth_required", lambda: False)
    monkeypatch.setattr(legacy, "_ensure_thesis_model", lambda t: False)
    monkeypatch.setattr(legacy, "_refresh_thesis_mcff", lambda u, t: None)
    monkeypatch.setattr(legacy, "_thesis_ath_bars", lambda t: bars)
    monkeypatch.setattr(legacy, "_thesis_live_price", lambda t: dict(price=295.73, epoch=QUOTE_TIME.timestamp()))
    monkeypatch.setattr(fundamentals_engine, "get_fundamentals", lambda t: {"currency": "USD"})
    monkeypatch.setattr("opportunity_engine.get_fundamentals", lambda t: {})
    monkeypatch.setattr(intel_hub, "segments", lambda *a, **kw: {})
    monkeypatch.setattr(ir, "latest", lambda c, t: full)
    monkeypatch.setattr(ir, "history", lambda c, t: [full])
    response = client.get("/api/thesis/decision/STRL?attempt=0")
    assert response.status_code == 200
    result = response.get_json()
    assert result["ok"] and result["decision"]["price"] == 295.73
    assert result["decision"]["price_as_of"] == QUOTE_TIME.isoformat()
    assert "data-bd-alert=" not in result["html"] and "Discounted buy price" not in result["html"]
    return result


def test_optional_price_history_cannot_take_down_strl(monkeypatch):
    full = snapshot()
    baseline = decision(monkeypatch, full)
    bars = {"timestamps": [None, "bad", 10**18, 1790812800, 1790812801],
            "closes": [80, 81, 82, 83, float("nan")]}
    assert historical_multiples.month_ends(bars) == [(date(2026, 10, 1), 83)]
    result = decision(monkeypatch, full, bars)
    assert result["decision"]["fair_value"] == baseline["decision"]["fair_value"] > 0
    assert "Check the valuation math" in result["html"] and "2026-09-30" in result["html"]


@pytest.mark.parametrize("field", ["growth", "discount"])
def test_incomplete_saved_assumptions_do_not_crash_model_lab(monkeypatch, field):
    full = snapshot()
    full["assumptions"]["base"][field] = None
    result = decision(monkeypatch, full)
    assert not result["decision"]["live"]
    assert "Research only" in result["html"] and "Make your own case" not in result["html"]


def test_undated_header_price_cannot_borrow_newer_saved_quote(monkeypatch):
    legacy, _ = _client()
    full = snapshot()
    now = datetime.now(timezone.utc)
    full["quote"] = ir.market({"price": 270, "as_of": now.isoformat()}, now.date())
    monkeypatch.setattr(legacy, "_thesis_live_price", lambda t: {"price": 295.73})
    monkeypatch.setattr(legacy, "_thesis_ath_bars", lambda t: None)
    monkeypatch.setattr(fundamentals_engine, "get_fundamentals", lambda t: {"currency": "USD"})
    monkeypatch.setattr("opportunity_engine.get_fundamentals", lambda t: {})
    monkeypatch.setattr(intel_hub, "segments", lambda *a, **kw: {})
    monkeypatch.setattr(ir, "latest", lambda c, t: full)
    with legacy.app.test_request_context("/api/thesis/decision/STRL"):
        point = legacy._thesis_methods_context("STRL")["point"]
    assert point["price"] == 295.73 and point["price_as_of"] is None
    assert not point["decision_current"] and not point["actionable"]
    assert full["quote"]["price"] == 270
