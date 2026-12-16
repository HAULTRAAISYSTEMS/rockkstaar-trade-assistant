"""Regression cases for incomplete V8 decision cards."""
from datetime import date, datetime, timezone
from unittest.mock import patch

import pytest

import adr_earnings as adr
import intel_hub as hub
import intrinsic_research as ir
import valuation_filing as vf
from test_intrinsic_value import db, quarters
from test_valuation_filing import _Resp
from test_value_zones import _client

TODAY = date(2026, 12, 16)
VISA = "https://www.sec.gov/Archives/edgar/data/1403161/000140316126000134/"
NOTE = b"""<html xmlns:x="urn:xbrl" xmlns:ix="urn:inline">
<x:context id="total"><x:entity><x:identifier>0001403161</x:identifier></x:entity>
<x:period><x:instant>2026-09-30</x:instant></x:period></x:context>
<x:context id="class"><x:entity><x:identifier>0001403161</x:identifier><x:segment/></x:entity>
<x:period><x:instant>2026-09-30</x:instant></x:period></x:context>
<ix:nonFraction contextRef="class" unitRef="shares" name="v:SharesOutstandingAsConvertedBasis" scale="6">1,728</ix:nonFraction>
<ix:nonFraction contextRef="total" unitRef="shares" name="v:SharesOutstandingAsConvertedBasis" scale="6">1,867</ix:nonFraction>
</html>"""


def bars(ticker):
    return dict(symbol=ticker, currency="USD", splits=[], timestamps=[1650000000, 1797294000])


def visa_rows():
    rows = quarters()
    for row in rows:
        row.update(url=VISA, filed="2026-11-05")
    def read(url, **kw):
        assert url == VISA + "v-20260930.htm" and "Host" not in kw["headers"]
        return _Resp(body=NOTE)
    rows[-1]["converted_shares"] = vf.fetch_visa_shares(rows[-1], get=read, headers={"Host": "data.sec.gov"})
    return rows


def test_visa_uses_only_consolidated_class_a_equivalents():
    rows = visa_rows()
    rows[-1].update(common_shares=1728e6, cover_shares=dict(value=1728e6, as_of="2026-09-30", filed="2026-11-05"))
    def inputs():
        return ir.inputs("V", {"currency": "USD", "capital": {"current_shares": 123}},
                         {"quarters": rows}, None, today=TODAY, bars=bars("V"))
    d = inputs()
    assert d["shares"] == 1867e6 and d["share_basis_verified"] and not d["missing"]
    assert not d["cover_matches_end"]
    rows[-1]["converted_shares"]["as_of"] = "2025-09-30"
    assert inputs()["shares"] is None and inputs()["missing"]
    assert vf.visa_converted_shares(NOTE, "2025-09-30") is None
    assert vf.visa_converted_shares(NOTE.replace(b"<x:segment/>", b""), "2026-09-30") is None
    assert not vf.visa_converted_shares(b"unavailable", "2026-09-30")


def test_visa_cache_upgrade_and_failed_model_recovery(db, monkeypatch):
    import intrinsic_routes
    import wealth_routes
    monkeypatch.setattr(intrinsic_routes, "_today", lambda: TODAY)
    monkeypatch.setattr(intrinsic_routes, "_risk_free", lambda: None)
    rows = visa_rows()
    evidence = rows[-1].pop("converted_shares")
    q = {"quarters": rows, "schema": hub.QUARTERS_SCHEMA}
    def cache():
        hub.put_snapshot(db, "V", "quarters", "latest", q, sources=[], as_of="2026-11-05", confidence="high")
    cache()
    failed = ir.inputs("V", {"currency": "USD"}, q, None, today=TODAY)
    ir.observe(db, "V", failed, ir.market({}, TODAY))
    bp = wealth_routes.create_wealth_blueprint(current_user=lambda: None, bars_lookup=bars,
            price_lookup=lambda ts: {}, fundamentals_lookup=lambda t: ({"currency": "USD"}, None))
    queued = []
    monkeypatch.setattr(hub, "_spawn", queued.append)
    assert bp.intrinsic_ensure_model(db, "V") and queued == ["V"]
    rows[-1]["converted_shares"] = evidence
    cache()
    bp.intrinsic_ensure_model(db, "V")
    point = ir.latest(db, "V")
    assert point["inputs"]["shares"] == 1867e6 and point["values"]["base"] > 0


def test_deere_year_end_gap_only_permits_research():
    rows = quarters(("2025-11-02", "2026-02-01", "2026-05-03", "2026-08-02"))
    for r in rows:
        r["url"] = "https://www.sec.gov/Archives/edgar/data/315189/000110465926102213/"
    rows[-1].update(filed="2026-08-27", diluted_shares=270700000,
                    cover_shares=dict(value=269625412, as_of="2026-08-02", filed="2026-08-27"))
    def inputs(b, today=TODAY):
        return ir.inputs("DE", {"currency":"USD"}, {"quarters": rows}, None, today=today, bars=b)
    d = inputs(bars("DE"))
    assert d["reported_current_shares"] == 269625412 and d["shares"] == 270700000
    assert d["aged_share_count"] and d["method"] == "residual_income"
    model = ir.result(d, ir.market({}, TODAY))
    assert model["available"] and model["confidence"]["level"] == "low"
    assert inputs(None)["shares"] and not inputs(None)["share_basis_verified"]
    assert not inputs(bars("V"))["shares"]
    assert not inputs(bars("DE"), date(2027, 3, 1))["shares"]
    rows[-1]["diluted_shares"] *= 5
    assert not inputs(None)["shares"]


