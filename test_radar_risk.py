"""Radar dilution and risk intelligence. Filings, facts and text are made-up fixtures."""
from datetime import date

import radar_risk as rr

TODAY = date(2026, 12, 14)


def subs(*rows):
    cols = {"form": [], "filingDate": [], "items": [], "accessionNumber": [], "primaryDocument": [], "reportDate": []}
    for form, filed, items, doc in rows:
        cols["form"].append(form); cols["filingDate"].append(filed); cols["items"].append(items)
        cols["accessionNumber"].append("0001-26-" + filed.replace("-", "")); cols["primaryDocument"].append(doc)
        cols["reportDate"].append("")
    return {"filings": {"recent": cols}}


def test_index_flags_offerings_listing_and_charter_items():
    import filing_signals
    rows = filing_signals._rows(subs(("8-K", "2026-12-01", "3.02,9.01", "a.htm"), ("8-K", "2026-10-01", "3.01", "b.htm"),
                                     ("8-K", "2026-11-20", "5.03", "c.htm"), ("EFFECT", "2026-11-30", "", ""),
                                     ("NT 10-Q", "2026-11-15", "", "d.htm"), ("S-3", "2025-01-10", "", "e.htm"),
                                     ("424B5", "2026-06-01", "", "f.htm"), ("424B4", "2026-12-10", "", "g.htm"))["filings"]["recent"])
    items = {i["kind"]: i for i in rr.from_index(rows, cik="123", today=TODAY)}
    assert items["unregistered_sale"]["dilution"] == "confirmed" and items["prospectus"]["dilution"] == "confirmed"
    assert items["delisting"]["level"] == "danger" and "reverse split" in items["charter"]["why"]
    assert items["effective"]["dilution"] == "potential" and items["late_filing"]["form"] == "NT 10-Q"
    assert items["shelf"]["dilution"] == "potential" and items["prospectus_supplement"]["kind"] == "prospectus_supplement"
    assert items["prospectus"]["url"].startswith("https://www.sec.gov/Archives/edgar/data/123/")


def test_assess_finds_atm_warrants_convertibles_and_going_concern(monkeypatch):
    import fundamentals_engine as fe
    monkeypatch.setattr(fe, "_edgar_cik", lambda s: ("0000123", "Xyz"))
    rr._cache.clear()
    facts = {"facts": {"us-gaap": {
        "ClassOfWarrantOrRightOutstanding": {"units": {"shares": [{"val": 4_500_000, "end": "2026-09-30", "filed": "2026-11-10"}]}},
        "ConvertibleNotesPayableCurrent": {"units": {"USD": [{"val": 2_000_000, "end": "2026-09-30", "filed": "2026-11-10"}]}}}}}

    def fetch(url, limit=None):
        if "submissions" in url:
            return subs(("424B5", "2026-09-01", "", "atm.htm"), ("10-Q", "2026-11-10", "", "q.htm"))
        if "companyfacts" in url:
            return facts
        if url.endswith("atm.htm"):
            return "... entered into an At-The-Market Sales Agreement with ..."
        if url.endswith("q.htm"):
            return "These conditions raise substantial doubt about the Company's ability to continue as a going concern."
        return None
    row = {"symbol": "XYZQ", "price": 3.0, "avg10_volume": 100_000, "spread_pct": 18.0, "spread_state": "unreliable",
           "gain_pct": 140.0, "catalyst": None}
    r = rr.assess("XYZQ", row, fetch=fetch, today=TODAY, stories=[])
    kinds = {i["kind"] for i in r["items"]}
    assert {"atm", "warrants", "convertible", "going_concern", "spread", "liquidity", "pump"} <= kinds
    assert r["dilution"] == "potential" and r["level"] == "danger" and r["available"] and not r["partial"]
    rr._cache.clear()


def test_missing_information_is_unknown_never_low(monkeypatch):
    import fundamentals_engine as fe
    monkeypatch.setattr(fe, "_edgar_cik", lambda s: ("0000123", "Xyz"))
    rr._cache.clear()
    r = rr.assess("XYZQ", None, fetch=lambda url, limit=None: None, today=TODAY, stories=[])
    assert r["dilution"] == "unknown" and r["level"] == "unknown" and not r["available"]
    assert "not treated as low risk" in r["note"]
    rr._cache.clear()
    # A clean filing index with every check run: "none found", with the caveat.
    def fetch(url, limit=None):
        if "submissions" in url:
            return subs(("10-Q", "2026-11-10", "", "q.htm"))
        return {} if "companyfacts" in url else "nothing to see"
    r = rr.assess("XYZQ", None, fetch=fetch, today=TODAY, stories=[])
    assert r["dilution"] == "none_found" and r["level"] == "clear" and "not that the risk is low" in r["note"]
    rr._cache.clear()


def test_news_risks_from_the_stream():
    stories = [{"headline": "XYZQ Prices $5 Million Registered Direct Offering", "url": "u1", "published_at": "2026-12-12T13:00:00Z",
                "analysis": {"category": "offering", "dilution": "confirmed"}},
               {"headline": "XYZQ Announces 1-for-10 Reverse Split", "url": "u2", "published_at": "2026-12-11T13:00:00Z",
                "analysis": {"category": "reverse_split"}}]
    got = {i["kind"]: i for i in rr.news_risks("XYZQ", stories)}
    assert got["offering_news"]["dilution"] == "confirmed" and got["reverse_split"]["url"] == "u2"


def test_board_view_has_top_gainers_and_risk_flags(tmp_path, monkeypatch):
    import time
    import radar
    import radar_data
    monkeypatch.setattr(radar_data, "float_for", lambda sym, **kw: {"float": None, "outstanding": None})
    rows = [{"symbol": "AAQQ", "price": 3.0, "gain_pct": 40.0, "rvol": 9.0, "status": "Normal", "session": "pre_market",
             "spread_pct": 22.0, "spread_state": "unreliable", "avg10_volume": 50_000},
            {"symbol": "BBQQ", "price": 6.0, "gain_pct": 8.0, "rvol": 3.0, "status": "Normal", "session": "pre_market"},
            {"symbol": "CCQQ", "price": 60.0, "gain_pct": 90.0, "rvol": 3.0, "status": "Normal"}]
    v = radar.view(radar.clean_criteria({}), {"full_at": time.time(), "hot_at": time.time(), "rows": rows})
    assert [g["symbol"] for g in v["top_gainers"]] == ["AAQQ", "BBQQ"]          # CCQQ is outside $2-$20
    flags = {f["kind"] for f in v["risk_board"][0]["flags"]}
    assert v["risk_board"][0]["symbol"] == "AAQQ" and {"spread", "liquidity"} <= flags
