"""Segment / product / geography revenue read from an annual report's inline XBRL."""
from types import SimpleNamespace

import filing_segments as fs

DOC = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
      xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
<body>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY26" unitRef="usd" scale="6">5,767.3</ix:nonFraction>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY26_dc" unitRef="usd" scale="6">4,164.2</ix:nonFraction>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY26_ent" unitRef="usd" scale="6">1,603.1</ix:nonFraction>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY25" unitRef="usd" scale="6">5,507.7</ix:nonFraction>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY25_dc" unitRef="usd" scale="6">2,500.0</ix:nonFraction>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY25_ent" unitRef="usd" scale="6">3,007.7</ix:nonFraction>
<ix:nonFraction name="us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax" contextRef="FY26_us" unitRef="usd" scale="6">900</ix:nonFraction>
<ix:header><ix:resources>
<xbrli:context id="FY26"><xbrli:period><xbrli:startDate>2025-02-02</xbrli:startDate><xbrli:endDate>2026-01-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="FY25"><xbrli:period><xbrli:startDate>2024-02-04</xbrli:startDate><xbrli:endDate>2025-02-01</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="FY26_dc"><xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">mrvl:DataCenterMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2025-02-02</xbrli:startDate><xbrli:endDate>2026-01-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="FY26_ent"><xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">mrvl:EnterpriseNetworkingAndOtherMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2025-02-02</xbrli:startDate><xbrli:endDate>2026-01-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="FY25_dc"><xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">mrvl:DataCenterMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2024-02-04</xbrli:startDate><xbrli:endDate>2025-02-01</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="FY25_ent"><xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">mrvl:EnterpriseNetworkingAndOtherMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2024-02-04</xbrli:startDate><xbrli:endDate>2025-02-01</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="FY26_us"><xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="srt:StatementGeographicalAxis">country:US</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>2025-02-02</xbrli:startDate><xbrli:endDate>2026-01-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
</ix:resources></ix:header></body></html>"""


def chunked(b, n=97):
    return (b[i:i + n] for i in range(0, len(b), n))


def test_parse_and_reconcile_products_drops_partial_geography():
    p = fs.parse(chunked(DOC))
    axes = fs.reconcile(p["facts"])
    assert [a["axis"] for a in axes] == ["Products & services"]        # geography covers 900 of 5,767: dropped
    y = axes[0]["years"][0]
    assert y["period_end"] == "2026-01-31" and y["total"] == 5767.3e6
    dc = y["members"][0]
    assert dc["name"] == "Data Center" and round(dc["share"], 3) == 0.722 and round(dc["yoy"], 4) == round(4164.2 / 2500 - 1, 4)
    assert y["members"][1]["name"] == "Enterprise Networking And Other"


def test_member_names():
    assert fs.member_name("mrvl:DataCenterMember") == "Data Center"
    assert fs.member_name("country:US") == "US"
    assert fs.member_name("klac:SemiconductorProcessControlSegmentMember") == "Semiconductor Process Control"


def test_fetch_end_to_end_with_size_cap(monkeypatch):
    import fundamentals_engine as fe
    monkeypatch.setattr(fe, "_edgar_cik", lambda t: ("1835632", "Marvell"))
    sub = {"filings": {"recent": {"form": ["10-Q", "10-K"], "accessionNumber": ["a", "0001835632-26-000010"],
                                  "primaryDocument": ["q.htm", "mrvl-20260131.htm"], "filingDate": ["x", "2026-03-12"],
                                  "reportDate": ["x", "2026-01-31"]}}}

    def get(url, timeout, headers, stream=False):
        if "submissions" in url:
            return SimpleNamespace(status_code=200, json=lambda: sub)
        assert "Host" not in headers
        assert url.endswith("/000183563226000010/mrvl-20260131.htm")
        return SimpleNamespace(status_code=200, iter_content=lambda n: chunked(DOC, n))
    out = fs.fetch("MRVL", get=get)
    assert out["available"] and out["form"] == "10-K" and out["filed"] == "2026-03-12"
    monkeypatch.setattr(fs, "MAX_DOCUMENT", 100)
    out = fs.fetch("MRVL", get=get)
    assert not out["available"] and "could not be read" in out["note"]


def test_hub_caches_segments_and_answers_pending_in_background(tmp_path, monkeypatch):
    import database
    import intel_hub as hub
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    conn = database.get_db()
    spawned = []
    monkeypatch.setattr(hub, "_spawn", spawned.append)
    assert hub.segments("MRVL", conn=conn, background=True)["pending"] and spawned == ["seg:MRVL"]
    calls = []
    out = hub.segments("MRVL", conn=conn, refresh=True, fetch=lambda t: calls.append(t) or {"available": True, "axes": [], "form": "10-K"})
    assert out["available"] and calls == ["MRVL"]
    assert hub.segments("MRVL", conn=conn, background=True)["available"] and calls == ["MRVL"]   # cached
    conn.close()


def test_dossier_script_knows_every_comparison_row():
    """#335 added fcf_margin on the server only; every dossier then failed to open."""
    import re
    import intel_hub as hub
    js = open("static/js/intel.js").read()
    rows = re.search(r"var ROWS = \{(.*?)\};", js, re.S).group(1)
    for k in hub.COMPARE_KEYS:
        assert re.search(r"\b" + k + r"\s*:", rows), k
    assert "ROWS[r.key] ||" in js