def tsm_rows():
    recent = {k: [] for k in ("form", "accessionNumber", "primaryDocument", "filingDate")}
    replies = {}
    for i, (filed, name, label, end, eps) in enumerate([
        ("2026-10-15", "a3q26", "third", "September 30, 2026", "4.60"),
        ("2026-07-16", "a2q26", "second", "June 30, 2026", "4.31"),
        ("2026-04-16", "a1q26", "first", "March 31, 2026", "3.49"),
        ("2026-01-15", "a4q25", "fourth", "December 31, 2025", "3.14"),
    ]):
        doc = "tsm-" + filed.replace("-", "") + "x6k.htm"
        acc = f"0001046179-26-{i:06d}"
        for k, value in zip(recent, ("6-K", acc, doc, filed)):
            recent[k].append(value)
        base = adr.ARCHIVE + acc.replace("-", "") + "/"
        link = name + "e_withguidancexfinal.htm"
        replies[base+doc] = f'<a href="{link}">Exhibit</a>'.encode()
        replies[base+link] = (f"(NYSE: TSM) diluted earnings per share of NT$29.43 (US${eps} per ADR unit) "
                              f"for the {label} quarter ended {end}.").encode()
    def get(url, **kw):
        if url == adr.SUBMISSIONS:
            return _Resp(payload={"filings":{"recent": recent}})
        return _Resp(body=replies[url])
    return adr.load_reports(get=get, headers={}, today=TODAY)


def test_tsm_uses_reported_usd_per_adr_without_another_conversion():
    rows = tsm_rows()
    compare = adr.comparison(rows, TODAY)
    assert compare["eps"] == 15.54 and compare["cases"][1]["value"] == 310.80
    assert not adr.comparison(rows[:3], TODAY)
    assert not adr.comparison([rows[0], *rows[:3]], TODAY)
    assert not adr.comparison(rows, date(2027, 4, 1))
    assert not adr.comparison(rows, TODAY, {"splits": [{"date": 1797294000}]})
    assert not adr.extract(b"NT$29.43 per share", date(2026, 9, 30))


def test_tsm_cached_failure_retries_and_keeps_a_complete_set(db, monkeypatch):
    monkeypatch.setattr(hub, "_now", lambda: datetime(2026, 12, 16, tzinfo=timezone.utc))
    import tsm_statements
    monkeypatch.setitem(tsm_statements.ARCHIVED, "reports", [])
    queue = []
    monkeypatch.setattr(hub, "_spawn", queue.append)
    assert adr.lookup() == (None, True) and queue == ["adr:TSM"]
    rows = tsm_rows()
    monkeypatch.setattr(adr, "load_reports", lambda **kw: rows)
    adr.refresh()
    assert adr.lookup()[0]["eps"] == 15.54
    monkeypatch.setattr(adr, "load_reports", lambda **kw: [])
    adr.refresh()
    assert adr.lookup()[0]["refresh_failed"] and len(queue) == 1


@pytest.mark.parametrize("ready,pending,attempt", [(True,False,1), (False,True,0), (False,True,8), (False,False,0)])
def test_adr_card_does_not_promote_examples_to_targets(ready, pending, attempt):
    legacy, client = _client()
    ctx = {"point": {}, "full": None, "methods": {"rows": []}, "price": 314.64}
    example = adr.comparison(tsm_rows(), TODAY) if ready else None
    with (patch.object(legacy, "_auth_required", return_value=False),
          patch.object(legacy, "_refresh_thesis_mcff", return_value=None),
          patch.object(legacy, "_thesis_methods_context", return_value=ctx),
          patch.object(adr, "lookup", return_value=(example, pending))):
        r = client.get(f"/api/thesis/decision/TSM?attempt={attempt}").get_json()
    assert r["ok"] and "M.C.F.F. verdict" in r["html"]
    assert not r["decision"]["live"] and not r["decision"]["entry_20"]
    if ready:
        assert "Blended P/E scenario" in r["html"] and "$248.64" in r["html"]
        assert f"${310.80 / 1.2**5:.2f}" in r["html"] and "Discounted buy price" not in r["html"]
        assert "$15.54" in r["html"] and "$310.80" in r["html"] and "20.2×" in r["html"]
    elif pending and attempt < 8:
        assert "data-bd-building" in r["html"]
    else:
        assert "data-bd-building" not in r["html"] and "Retry SEC 6-K" in r["html"]
