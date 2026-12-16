"""Research coverage must follow the evidence, including for unfamiliar symbols."""
from datetime import date
import json
from unittest.mock import MagicMock

import pytest

import filing_summary as reports
import fundamentals_engine as fe
import intel_hub as hub
import intrinsic_research as research
import sec_supplements as ss
from test_intrinsic_value import quarters
from test_valuation_filing_regression import filed_data


def _bank():
    rows = quarters()
    for r in rows:
        r.update(common_income=20, declared_common=8, preferred_dividends=4,
                 preferred=50, dividends=None, common_shares=100, url="https://www.sec.gov/example")
    return rows


def _model(rows, business="bank"):
    return research.inputs("EXAMPLE", {"business_type": business, "currency": "USD"},
                           {"quarters": rows}, None, today=date(2026, 12, 10))


def test_common_income_equity_and_payout_use_the_same_class():
    rows = _bank()
    data = _model(rows)
    assert data["method"] == "residual_income" and not data["missing"]
    assert data["equity"] == 600 and data["earnings"] == 80 and data["dividends"] == 32
    assert data["roe"] == pytest.approx(80/600)
    rows[-1]["preferred"] = None
    assert any("Preferred" in s for s in _model(rows)["missing"])
    rows[-1]["declared_common"] = None
    assert _model(rows)["dividends"] is None


def test_estimated_payout_requires_complete_split_consistent_basis():
    rows = _bank()
    for r in rows:
        r.update(declared_common=None, declared_dps=.08, basic_shares=100)
    assert _model(rows)["dividends"] == 32
    rows[0]["basic_shares"] = 50
    assert _model(rows)["dividends"] is None


def _xml():
    context = lambda key, member: f"""<context id="{key}"><entity><identifier>111</identifier>{member}</entity>
        <period><instant>2026-09-30</instant></period></context>"""
    text = """<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:d="http://xbrl.sec.gov/dei/2026"
       xmlns:g="http://fasb.org/us-gaap/2026" xmlns:m="http://xbrl.org/2006/xbrldi" xmlns:e="issuer">
       <unit id="s"><measure>shares</measure></unit><unit id="u"><measure>iso4217:USD</measure></unit>
       <d:DocumentType contextRef="c">10-Q</d:DocumentType>
       <d:DocumentPeriodEndDate contextRef="c">2026-09-30</d:DocumentPeriodEndDate>
       <e:PreferredStockCarryingValue contextRef="c" unitRef="u">2000</e:PreferredStockCarryingValue>"""
    text += context("c", "")
    for key, value in (("A", 900), ("B", 100)):
        text += context(key, f'<segment><m:explicitMember dimension="g:StatementClassOfStockAxis">g:CommonClass{key}Member</m:explicitMember></segment>')
        for name in ("d:EntityCommonStockSharesOutstanding", "g:CommonStockSharesOutstanding"):
            text += f'<{name} contextRef="{key}" unitRef="s">{value}</{name}>'
    return (text + "</xbrl>").encode()


def test_missing_or_unequal_classes_cannot_manufacture_an_entry():
    row = dict(period_end="2026-09-30", filed="2026-10-31", form="10-Q", diluted_shares=1005)
    body = _xml()
    extra = ss.instance(body, "111", row)
    assert extra["preferred"] == 2000 and extra["class_count"]["value"] == 1000
    assert not ss.instance(body, "222", row)
    assert "class_count" not in ss.instance(body, "111", dict(row, diluted_shares=100))
    assert "class_count" not in ss.instance(body.replace(b'contextRef="B"', b'contextRef="omitted"', 1), "111", row)
    rows = quarters()
    for r in rows:
        r.update(url="https://www.sec.gov/example")
    rows[-1].update(row, **extra)
    data = research.inputs("SAMPLE", {"currency": "USD"}, {"quarters": rows}, None,
                           today=date(2026,12,10), bars=dict(currency="USD", symbol="SAMPLE", splits=[],
                                                          timestamps=[1699999999,1796860800]))
    assert data["shares"] == 1005 and not data["share_basis_verified"]


def test_single_download_uses_issuer_and_discards_irrelevant_tags(monkeypatch):
    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [json.dumps({"cik": 222, "facts": {"us-gaap": {
        "Revenues": {}, "Unrelated": {}}}}).encode()]
    monkeypatch.setattr(fe._req_module, "get", lambda *a, **kw: response)
    assert not hub._statement_tags("111", fe)
    assert set(hub._statement_tags("222", fe)["facts"]["us-gaap"]) == {"Revenues"}


def _table(lines):
    return ("<table>" + "".join("<tr><td>"+s+"</td></tr>" for s in lines) + "</table>").encode()


def test_prospectus_comparatives_require_reconciled_totals():
    doc = dict(form="424B4", filed="2026-06-01")
    raw = _table(["Three Months Ended March 31, Year Ended December 31,", "2026 2025 2025 2024 2023",
                  "(in millions, except per share data)", "Revenue $ 47 40 180 140 100",
                  "Total costs and expenses 60 40 200 130 100", "Income (loss) from operations (13) 0 (20) 10 0",
                  "Net income (loss) (5) 2 (11) 6 1"])
    result = reports.parse(raw, doc)
    assert result["years"][0]["revenue"] == 180e6 and result["interim"]["net_income"] == -5e6
    assert not reports.parse(raw.replace(b"200", b"400"), doc)


def test_local_currency_interim_and_annual_are_separate(monkeypatch):
    raw = _table(["In millions of Won and number of consolidated subsidiaries",
                  "For the nine months ended September 30, 2026 For the year ended December 31, 2025 For the year ended December 31, 2024",
                  "Revenue 200 100 80", "Operating profit 40 10 5", "Profit for the period 30 8 3"])
    result = reports.parse(raw, dict(form="6-K", filed="2026-11-01", url="https://www.sec.gov/example"))
    assert result["years"][0]["revenue"] == 100e6
    monkeypatch.setattr(reports, "cached", lambda _: {"summary": result})
    decision = {}
    reports.overview(decision, "EXAMPLE", {})
    assert decision["reported"]["unit"] == "KRW" and decision["reported"]["end"] == "2026-09-30"
    assert not decision.get("fair_value") and not decision.get("building")


def test_failed_terminal_model_displays_separate_cash_scenario_only(monkeypatch):
    monkeypatch.setattr(reports, "cached", lambda _: {})
    _, inputs = filed_data("CRWD")
    model = research.result(inputs, {"current": True, "price": 200})
    full = dict(inputs=inputs, failure=model["scenarios"]["base"]["reason"], assumptions=model["defaults"])
    ctx = dict(point={"financial_current": True}, full=full)
    d = {}
    reports.overview(d, "EXAMPLE", ctx)
    assert d["cash_scenario"] and not d["live"] and not d["actionable"]
    assert d["target_math"]["discount"] == pytest.approx(.8*d["fair_value"])
    assert d["target_math"]["entry"] == pytest.approx(d["target_math"]["exit"]/1.2**5)
    for gap in ({"share_basis_verified": False}, {"fcff": -1}, {"currency": "KRW"}, {"missing": ["debt"]}):
        ctx["full"] = dict(full, inputs=dict(inputs, **gap))
        d = {}
        reports.overview(d, "EXAMPLE", ctx)
        assert not d.get("cash_scenario")
